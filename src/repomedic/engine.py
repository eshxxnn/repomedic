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

import contextvars
import hashlib
from concurrent.futures import Future, ThreadPoolExecutor
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from . import metrics, sandbox
from .artifacts import RunStore, derive_counts, utcnow
from .verify import VerificationOutcome, verify_finding
from .context import DEFAULT_BUDGET_CHARS, MAX_BATCH_UNITS, BatchContext, build_batch_context, plan_batches
from .cache import InspectionCache
from .clones import build_clones
from .facts import FactIndex
from .patterns import build_patterns
from .scoring import Model as ScoringModel
from .scoring import features as scoring_features
from .index import index_repository, read_unit_source
from .models import Finding, InspectionRecord, RunManifest
from .remote import fetch_repo, looks_remote
from .provider import ClaudeCodeProvider, Provider, ProviderCallError, ProviderLimitReached, ProviderUnavailable, StructuredResult
from .scanner import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt, output_schema, parse_model_output, validate_hypotheses

# A unit that can't be inspected never ends a run: it is retried once, then marked X and the scan moves
# on (D59). Only SYSTEM-wide failures stop a run: a failed health check (auth/CLI), or the same provider
# error repeating across this many DIFFERENT units in a row. Usage limits stop at once (resumable).
UNIT_RETRIES = 1
MAX_CONSECUTIVE_ERRORS = 5
HEALTH_CHECK_AFTER = 2


