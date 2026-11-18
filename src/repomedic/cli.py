"""RepoMedic command line. Nothing here runs on a timer: every command is one explicit user action."""

from __future__ import annotations

import json
import platform
import re
import sys
from collections import Counter
from pathlib import Path

import typer

from . import metrics, sandbox
from .index import IndexError_, index_repository
from .provider import ClaudeCodeProvider, ProviderCallError, ProviderUnavailable
from .artifacts import RunStore
from .remote import RemoteError

app = typer.Typer(add_completion=False, no_args_is_help=True, help="On-demand AI bug discovery for local Python repos.")


def _ok(label: str, detail: str = "") -> None:
    typer.echo(f"  [ OK ] {label}" + (f" - {detail}" if detail else ""))


def _fail(label: str, detail: str = "") -> None:
    typer.echo(f"  [FAIL] {label}" + (f" - {detail}" if detail else ""))


@app.command()
def doctor(
    smoke: bool = typer.Option(False, help="Make ONE tiny model call (no code sent) to prove structured output works."),
    docker_probe: bool = typer.Option(False, help="Build the sandbox image if needed and verify isolation from inside a container."),
    model: str = typer.Option("haiku", help="Model for the smoke call."),
) -> None:
    """Check the local environment: Python, Claude Code subscription auth, Docker sandbox."""
    healthy = True
    typer.echo("RepoMedic environment check")
    _ok("python", f"{platform.python_version()} ({sys.executable})")

    prov = ClaudeCodeProvider(model=model)
    if prov.binary:
        _ok("claude binary", str(prov.binary))
    else:
        _fail("claude binary", "not found (set REPOMEDIC_CLAUDE_BIN)")
        healthy = False
    try:
        status = prov.preflight()
        _ok("claude auth", f"{status['authMethod']} / {status['apiProvider']} (subscription; no API billing)")
    except ProviderUnavailable as e:
        _fail("claude auth", str(e))
        healthy = False

    if smoke and healthy:
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}, "sum": {"type": "integer"}},
            "required": ["ok", "sum"],
            "additionalProperties": False,
        }
        try:
            res = prov.call_structured("You are a connectivity check.", "Return ok=true and sum=2+3.", schema)
            good = res.output == {"ok": True, "sum": 5}
            (_ok if good else _fail)("model smoke", f"output={res.output} info={res.model_info}")
            healthy &= good
        except (ProviderCallError, ProviderUnavailable) as e:
            _fail("model smoke", str(e))
            healthy = False

    ok, info = sandbox.ensure_docker(on_status=lambda msg: typer.echo(f"  ...... {msg}"))  # starts Docker Desktop if needed
    (_ok if ok else _fail)("docker daemon", info)
    if ok:
        present = sandbox.image_present()
        if not present and docker_probe:
            typer.echo(f"  ...... building {sandbox.IMAGE} (one-time; needs network at build time only)")
            built, log = sandbox.build_image()
            if not built:
                _fail("sandbox image build", log[-800:])
            present = built
        (_ok if present else _fail)("sandbox image", sandbox.IMAGE if present else "missing - run `repomedic doctor --docker-probe`")
        if present and docker_probe:
            passed, detail = sandbox.isolation_probe()
            (_ok if passed else _fail)("sandbox isolation", json.dumps(detail))
            healthy &= passed
    else:
        typer.echo("         `scan --verify` will not start until Docker is running")

    typer.echo("Healthy." if healthy else "Problems found (see FAIL lines).")
    raise typer.Exit(0 if healthy else 1)


