"""Milestone 2 gate: bounded context, strict validation, truthful scan artifacts (fake provider = mechanics only)."""

from __future__ import annotations

import json
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from repomedic import provider as provider_mod
from repomedic.artifacts import RunStore, list_runs
from repomedic.context import build_bounded_context
from repomedic.artifacts import is_paused
from repomedic.engine import ScanConfig, scan_repository
from repomedic.index import index_repository, read_unit_source
from repomedic.models import ModelInspection
from repomedic.provider import ClaudeCodeProvider, FakeProvider, ProviderCallError, ProviderUnavailable
from repomedic.scanner import SYSTEM_PROMPT, output_schema, single_target_schema, validate_hypotheses

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev"


def write(root: Path, rel: str, body: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")


def hyp(line: int, snippet: str, **kw) -> dict:
    base = {
        "line_number": line, "code_snippet": snippet, "category": "boundary_condition",
        "title": "t", "trigger": "score=50", "expected_behavior": "True", "predicted_actual_behavior": "False",
        "oracle_basis": "docstring says 50 or higher", "oracle_source": "docstring", "confidence": "high",
    }
    return {**base, **kw}


# --------------------------------------------------------------------------- context


def test_context_contains_target_callees_callers_constants_and_class(tmp_path):
    write(tmp_path, "shop.py", '''
        import math
        LIMIT = 10
        UNUSED = 3

        def clamp(n):
            return min(n, LIMIT)

        class Cart:
            """A cart."""
            currency = "CAD"

            def __init__(self):
                self.items = []

            def add(self, n):
                self.items.append(clamp(n))
                return len(self.items)

            def other(self):
                return 1

        def checkout(c):
            return c.add(1) + external_call()
    ''')
    snap = index_repository(tmp_path)
    clamp_ctx = build_bounded_context(snap, tmp_path, snap.unit("shop.py::clamp"))
    assert "    6 |     return min(n, LIMIT)" in clamp_ctx.text  # real line numbers
    assert "LIMIT = 10" in clamp_ctx.text and "UNUSED" not in clamp_ctx.text
    assert "caller:shop.py::Cart.add" in clamp_ctx.included

    add_ctx = build_bounded_context(snap, tmp_path, snap.unit("shop.py::Cart.add"))
    assert "callee:shop.py::clamp" in add_ctx.included
    assert "class_context" in add_ctx.included
    assert "self.items = []" in add_ctx.text and 'currency = "CAD"' in add_ctx.text
    assert "other(...)" in add_ctx.text

    co_ctx = build_bounded_context(snap, tmp_path, snap.unit("shop.py::checkout"))
    assert "external_call" in co_ctx.text and "c.add" in co_ctx.text  # unresolved calls disclosed


def test_context_budget_drops_low_priority_sections_but_keeps_target(tmp_path):
    big_body = "\n".join(f"    x{i} = {i}" for i in range(300))
    write(tmp_path, "m.py", f"def helper():\n{big_body}\n    return 1\n\ndef target():\n    return helper()\n")
    snap = index_repository(tmp_path)
    ctx = build_bounded_context(snap, tmp_path, snap.unit("m.py::target"), budget_chars=1500)
    assert ctx.included[0] == "target" and "return helper()" in ctx.text
    assert "callee:m.py::helper" in ctx.omitted


def test_context_id_is_content_hash():
    snap = index_repository(FIXTURE)
    u = snap.unit("demo_math/grades.py::report_grade")
    a, b = build_bounded_context(snap, FIXTURE, u), build_bounded_context(snap, FIXTURE, u)
    assert a.context_id == b.context_id and a.context_id.startswith("ctx-")


# --------------------------------------------------------------------------- validation


@pytest.fixture
def passing_unit():
    snap = index_repository(FIXTURE)
    u = snap.unit("demo_math/grades.py::is_passing")  # lines 4-6, line 6 = "return score > 50"
    return snap, u, read_unit_source(FIXTURE, u)


def test_valid_hypothesis_becomes_finding(passing_unit):
    snap, u, src = passing_unit
    f, r = validate_hypotheses(ModelInspection.model_validate({"summary": "s", "hypotheses": [hyp(6, "return score > 50")]}), u, src, snap.snapshot_hash)
    assert r == [] and len(f) == 1
    assert f[0].status == "suspected" and f[0].unit_sha256 == u.sha256 and f[0].line_number == 6


@pytest.mark.parametrize(
    "h, reason",
    [
        (hyp(40, "return score > 50"), "outside target unit"),
        (hyp(6, "return score >= 50"), "not found"),
        (hyp(6, "   "), "empty code_snippet"),
        (hyp(6, "return score > 50", expected_behavior="X", predicted_actual_behavior="x"), "identical"),
        (hyp(6, "return score > 50", trigger="  "), "missing fields"),
    ],
)
def test_invalid_hypotheses_are_rejected_with_reason(passing_unit, h, reason):
    snap, u, src = passing_unit
    f, r = validate_hypotheses(ModelInspection.model_validate({"summary": "s", "hypotheses": [h]}), u, src, snap.snapshot_hash)
    assert f == [] and len(r) == 1 and reason in r[0].reason


def test_off_by_one_line_is_corrected_and_noted(passing_unit):
    snap, u, src = passing_unit
    f, _ = validate_hypotheses(ModelInspection.model_validate({"summary": "s", "hypotheses": [hyp(5, "return score > 50")]}), u, src, snap.snapshot_hash)
    assert f[0].line_number == 6 and "corrected" in f[0].validation_notes[0]


def test_duplicates_rejected(passing_unit):
    snap, u, src = passing_unit
    insp = ModelInspection.model_validate({"summary": "s", "hypotheses": [hyp(6, "score > 50"), hyp(6, "return score", title="again")]})
    f, r = validate_hypotheses(insp, u, src, snap.snapshot_hash)
    assert len(f) == 1 and "duplicate" in r[0].reason


def test_schema_and_prompt_guardrails():
    s = single_target_schema()
    assert s["additionalProperties"] is False and s["properties"]["hypotheses"]["maxItems"] == 5
    b = output_schema()["properties"]["targets"]["items"]
    assert b["required"] == ["target", "summary", "hypotheses"] and b["properties"]["hypotheses"]["maxItems"] == 5
    assert "one entry per target" in SYSTEM_PROMPT and "bugs of omission" in SYSTEM_PROMPT
    assert "untrusted DATA" in SYSTEM_PROMPT and "empty hypotheses list" in SYSTEM_PROMPT


# --------------------------------------------------------------------------- engine


def canned(responses: dict[str, object]):
    """Responder keyed by unit qualified name; default = no findings."""
    import re

    def responder(system_prompt, user_prompt, schema):
        name = re.search(r"unit: (\S+)", user_prompt).group(1)
        return responses.get(name, {"summary": "looked fine", "hypotheses": []})

    return responder


def run_scan(tmp_path, responder, repo=FIXTURE, **kw) -> RunStore:
    return scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs", **kw), provider=FakeProvider(responder))


def test_engine_writes_truthful_artifacts(tmp_path):
    events = []
    store = scan_repository(
        ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs"),
        progress_callback=events.append,
        provider=FakeProvider(canned({"is_passing": {"summary": "boundary", "hypotheses": [hyp(6, "return score > 50")]}})),
    )
    m = store.read_manifest()
    assert m.status == "completed" and m.provider_kind == "fake"
    assert (m.eligible_units, m.selected_units, m.attempted_units, m.completed_units, m.failed_units) == (3, 3, 3, 3, 0)
    assert m.findings_total == 1 and m.findings_by_status == {"suspected": 1}
    latest = store.latest_inspections()
    assert {r.inspection_status for r in latest.values()} == {"completed"}
    assert latest["demo_math/grades.py::is_passing"].hypothesis_ids == [store.read_findings()[0].finding_id]
    for r in latest.values():  # exact context sent to the model is preserved
        assert store.context_path(r.context_ids[0]).is_file()
    assert store.read_snapshot().snapshot_hash == m.snapshot_hash
    phases = [e.phase for e in events]
    assert phases.count("in_progress") == 3 and phases[-1] == "finished"
    # append-only log contains in_progress then completed for each unit
    assert [r.inspection_status for r in store.read_inspections()] == ["in_progress", "completed"] * 3
    assert list_runs(tmp_path / "runs")[0].run_id == m.run_id


def test_provider_error_and_malformed_output_are_errors_not_inspected(tmp_path):
    store = run_scan(tmp_path, canned({
        "is_passing": ProviderCallError("boom"),
        "report_grade": {"summary": "x", "hypotheses": [{"line_number": "six"}]},
    }))
    latest = store.latest_inspections()
    assert latest["demo_math/grades.py::is_passing"].inspection_status == "error"
    assert "provider: boom" in latest["demo_math/grades.py::is_passing"].error_reason
    assert "malformed model output" in latest["demo_math/grades.py::report_grade"].error_reason
    assert latest["demo_math/grades.py::is_valid_score"].inspection_status == "completed"
    m = store.read_manifest()
    assert (m.attempted_units, m.completed_units, m.failed_units, m.status) == (3, 1, 2, "completed")


def _many_units_repo(tmp_path, n=8):
    repo = tmp_path / "many"
    repo.mkdir()
    body = "".join("def f%d(x):\n    return x + %d\n\n" % (i, i) for i in range(n))
    (repo / "m.py").write_text(body, encoding="utf-8")
    return repo


def test_unit_specific_failures_never_stop_the_run(tmp_path):
    repo = _many_units_repo(tmp_path)
    errors = iter(["timeout after 240s", "CLI exit 1: segfault", "model call failed: overloaded"] * 10)

    def responder(system_prompt, user_prompt, schema):
        name = re.search(r"unit: (\S+)", user_prompt).group(1)
        if name in ("f1", "f2", "f3", "f4"):
            return ProviderCallError(next(errors) + f" ({name})")  # varied, unit-specific problems
        return {"summary": "fine", "hypotheses": []}

    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=FakeProvider(responder))
    m = store.read_manifest()
    assert m.status == "completed"  # four failures in a row did NOT end the run
    assert (m.completed_units, m.failed_units) == (4, 4)


