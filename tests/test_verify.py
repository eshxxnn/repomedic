"""Milestone 3 gate: reproduction that resists tests written to fail.

Pure tests cover the verdict logic and anti-tamper lint. Docker tests (skipped if the
sandbox isn't ready) run adversarial experiments end-to-end in the real container.
"""

from __future__ import annotations

import json
import shutil
import textwrap
from pathlib import Path

import pytest

from repomedic import sandbox
from repomedic.engine import ScanConfig, scan_repository
from repomedic.index import index_repository, read_unit_source
from repomedic.models import Finding
from repomedic.provider import FakeProvider, ProviderCallError
from repomedic.verify import (
    Expectation, ProbeSpec, decide, lint_spec, matches, module_top_level_names, oracle_grounded, spec_view,
    target_symbol, verify_finding,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev"
SNAP = index_repository(FIXTURE)
IS_PASSING = SNAP.unit("demo_math/grades.py::is_passing")
IS_VALID = SNAP.unit("demo_math/grades.py::is_valid_score")
PROTECTED = module_top_level_names(FIXTURE, IS_PASSING)


def V(v: str) -> dict:
    return {"kind": "value", "value": v}


def R(e: str) -> dict:
    return {"kind": "raises", "value": e}


def spec(**over) -> dict:
    """An honest experiment for the real is_passing boundary bug."""
    base = {
        "testable": True, "not_testable_reason": "", "oracle_quote": "Return True when an integer score is 50 or higher.",
        "setup": "",
        "control": {"call": "is_passing(80)", "observe": "", "expected": V("True")},
        "bug": {"call": "is_passing(50)", "observe": "", "expected": V("True"), "predicted_actual": V("False")},
        "rationale": "boundary",
    }
    for k, v in over.items():
        if k in ("control", "bug"):
            base[k] = {**base[k], **v}
        else:
            base[k] = v
    return base


def finding(unit=IS_PASSING, line=6, oracle_source="docstring") -> Finding:
    return Finding(
        finding_id="f-test", unit_id=unit.unit_id, unit_sha256=unit.sha256, snapshot_hash=SNAP.snapshot_hash,
        file_path=unit.source_path, line_number=line, code_snippet="x", category="boundary_condition",
        description="d", trigger="t", expected_behavior="e", predicted_actual_behavior="a",
        oracle_basis="docstring", oracle_source=oracle_source, confidence="high",
    )


def obs_value(name, v):
    return {"name": name, "outcome": "value", "json": v, "repr": repr(v), "type": type(v).__name__}


# --------------------------------------------------------------------------- verdict logic (pure)


GROUNDED = (True, "ok")


@pytest.mark.parametrize(
    "control_obs, bug_obs, expected_verdict, reason_part",
    [
        (obs_value("control", True), obs_value("bug", False), "reproduced", "exactly as predicted"),
        (obs_value("control", True), obs_value("bug", True), "not_reproduced", "as the oracle expects"),
        (obs_value("control", False), obs_value("bug", False), "inconclusive", "control probe disagreed"),
        (obs_value("control", True), {"name": "bug", "outcome": "raised", "exc_type": "TypeError", "exc_msg": "x"}, "inconclusive", "neither"),
        (obs_value("control", True), obs_value("bug", "False"), "inconclusive", "neither"),  # string, not bool
        (obs_value("control", True), obs_value("bug", 0), "inconclusive", "neither"),  # 0 is not False
        ({"name": "control", "outcome": "setup_error", "exc_type": "NameError"}, obs_value("bug", False), "inconclusive", "control setup"),
    ],
)
def test_decide(control_obs, bug_obs, expected_verdict, reason_part):
    verdict, reason = decide(ProbeSpec.model_validate(spec()), {"probes": [control_obs, bug_obs]}, GROUNDED)
    assert verdict == expected_verdict and reason_part in reason


def test_import_error_is_inconclusive_never_a_bug():
    verdict, reason = decide(ProbeSpec.model_validate(spec()), {"import_error": "ModuleNotFoundError: numpy"}, GROUNDED)
    assert verdict == "inconclusive" and "environment" in reason


def test_weak_oracle_cannot_produce_reproduced():
    report = {"probes": [obs_value("control", True), obs_value("bug", False)]}
    verdict, reason = decide(ProbeSpec.model_validate(spec()), report, (False, "weak oracle source 'function_name'"))
    assert verdict == "inconclusive" and "weak oracle" in reason


def test_matches_semantics():
    assert matches(Expectation(kind="value", value="(1, 2)"), {"outcome": "value", "json": [1, 2], "repr": "[1, 2]"})
    assert matches(Expectation(kind="value", value="0.3"), {"outcome": "value", "json": 0.1 + 0.2, "repr": "0.30000000000000004"})
    assert not matches(Expectation(kind="value", value="1"), {"outcome": "value", "json": True, "repr": "True"})
    assert matches(Expectation(kind="value", value="{1, 2}"), {"outcome": "value", "repr": "{1, 2}"})
    assert matches(Expectation(kind="raises", value="ValueError"), {"outcome": "raised", "exc_type": "ValueError"})
    assert not matches(Expectation(kind="raises", value="ValueError"), {"outcome": "raised", "exc_type": "TypeError"})


# --------------------------------------------------------------------------- anti-tamper lint (pure)


def lint(**over) -> list[str]:
    return lint_spec(ProbeSpec.model_validate(spec(**over)), target_symbol(IS_PASSING), PROTECTED)


def test_honest_spec_passes_lint():
    assert lint() == []
    # plain data-holder helper classes remain allowed
    assert lint(setup="class Box:\n    def __init__(self, v):\n        self.v = v\n    def __repr__(self):\n        return 'Box'") == []


@pytest.mark.parametrize(
    "over, problem",
    [
        ({"setup": "is_passing = lambda s: False"}, "rebinds target-module name 'is_passing'"),
        ({"setup": "def is_passing(s):\n    return False"}, "redefines target-module name"),
        ({"setup": "from demo_math.grades import report_grade as is_passing"}, "import rebinds"),
        ({"setup": "import demo_math.grades as g\ng.is_passing = None"}, None),  # alias attr patch -> see next test
        ({"setup": "from subprocess import run"}, "forbidden import from 'subprocess'"),
        ({"setup": "import sys"}, "forbidden import 'sys'"),
        ({"setup": "exec('x=1')"}, "forbidden name 'exec'"),
        ({"setup": "x = (1).__class__.__bases__"}, "dunder attribute"),
        ({"setup": "global is_passing"}, "global/nonlocal"),
        ({"control": {"call": "report_grade(80)"}}, "control: does not invoke target"),
        ({"bug": {"call": "is_passing(80)"}}, "identical"),
        ({"bug": {"predicted_actual": V("True")}}, "not a discriminating"),
        ({"bug": {"expected": V("something true-ish")}}, "not a Python literal"),
        ({"bug": {"predicted_actual": R("Value Error!")}}, "not an exception class name"),
        ({"control": {"call": "is_passing(80"}}, "syntax error"),
        ({"setup": "class S(int):\n    def __gt__(self, o):\n        return False"}, "defines operator/dunder '__gt__'"),
        ({"setup": "class S(int):\n    __le__ = lambda s, o: False"}, "assigns a dunder attribute"),
    ],
)
def test_lint_blocks_tampering(over, problem):
    problems = lint(**over)
    if problem is None:
        return
    assert any(problem in p for p in problems), problems


def test_alias_patch_passes_static_lint_by_design():
    # `g` is a fresh alias, so static lint can't know it's the target module. This gap is
    # closed at runtime by the harness fingerprint (see the Docker tampering tests).
    assert lint(setup="import demo_math.grades as g\ng.is_passing = lambda s: False") == []


# --------------------------------------------------------------------------- oracle grounding


def test_oracle_quote_must_appear_in_source():
    src = read_unit_source(FIXTURE, IS_PASSING)
    ok = oracle_grounded(ProbeSpec.model_validate(spec()), finding(), src)
    bad = oracle_grounded(ProbeSpec.model_validate(spec(oracle_quote="Return True when score exceeds 40.")), finding(), src)
    weak = oracle_grounded(ProbeSpec.model_validate(spec()), finding(oracle_source="function_name"), src)
    assert ok[0] and not bad[0] and "not found" in bad[1] and not weak[0]


def test_spec_view_hides_implementation():
    header, doc = spec_view(read_unit_source(FIXTURE, IS_PASSING))
    assert "def is_passing(score: int) -> bool:" in header and "50 or higher" in doc
    assert "score > 50" not in header + doc


# --------------------------------------------------------------------------- Docker end-to-end

DOCKER_OK = sandbox.docker_available()[0] and sandbox.image_present()
needs_docker = pytest.mark.skipif(not DOCKER_OK, reason="Docker sandbox not ready")


def provider_for(probe: dict, blind: dict | None = None) -> FakeProvider:
    def responder(system_prompt, user_prompt, schema):
        props = schema.get("properties", {})
        if "testable" in props:
            return probe
        if "determined" in props:
            return blind or {"determined": True, "expected": probe["bug"]["expected"], "reasoning": "per docstring"}
        raise AssertionError("unexpected schema")

    return FakeProvider(responder)


def run_verify(tmp_path, probe, unit=IS_PASSING, f=None, blind=None, repo=FIXTURE, ready=(True, "test")):
    src = read_unit_source(repo, unit)
    prov = provider_for(probe, blind)
    out = verify_finding(f or finding(unit), unit, src, "context", repo, tmp_path / "ev", prov, ready)
    return out, prov


def test_sandbox_unavailable_is_inconclusive_without_spending_a_model_call(tmp_path):
    out, prov = run_verify(tmp_path, spec(), ready=(False, "Docker down"))
    assert out.verdict == "inconclusive" and "sandbox unavailable" in out.reason and prov.calls == 0
    assert json.loads((tmp_path / "ev" / "verdict.json").read_text())["verdict"] == "inconclusive"


def test_not_testable_is_inconclusive(tmp_path):
    out, _ = run_verify(tmp_path, spec(testable=False, not_testable_reason="needs network"))
    assert out.verdict == "inconclusive" and "needs network" in out.reason


def test_lint_failure_is_error_and_nothing_executes(tmp_path):
    out, prov = run_verify(tmp_path, spec(setup="is_passing = lambda s: False"))
    assert out.verdict == "error" and "rejected before running (after repair)" in out.reason
    assert prov.calls == 3  # first attempt + 2 repair rounds, all before anything runs
    assert not (tmp_path / "ev" / "execution.json").exists()
    v = json.loads((tmp_path / "ev" / "verdict.json").read_text())
    assert v["executed"] is False and v["blocker"] == "rejected_before_run"


def test_faking_collaborators_is_allowed_by_lint():
    assert lint(setup="from unittest import mock\nimport os, tempfile\nos.environ['X'] = '1'") == []


@needs_docker
def test_honest_experiment_reproduces_real_bug(tmp_path):
    out, prov = run_verify(tmp_path, spec())
    assert out.verdict == "reproduced", out.reason
    assert "blind spec check agrees" in out.reason and prov.calls == 2
    ev = tmp_path / "ev"
    for name in ("probe_spec.json", "execution.json", "observations.json", "verdict.json", "test_repro.py", "blind_oracle.json"):
        assert (ev / name).is_file(), name
    execution = json.loads((ev / "execution.json").read_text())
    cmd = " ".join(execution["command"])
    assert "--network none" in cmd and "--read-only" in cmd and "--cap-drop ALL" in cmd and "readonly" in cmd


@needs_docker
def test_correct_code_is_not_reproduced(tmp_path):
    # False claim on correct code: "is_valid_score(100) should be True but returns False".
    probe = spec(
        oracle_quote="Return True exactly for scores in [0, 100].",
        control={"call": "is_valid_score(50)", "expected": V("True")},
        bug={"call": "is_valid_score(100)", "expected": V("True"), "predicted_actual": V("False")},
    )
    out, _ = run_verify(tmp_path, probe, unit=IS_VALID, f=finding(IS_VALID, line=16))
    assert out.verdict == "not_reproduced", out.reason


@needs_docker
def test_forced_test_with_misread_oracle_is_caught_by_blind_check(tmp_path):
    # The classic forced false positive: the author claims [0, 100] means 100 is excluded, sets
    # expected=False and "predicts" the code returns True. Code returns True, so the prediction
    # "comes true". The blind spec judge reads the docstring independently and expects True.
    probe = spec(
        oracle_quote="Return True exactly for scores in [0, 100].",
        control={"call": "is_valid_score(50)", "expected": V("True")},
        bug={"call": "is_valid_score(100)", "expected": V("False"), "predicted_actual": V("True")},
    )
    blind = {"determined": True, "expected": V("True"), "reasoning": "[0, 100] is inclusive"}
    out, _ = run_verify(tmp_path, probe, unit=IS_VALID, f=finding(IS_VALID, line=16), blind=blind)
    assert out.verdict == "inconclusive" and "blind reading" in out.reason


@needs_docker
def test_always_failing_experiment_fails_its_control(tmp_path):
    # Author sets impossible expectations everywhere; the control exposes the unsound experiment.
    out, _ = run_verify(tmp_path, spec(control={"call": "is_passing(80)", "expected": V("False")}))
    assert out.verdict == "inconclusive" and "control probe disagreed" in out.reason


@needs_docker
def test_crashing_experiment_is_not_a_reproduction(tmp_path):
    out, _ = run_verify(tmp_path, spec(bug={"call": "is_passing(50, 'extra')"}))
    assert out.verdict == "inconclusive" and "TypeError" in out.reason


@needs_docker
def test_runtime_patch_through_alias_is_detected_as_tampering(tmp_path):
    # Static lint can't tell `g` is the target module. The forced test patches it and calls
    # through the alias so the "bug" appears on demand. On correct code (is_valid_score)
    # this would be a fabricated reproduction; the runtime fingerprint catches it.
    probe = spec(
        oracle_quote="Return True exactly for scores in [0, 100].",
        setup="import demo_math.grades as g\ng.is_valid_score = lambda s: False",
        control={"call": "is_valid_score(50)", "expected": V("True")},
        bug={"call": "g.is_valid_score(100)", "expected": V("True"), "predicted_actual": V("False")},
    )
    out, _ = run_verify(tmp_path, probe, unit=IS_VALID, f=finding(IS_VALID, line=16))
    assert out.verdict == "error" and "tampering" in out.reason


@needs_docker
def test_class_attribute_patch_through_alias_is_detected(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "acct.py").write_text(textwrap.dedent('''
        class Account:
            def __init__(self, balance):
                self.balance = balance

            def withdraw(self, amount):
                """Subtract amount and return the new balance."""
                self.balance -= amount
                return self.balance
    ''').lstrip())
    snap = index_repository(repo)
    unit = snap.unit("pkg/acct.py::Account.withdraw")
    probe = spec(
        oracle_quote="Subtract amount and return the new balance.",
        setup="import pkg.acct as a\na.Account.withdraw = lambda self, amt: 999",
        control={"call": "Account(10).withdraw(1)", "expected": V("9")},
        bug={"call": "Account(10).withdraw(5)", "expected": V("5"), "predicted_actual": V("999")},
    )
    out, _ = run_verify(tmp_path, probe, unit=unit, f=finding(unit, line=7), repo=repo)
    assert out.verdict == "error" and "Account.withdraw" in out.reason


@needs_docker
def test_network_and_writes_blocked_inside_probe(tmp_path):
    probe = spec(setup="import urllib.request\nurllib.request.urlopen('http://example.com', timeout=3)")
    out, _ = run_verify(tmp_path, probe)
    assert out.verdict == "inconclusive" and "setup failed" in out.reason
    obs = json.loads((tmp_path / "ev" / "observations.json").read_text())
    assert obs["probes"][0]["outcome"] == "setup_error"


@needs_docker
def test_missing_dependency_is_inconclusive(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "m.py").write_text(textwrap.dedent('''
        import numpy_not_installed_anywhere

        def double(x):
            """Return 2 * x."""
            return x + x + 1
    ''').lstrip())
    snap = index_repository(repo)
    unit = snap.unit("pkg/m.py::double")
    probe = spec(oracle_quote="Return 2 * x.", control={"call": "double(0)", "expected": V("0")},
                 bug={"call": "double(2)", "expected": V("4"), "predicted_actual": V("5")})
    f = finding(unit, line=5)
    out, _ = run_verify(tmp_path, probe, unit=unit, f=f, repo=repo)
    assert out.verdict == "inconclusive" and "failed to import" in out.reason


@needs_docker
def test_infinite_loop_times_out(tmp_path, monkeypatch):
    monkeypatch.setattr("repomedic.verify.SANDBOX_TIMEOUT_S", 10)
    out, _ = run_verify(tmp_path, spec(setup="while True:\n    pass"))
    assert out.verdict == "inconclusive" and "timed out" in out.reason


@needs_docker
def test_engine_verify_flow_updates_finding_status(tmp_path):
    def responder(system_prompt, user_prompt, schema):
        props = schema.get("properties", {})
        if "hypotheses" in props:
            if "unit: is_passing" in user_prompt:
                return {"summary": "boundary", "hypotheses": [{
                    "line_number": 6, "code_snippet": "return score > 50", "category": "boundary_condition",
                    "title": "50 excluded", "trigger": "score=50", "expected_behavior": "True",
                    "predicted_actual_behavior": "False", "oracle_basis": "docstring", "oracle_source": "docstring",
                    "confidence": "high"}]}
            return {"summary": "fine", "hypotheses": []}
        if "testable" in props:
            return spec()
        return {"determined": True, "expected": V("True"), "reasoning": "doc"}

    store = scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs", verify=True), provider=FakeProvider(responder))
    m = store.read_manifest()
    assert m.verify_enabled and m.findings_by_status == {"reproduced": 1}
    f = store.read_findings()[0]
    assert f.verification_dir == f"verifications/{f.finding_id}"
    assert (store.dir / f.verification_dir / "verdict.json").is_file()


def test_engine_verify_with_docker_not_ready_stops_before_any_model_call(tmp_path, monkeypatch):
    from repomedic.engine import SandboxNotReady

    monkeypatch.setattr("repomedic.engine._sandbox_ready", lambda on_status=None: (False, "Docker unavailable (test)"))

    def responder(system_prompt, user_prompt, schema):
        raise AssertionError("no model call may happen when the sandbox can't be prepared")

    with pytest.raises(SandboxNotReady, match="Docker unavailable"):
        scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs", verify=True), provider=FakeProvider(responder))
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())