@app.command("index")
def index_cmd(
    repo: str = typer.Argument(..., help="Local repository path, or a repository URL (https://github.com/owner/repo)."),
    max_units: int | None = typer.Option(None, "--max-units", min=1, help="Scope cap: inspect only the first N eligible functions."),
    include_tests: bool = typer.Option(False, help="Also inventory test files/directories."),
    out: Path | None = typer.Option(None, help="Write the full snapshot JSON here."),
    list_units: bool = typer.Option(False, "--list", help="Print every eligible unit."),
) -> None:
    """Inventory code units in any language WITHOUT importing or running any target code. Accepts a URL too."""
    from .remote import fetch_repo, looks_remote

    try:
        if looks_remote(str(repo)):
            fetched = fetch_repo(str(repo), Path("runs") / "_repos")
            typer.echo(f"Fetched    : {fetched.label}" + (" (cached)" if fetched.reused_cache else ""))
            repo = fetched.path
        snap = index_repository(repo, scope_cap=max_units, include_tests=include_tests)
    except (IndexError_, RemoteError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2)

    typer.echo(f"Repository : {snap.repo_root_display}")
    typer.echo(f"Snapshot   : {snap.snapshot_hash[:16]}")
    typer.echo(f"Files      : {len(snap.files)} parsed")
    typer.echo(f"Eligible   : {snap.eligible_count} functions/methods")
    typer.echo(f"Selected   : {snap.selected_count}" + (f" (scope cap {max_units})" if max_units else ""))
    reasons = Counter(e.reason for e in snap.exclusions)
    typer.echo("Excluded   : " + (", ".join(f"{r}={n}" for r, n in sorted(reasons.items())) or "none"))
    langs = Counter(u.language for u in snap.units)
    typer.echo("Languages  : " + (", ".join(f"{lang}={n}" for lang, n in langs.most_common()) or "none"))
    if list_units:
        selected = set(snap.selected_unit_ids)
        for u in snap.units:
            mark = "*" if u.unit_id in selected else " "
            typer.echo(f"  {mark} {u.unit_id}  L{u.start_line}-{u.end_line}  links={len(u.static_links)}")
        for e in snap.exclusions:
            typer.echo(f"  - excluded {e.path}{'::' + e.unit_name if e.unit_name else ''} [{e.reason}] {e.detail}")
    if out:
        out.write_text(snap.model_dump_json(indent=2), encoding="utf-8")
        typer.echo(f"Wrote {out}")


