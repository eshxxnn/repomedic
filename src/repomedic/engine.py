"""The scan engine: one function, ``scan_repository``, shared by the CLI and the dashboard.

It is a plain sequential ``for`` loop started by an explicit user action. There is no
scheduler, queue, daemon or background trigger.

    index -> for each selected unit:
                 mark in_progress
                 re-check the unit's source hash (code must not change mid-scan)
                 build bounded context -> model call -> strict parse -> validate
                 save inspection + findings
                 if the user opted in (--verify): reproduce each finding in Docker
             -> finalize run.json
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from . import sandbox
from .artifacts import RunStore, derive_counts, utcnow
from .verify import VerificationOutcome, verify_finding
from .context import DEFAULT_BUDGET_CHARS, build_bounded_context
from .index import index_repository, read_unit_source
from .models import Finding, InspectionRecord, RunManifest
from .remote import fetch_repo, looks_remote
from .provider import ClaudeCodeProvider, Provider, ProviderCallError, ProviderUnavailable
from .scanner import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt, output_schema, parse_model_output, validate_hypotheses

MAX_CONSECUTIVE_ERRORS = 3  # e.g. usage limit reached / auth expired: stop instead of burning through units


@dataclass
class ScanConfig:
    repo_path: Path | str  # local folder, or a repository URL (https://github.com/owner/repo)
    runs_dir: Path = Path("runs")
    max_units: int | None = None
    include_tests: bool = False
    model: str = "sonnet"
    verify: bool = False  # only ever set from an explicit CLI flag / UI checkbox
    context_budget_chars: int = DEFAULT_BUDGET_CHARS
    run_id: str | None = None  # lets the dashboard know the run folder before the scan process starts
    section: str | None = None  # scan only this repo-relative folder (e.g. "frontend")


@dataclass
class ProgressEvent:
    run_id: str
    run_dir: Path
    index: int  # 1-based position in the selected units
    total: int
    unit_id: str
    phase: str  # "in_progress" | "completed" | "error" | "finished"
    counts: dict = field(default_factory=dict)
    message: str = ""


ProgressCallback = Callable[[ProgressEvent], None]


def scan_repository(
    config: ScanConfig, progress_callback: ProgressCallback | None = None, provider: Provider | None = None
) -> RunStore:
    emit = progress_callback or (lambda e: None)
    provider = provider or ClaudeCodeProvider(model=config.model)
    provider.preflight()  # raises ProviderUnavailable: never falls back to a paid path

    sandbox_ready = (False, "verification not requested")
    if config.verify:
        sandbox_ready = _sandbox_ready()

    source: dict = {"kind": "local"}
    if looks_remote(str(config.repo_path)):
        emit(ProgressEvent("", Path(config.runs_dir), 0, 0, "", "fetching", {}, str(config.repo_path)))
        fetched = fetch_repo(str(config.repo_path), Path(config.runs_dir) / "_repos")
        repo_root = fetched.path
        source = {"kind": "git", "url": fetched.spec.display, "commit": fetched.commit, "ref": fetched.spec.ref,
                  "reused_cache": fetched.reused_cache}
    else:
        repo_root = Path(config.repo_path).resolve()
    snapshot = index_repository(repo_root, scope_cap=config.max_units, include_tests=config.include_tests, section=config.section)
    store = RunStore.create(config.runs_dir, config.run_id)
    store.write_snapshot(snapshot)

    manifest = RunManifest(
        run_id=store.run_id,
        repo_root=(f"{source['url']}@{source['commit'][:12]}" if source["kind"] == "git" else snapshot.repo_root_display),
        source=source,
        snapshot_hash=snapshot.snapshot_hash,
        provider=provider.name,
        provider_kind=provider.kind,
        model=getattr(provider, "model", provider.name),
        eligible_units=snapshot.eligible_count,
        selected_units=snapshot.selected_count,
        exclusion_counts=dict(sorted(Counter(e.reason for e in snapshot.exclusions).items())),
        verify_enabled=config.verify,
        started_at=utcnow(),
    )
    store.write_manifest(manifest)
    store.write_findings([])

    findings: list[Finding] = []
    latest: dict[str, InspectionRecord] = {}
    schema = output_schema()
    consecutive_errors = 0
    total = snapshot.selected_count

    def refresh_manifest() -> None:
        for k, v in derive_counts(snapshot.selected_unit_ids, latest, findings).items():
            setattr(manifest, k, v)
        store.write_manifest(manifest)

    def record(rec: InspectionRecord) -> None:
        latest[rec.unit_id] = rec
        store.append_inspection(rec)

    try:
        for i, unit_id in enumerate(snapshot.selected_unit_ids, start=1):
            unit = snapshot.unit(unit_id)
            started = utcnow()
            record(InspectionRecord(
                unit_id=unit_id, unit_sha256=unit.sha256, snapshot_hash=snapshot.snapshot_hash,
                inspection_status="in_progress", started_at=started,
            ))
            refresh_manifest()
            emit(ProgressEvent(store.run_id, store.dir, i, total, unit_id, "in_progress", derive_counts(snapshot.selected_unit_ids, latest, findings)))

            rec = InspectionRecord(
                unit_id=unit_id, unit_sha256=unit.sha256, snapshot_hash=snapshot.snapshot_hash,
                inspection_status="error", started_at=started,
            )
            try:
                source = read_unit_source(repo_root, unit)
                if hashlib.sha256(source.encode("utf-8")).hexdigest() != unit.sha256:
                    raise _InspectionFailure("source changed since indexing; evidence would not match snapshot")
                ctx = build_bounded_context(snapshot, repo_root, unit, budget_chars=config.context_budget_chars)
                store.write_context(ctx.context_id, ctx.text)
                rec.context_ids = [ctx.context_id]
                result = provider.call_structured(SYSTEM_PROMPT, build_user_prompt(ctx.text), schema)
                rec.model_info = {**result.model_info, "prompt_version": PROMPT_VERSION,
                                  "context_included": ctx.included, "context_omitted": ctx.omitted}
                parsed = parse_model_output(result.output)
                new_findings, rejected = validate_hypotheses(parsed, unit, source, snapshot.snapshot_hash)
                findings.extend(new_findings)
                store.write_findings(findings)
                manifest.notional_cost_usd = round(manifest.notional_cost_usd + float(result.model_info.get("notional_cost_usd") or 0), 6)
                if config.verify:
                    for f in new_findings:
                        emit(ProgressEvent(store.run_id, store.dir, i, total, unit_id, "verifying",
                                           derive_counts(snapshot.selected_unit_ids, latest, findings), f.finding_id))
                        vdir = store.verification_dir(f.finding_id)
                        try:
                            outcome = verify_finding(f, unit, source, ctx.text, repo_root, vdir, provider, sandbox_ready)
                        except ProviderUnavailable:
                            raise
                        except Exception as e:  # a verifier bug must not erase a completed inspection
                            outcome = VerificationOutcome("error", f"internal verifier error: {type(e).__name__}: {e}", vdir)
                        f.status = outcome.verdict
                        f.verification_dir = vdir.relative_to(store.dir).as_posix()
                        f.validation_notes.append(f"verification: {outcome.verdict}: {outcome.reason}")
                        manifest.notional_cost_usd = round(manifest.notional_cost_usd + float(outcome.model_info.get("notional_cost_usd") or 0), 6)
                        store.write_findings(findings)
                rec.inspection_status = "completed"
                rec.summary = parsed.summary
                rec.hypothesis_ids = [f.finding_id for f in new_findings]
                rec.rejected = rejected
                consecutive_errors = 0
            except ProviderUnavailable:
                raise
            except ProviderCallError as e:
                rec.error_reason = f"provider: {e}"
                consecutive_errors += 1
            except ValidationError as e:
                rec.error_reason = f"malformed model output: {e.error_count()} schema errors"
                consecutive_errors += 1
            except _InspectionFailure as e:
                rec.error_reason = str(e)
            except Exception as e:  # never let one unit kill the run silently
                rec.error_reason = f"internal error: {type(e).__name__}: {e}"
            rec.finished_at = utcnow()
            record(rec)
            refresh_manifest()
            emit(ProgressEvent(store.run_id, store.dir, i, total, unit_id, rec.inspection_status,
                               derive_counts(snapshot.selected_unit_ids, latest, findings), rec.error_reason or ""))

            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                manifest.status = "aborted"
                manifest.status_detail = f"stopped after {consecutive_errors} consecutive model errors; last: {rec.error_reason}"
                break
        else:
            manifest.status = "completed"
    except ProviderUnavailable as e:
        manifest.status = "failed"
        manifest.status_detail = str(e)
        _close_dangling(snapshot, latest, record)
    except BaseException as e:  # Ctrl-C, process termination, or an unexpected crash: record it honestly
        interrupted = isinstance(e, KeyboardInterrupt) or not isinstance(e, Exception)
        manifest.status = "interrupted" if interrupted else "failed"
        manifest.status_detail = "stopped by user" if isinstance(e, KeyboardInterrupt) else f"{type(e).__name__}: {e}"[:300]
        _close_dangling(snapshot, latest, record)
        raise
    finally:
        manifest.finished_at = utcnow()
        refresh_manifest()
        emit(ProgressEvent(store.run_id, store.dir, total, total, "", "finished",
                           derive_counts(snapshot.selected_unit_ids, latest, findings), manifest.status))
    return store


class _InspectionFailure(RuntimeError):
    pass


def _sandbox_ready() -> tuple[bool, str]:
    ok, info = sandbox.docker_available()
    if not ok:
        return False, f"Docker unavailable ({info})"
    if not sandbox.image_present():
        return False, f"sandbox image {sandbox.IMAGE} missing; run `repomedic doctor --docker-probe`"
    return True, info


def _close_dangling(snapshot, latest: dict[str, InspectionRecord], record) -> None:
    """A unit left 'in_progress' by an interruption is recorded as an error, never as inspected."""
    for uid, rec in list(latest.items()):
        if rec.inspection_status == "in_progress":
            record(rec.model_copy(update={"inspection_status": "error", "finished_at": utcnow(), "error_reason": "scan interrupted"}))
