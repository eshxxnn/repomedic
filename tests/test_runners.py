"""Structured runners for JS/TS, Ruby and PHP (D66).

Static checks run everywhere; end-to-end tests need Docker (they pull node/ruby/composer images once).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from repomedic import sandbox
from repomedic.index import index_repository, read_unit_source
from repomedic.models import Finding
from repomedic.provider import FakeProvider
from repomedic.runners import RUNNERS, RunnerSpec, check_runner_spec, runner_for
from repomedic.verify import verify_finding

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "runners"
DOCKER_OK = sandbox.docker_available()[0]
needs_docker = pytest.mark.skipif(not DOCKER_OK, reason="Docker not available")


def spec(setup="", control="isPassing(80)", bug="isPassing(50)", observe="", **kw) -> dict:
    d = {"testable": True, "not_testable_reason": "", "oracle_quote": "50 or higher passes", "extra_packages": [],
         "setup": setup, "control": {"call": control, "observe": observe, "expected": {"kind": "value", "value": "true"}},
         "bug": {"call": bug, "observe": observe, "expected": {"kind": "value", "value": "true"},
                 "predicted_actual": {"kind": "value", "value": "false"}}, "rationale": "boundary"}
    d.update(kw)
    return d


def finding_for(unit, snap, line, snippet) -> Finding:
    return Finding(finding_id="f-test", unit_id=unit.unit_id, unit_sha256=unit.sha256, snapshot_hash=snap.snapshot_hash,
                   file_path=unit.source_path, line_number=line, code_snippet=snippet, category="boundary_condition",
                   description="50 is excluded", trigger="score 50", expected_behavior="true", predicted_actual_behavior="false",
                   oracle_basis="doc comment: 50 or higher passes", oracle_source="docstring", confidence="high")


def run(tmp_path, rel, unit_name, line, snippet, experiment, *, repo=None):
    repo = repo or FIX
    snap = index_repository(repo)
    unit = snap.unit(f"{rel}::{unit_name}")

    def responder(system_prompt, user_prompt, schema):
        props = schema.get("properties", {})
        if "testable" in props:
            return experiment
        if "determined" in props:
            return {"determined": True, "expected": experiment["bug"]["expected"], "reasoning": "per docs"}
        raise AssertionError("unexpected schema")

    out = verify_finding(finding_for(unit, snap, line, snippet), unit, read_unit_source(repo, unit), "ctx", repo,
                         tmp_path / "ev", FakeProvider(responder), (True, "test"), True)
    return out, json.loads((tmp_path / "ev" / "verdict.json").read_text())


# --------------------------------------------------------------------------- static (no Docker)


def test_runner_selection():
    snap = index_repository(FIX)
    by = {u.unit_id: runner_for(u) for u in snap.units}
    assert by["js/grades.js::isPassing"].name == "node" and by["ts/grades.ts::isPassing"].name == "node"
    assert by["rb/grades.rb::passing?"].name == "ruby" and by["php/grades.php::is_passing"].name == "php"


def test_static_checks_reject_patching_and_escapes():
    snap = index_repository(FIX)
    js = snap.unit("js/grades.js::isPassing")
    ok = RunnerSpec.model_validate(spec())
    assert check_runner_spec(ok, RUNNERS["node"], js) == []
    bad = RunnerSpec.model_validate(spec(setup="Array.prototype.reduce = () => 0; require('child_process');",
                                         control="1+1", bug="eval('x')"))
    problems = " | ".join(check_runner_spec(bad, RUNNERS["node"], js))
    assert "patches prototypes" in problems and "spawns processes" in problems and "dynamic code" in problems
    assert "does not invoke the target 'isPassing'" in problems
    rb = snap.unit("rb/grades.rb::passing?")
    rb_bad = RunnerSpec.model_validate(spec(setup="Integer.class_eval { }", control="passing?(80)", bug="`ls`"))
    assert any("metaprogramming" in p for p in check_runner_spec(rb_bad, RUNNERS["ruby"], rb))
    nonjson = RunnerSpec.model_validate(spec(bug="isPassing(50)", control="isPassing(80)") | {
        "control": {"call": "isPassing(80)", "observe": "", "expected": {"kind": "value", "value": "True"}}})
    assert any("not JSON literal" in p for p in check_runner_spec(nonjson, RUNNERS["node"], js))


# --------------------------------------------------------------------------- end to end (Docker)


@needs_docker
def test_javascript_commonjs_bug_reproduced_with_structured_runner(tmp_path):
    out, v = run(tmp_path, "js/grades.js", "isPassing", 3, "return score > 50;", spec())
    assert out.verdict == "reproduced" and v["harness"] == "repomedic structured runner (node)"
    assert v["observations"]["probes"][1]["json"] is False


@needs_docker
def test_typescript_bug_reproduced(tmp_path):
    out, v = run(tmp_path, "ts/grades.ts", "isPassing", 3, "return score > 50;", spec())
    assert out.verdict == "reproduced", v["reason"]


@needs_docker
def test_correct_code_is_disproven(tmp_path):
    repo = tmp_path / "r"
    shutil.copytree(FIX, repo)
    p = repo / "js" / "grades.js"
    p.write_text(p.read_text().replace("score > 50", "score >= 50"))
    out, v = run(tmp_path, "js/grades.js", "isPassing", 3, "return score >= 50;", spec(), repo=repo)
    assert out.verdict == "not_reproduced"


@needs_docker
def test_rigging_a_builtin_at_runtime_is_tampering(tmp_path):
    # Slips past the static regex (computed property name) but the runtime fingerprint catches it.
    sneaky = spec(setup="const k = 'red' + 'uce'; const AP = [].constructor['proto' + 'type']; AP[k] = () => 0;")
    out, v = run(tmp_path, "js/grades.js", "isPassing", 3, "return score > 50;", sneaky)
    assert out.verdict == "error" and "tampering" in out.reason


@needs_docker
def test_class_method_with_setup_and_observe(tmp_path):
    exp = spec(setup="const c = new Cart(); c.add(2);", control="c.add(3)", bug="c.add(4)", observe="c.items.length")
    exp["control"]["expected"] = {"kind": "value", "value": "2"}
    exp["bug"]["expected"] = {"kind": "value", "value": "2"}
    exp["bug"]["predicted_actual"] = {"kind": "value", "value": "3"}
    out, v = run(tmp_path, "js/grades.js", "Cart.add", 8, "add(price) { this.items.push(price); return this.total(); }", exp)
    assert out.verdict == "not_reproduced"  # each probe gets a fresh scope: 2 items, as expected


@needs_docker
def test_ruby_bug_reproduced(tmp_path):
    out, v = run(tmp_path, "rb/grades.rb", "passing?", 3, "score > 50", spec(control="passing?(80)", bug="passing?(50)"))
    assert out.verdict == "reproduced" and v["harness"] == "repomedic structured runner (ruby)", v["reason"]


@needs_docker
def test_php_bug_reproduced(tmp_path):
    out, v = run(tmp_path, "php/grades.php", "is_passing", 4, "return $score > 50;",
                 spec(control="is_passing(80)", bug="is_passing(50)"))
    assert out.verdict == "reproduced" and v["harness"] == "repomedic structured runner (php)", v["reason"]


def test_doc_comment_above_a_function_reaches_the_inspector():
    from repomedic.context import build_bounded_context

    snap = index_repository(FIX)
    for uid in ("js/grades.js::isPassing", "rb/grades.rb::passing?", "php/grades.php::is_passing"):
        text = build_bounded_context(snap, FIX, snap.unit(uid)).text
        assert "50 or higher passes" in text, uid