@app.command()
def scan(
    repo: str | None = typer.Argument(None, help="Local repository path, or a repository URL (https://github.com/owner/repo). Optional with --resume."),
    max_units: int | None = typer.Option(None, "--max-units", min=1, help="Scope cap: inspect only the first N eligible functions."),
    include_tests: bool = typer.Option(False, help="Also scan test code."),
    resume: str | None = typer.Option(None, "--resume", help="Continue an aborted/interrupted run (e.g. after a usage limit) by its run id."),
    model: str = typer.Option("sonnet", help="Claude model alias for inspection calls."),
    runs_dir: Path = typer.Option(Path("runs"), help="Where run artifacts are written."),
    fake: bool = typer.Option(False, help="Use the FAKE provider (plumbing test only; not AI output)."),
    verify: bool = typer.Option(False, help="Attempt to reproduce each finding in the restricted Docker sandbox (runs target code in a container)."),
    install_deps: bool = typer.Option(True, help="With --verify: install the project's dependencies into a cached sandbox image (network is used during the install only, never while experiments run)."),
    run_id: str | None = typer.Option(None, hidden=True, help="Pre-assigned run id (used by the dashboard)."),
    parallel: int = typer.Option(1, "--parallel", min=1, max=8, help="Model calls in flight at once (results still processed in order). Off by default: on a claude.ai subscription calls did not get faster in parallel (measured)."),
    no_cache: bool = typer.Option(False, "--no-cache", help="Ask the model again even when an identical prompt was answered before."),
    batch_size: int = typer.Option(1, "--batch-size", min=1, max=20, help="Economy mode: inspect up to N functions of one class/file per model call (default 1 = one call per function, the most thorough). Batching roughly halves tokens and time but found fewer bugs in our A/B test."),
) -> None:
    """Run one on-demand scan. Selected code is sent to Claude via your subscription. Only scan code you're allowed to share."""
    from .engine import ResumeError, SandboxNotReady, ScanConfig, scan_repository
    from .provider import FakeProvider

    if not repo and not resume:
        typer.echo("error: give a repository path/URL, or --resume <run_id>", err=True)
        raise typer.Exit(2)

    provider = FakeProvider(responder=fake_responder) if fake else None
    if fake:
        typer.echo("*** TEST/FAKE PROVIDER: results are canned, NOT AI bug discovery ***")

    def on_progress(ev) -> None:
        if ev.phase == "in_progress":
            typer.echo(f"[{ev.index}/{ev.total}] {ev.unit_id} ..." + (f"  ({ev.message})" if ev.message else ""))
        elif ev.phase == "preparing":
            typer.echo(ev.message)
        elif ev.phase == "fetching":
            typer.echo(f"Fetching {ev.message} (shallow clone into the local cache)...")
        elif ev.phase == "verifying":
            typer.echo(f"      verifying {ev.message} ...")
        elif ev.phase in ("completed", "error"):
            c = ev.counts
            tail = f" ERROR: {ev.message}" if ev.phase == "error" else ""
            typer.echo(f"   {ev.unit_id}: {ev.phase}  (findings so far: {c.get('findings_total', 0)}){tail}")

    try:
        store = scan_repository(
            ScanConfig(repo_path=repo or "", resume_run_id=resume, runs_dir=runs_dir, max_units=max_units, include_tests=include_tests, model=model, verify=verify, run_id=run_id, install_deps=install_deps, batch_size=batch_size, parallel=parallel, use_cache=not no_cache),
            progress_callback=on_progress,
            provider=provider,
        )
    except (ProviderUnavailable, IndexError_, RemoteError, ResumeError, SandboxNotReady) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(2)

    m = store.read_manifest()
    typer.echo("")
    typer.echo(f"Run        : {m.run_id}  [{m.status}]" + (f" - {m.status_detail}" if m.status_detail else ""))
    typer.echo(f"Provider   : {m.provider} ({m.provider_kind}) model={m.model}")
    typer.echo(f"Coverage   : {m.completed_units}/{m.selected_units} inspected, {m.failed_units} failed, {m.eligible_units} eligible")
    typer.echo(f"Findings   : {m.findings_total} {m.findings_by_status}  (rejected hypotheses: {m.rejected_hypotheses})")
    typer.echo(f"Notional $ : {m.notional_cost_usd:.4f} (list-price estimate; subscription usage is not billed per call)")
    typer.echo("Where the time and tokens went:")
    for line in metrics.format_report(m.usage):
        typer.echo("  " + line)
    found = sorted(store.read_findings(), key=lambda f: -(f.score or 0.0))  # most likely real first; none hidden
    if found and found[0].score_basis:
        typer.echo(f"Ranked by likelihood of being real ({found[0].score_basis.split(';')[0]}):")
    for f in found:
        likely = f" {int(round((f.score or 0) * 100))}%" if f.score is not None else ""
        typer.echo(f"  - [{f.status}]{likely} {f.file_path}:{f.line_number} {f.description}  ({f.confidence})")
        if f.suggested_fix:
            typer.echo(f"      fix: {f.suggested_fix}")
        for note in f.validation_notes:
            if note.startswith("verification:"):
                typer.echo(f"      {note}")
    typer.echo(f"Artifacts  : {store.dir}")