@dataclass
class ScanConfig:
    repo_path: Path | str  # local folder, or a repository URL (https://github.com/owner/repo)
    runs_dir: Path = Path("runs")
    max_units: int | None = None
    include_tests: bool = False
    model: str = "sonnet"
    verify: bool = False  # only ever set from an explicit CLI flag / UI checkbox
    install_deps: bool = True  # with verify: build a cached image with the project's dependencies (network during install only)
    context_budget_chars: int = DEFAULT_BUDGET_CHARS
    run_id: str | None = None  # lets the dashboard know the run folder before the scan process starts
    resume_run_id: str | None = None  # continue an aborted/interrupted run instead of starting a new one
    parallel: int = 1  # model calls in flight at once (prefetch); results are still processed in order, D69
    use_cache: bool = True  # reuse answers for byte-identical prompts (real provider only), D69
    batch_size: int = 1  # functions of one class/file per model call; 1 = one call per function (default, D65 A/B)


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
    store_existing = RunStore(Path(config.runs_dir) / config.resume_run_id) if config.resume_run_id else None
    if store_existing is not None and not store_existing.manifest_path.is_file():
        raise ResumeError(f"no run '{config.resume_run_id}' in {config.runs_dir}")
    old = store_existing.read_manifest() if store_existing else None
    model = old.model if old and old.provider_kind == "real" else config.model
    provider = provider or ClaudeCodeProvider(model=model)
    provider.preflight()  # raises ProviderUnavailable: never falls back to a paid path

    verify = old.verify_enabled if old else config.verify
    if verify:  # before any model call or run folder: a verified scan needs a working sandbox
        sandbox_ready = _sandbox_ready(
            lambda msg: emit(ProgressEvent("", Path(config.runs_dir), 0, 0, "", "preparing", {}, msg)))
        if not sandbox_ready[0]:
            raise SandboxNotReady(sandbox_ready[1])
    else:
        sandbox_ready = (False, "verification not requested")

    if old is None:
        # ------------------------------------------------------------ new run
        source: dict = {"kind": "local"}
        if looks_remote(str(config.repo_path)):
            emit(ProgressEvent("", Path(config.runs_dir), 0, 0, "", "fetching", {}, str(config.repo_path)))
            fetched = fetch_repo(str(config.repo_path), Path(config.runs_dir) / "_repos")
            repo_root = fetched.path
            source = {"kind": "git", "url": fetched.spec.display, "commit": fetched.commit, "ref": fetched.spec.ref,
                      "reused_cache": fetched.reused_cache}
        else:
            repo_root = Path(config.repo_path).resolve()
        snapshot = index_repository(repo_root, scope_cap=config.max_units, include_tests=config.include_tests)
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
            verify_enabled=verify,
            install_deps=config.install_deps,
            started_at=utcnow(),
        )
        store.write_manifest(manifest)
        store.write_findings([])
        findings: list[Finding] = []
        latest: dict[str, InspectionRecord] = {}
    else:
        # ------------------------------------------------------------ resume an existing run
        store, manifest = store_existing, old
        snapshot = store.read_snapshot()
        repo_root = _resume_repo_root(manifest, Path(config.runs_dir), config.repo_path)
        current = index_repository(repo_root, scope_cap=snapshot.scope_cap, include_tests=snapshot.include_tests)
        if current.snapshot_hash != snapshot.snapshot_hash:
            raise ResumeError("the repository changed since this run started, so its evidence would no longer match; "
                              "start a new scan instead")
        findings = store.read_findings()
        latest = store.latest_inspections()
        manifest.status, manifest.status_detail, manifest.finished_at = "running", None, None
        manifest.resumes += 1
        store.write_manifest(manifest)
        config.install_deps = manifest.install_deps

    schema = output_schema()
    consecutive_errors = 0
    error_signatures: list[str] = []
    total = snapshot.selected_count

    def counts() -> dict:
        return derive_counts(snapshot.selected_unit_ids, latest, findings)

    meter = metrics.Meter.from_dict(manifest.usage)  # a resumed run keeps adding to its totals
    meter.start()

    def refresh_manifest() -> None:
        for k, v in counts().items():
            setattr(manifest, k, v)
        meter.checkpoint()
        manifest.usage = meter.to_dict()
        store.write_manifest(manifest)

    def record(rec: InspectionRecord) -> None:
        latest[rec.unit_id] = rec
        store.append_inspection(rec)

    def verify_one(i: int, f: Finding, unit, source: str, ctx_text: str) -> None:
        emit(ProgressEvent(store.run_id, store.dir, i, total, unit.unit_id, "verifying", counts(), f.finding_id))
        with metrics.phase("verification"):
            _verify_one(i, f, unit, source, ctx_text)

    def _verify_one(i: int, f: Finding, unit, source: str, ctx_text: str) -> None:
        vdir = store.verification_dir(f.finding_id)
        try:
            outcome = verify_finding(f, unit, source, ctx_text, repo_root, vdir, provider, sandbox_ready, config.install_deps)
        except (ProviderUnavailable, ProviderLimitReached):
            raise
        except Exception as e:  # a verifier bug must not erase a completed inspection
            outcome = VerificationOutcome("error", f"internal verifier error: {type(e).__name__}: {e}", vdir)
        f.status = outcome.verdict
        f.proof_qualifier = outcome.qualifier
        f.verification_dir = vdir.relative_to(store.dir).as_posix()
        f.validation_notes = [n for n in f.validation_notes if not n.startswith("verification:")]
        f.validation_notes.append(f"verification: {outcome.verdict}: {outcome.reason}")
        manifest.notional_cost_usd = round(manifest.notional_cost_usd + float(outcome.model_info.get("notional_cost_usd") or 0), 6)
        store.write_findings(findings)

    try:
        facts_index = FactIndex.build(snapshot, repo_root)
    except Exception:  # noqa: BLE001 - facts are leads; losing them must never stop a scan
        facts_index = None
    try:
        pattern_index = build_patterns(snapshot, repo_root)  # D71: majority rules learned from the repo
    except Exception:  # noqa: BLE001
        pattern_index = None
    try:
        clone_index = build_clones(snapshot, repo_root)  # D72: near-copies (MinHash + LSH)
    except Exception:  # noqa: BLE001
        clone_index = None
    scoring_model = ScoringModel.load(Path(config.runs_dir) / "_calibration.json")

    def unit_leads(unit_id: str) -> list[str]:
        """Whole-repo leads that point at this function: fact warnings (D64) and repo patterns (D71)."""
        out = [ld.text for ld in pattern_index.for_unit(unit_id)] if pattern_index is not None else []
        unit = snapshot.unit(unit_id)
        cf = facts_index.for_unit(unit) if facts_index is not None else None
        short = unit.qualified_name.split(".")[-1].split("@")[0]
        if cf is not None:
            out += [w for w in cf.warnings if f"{short}()" in w]
        return out

    def has_static_lead(unit_id: str) -> bool:
        return bool(unit_leads(unit_id))

    cache = (InspectionCache(Path(config.runs_dir) / "_cache" / "inspections")
             if config.use_cache and provider.kind == "real" else None)

    def ask(units: list) -> tuple[dict | None, BatchContext, object, Exception | None]:
        """One model call for ``units`` (retried once). Returns (parsed by ref, context, result, error)."""
        ctx = build_batch_context(snapshot, repo_root, units, facts_index, patterns=pattern_index, clones=clone_index)
        store.write_context(ctx.context_id, ctx.text)
        refs = list(ctx.refs)
        user = build_user_prompt(ctx.text, refs)
        key = None
        if cache is not None:
            key = InspectionCache.key(provider=provider.name, model=getattr(provider, "model", ""), prompt_version=PROMPT_VERSION,
                                      system_prompt=SYSTEM_PROMPT, user_prompt=user, schema=schema)
            hit = cache.get(key)
            if hit is not None:
                parsed, entry_errors = parse_model_output(hit["output"], refs)
                if parsed and not entry_errors:
                    metrics.record_seconds("inspection_cache_hits", 0.0)
                    info = {**hit["model_info"], "cache_hit": True, "cache_key": key[:16], "notional_cost_usd": 0.0}
                    return parsed, ctx, StructuredResult(output=hit["output"], model_info=info), None
        last: Exception | None = None
        for _try in range(UNIT_RETRIES + 1):  # transient problems get one more try
            try:
                result = provider.call_structured(SYSTEM_PROMPT, user, schema)
                parsed, entry_errors = parse_model_output(result.output, refs)
                if not parsed and entry_errors:  # nothing usable at all: treat like malformed output
                    raise next(iter(entry_errors.values()))
                if cache is not None and not entry_errors and len(parsed) == len(refs):
                    cache.put(key, result.output, result.model_info)  # only complete, valid answers are reused
                return parsed, ctx, result, None
            except (ProviderUnavailable, ProviderLimitReached):
                raise
            except (ProviderCallError, ValidationError) as e:
                last = e
        return None, ctx, None, last

    def inspect_batch(batch: list, prefetched: Future | None = None) -> bool:
        """Inspect a batch (one file + container). Every unit ends completed or with a reason. True = stop the run."""
        nonlocal consecutive_errors
        started = utcnow()
        for u in batch:
            record(InspectionRecord(unit_id=u.unit_id, unit_sha256=u.sha256, snapshot_hash=snapshot.snapshot_hash,
                                    inspection_status="in_progress", started_at=started))
        refresh_manifest()
        for u in batch:
            emit(ProgressEvent(store.run_id, store.dir, snapshot.selected_unit_ids.index(u.unit_id) + 1, total,
                               u.unit_id, "in_progress", counts(), f"batch of {len(batch)}" if len(batch) > 1 else ""))
        recs = {u.unit_id: InspectionRecord(unit_id=u.unit_id, unit_sha256=u.sha256, snapshot_hash=snapshot.snapshot_hash,
                                            inspection_status="error", started_at=started) for u in batch}
        sources: dict[str, str] = {}
        new_by: dict[str, list[Finding]] = {}
        ctx_for: dict[str, str] = {}
        errors: dict[str, Exception] = {}
        ready = []
        for u in batch:
            try:
                src = read_unit_source(repo_root, u)
                if hashlib.sha256(src.encode("utf-8")).hexdigest() != u.sha256:
                    raise _InspectionFailure("source changed since indexing; evidence would not match snapshot")
                sources[u.unit_id] = src
                ready.append(u)
            except Exception as e:  # noqa: BLE001
                errors[u.unit_id] = e

        def accept(parsed: dict, ctx: BatchContext, result) -> None:
            manifest.notional_cost_usd = round(manifest.notional_cost_usd + float(result.model_info.get("notional_cost_usd") or 0), 6)
            for ref, uid in ctx.refs.items():
                insp = parsed.get(ref)
                if insp is None:
                    continue
                unit = snapshot.unit(uid)
                nf, rejected = validate_hypotheses(insp, unit, sources[uid], snapshot.snapshot_hash)
                copies = clone_index.for_unit(uid) if clone_index is not None else []
                if copies:
                    for f in nf:  # copy-pasted code carries copy-pasted bugs
                        f.validation_notes.append("near-copies that may share this bug: " + ", ".join(
                            f"{cid} ({int(sim * 100)}% similar)" for cid, sim in copies[:5]))
                findings.extend(nf)
                rec = recs[uid]
                rec.model_info = {**result.model_info, "prompt_version": PROMPT_VERSION,
                                  "context_included": ctx.included, "context_omitted": ctx.omitted,
                                  "batch_id": ctx.context_id, "batch_size": len(ctx.refs), "batch_ref": ref}
                rec.context_ids = [ctx.context_id]
                rec.model_info["leads"] = unit_leads(uid)  # shown on the map and in the detail panel (D75)
                rec.model_info["copies"] = [cid for cid, _ in copies[:5]]
                rec.inspection_status, rec.error_reason = "completed", None
                rec.summary = insp.summary
                rec.hypothesis_ids = [f.finding_id for f in nf]
                rec.rejected = rejected
                new_by[uid], ctx_for[uid] = nf, ctx.text
                errors.pop(uid, None)
            store.write_findings(findings)

        # Round 1 asks for the whole batch; round 2 asks again only for targets the model skipped or garbled.
        pending, batch_failed = list(ready), False
        for _round in range(2):
            if not pending:
                break
            try:
                if _round == 0 and prefetched is not None and len(pending) == len(batch):
                    parsed, ctx, result, err = prefetched.result()  # re-raises a usage limit / auth failure here
                else:
                    parsed, ctx, result, err = ask(pending)
            except (ProviderUnavailable, ProviderLimitReached):
                raise
            except Exception as e:  # noqa: BLE001 - an internal error is per batch, never per run
                parsed, err = None, e
            if parsed is None:
                for u in pending:
                    errors[u.unit_id] = err
                batch_failed = len(pending) > 1
                break
            accept(parsed, ctx, result)
            pending = [u for u in pending if recs[u.unit_id].inspection_status != "completed"]
        for u in pending:
            errors.setdefault(u.unit_id, _InspectionFailure("the model returned no verdict for this function (asked twice)"))

        # Finalise in order. If a multi-function call failed, each function gets its own call, so one
        # problematic function (or a transient error) can't sink its neighbours.
        for u in batch:
            uid = u.unit_id
            i = snapshot.selected_unit_ids.index(uid) + 1
            rec = recs[uid]
            if rec.inspection_status != "completed" and batch_failed and uid in sources:
                try:
                    parsed, ctx, result, err = ask([u])
                except (ProviderUnavailable, ProviderLimitReached):
                    raise
                except Exception as e:  # noqa: BLE001
                    parsed, err = None, e
                if parsed is not None and parsed:
                    accept(parsed, ctx, result)
                else:
                    errors[uid] = err or _InspectionFailure("the model returned no verdict for this function")
            if rec.inspection_status == "completed":
                consecutive_errors = 0
                error_signatures.clear()
            else:
                e = errors.get(uid)
                if isinstance(e, ProviderCallError):
                    rec.error_reason = f"provider: {e}"
                    consecutive_errors += 1
                    error_signatures.append(_signature(str(e)))
                elif isinstance(e, ValidationError):  # malformed twice: unit-specific, never stops the run
                    rec.error_reason = f"malformed model output (after retry): {e.error_count()} schema errors"
                elif isinstance(e, _InspectionFailure):
                    rec.error_reason = str(e)
                else:
                    rec.error_reason = f"internal error: {type(e).__name__}: {e}"
            rec.finished_at = utcnow()
            record(rec)  # the inspection is final BEFORE verification, so a later stop never re-inspects it
            refresh_manifest()
            emit(ProgressEvent(store.run_id, store.dir, i, total, uid, rec.inspection_status, counts(), rec.error_reason or ""))

            if verify and rec.inspection_status == "completed":
                for f in new_by.get(uid, []):
                    verify_one(i, f, u, sources[uid], ctx_for[uid])
                refresh_manifest()

            if rec.inspection_status != "completed" and consecutive_errors >= HEALTH_CHECK_AFTER \
                    and consecutive_errors == len(error_signatures):
                provider.preflight()  # free check (no model call): raises ProviderUnavailable if auth/CLI is broken
                recent = error_signatures[-MAX_CONSECUTIVE_ERRORS:]
                if len(recent) >= MAX_CONSECUTIVE_ERRORS and len(set(recent)) == 1:
                    manifest.status = "aborted"
                    manifest.status_detail = (f"the model provider failed the same way on {len(recent)} different functions in a row "
                                              f"({rec.error_reason}); this looks system-wide, not specific to your code. "
                                              f"Resume later with: repomedic scan --resume {store.run_id}")
                    return True
        return False

    meter_token = metrics.activate(meter)
    try:
        # Resumed runs first finish verifications that were cut off (e.g. by a usage limit).
        if verify and old is not None:
            for f in [f for f in findings if _needs_verification(store, f)]:
                rec = latest.get(f.unit_id)
                if rec is None or rec.inspection_status != "completed" or not rec.context_ids:
                    continue
                unit = snapshot.unit(f.unit_id)
                ctx_path = store.context_path(rec.context_ids[0])
                ctx_text = ctx_path.read_text(encoding="utf-8") if ctx_path.exists() else ""
                verify_one(snapshot.selected_unit_ids.index(f.unit_id) + 1, f, unit, read_unit_source(repo_root, unit), ctx_text)

        todo = [uid for uid in snapshot.selected_unit_ids if latest.get(uid) is None or latest[uid].inspection_status != "completed"]
        batches = plan_batches([snapshot.unit(uid) for uid in todo], max_units=config.batch_size)
        stopped = False
        # D69: model calls for the next few batches run in parallel worker threads ("prefetch"); recording,
        # validation and verification stay on this thread, strictly in folder-walk order, so results and
        # artifacts are identical to a sequential scan, only sooner.
        pool = ThreadPoolExecutor(max_workers=config.parallel) if config.parallel > 1 else None
        futures: dict[int, Future] = {}
        try:
            for i, batch in enumerate(batches):
                if pool is not None:
                    for j in range(i, min(i + config.parallel, len(batches))):
                        if j not in futures:
                            futures[j] = pool.submit(contextvars.copy_context().run, ask, batches[j])
                if inspect_batch(batch, futures.pop(i, None)):
                    stopped = True
                    break
        finally:
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
        if not stopped:
            manifest.status = "completed"
        else:
            _close_dangling(snapshot, latest, record, "stopped: the scan was aborted before this function was checked")
    except ProviderLimitReached as e:
        manifest.status = "aborted"
        manifest.status_detail = f"Claude usage limit reached ({e}). Nothing was lost: resume later with `repomedic scan --resume {store.run_id}`."
        _close_dangling(snapshot, latest, record, "stopped: Claude usage limit reached")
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
        try:
            _score_findings(findings, scoring_model, has_static_lead, clone_index)
            store.write_findings(findings)
        except Exception:  # noqa: BLE001 - a scoring problem must never lose the run's results
            pass
        manifest.finished_at = utcnow()
        refresh_manifest()
        metrics.deactivate(meter_token)
        emit(ProgressEvent(store.run_id, store.dir, total, total, "", "finished", counts(), manifest.status))
    return store


