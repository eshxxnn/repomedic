"""Usage limits stop a scan immediately and resumably; --resume finishes it without redoing work."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from repomedic import provider as provider_mod
from repomedic.engine import ResumeError, ScanConfig, scan_repository
from repomedic.provider import ClaudeCodeProvider, FakeProvider, ProviderLimitReached

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev"
HYP = {"line_number": 6, "code_snippet": "return score > 50", "category": "boundary_condition", "title": "50 excluded",
       "trigger": "is_passing(50)", "expected_behavior": "True", "predicted_actual_behavior": "False",
       "oracle_basis": "docstring", "oracle_source": "docstring", "confidence": "high",
       "impact": "50 fails", "suggested_fix": "use >="}


def test_429_envelope_raises_limit_error(monkeypatch):
    out = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429,
           "result": "You've hit your 5-hour limit · resets 2:30am"}
    monkeypatch.setattr(provider_mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, json.dumps(out), ""))
    with pytest.raises(ProviderLimitReached, match="5-hour limit"):
        ClaudeCodeProvider(binary=Path("claude.exe")).call_structured("s", "u", {})


class Scripted(FakeProvider):
    """Answers inspections; raises the usage limit on the Nth inspection call."""

    def __init__(self, limit_at: int | None = None):
        self.inspections = []
        self.limit_at = limit_at

        def responder(system_prompt, user_prompt, schema):
            if "hypotheses" not in schema.get("properties", {}):
                raise AssertionError("verification not expected here")
            name = re.search(r"unit: (\S+)", user_prompt).group(1)
            self.inspections.append(name)
            if self.limit_at and len(self.inspections) == self.limit_at:
                return ProviderLimitReached("You've hit your 5-hour limit")
            return {"summary": "s", "hypotheses": [HYP] if name == "is_passing" else []}

        super().__init__(responder)


def copy_repo(tmp_path) -> Path:
    dst = tmp_path / "repo"
    shutil.copytree(FIXTURE, dst)
    return dst


def test_limit_stops_immediately_and_resume_finishes_without_redoing(tmp_path):
    repo = copy_repo(tmp_path)
    first = Scripted(limit_at=2)
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs", batch_size=1), provider=first)
    m = store.read_manifest()
    assert m.status == "aborted" and "usage limit" in m.status_detail and "--resume" in m.status_detail
    assert first.inspections == ["is_passing", "report_grade"]  # stopped at the first limit, no 3-strike wait
    latest = store.latest_inspections()
    assert latest["demo_math/grades.py::is_passing"].inspection_status == "completed"
    assert latest["demo_math/grades.py::report_grade"].inspection_status == "error"  # cut off, never "inspected"
    assert "demo_math/grades.py::is_valid_score" not in latest  # unseen

    second = Scripted()
    store2 = scan_repository(ScanConfig(repo_path="", resume_run_id=store.run_id, runs_dir=tmp_path / "runs", batch_size=1), provider=second)
    m2 = store2.read_manifest()
    assert store2.run_id == store.run_id and m2.status == "completed" and m2.resumes == 1
    assert second.inspections == ["report_grade", "is_valid_score"]  # completed unit NOT re-inspected
    assert (m2.completed_units, m2.failed_units, m2.findings_total) == (3, 0, 1)  # no duplicate findings


def test_resume_refuses_if_code_changed(tmp_path):
    repo = copy_repo(tmp_path)
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=Scripted(limit_at=2))
    grades = repo / "demo_math" / "grades.py"
    grades.write_text(grades.read_text(encoding="utf-8").replace("> 50", ">= 50"), encoding="utf-8")
    with pytest.raises(ResumeError, match="changed since this run started"):
        scan_repository(ScanConfig(repo_path=repo, resume_run_id=store.run_id, runs_dir=tmp_path / "runs"), provider=Scripted())


def test_resume_unknown_run(tmp_path):
    with pytest.raises(ResumeError, match="no run"):
        scan_repository(ScanConfig(repo_path="", resume_run_id="run_nope", runs_dir=tmp_path / "runs"), provider=Scripted())


def test_limit_during_verification_is_resumed(tmp_path, monkeypatch):
    repo = copy_repo(tmp_path)
    calls = {"verify": 0}
    monkeypatch.setattr("repomedic.engine._sandbox_ready", lambda on_status=None: (True, "test"))

    def fake_verify(f, unit, source, ctx, root, vdir, prov, ready, install_deps=True):
        calls["verify"] += 1
        if calls["verify"] == 1:
            raise ProviderLimitReached("limit during verification")
        from repomedic.verify import VerificationOutcome

        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "verdict.json").write_text(json.dumps({"verdict": "reproduced", "reason": "ok", "executed": True}))
        return VerificationOutcome("reproduced", "ok", vdir)

    monkeypatch.setattr("repomedic.engine.verify_finding", fake_verify)
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs", verify=True), provider=Scripted())
    assert store.read_manifest().status == "aborted"
    assert store.read_findings()[0].status == "suspected"  # verification cut off, finding kept, inspection kept
    assert store.latest_inspections()["demo_math/grades.py::is_passing"].inspection_status == "completed"

    second = Scripted()
    store2 = scan_repository(ScanConfig(repo_path="", resume_run_id=store.run_id, runs_dir=tmp_path / "runs"), provider=second)
    f = store2.read_findings()[0]
    assert f.status == "reproduced" and calls["verify"] == 2
    assert "is_passing" not in second.inspections  # finished the verification without re-inspecting
    assert store2.read_manifest().status == "completed"