def fake_responder(system_prompt: str, user_prompt: str, schema: dict) -> dict:
    """Deterministic canned output for plumbing tests: flags the last line of every function
    whose name has an even length. Obviously not a bug detector."""
    import re

    if "testable" in schema.get("properties", {}):
        return {"testable": False, "not_testable_reason": "FAKE provider does not write experiments", "oracle_quote": "",
                "setup": "", "control": {"call": "", "observe": "", "expected": {"kind": "value", "value": "None"}},
                "bug": {"call": "", "observe": "", "expected": {"kind": "value", "value": "None"},
                        "predicted_actual": {"kind": "value", "value": "None"}}, "rationale": "fake"}
    m = re.search(r"unit: (\S+)\s+lines (\d+)-(\d+)", user_prompt)
    if not m:
        return {"summary": "FAKE: no target found", "hypotheses": []}
    name, last = m.group(1), int(m.group(3))
    if len(name.split(".")[-1]) % 2:
        return {"summary": "FAKE provider: nothing flagged.", "hypotheses": []}
    line = re.search(rf"^\s*{last} \| (.*)$", user_prompt, re.MULTILINE)
    return {
        "summary": "FAKE provider: canned hypothesis for plumbing tests.",
        "hypotheses": [{
            "line_number": last, "code_snippet": (line.group(1).strip() if line else ""),
            "category": "other", "title": "FAKE finding (plumbing test)", "trigger": "n/a",
            "expected_behavior": "n/a (fake)", "predicted_actual_behavior": "n/a (fake provider)",
            "oracle_basis": "none: fake provider", "oracle_source": "other", "confidence": "low",
        }],
    }


@app.command()
def replay(
    run: str = typer.Argument(..., help="Run id (in --runs-dir) or path to a run folder."),
    against: Path = typer.Option(..., "--against", help="Another version of the repository, e.g. the commit with the fix."),
    finding: str | None = typer.Option(None, "--finding", help="One finding id (default: every finding that was executed)."),
    label: str = typer.Option("", help="Name for this version in the records, e.g. 'fix commit abc123'."),
    runs_dir: Path = typer.Option(Path("runs"), help="Where run artifacts are."),
    out: Path | None = typer.Option(None, help="Where to write replay records (default: <run>/replays/<label or folder name>/)."),
    install_deps: bool = typer.Option(True, help="Install that version's dependencies into a cached sandbox image."),
    as_json: bool = typer.Option(False, "--json", help="Print the records as JSON."),
) -> None:
    """Re-run findings' SAVED experiments, unchanged, against another version of the code (no AI calls).
    Shows whether each bug is fixed, still there, or changed in that version."""
    from .replay import ReplayError, replay_finding

    run_dir = Path(run) if Path(run).is_dir() else runs_dir / run
    if not (run_dir / "run.json").is_file():
        typer.echo(f"error: no run at {run_dir}", err=True)
        raise typer.Exit(2)
    if not against.is_dir():
        typer.echo(f"error: --against {against} is not a folder", err=True)
        raise typer.Exit(2)
    store = RunStore(run_dir)
    if finding:
        ids = [finding]
    else:
        ids = []
        for f in store.read_findings():
            v = store.verification_dir(f.finding_id) / "verdict.json"
            if v.is_file() and json.loads(v.read_text(encoding="utf-8")).get("executed"):
                ids.append(f.finding_id)
    base = out or (run_dir / "replays" / re.sub(r"[^A-Za-z0-9._-]+", "_", label or against.resolve().name))
    records = []
    for fid in ids:
        try:
            rec = replay_finding(run_dir, fid, against, base / fid, install_deps=install_deps, label=label)
        except ReplayError as e:
            rec = {"finding_id": fid, "outcome": "not_replayable", "detail": str(e)}
        records.append(rec)
        if not as_json:
            typer.echo(f"  {fid}: {rec['outcome']:<20} {rec.get('detail', '')}")
    if as_json:
        typer.echo(json.dumps(records, indent=2, default=str))
    elif not ids:
        typer.echo("No executed findings to replay.")