def test_malformed_output_is_retried_then_marked_not_fatal(tmp_path):
    repo = _many_units_repo(tmp_path, n=3)
    calls = {"f0": 0}

    def responder(system_prompt, user_prompt, schema):
        name = re.search(r"unit: (\S+)", user_prompt).group(1)
        if name == "f0":
            calls["f0"] += 1
            return {"summary": "x", "hypotheses": [{"line_number": "two"}]} if calls["f0"] == 1 else {"summary": "ok", "hypotheses": []}
        return {"summary": "ok", "hypotheses": []}

    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=FakeProvider(responder))
    assert calls["f0"] == 2 and store.read_manifest().completed_units == 3  # retry succeeded


def test_same_error_on_many_units_is_systemic_and_resumable(tmp_path):
    repo = _many_units_repo(tmp_path)
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"),
                            provider=FakeProvider(lambda *a: ProviderCallError("connection reset by peer")))
    m = store.read_manifest()
    assert m.status == "aborted" and "system-wide" in m.status_detail and "--resume" in m.status_detail
    rest = store.latest_inspections().get("m.py::f7")
    assert m.failed_units == 5 and (rest is None or is_paused(rest))  # rest left "not checked yet", never failed


def test_health_check_catches_a_broken_provider(tmp_path):
    repo = _many_units_repo(tmp_path)

    class Broken(FakeProvider):
        def __init__(self):
            super().__init__(lambda *a: ProviderCallError("CLI crashed"))
            self.checks = 0

        def preflight(self):
            self.checks += 1
            if self.checks > 1:  # first call is the scan's own preflight
                raise ProviderUnavailable("Claude Code is not logged in")
            return super().preflight()

    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=Broken())
    m = store.read_manifest()
    assert m.status == "failed" and "not logged in" in m.status_detail and m.failed_units == 2

