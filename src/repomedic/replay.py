"""Replay a finding's saved experiment against ANOTHER version of the code.

Verification already produced an accepted experiment (control probe + bug probe, with expectations
fixed before anything ran). Replay runs that exact experiment, unchanged, against a different tree,
for example the commit where the maintainers fixed the bug, or the project's latest version:

- fixed        the bug input now behaves as the oracle expects
- still_buggy  the bug input still shows the predicted wrong behavior
- changed      the bug input does something else (the code changed in another way)
- unsound      the control probe no longer behaves as expected, so nothing can be concluded
- no_result / import_failed / timeout / environment_failed / sandbox_unavailable / target_missing

No model calls and no new judgments: the expectations are the ones recorded before the original run.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import sandbox
from .artifacts import RunStore, atomic_write_text, utcnow
from .verify import ProbeSpec, describe, matches, run_experiment


class ReplayError(RuntimeError):
    pass


def _latest_spec_file(vdir: Path) -> Path | None:
    rounds = sorted(vdir.glob("probe_spec_round*.json"), key=lambda p: int(p.stem.rsplit("round", 1)[1]))
    if rounds:
        return rounds[-1]
    p = vdir / "probe_spec.json"
    return p if p.is_file() else None


def replay_finding(run_dir: Path, finding_id: str, other_root: Path, out_dir: Path, install_deps: bool = True,
                   label: str = "") -> dict:
    from . import environments
    from .toolchains import find_project

    store = RunStore(Path(run_dir))
    finding = next((f for f in store.read_findings() if f.finding_id == finding_id), None)
    if finding is None:
        raise ReplayError(f"no finding {finding_id} in {store.run_id}")
    unit = next((u for u in store.read_snapshot().units if u.unit_id == finding.unit_id), None)
    if unit is None:
        raise ReplayError(f"unit {finding.unit_id} missing from the run's snapshot")
    vdir = store.verification_dir(finding_id)
    verdict = json.loads((vdir / "verdict.json").read_text(encoding="utf-8")) if (vdir / "verdict.json").exists() else {}
    if not verdict.get("executed"):
        raise ReplayError(f"finding {finding_id} was never executed in the sandbox, so there is no experiment to replay")
    spec_file = _latest_spec_file(vdir)
    if spec_file is None:
        raise ReplayError(f"no saved experiment for {finding_id}")

    is_py = unit.language == "python" and unit.kind != "chunk"
    flavor = "python" if is_py else "json"
    if is_py:
        spec = ProbeSpec.model_validate_json(spec_file.read_text(encoding="utf-8"))
    else:
        import json as _json

        from .runners import RunnerSpec
        from .verify_generic import GenericSpec

        raw = _json.loads(spec_file.read_text(encoding="utf-8"))
        # a structured-runner experiment (D66) has setup/call; a universal one has files + run_command
        spec = GenericSpec.model_validate(raw) if "run_command" in raw else RunnerSpec.model_validate(raw)

    other_root = Path(other_root).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "finding_id": finding_id, "run_id": store.run_id, "against": label or str(other_root), "replayed_at": utcnow(),
        "experiment": spec_file.name, "original_verdict": verdict.get("verdict"),
        "control_expected": spec.control.expected.model_dump(), "bug_expected": spec.bug.expected.model_dump(),
        "bug_predicted": spec.bug.predicted_actual.model_dump(),
    }

    def done(outcome: str, detail: str, **extra) -> dict:
        record.update(outcome=outcome, detail=detail, **extra)
        atomic_write_text(out_dir / "replay.json", json.dumps(record, indent=2, default=str))
        return record

    if not (other_root / unit.source_path).is_file():
        return done("target_missing", f"{unit.source_path} does not exist in this version")
    ok, why = sandbox.docker_available()
    if not ok:
        return done("sandbox_unavailable", why)

    project = find_project(other_root, unit.source_path, unit.language)
    try:
        ran = run_experiment(spec, unit, other_root, project, install_deps, out_dir)
    except environments.EnvironmentError_ as e:
        atomic_write_text(out_dir / "environment_build.log", e.log or str(e))
        return done("environment_failed", str(e))
    except sandbox.SandboxUnavailable as e:
        return done("sandbox_unavailable", str(e))
    if ran.res.timed_out:
        return done("timeout", f"timed out after {ran.res.limits.get('timeout_s')}s")
    if ran.tampered:
        return done("unsound", "the experiment modified the target's source file")
    report = ran.report
    if report is None:
        return done("no_result", "the experiment reported no observations")
    atomic_write_text(out_dir / "observations.json", json.dumps(report, indent=2))
    if "import_error" in report:
        return done("import_failed", str(report["import_error"])[:300])
    probes = {p["name"]: p for p in report.get("probes", [])}
    control, bug = probes.get("control"), probes.get("bug")
    if not control or not bug:
        return done("no_result", "incomplete observations")
    obs = {"control_observed": describe(control), "bug_observed": describe(bug)}
    if control.get("outcome") == "setup_error" or not matches(spec.control.expected, control, flavor):
        return done("unsound", "the control probe no longer behaves as expected in this version", **obs)
    if bug.get("outcome") == "setup_error":
        return done("unsound", "the bug probe's setup failed in this version", **obs)
    if matches(spec.bug.expected, bug, flavor):
        return done("fixed", "the bug input now behaves as the oracle expects", **obs)
    if matches(spec.bug.predicted_actual, bug, flavor):
        return done("still_buggy", "the bug input still shows the predicted wrong behavior", **obs)
    return done("changed", "the bug input behaves differently from both the expected and the predicted behavior", **obs)