@app.command()
def usage(
    run: str = typer.Argument(..., help="Run id (inside --runs-dir) or a path to a run folder."),
    runs_dir: Path = typer.Option(Path("runs"), help="Where run artifacts are written."),
) -> None:
    """Show where a run's time and tokens went, phase by phase."""
    run_dir = Path(run) if Path(run).is_dir() else runs_dir / run
    store = RunStore(run_dir)
    if not store.manifest_path.is_file():
        typer.echo(f"error: no run at {run_dir}", err=True)
        raise typer.Exit(2)
    m = store.read_manifest()
    data = m.usage or metrics.estimate_from_records(
        [r.model_info for r in store.latest_inspections().values() if r.inspection_status == "completed"],
        m.started_at, m.finished_at)
    typer.echo(f"Run {m.run_id} [{m.status}]  {m.completed_units}/{m.selected_units} functions inspected, "
               f"{m.findings_total} findings")
    for line in metrics.format_report(data):
        typer.echo("  " + line)


@app.command()
def calibrate(
    labels: Path = typer.Argument(..., help='JSONL, one line per judged finding: {"run": "<run folder>", "finding_id": "f-...", "real": true}'),
    runs_dir: Path = typer.Option(Path("runs"), help="Where the calibration is saved (<runs-dir>/_calibration.json)."),
) -> None:
    """Fit the finding score (D73) to findings that were judged real / not real. Use dev repos only."""
    from .scoring import FEATURES, Model, brier, fit

    rows, repos = [], set()
    for n, line in enumerate(labels.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        rec = json.loads(line)
        store = RunStore(Path(rec["run"]))
        f = next((x for x in store.read_findings() if x.finding_id == rec["finding_id"]), None)
        if f is None or not f.score_features:
            typer.echo(f"  skip line {n}: finding {rec['finding_id']} not found or not scored", err=True)
            continue
        rows.append(({k: f.score_features.get(k, 0.0) for k in FEATURES}, int(bool(rec["real"]))))
        repos.add(store.read_manifest().repo_root)
    if len(rows) < 20:
        typer.echo(f"error: only {len(rows)} usable labels; at least 20 are needed (more, from several repos, is better)", err=True)
        raise typer.Exit(2)
    prior = Model()
    # 5-fold cross-validation: how well do weights fitted WITHOUT a finding predict it?
    folds = [rows[i::5] for i in range(5)]
    cv = [brier(fold, Model(weights=fit([r for j, g in enumerate(folds) if j != i for r in g]))) for i, fold in enumerate(folds) if fold]
    model = Model(weights=fit(rows), basis=f"calibrated on {len(rows)} labelled findings from {len(repos)} repo(s)")
    model.save(runs_dir / "_calibration.json")
    typer.echo(f"Labels: {len(rows)} ({sum(y for _, y in rows)} real) from {len(repos)} repo(s)")
    typer.echo(f"Brier score (0 best, 0.25 = coin flip): prior {brier(rows, prior):.3f} -> held-out {sum(cv) / len(cv):.3f}")
    typer.echo("Weights (log-odds; prior -> fitted):")
    for k in ("bias", *FEATURES):
        typer.echo(f"  {k:<14} {prior.weights[k]:+.2f} -> {model.weights[k]:+.2f}")
    typer.echo(f"Saved {runs_dir / '_calibration.json'}; new scans in this runs folder use it.")
    if len(repos) < 3:
        typer.echo("note: fewer than 3 repos; these weights may not generalise. Never calibrate on the repo you score.")


@app.command()
def dashboard(port: int = typer.Option(8501, help="Local port.")) -> None:
    """Open the local dashboard (bound to localhost only, Streamlit telemetry off). Does not start a scan."""
    import subprocess

    script = Path(__file__).resolve().parents[2] / "app" / "dashboard.py"
    raise typer.Exit(subprocess.call([
        sys.executable, "-m", "streamlit", "run", str(script),
        "--server.address", "localhost", "--server.port", str(port),
        "--browser.gatherUsageStats", "false", "--server.runOnSave", "false",
    ]))


if __name__ == "__main__":
    app()