def _score_findings(findings: list[Finding], model, has_static_lead, clone_index) -> None:
    for f in findings:
        x = scoring_features(f, static_lead=has_static_lead(f.unit_id),
                             has_copies=bool(clone_index is not None and clone_index.for_unit(f.unit_id)))
        f.score_features = x
        f.score = round(model.probability(x), 3)
        f.score_basis = f"{model.basis}; {model.explain(x)}"


class ResumeError(ValueError):
    pass


def _signature(message: str) -> str:
    """Error 'shape' without numbers/ids, to tell one systemic error from varied unit-specific ones."""
    import re as _re

    return _re.sub(r"\d+", "#", message.lower())[:80]


def _resume_repo_root(manifest: RunManifest, runs_dir: Path, repo_path) -> Path:
    if manifest.source.get("kind") == "git":
        parts = manifest.source["url"].split("/")
        cached = runs_dir / "_repos" / f"{parts[-2]}__{parts[-1]}@{manifest.source['commit'][:12]}"
        if not cached.is_dir():
            raise ResumeError(f"the cloned repository for this run is no longer cached at {cached}; start a new scan")
        return cached
    if repo_path:
        return Path(repo_path).resolve()
    shown = manifest.repo_root
    return (Path.home() / shown[2:]) if shown.startswith("~/") else Path(shown)


def _needs_verification(store: RunStore, f: Finding) -> bool:
    """Never verified, or verification was cut off by a provider/usage-limit problem."""
    if not f.verification_dir:
        return True
    try:
        import json as _json

        v = _json.loads((store.dir / f.verification_dir / "verdict.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    reason = (v.get("reason") or "").lower()
    return v.get("blocker") == "generation_failed" or "blind oracle check failed" in reason or "usage limit" in reason


class _InspectionFailure(RuntimeError):
    pass


def _sandbox_ready(on_status=None) -> tuple[bool, str]:
    """Docker running (auto-started if needed) and the sandbox image present."""
    return sandbox.ensure_sandbox(on_status=on_status)


class SandboxNotReady(RuntimeError):
    """--verify was requested but Docker could not be made ready. Raised before the run starts."""


def _close_dangling(snapshot, latest: dict[str, InspectionRecord], record, reason: str = "scan interrupted") -> None:
    """A unit left 'in_progress' by an interruption is recorded as an error, never as inspected."""
    for uid, rec in list(latest.items()):
        if rec.inspection_status == "in_progress":
            record(rec.model_copy(update={"inspection_status": "error", "finished_at": utcnow(), "error_reason": reason}))
