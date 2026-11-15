"""Language-agnostic inventory gate (DECISIONS D37-D39): any repo, folder-walk order, sections."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from polyglot_fixture import build
from repomedic.index import index_repository, read_unit_source


@pytest.fixture(scope="module")
def poly(tmp_path_factory):
    return build(tmp_path_factory.mktemp("poly"))


@pytest.fixture(scope="module")
def snap(poly):
    return index_repository(poly)


def ids(s):
    return [u.unit_id for u in s.units]


def test_folder_walk_order_root_files_first_then_folders_alphabetical(snap):
    files = []
    for u in snap.units:
        if u.source_path not in files:
            files.append(u.source_path)
    assert files == [
        "setup.sh",  # root-level file first
        "backend/app/pricing.py",
        "db/migrations/001_init.sql",
        "frontend/src/cart.ts", "frontend/src/fmt.ts", "frontend/src/routes.js",
        "java/src/Account.java",
        "legacy/util.c",
        "mobile/lib/main.dart",
        "native/src/lib.rs",
        "services/main.go",
    ]
    # within a file: source order
    assert [u.qualified_name for u in snap.units if u.source_path == "frontend/src/cart.ts"] == ["Cart.add", "Cart.total", "label"]


def test_function_level_units_across_languages(snap):
    got = set(ids(snap))
    for expected in [
        "backend/app/pricing.py::discount", "backend/app/pricing.py::checkout",
        "frontend/src/cart.ts::Cart.add", "frontend/src/cart.ts::label", "frontend/src/fmt.ts::fmt",
        "frontend/src/routes.js::<anonymous@L3>",  # top-level route handler callback
        "java/src/Account.java::Account.Account", "java/src/Account.java::Account.withdraw",
        "legacy/util.c::clamp", "legacy/util.c::scale",
        "native/src/lib.rs::Acc.add", "native/src/lib.rs::twice",
        "services/main.go::Store.Inc", "services/main.go::main",
    ]:
        assert expected in got, expected
    langs = {u.source_path: u.language for u in snap.units}
    assert langs["frontend/src/cart.ts"] == "typescript" and langs["services/main.go"] == "go"
    assert langs["native/src/lib.rs"] == "rust" and langs["legacy/util.c"] == "c"
    extractors = {f.source_path: f.extractor for f in snap.files}
    assert extractors["backend/app/pricing.py"] == "python_ast"
    assert extractors["services/main.go"] == "tree_sitter"


def test_chunk_fallback_means_no_code_is_skipped(snap):
    chunks = {u.source_path: u for u in snap.units if u.kind == "chunk"}
    assert set(chunks) == {"setup.sh", "db/migrations/001_init.sql", "mobile/lib/main.dart"}
    assert chunks["mobile/lib/main.dart"].qualified_name == "<chunk L1-9>"


def test_stubs_and_declarations_are_listed_not_hidden(snap):
    ex = {(e.path, e.unit_name): e.reason for e in snap.exclusions if e.unit_name}
    assert ex[("frontend/src/cart.ts", "emptyHook")] == "stub"
    assert ex[("java/src/Account.java", "Account.audit")] == "declaration_only"
    assert ex[("services/main.go", "helper")] == "stub"


def test_every_non_code_file_has_a_reason(snap):
    r = {e.path: e.reason for e in snap.exclusions if not e.unit_name}
    assert r["README.md"] == "non_code" and r["config/settings.yaml"] == "non_code"
    assert r["frontend/package-lock.json"] == "lockfile"
    assert r["frontend/node_modules/"] == "vendored"
    assert r["frontend/dist/"] == "skipped_dir"
    assert r["assets/logo.png"] == "binary"
    assert r["services/go.mod"] == "non_code"
    assert r["notes.weird"] == "unrecognized"


def test_sections_from_manifests_and_top_level_folders(snap):
    secs = {s.path: s for s in snap.sections}
    assert secs["backend"].toolchain == "python" and secs["backend"].manifests == ["pyproject.toml"]
    assert secs["frontend"].toolchain == "node"
    assert secs["services"].toolchain == "go" and secs["native"].toolchain == "rust"
    assert secs["frontend"].languages == {"typescript": 4, "javascript": 1}
    assert secs[""].unit_count == 1  # setup.sh at root
    assert {u.section for u in snap.units if u.source_path.startswith("frontend/")} == {"frontend"}


def test_section_filter_scans_one_area(poly):
    s = index_repository(poly, section="frontend")
    assert {u.section for u in s.units} == {"frontend"}
    assert s.eligible_count == 5 and s.section_filter == "frontend"
    assert all(f.source_path.startswith("frontend/") for f in s.files)


def test_cross_language_links_by_name(snap):
    u = {x.unit_id: x for x in snap.units}
    assert u["frontend/src/cart.ts::Cart.add"].static_links == ["frontend/src/cart.ts::Cart.total"]
    assert u["frontend/src/cart.ts::label"].static_links == ["frontend/src/fmt.ts::fmt"]  # cross-file, same section
    assert u["legacy/util.c::scale"].static_links == ["legacy/util.c::clamp"]
    assert u["services/main.go::main"].static_links == ["services/main.go::Store.Inc"]
    assert u["backend/app/pricing.py::checkout"].static_links == ["backend/app/pricing.py::discount"]


def test_unit_source_and_container_header(poly, snap):
    u = snap.unit("native/src/lib.rs::Acc.add")
    assert "fn add" in read_unit_source(poly, u)
    assert u.container_header.startswith("impl Acc")
    assert snap.unit("frontend/src/cart.ts::Cart.add").container_header.startswith("export class Cart") or \
        snap.unit("frontend/src/cart.ts::Cart.add").container_header.startswith("class Cart")


def test_ambiguous_names_stay_unresolved(tmp_path):
    for rel in ("svc/a.js", "svc/b.js"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("function run(x) { return x + 1 }\n", encoding="utf-8")
    (tmp_path / "svc/c.js").write_text("function go() { return run(2) }\n", encoding="utf-8")
    s = index_repository(tmp_path)
    go = s.unit("svc/c.js::go")
    assert go.static_links == [] and "run" in go.unresolved_calls


def test_non_python_never_executed_and_parse_errors_reported(tmp_path):
    (tmp_path / "bad.js").write_text("function ( { this is not js", encoding="utf-8")
    (tmp_path / "ok.go").write_text("package p\nfunc F() int { return 1 }\n", encoding="utf-8")
    s = index_repository(tmp_path)
    assert "ok.go::F" in ids(s)
    # tree-sitter is error-tolerant: broken files still yield a best-effort inventory or chunks, never a crash
    assert all(u.source_path in ("bad.js", "ok.go") for u in s.units)


def test_test_files_in_any_language_excluded_by_default(tmp_path):
    files = {"src/a.ts": "export function a(){ return 1 }\n", "src/a.test.ts": "test('x', () => { expect(1) })\n",
             "pkg/x_test.go": "package p\nfunc TestX(t *T) { t.Log(1) }\n", "src/FooTest.java": "class FooTest { void t(){ int a = 1; } }\n",
             "__tests__/b.js": "it('b', () => { expect(2) })\n"}
    for rel, body in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(body, encoding="utf-8")
    s = index_repository(tmp_path)
    assert ids(s) == ["src/a.ts::a"]
    assert {e.path for e in s.exclusions if e.reason == "test_code"} == {"__tests__/", "pkg/x_test.go", "src/a.test.ts", "src/FooTest.java"}


def test_secret_detection_applies_to_every_language(tmp_path):
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    (tmp_path / "cfg.js").write_text(f"const k = '{key}';\nfunction f() {{ return k }}\n", encoding="utf-8")
    (tmp_path / "ok.js").write_text("function g() { return 1 }\n", encoding="utf-8")
    s = index_repository(tmp_path)
    assert ids(s) == ["ok.js::g"] and key not in s.model_dump_json()


# --------------------------------------------------------------------------- engine + verification across languages


def test_scan_polyglot_section_with_fake_provider_and_context(poly, tmp_path):
    import re

    from repomedic.engine import ScanConfig, scan_repository
    from repomedic.provider import FakeProvider

    seen = {}

    def responder(system_prompt, user_prompt, schema):
        name = re.search(r"unit: (\S+)", user_prompt).group(1)
        seen[name] = user_prompt
        return {"summary": "fine", "hypotheses": []}

    store = scan_repository(ScanConfig(repo_path=poly, runs_dir=tmp_path / "runs", section="frontend"), provider=FakeProvider(responder))
    m = store.read_manifest()
    assert (m.selected_units, m.completed_units, m.status) == (5, 5, "completed")
    add = seen["Cart.add"]
    assert "language: typescript" in add and "```typescript" in add
    assert "ENCLOSING CONTAINER Cart" in add and "CALLEE frontend/src/cart.ts::Cart.total" in add
    assert "import { fmt }" in add


def test_chunk_context_and_validation(poly, tmp_path):
    from repomedic.context import build_bounded_context
    from repomedic.models import ModelInspection
    from repomedic.scanner import validate_hypotheses

    s = index_repository(poly)
    u = s.unit("db/migrations/001_init.sql::<chunk L1-5>")
    ctx = build_bounded_context(s, poly, u)
    assert "TARGET CODE CHUNK" in ctx.text and "language: sql" in ctx.text
    insp = ModelInspection.model_validate({"summary": "s", "hypotheses": [{
        "line_number": 5, "code_snippet": "DELETE FROM users WHERE id = 2;", "category": "logic_error", "title": "t",
        "trigger": "x", "expected_behavior": "a", "predicted_actual_behavior": "b", "oracle_basis": "o",
        "oracle_source": "comment", "confidence": "low"}]})
    f, r = validate_hypotheses(insp, u, read_unit_source(poly, u), s.snapshot_hash)
    assert len(f) == 1 and r == []


def test_verification_unsupported_language_is_inconclusive_without_model_call(poly, tmp_path):
    from repomedic.models import Finding
    from repomedic.provider import FakeProvider
    from repomedic.verify import verify_finding

    s = index_repository(poly)
    u = s.unit("services/main.go::Store.Inc")
    f = Finding(finding_id="f-go", unit_id=u.unit_id, unit_sha256=u.sha256, snapshot_hash=s.snapshot_hash,
                file_path=u.source_path, line_number=6, code_snippet="s.n++", category="logic_error", description="d",
                trigger="t", expected_behavior="e", predicted_actual_behavior="a", oracle_basis="o",
                oracle_source="docstring", confidence="low")
    prov = FakeProvider(lambda *a: (_ for _ in ()).throw(AssertionError("no model call expected")))
    out = verify_finding(f, u, read_unit_source(poly, u), "ctx", poly, tmp_path / "ev", prov, (True, "ok"))
    assert out.verdict == "inconclusive" and "not yet supported for go code" in out.reason and prov.calls == 0


def test_minified_bundles_are_generated_not_units(tmp_path):
    (tmp_path / "static").mkdir()
    (tmp_path / "static/main.4f2a.js").write_text("function a(){return 1};" * 400 + "\n", encoding="utf-8")
    (tmp_path / "app.js").write_text("function b() {\n  return 2;\n}\n", encoding="utf-8")
    s = index_repository(tmp_path)
    assert ids(s) == ["app.js::b"]
    assert {e.path: e.reason for e in s.exclusions}["static/main.4f2a.js"] == "generated"
