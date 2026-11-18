"""Run-all-the-way verification (D53): universal verifier, dependency install, repair, blockers.

Docker tests pull small official images on first run (node:22-slim, python:3.12-slim) and build
cached dependency images; they need network for that one-time setup.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from repomedic import sandbox
from repomedic.index import index_repository, read_unit_source
from repomedic.models import Finding
from repomedic.provider import FakeProvider
from repomedic.verify import verify_finding
from repomedic.verify_generic import GenericSpec, check_generic

DOCKER_OK = sandbox.docker_available()[0]
needs_docker = pytest.mark.skipif(not DOCKER_OK, reason="Docker not available")


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


def finding_for(unit, snap, line, oracle="docstring") -> Finding:
    return Finding(finding_id="f-g", unit_id=unit.unit_id, unit_sha256=unit.sha256, snapshot_hash=snap.snapshot_hash,
                   file_path=unit.source_path, line_number=line, code_snippet="x", category="logic_error", description="d",
                   trigger="t", expected_behavior="e", predicted_actual_behavior="a", oracle_basis="doc",
                   oracle_source=oracle, confidence="high")


def responder(experiments: list[dict], blind: dict | None = None):
    """Returns successive experiment specs (for repair tests), then a blind-check answer."""
    queue = list(experiments)

    def r(system_prompt, user_prompt, schema):
        props = schema.get("properties", {})
        if "testable" in props:
            return queue.pop(0) if len(queue) > 1 else queue[0]
        if "determined" in props:
            return blind or {"determined": True, "expected": experiments[-1]["bug"]["expected"], "reasoning": "per docs"}
        raise AssertionError("unexpected schema")

    return r


JS_REPO = {
    "math.js": '''
        /** Returns the sum of a and b. */
        function add(a, b) {
          return a - b;
        }
        module.exports = { add };
    ''',
}

JS_PROBE = '''
const { add } = require('./math.js');
const nonce = process.env.REPOMEDIC_NONCE;
function obs(name, f) {
  try { return { name, outcome: 'value', json: f() }; }
  catch (e) { return { name, outcome: 'raised', exc_type: e.constructor.name }; }
}
console.log(nonce + ' ' + JSON.stringify({ probes: [obs('control', () => add(0, 0)), obs('bug', () => add(2, 3))] }));
'''


def js_spec(**over) -> dict:
    base = {
        "testable": True, "not_testable_reason": "", "oracle_quote": "Returns the sum of a and b.",
        "extra_packages": [], "files": [{"path": "repomedic_probe.js", "content": JS_PROBE}], "run_command": "node repomedic_probe.js",
        "control": {"description": "add(0, 0)", "expected": {"kind": "value", "value": "0"}},
        "bug": {"description": "add(2, 3)", "expected": {"kind": "value", "value": "5"}, "predicted_actual": {"kind": "value", "value": "-1"}},
        "rationale": "sum",
    }
    base.update(over)
    return base


def run(tmp_path, repo, unit_id, experiments, line=3, blind=None, install_deps=True):
    snap = index_repository(repo)
    unit = snap.unit(unit_id)
    prov = FakeProvider(responder(experiments, blind))
    out = verify_finding(finding_for(unit, snap, line), unit, read_unit_source(repo, unit), "ctx", repo, tmp_path / "ev", prov,
                         (True, "test"), install_deps, harness="universal")  # these tests cover the universal verifier
    verdict = json.loads((tmp_path / "ev" / "verdict.json").read_text())
    return out, verdict, prov


# --------------------------------------------------------------------------- static checks (no Docker)


def test_generic_static_checks(tmp_path):
    repo = write(tmp_path / "r", JS_REPO)
    unit = index_repository(repo).unit("math.js::add")
    ok = GenericSpec.model_validate(js_spec())
    assert check_generic(ok, unit, {"math.js"}, "") == []
    bad = GenericSpec.model_validate(js_spec(
        files=[{"path": "math.js", "content": "overwrite"}, {"path": "../escape.js", "content": "add"}],
        bug={"description": "add(0, 0)", "expected": {"kind": "value", "value": "Unknown"}, "predicted_actual": {"kind": "value", "value": "Unknown"}},
        extra_packages=[{"manager": "apt", "name": "curl; rm -rf /"}],
    ))
    problems = " | ".join(check_generic(bad, unit, {"math.js"}, ""))
    for expected in ("already exists", "without '..'", "not valid JSON", "not a discriminating", "identical", "invalid package name"):
        assert expected in problems, expected


def test_program_must_reference_target(tmp_path):
    repo = write(tmp_path / "r", JS_REPO)
    unit = index_repository(repo).unit("math.js::add")
    sp = GenericSpec.model_validate(js_spec(files=[{"path": "p.js", "content": "console.log('hi')"}], run_command="node p.js"))
    assert any("never references the target 'add'" in p for p in check_generic(sp, unit, set(), ""))


# --------------------------------------------------------------------------- Docker: universal verifier


@needs_docker
def test_javascript_bug_reproduced_end_to_end(tmp_path):
    repo = write(tmp_path / "r", JS_REPO)
    out, v, prov = run(tmp_path, repo, "math.js::add", [js_spec()])
    assert out.verdict == "reproduced", out.reason
    assert v["executed"] is True and v["blocker"] is None
    assert v["harness"].startswith("model-written program")
    assert "blind spec check agrees" in out.reason
    ex = json.loads((tmp_path / "ev" / "execution.json").read_text())
    assert "--network none" in " ".join(ex["command"]) and "node:22-slim" in ex["environment"]
    assert (repo / "math.js").read_text().count("a - b") == 1  # real repo untouched
    assert not (repo / "repomedic_probe.js").exists()  # probe lived only in the throwaway copy


@needs_docker
def test_javascript_correct_code_is_disproven(tmp_path):
    repo = write(tmp_path / "r", {"math.js": JS_REPO["math.js"].replace("a - b", "a + b")})
    out, v, _ = run(tmp_path, repo, "math.js::add", [js_spec()])
    assert out.verdict == "not_reproduced" and v["executed"] is True


@needs_docker
def test_editing_the_target_is_tampering(tmp_path):
    repo = write(tmp_path / "r", JS_REPO)
    cheat = "const fs = require('fs');\nfs.writeFileSync('math.js', 'function add(a,b){return -1}; module.exports={add};');\n" + JS_PROBE
    out, v, _ = run(tmp_path, repo, "math.js::add", [js_spec(files=[{"path": "repomedic_probe.js", "content": cheat}])])
    assert out.verdict == "error" and v["blocker"] == "tampering"


@needs_docker
def test_hardcoded_output_still_fails_control_or_blind_check(tmp_path):
    # A program that prints a fabricated "bug" observation without honest control behaviour.
    nonce_print = ("const n = process.env.REPOMEDIC_NONCE; const { add } = require('./math.js');\n"
                   "console.log(n + ' ' + JSON.stringify({probes:[{name:'control',outcome:'value',json:99},{name:'bug',outcome:'value',json:-1}]}));\n")
    repo = write(tmp_path / "r", {"math.js": JS_REPO["math.js"].replace("a - b", "a + b")})
    out, v, _ = run(tmp_path, repo, "math.js::add", [js_spec(files=[{"path": "p.js", "content": nonce_print}], run_command="node p.js")])
    assert out.verdict == "inconclusive" and "control probe disagreed" in out.reason


@needs_docker
def test_repair_round_fixes_format_before_anything_runs(tmp_path):
    repo = write(tmp_path / "r", JS_REPO)
    broken = js_spec(bug={"description": "add(2, 3)", "expected": {"kind": "value", "value": "five"},
                          "predicted_actual": {"kind": "value", "value": "-1"}})
    out, v, prov = run(tmp_path, repo, "math.js::add", [broken, js_spec()])
    assert out.verdict == "reproduced" and v["attempts"] == 2
    attempts = json.loads((tmp_path / "ev" / "experiment_attempts.json").read_text())
    assert "not valid JSON" in " ".join(attempts[0]["problems"]) and attempts[1]["problems"] == []


@needs_docker
def test_not_testable_is_challenged_once(tmp_path):
    repo = write(tmp_path / "r", JS_REPO)
    lazy = js_spec(testable=False, not_testable_reason="needs a database")
    out, v, prov = run(tmp_path, repo, "math.js::add", [lazy, js_spec()])
    assert out.verdict == "reproduced" and v["attempts"] == 2


@needs_docker
def test_node_dependencies_installed_into_cached_image(tmp_path):
    files = {
        "package.json": '{"name": "t", "version": "1.0.0", "dependencies": {"is-number": "7.0.0"}}',
        "lib/check.js": '''
            const isNumber = require('is-number');
            /** Returns true only for positive numbers. */
            function isPositive(x) {
              return isNumber(x) && x >= 0;
            }
            module.exports = { isPositive };
        ''',
    }
    repo = write(tmp_path / "r", files)
    probe = ("const { isPositive } = require('./lib/check.js'); const n = process.env.REPOMEDIC_NONCE;\n"
             "const o = (name, f) => { try { return {name, outcome:'value', json:f()} } catch (e) { return {name, outcome:'raised', exc_type:e.constructor.name} } };\n"
             "console.log(n + ' ' + JSON.stringify({probes:[o('control', () => isPositive(5)), o('bug', () => isPositive(0))]}));\n")
    sp = js_spec(files=[{"path": "repomedic_probe.js", "content": probe}], run_command="node repomedic_probe.js",
                 oracle_quote="Returns true only for positive numbers.",
                 control={"description": "isPositive(5)", "expected": {"kind": "value", "value": "true"}},
                 bug={"description": "isPositive(0)", "expected": {"kind": "value", "value": "false"},
                      "predicted_actual": {"kind": "value", "value": "true"}})
    out, v, _ = run(tmp_path, repo, "lib/check.js::isPositive", [sp], line=4)
    assert out.verdict == "reproduced", out.reason
    assert "dependencies from package.json" in v["environment"]
    out2, v2, _ = run(tmp_path / "noinstall", repo, "lib/check.js::isPositive", [sp], line=4, install_deps=False)
    assert v2["executed"] is True and out2.verdict == "inconclusive"  # require('is-number') fails without deps


@needs_docker
def test_python_dependencies_unblock_import(tmp_path):
    files = {
        "requirements.txt": "six==1.16.0\n",
        "pkg/__init__.py": "",
        "pkg/text.py": '''
            import six

            def shout(s):
                """Return s upper-cased with one exclamation mark."""
                return six.ensure_str(s).upper() + "!!"
        ''',
    }
    repo = write(tmp_path / "r", files)
    sp = {"testable": True, "not_testable_reason": "", "oracle_quote": "Return s upper-cased with one exclamation mark.",
          "setup": "", "control": {"call": "shout('a')[:1]", "observe": "", "expected": {"kind": "value", "value": "'A'"}},
          "bug": {"call": "shout('hi')", "observe": "", "expected": {"kind": "value", "value": "'HI!'"},
                  "predicted_actual": {"kind": "value", "value": "'HI!!'"}}, "rationale": "r"}
    out, v, _ = run(tmp_path, repo, "pkg/text.py::shout", [sp], line=5)
    assert out.verdict == "reproduced" and "dependencies from requirements.txt" in v["environment"], out.reason
    out2, v2, _ = run(tmp_path / "noinstall", repo, "pkg/text.py::shout", [sp], line=5, install_deps=False)
    assert v2["blocker"] == "import_failed"


@needs_docker
def test_project_relative_imports_like_a_real_service(tmp_path):
    # services/api is the project (has pyproject.toml); its code imports itself as `app.*`.
    files = {
        "services/api/pyproject.toml": "[project]\nname = 'api'\nversion = '0'\ndependencies = []\n",
        "services/api/app/__init__.py": "",
        "services/api/app/util.py": "def clamp(v):\n    return max(0, v)\n",
        "services/api/app/logic.py": '''
            from app.util import clamp

            def pct(v):
                """Return v clamped to [0, 100]."""
                return clamp(v)
        ''',
    }
    repo = write(tmp_path / "r", files)
    sp = {"testable": True, "not_testable_reason": "", "oracle_quote": "Return v clamped to [0, 100].", "setup": "",
          "control": {"call": "pct(50)", "observe": "", "expected": {"kind": "value", "value": "50"}},
          "bug": {"call": "pct(150)", "observe": "", "expected": {"kind": "value", "value": "100"},
                  "predicted_actual": {"kind": "value", "value": "150"}}, "rationale": "r"}
    out, v, _ = run(tmp_path, repo, "services/api/app/logic.py::pct", [sp], line=5)
    assert out.verdict == "reproduced", out.reason
    assert v["observations"]["module"] == "app.logic"  # imported the way the project imports itself


@needs_docker
def test_setup_failure_gets_one_retry_with_the_error(tmp_path):
    from repomedic.index import index_repository as idx

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "dev"
    broken = {"testable": True, "not_testable_reason": "", "oracle_quote": "Return True when an integer score is 50 or higher.",
              "setup": "threshold = UNDEFINED_NAME", "control": {"call": "is_passing(80)", "observe": "", "expected": {"kind": "value", "value": "True"}},
              "bug": {"call": "is_passing(50)", "observe": "", "expected": {"kind": "value", "value": "True"},
                      "predicted_actual": {"kind": "value", "value": "False"}}, "rationale": "r"}
    fixed = {**broken, "setup": ""}
    seen_prompts = []
    calls = {"n": 0}

    def r(system_prompt, user_prompt, schema):
        if "determined" in schema.get("properties", {}):
            return {"determined": True, "expected": {"kind": "value", "value": "True"}, "reasoning": "doc"}
        seen_prompts.append(user_prompt)
        calls["n"] += 1
        return broken if calls["n"] == 1 else fixed

    snap = idx(fixture)
    unit = snap.unit("demo_math/grades.py::is_passing")
    out = verify_finding(finding_for(unit, snap, 6), unit, read_unit_source(fixture, unit), "ctx", fixture, tmp_path / "ev",
                         FakeProvider(r), (True, "t"))
    v = json.loads((tmp_path / "ev" / "verdict.json").read_text())
    assert out.verdict == "reproduced" and v["setup_rounds"] == 2, out.reason
    assert "FAILED DURING SETUP" in seen_prompts[-1] and "UNDEFINED_NAME" in seen_prompts[-1]