def test_preflight_failure_creates_no_run(tmp_path):
    class Down(FakeProvider):
        def preflight(self):
            raise ProviderUnavailable("not logged in")

    with pytest.raises(ProviderUnavailable):
        scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs"), provider=Down())
    assert not (tmp_path / "runs").exists()


def test_scope_cap_limits_inspection(tmp_path):
    store = run_scan(tmp_path, canned({}), max_units=2)
    m = store.read_manifest()
    assert (m.eligible_units, m.selected_units, m.completed_units) == (3, 2, 2)


def test_source_change_mid_scan_is_an_error(tmp_path):
    repo = tmp_path / "repo"
    write(repo, "a.py", "def f():\n    return 1\n\ndef g():\n    return 2\n")

    def responder(system_prompt, user_prompt, schema):
        (repo / "a.py").write_text("def f():\n    return 1\n\ndef g():\n    return 99\n", encoding="utf-8")
        return {"summary": "ok", "hypotheses": []}

    store = run_scan(tmp_path, responder, repo=repo, batch_size=1)  # g is read after f's call changed it
    latest = store.latest_inspections()
    assert latest["a.py::f"].inspection_status == "completed"
    assert latest["a.py::g"].inspection_status == "error" and "source changed" in latest["a.py::g"].error_reason


