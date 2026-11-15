"""Replay: a finding's saved experiment, unchanged, run against another version of the code."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from repomedic import sandbox
from repomedic.engine import ScanConfig, scan_repository
from repomedic.provider import FakeProvider
from repomedic.replay import ReplayError, replay_finding

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev"
DOCKER_OK = sandbox.docker_available()[0] and sandbox.image_present()
needs_docker = pytest.mark.skipif(not DOCKER_OK, reason="Docker sandbox not ready")

HYP = {"line_number": 6, "code_snippet": "return score > 50", "category": "boundary_condition", "title": "50 excluded",
       "trigger": "is_passing(50)", "expected_behavior": "True", "predicted_actual_behavior": "False",
       "oracle_basis": "docstring says 50 or higher passes", "oracle_source": "docstring", "confidence": "high",
       "impact": "a score of exactly 50 fails", "suggested_fix": "use >="}
PROBE = {
    "testable": True, "not_testable_reason": "", "oracle_quote": "Return True when an integer score is 50 or higher.",
    "setup": "",
    "control": {"call": "is_passing(80)", "observe": "", "expected": {"kind": "value", "value": "True"}},
    "bug": {"call": "is_passing(50)", "observe": "", "expected": {"kind": "value", "value": "True"},
            "predicted_actual": {"kind": "value", "value": "False"}},
    "rationale": "boundary",
}


def provider() -> FakeProvider:
    def responder(system_prompt, user_prompt, schema):
        props = schema.get("properties", {})
        if "hypotheses" in props:
            name = re.search(r"unit: (\S+)", user_prompt).group(1)
            return {"summary": "s", "hypotheses": [HYP] if name == "is_passing" else []}
        if "testable" in props:
            return PROBE
        if "determined" in props:
            return {"determined": True, "expected": PROBE["bug"]["expected"], "reasoning": "per docstring"}
        raise AssertionError("unexpected schema")

    return FakeProvider(responder)


@pytest.fixture
def proven_run(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs", verify=True), provider=provider())
    [f] = store.read_findings()
    assert f.status == "reproduced"
    return store, f, repo


def fixed_copy(repo: Path, dest: Path) -> Path:
    shutil.copytree(repo, dest)
    g = dest / "demo_math" / "grades.py"
    g.write_text(g.read_text(encoding="utf-8").replace("score > 50", "score >= 50"), encoding="utf-8")
    return dest


@needs_docker
def test_replay_against_fix_says_fixed_and_against_same_code_says_still_buggy(proven_run, tmp_path):
    store, f, repo = proven_run
    fixed = fixed_copy(repo, tmp_path / "fixed")
    rec = replay_finding(store.dir, f.finding_id, fixed, tmp_path / "out-fixed", label="fix")
    assert rec["outcome"] == "fixed", rec
    assert rec["bug_observed"] == "returned True" and rec["against"] == "fix"
    assert json.loads((tmp_path / "out-fixed" / "replay.json").read_text())["outcome"] == "fixed"

    same = replay_finding(store.dir, f.finding_id, repo, tmp_path / "out-same")
    assert same["outcome"] == "still_buggy", same


@needs_docker
def test_replay_flags_an_unsound_control_and_a_missing_file(proven_run, tmp_path):
    store, f, repo = proven_run
    broken = tmp_path / "broken"
    shutil.copytree(repo, broken)
    g = broken / "demo_math" / "grades.py"
    g.write_text(g.read_text(encoding="utf-8").replace("return score > 50", "return False"), encoding="utf-8")
    assert replay_finding(store.dir, f.finding_id, broken, tmp_path / "o1")["outcome"] == "unsound"  # control 80 now fails

    gone = tmp_path / "gone"
    shutil.copytree(repo, gone)
    (gone / "demo_math" / "grades.py").unlink()
    assert replay_finding(store.dir, f.finding_id, gone, tmp_path / "o2")["outcome"] == "target_missing"


def test_unexecuted_finding_cannot_be_replayed(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs", verify=False), provider=provider())
    [f] = store.read_findings()
    with pytest.raises(ReplayError, match="never executed"):
        replay_finding(store.dir, f.finding_id, repo, tmp_path / "out")