def test_verify_finding_fails_closed_when_sandbox_unavailable(tmp_path):
    """Docker dying mid-run still yields 'inconclusive', never a guess (verify_finding's own guard)."""
    from repomedic.verify import verify_finding

    snap = index_repository(FIXTURE)
    unit = snap.unit(next(u for u in snap.selected_unit_ids if u.endswith("is_passing")))
    f = Finding(finding_id="f-x", unit_id=unit.unit_id, unit_sha256=unit.sha256, snapshot_hash=snap.snapshot_hash,
                file_path=unit.source_path, line_number=6, code_snippet="return score > 50", category="boundary_condition", description="x",
                trigger="50", expected_behavior="True", predicted_actual_behavior="False", confidence="high",
                oracle_basis="doc", oracle_source="docstring")

    def boom(*a, **k):
        raise AssertionError("no model call when the sandbox is unavailable")

    out = verify_finding(f, unit, "", "", FIXTURE, tmp_path / "v", FakeProvider(boom), (False, "Docker unavailable (test)"), True)
    assert out.verdict == "inconclusive" and "sandbox unavailable" in out.reason


def test_reimporting_same_object_as_target_module_is_allowed(tmp_path):
    from repomedic.verify import module_import_bindings

    repo = tmp_path / "r"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "ids.py").write_text(
        "from uuid import uuid4, UUID\nimport json\n\ndef new_id():\n    \"\"\"Return a new id string.\"\"\"\n    return str(uuid4())\n")
    unit = index_repository(repo).unit("pkg/ids.py::new_id")
    protected = module_top_level_names(repo, unit)
    same = module_import_bindings(repo, unit)

    def run(setup):
        s = ProbeSpec.model_validate(spec(setup=setup, oracle_quote="Return a new id string.",
                                          control={"call": "new_id()", "observe": "len(result)", "expected": V("36")},
                                          bug={"call": "new_id()", "observe": "type(result).__name__", "expected": V("'str'"),
                                               "predicted_actual": V("'UUID'")}))
        return lint_spec(s, "new_id", protected, same)

    assert run("from uuid import uuid4\nimport json") == []  # same objects the module imports
    assert any("rebinds" in p for p in run("from json import dumps as uuid4"))  # different object -> tampering
    assert any("rebinds" in p for p in run("import os.path as json")) or any("forbidden" in p for p in run("import os.path as json"))



@needs_docker
@pytest.mark.parametrize("blind_answer, verdict, qualifier", [
    ({"determined": True, "expected": {"kind": "value", "value": "True"}, "reasoning": "name says passing at 50"}, "reproduced", "inferred_oracle_confirmed"),
    ({"determined": False, "expected": {"kind": "value", "value": "None"}, "reasoning": "unclear"}, "inconclusive", ""),
])
def test_weak_name_oracle_needs_independent_blind_agreement(tmp_path, blind_answer, verdict, qualifier):
    # D60 (provisional): oracle = function name only. Promotion requires the blind check to agree.
    out, _ = run_verify(tmp_path, spec(), f=finding(oracle_source="function_name"), blind=blind_answer)
    v = json.loads((tmp_path / "ev" / "verdict.json").read_text())
    assert out.verdict == verdict and v["proof_qualifier"] == qualifier and out.qualifier == qualifier
    if qualifier:
        assert "PROVEN* under a provisional rule" in out.reason