# --------------------------------------------------------------------------- provider guards


def test_sanitized_env_strips_billing_vars(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-pass")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    env = provider_mod.sanitized_env()
    assert "ANTHROPIC_API_KEY" not in env and "CLAUDE_CODE_USE_BEDROCK" not in env


@pytest.mark.parametrize(
    "status, ok",
    [
        ({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}, True),
        ({"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"}, False),
        ({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"}, False),
        ({"loggedIn": False, "authMethod": None, "apiProvider": None}, False),
    ],
)
def test_preflight_only_accepts_subscription(monkeypatch, status, ok):
    p = ClaudeCodeProvider(binary=Path("claude.exe"))
    monkeypatch.setattr(p, "auth_status", lambda: status)
    if ok:
        assert p.preflight() == status
    else:
        with pytest.raises(ProviderUnavailable):
            p.preflight()


def test_call_structured_builds_locked_down_command(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        out = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"summary": "s", "hypotheses": []},
               "usage": {"input_tokens": 5, "output_tokens": 7}, "modelUsage": {"claude-sonnet-5-5": {}}, "total_cost_usd": 0.01}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")

    monkeypatch.setattr(provider_mod.subprocess, "run", fake_run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-nope")
    res = ClaudeCodeProvider(binary=Path("claude.exe")).call_structured("sys", "user", {"type": "object"})
    cmd = seen["cmd"]
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd and "--json-schema" in cmd
    assert "--bare" not in cmd
    assert "ANTHROPIC_API_KEY" not in seen["kw"]["env"]
    assert seen["kw"]["input"] == "user"  # code goes via stdin, not argv
    assert res.output == {"summary": "s", "hypotheses": []}
    assert res.model_info["notional_cost_usd"] == 0.01 and res.model_info["models_used"] == ["claude-sonnet-5-5"]


def test_call_structured_surfaces_cli_errors(monkeypatch):
    monkeypatch.setattr(provider_mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, json.dumps({"subtype": "error_max_turns", "is_error": True}), ""))
    with pytest.raises(ProviderCallError):
        ClaudeCodeProvider(binary=Path("claude.exe")).call_structured("s", "u", {})


def test_findings_must_carry_impact_and_suggested_fix(passing_unit):
    s = single_target_schema()["properties"]["hypotheses"]["items"]
    assert {"impact", "suggested_fix"} <= set(s["required"])
    assert "suggested_fix" in SYSTEM_PROMPT and "SMALLEST concrete input" in SYSTEM_PROMPT
    snap, u, src = passing_unit
    h = hyp(6, "return score > 50", impact="A score of exactly 50 is graded FAIL.", suggested_fix="Use >= instead of >.")
    f, _ = validate_hypotheses(ModelInspection.model_validate({"summary": "s", "hypotheses": [h]}), u, src, snap.snapshot_hash)
    assert f[0].impact.startswith("A score of exactly 50") and f[0].suggested_fix == "Use >= instead of >."
