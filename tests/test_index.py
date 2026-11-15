"""Milestone 1 gate: deterministic, honest, import-free function inventory."""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

import pytest

from repomedic.index import IndexError_, index_repository, read_unit_source

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev"


def write(root: Path, rel: str, body: str | bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(body, bytes):
        p.write_bytes(body)
    else:
        p.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return p


def ids(snap) -> list[str]:
    return [u.unit_id for u in snap.units]


def reasons(snap) -> dict[str, str]:
    return {(e.path + ("::" + e.unit_name if e.unit_name else "")): e.reason for e in snap.exclusions}


# --------------------------------------------------------------------------- dev fixture


def test_dev_fixture_exact_inventory():
    snap = index_repository(FIXTURE)
    assert ids(snap) == [
        "demo_math/grades.py::is_passing",
        "demo_math/grades.py::report_grade",
        "demo_math/grades.py::is_valid_score",
    ]
    assert snap.eligible_count == snap.selected_count == 3
    assert [f.source_path for f in snap.files] == ["demo_math/__init__.py", "demo_math/grades.py"]
    u = snap.unit("demo_math/grades.py::is_passing")
    assert (u.start_line, u.end_line, u.kind) == (4, 6, "function")
    assert snap.unit("demo_math/grades.py::report_grade").static_links == ["demo_math/grades.py::is_passing"]
    assert snap.exclusions == []


# --------------------------------------------------------------------------- unit shapes


def test_methods_async_decorators_nesting_and_stubs(tmp_path):
    write(tmp_path, "pkg/shapes.py", '''
        import functools

        def deco(f):
            @functools.wraps(f)
            def inner(*a):          # nested: part of deco, not its own unit
                return f(*a)
            return inner

        @deco
        @deco
        def decorated(x):
            return x + 1

        async def fetch(n):
            return n

        square = lambda v: v * v   # lambdas are not units

        class Account:
            def __init__(self, balance):
                self._balance = balance

            @property
            def balance(self):
                return self._balance

            @balance.setter
            def balance(self, value):
                self._balance = value

            async def refresh(self):
                return self._balance

            class Meta:
                def describe(self):
                    return "meta"

            def abstract_hook(self):
                raise NotImplementedError

        if True:
            def conditional():
                return 1

        def only_pass():
            pass

        def only_ellipsis(): ...

        def only_doc():
            """Nothing here."""
    ''')
    snap = index_repository(tmp_path)
    assert ids(snap) == [
        "pkg/shapes.py::deco",
        "pkg/shapes.py::decorated",
        "pkg/shapes.py::fetch",
        "pkg/shapes.py::Account.__init__",
        "pkg/shapes.py::Account.balance",
        "pkg/shapes.py::Account.balance@L28",
        "pkg/shapes.py::Account.refresh",
        "pkg/shapes.py::Account.Meta.describe",
        "pkg/shapes.py::conditional",
    ]
    d = snap.unit("pkg/shapes.py::decorated")
    assert d.start_line == 9 and d.def_line == 11  # decorators included in the unit's range
    assert snap.unit("pkg/shapes.py::fetch").kind == "async_function"
    assert snap.unit("pkg/shapes.py::Account.refresh").kind == "async_method"
    assert snap.unit("pkg/shapes.py::Account.Meta.describe").class_name == "Account.Meta"
    stubs = {e.unit_name for e in snap.exclusions if e.reason == "stub"}
    assert stubs == {"Account.abstract_hook", "only_pass", "only_ellipsis", "only_doc"}


def test_unit_ids_unique_and_ranges_valid(tmp_path):
    write(tmp_path, "a.py", "def f():\n    return 1\n\ndef f():\n    return 2\n")
    snap = index_repository(tmp_path)
    assert ids(snap) == ["a.py::f", "a.py::f@L4"]
    assert len(set(ids(snap))) == len(ids(snap))
    for u in snap.units:
        assert 1 <= u.start_line <= u.def_line <= u.end_line


# --------------------------------------------------------------------------- safety


def test_indexing_never_imports_or_executes_target(tmp_path):
    sentinel = tmp_path.parent / f"{tmp_path.name}_SENTINEL"
    write(tmp_path, "evil.py", f'''
        import pathlib
        pathlib.Path(r"{sentinel}").write_text("executed!")
        raise SystemExit("top-level code ran")

        def payload():
            return 42
    ''')
    snap = index_repository(tmp_path)
    assert not sentinel.exists(), "target module top-level code was executed"
    assert ids(snap) == ["evil.py::payload"]


def test_syntax_error_and_decode_error_are_reported_not_inspected(tmp_path):
    write(tmp_path, "good.py", "def ok():\n    return 1\n")
    write(tmp_path, "broken.py", "def bad(:\n    return\n")
    write(tmp_path, "latin.py", "def x():\n    return '\xe9'\n".encode("latin-1"))
    write(tmp_path, "bom.py", b"\xef\xbb\xbfdef with_bom():\n    return 1\n")
    snap = index_repository(tmp_path)
    assert ids(snap) == ["bom.py::with_bom", "good.py::ok"]
    r = reasons(snap)
    assert r["broken.py"] == "syntax_error"
    assert r["latin.py"] == "decode_error"
    assert "line 1" in next(e.detail for e in snap.exclusions if e.path == "broken.py")


def test_test_code_excluded_by_default_and_includable(tmp_path):
    write(tmp_path, "lib.py", "def f():\n    return 1\n")
    write(tmp_path, "test_lib.py", "def test_f():\n    assert True\n")
    write(tmp_path, "lib_test.py", "def test_g():\n    assert True\n")
    write(tmp_path, "conftest.py", "def fixture_x():\n    return 1\n")
    write(tmp_path, "tests/helpers.py", "def helper():\n    return 1\n")
    snap = index_repository(tmp_path)
    assert ids(snap) == ["lib.py::f"]
    assert set(reasons(snap)) == {"test_lib.py", "lib_test.py", "conftest.py", "tests/"}
    assert set(reasons(snap).values()) == {"test_code"}
    assert index_repository(tmp_path, include_tests=True).eligible_count == 5


def test_tooling_dirs_skipped(tmp_path):
    write(tmp_path, "app.py", "def f():\n    return 1\n")
    for d in (".venv", "venv", "__pycache__", "node_modules", ".git", "build", "pkg.egg-info"):
        write(tmp_path, f"{d}/junk.py", "def junk():\n    return 1\n")
    snap = index_repository(tmp_path)
    assert ids(snap) == ["app.py::f"]
    assert {e.path: e.reason for e in snap.exclusions}["node_modules/"] == "vendored"
    assert all(e.reason == "skipped_dir" for e in snap.exclusions if e.path != "node_modules/")


def test_secret_files_never_read_into_snapshot(tmp_path):
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    write(tmp_path, "app.py", "def f():\n    return 1\n")
    write(tmp_path, "secrets.py", "def get():\n    return 'x'\n")
    write(tmp_path, "aws_credentials.py", "def get():\n    return 'x'\n")
    write(tmp_path, "config.py", f"KEY = '{key}'\n\ndef load():\n    return KEY\n")
    write(tmp_path, "keys.py", "PEM = '''-----BEGIN RSA PRIVATE KEY-----\nabc'''\n\ndef k():\n    return PEM\n")
    snap = index_repository(tmp_path)
    assert ids(snap) == ["app.py::f"]
    r = reasons(snap)
    assert {r[p] for p in ("secrets.py", "aws_credentials.py", "config.py", "keys.py")} == {"possible_secret"}
    assert key not in snap.model_dump_json(), "secret value leaked into snapshot artifact"


def test_symlinks_not_followed(tmp_path):
    outside = tmp_path / "outside"
    write(outside, "stolen.py", "def stolen():\n    return 1\n")
    repo = tmp_path / "repo"
    write(repo, "app.py", "def f():\n    return 1\n")
    try:
        os.symlink(outside / "stolen.py", repo / "link.py")
        os.symlink(outside, repo / "linkdir", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this machine")
    snap = index_repository(repo)
    assert ids(snap) == ["app.py::f"]
    assert reasons(snap) == {"link.py": "symlink", "linkdir/": "symlink"}


def test_root_validation(tmp_path):
    with pytest.raises(IndexError_):
        index_repository(tmp_path / "missing")
    f = write(tmp_path, "a.py", "x = 1\n")
    with pytest.raises(IndexError_):
        index_repository(f)
    with pytest.raises(IndexError_):
        index_repository(Path(tmp_path.anchor))
    with pytest.raises(IndexError_):
        index_repository(tmp_path, scope_cap=0)


# --------------------------------------------------------------------------- scope + determinism


def test_scope_cap_selects_prefix_and_keeps_honest_denominator(tmp_path):
    write(tmp_path, "a.py", "def a1():\n    return 1\n\ndef a2():\n    return 2\n")
    write(tmp_path, "b.py", "def b1():\n    return 1\n")
    snap = index_repository(tmp_path, scope_cap=2)
    assert snap.eligible_count == 3
    assert snap.selected_unit_ids == ["a.py::a1", "a.py::a2"]
    assert index_repository(tmp_path, scope_cap=99).selected_count == 3


def test_deterministic_and_change_sensitive(tmp_path):
    write(tmp_path, "a.py", "def f():\n    return 1\n\ndef g():\n    return 2\n")
    s1, s2 = index_repository(tmp_path), index_repository(tmp_path)
    assert ids(s1) == ids(s2) and s1.snapshot_hash == s2.snapshot_hash
    assert [u.sha256 for u in s1.units] == [u.sha256 for u in s2.units]
    write(tmp_path, "a.py", "def f():\n    return 1\n\ndef g():\n    return 3\n")
    s3 = index_repository(tmp_path)
    assert s3.snapshot_hash != s1.snapshot_hash
    assert s3.unit("a.py::f").sha256 == s1.unit("a.py::f").sha256  # untouched unit keeps its hash
    assert s3.unit("a.py::g").sha256 != s1.unit("a.py::g").sha256


def test_read_unit_source_matches_range():
    snap = index_repository(FIXTURE)
    src = read_unit_source(FIXTURE, snap.unit("demo_math/grades.py::is_passing"))
    assert src.startswith("def is_passing(score: int) -> bool:")
    assert src.rstrip().endswith("return score > 50")


# --------------------------------------------------------------------------- one-hop links


def test_static_links_across_modules(tmp_path):
    write(tmp_path, "src/shop/__init__.py", "")
    write(tmp_path, "src/shop/stock.py", '''
        def available(sku):
            return 5

        class Inventory:
            def __init__(self):
                self.items = {}

            def reserve(self, sku, n):
                return self._check(sku, n)

            def _check(self, sku, n):
                return available(sku) >= n
    ''')
    write(tmp_path, "src/shop/orders.py", '''
        import json
        import shop.stock as st
        from .stock import available, Inventory
        from shop import stock

        def submit(sku, n):
            inv = Inventory()
            if available(sku) < n:
                return json.dumps({"ok": False})
            st.available(sku)
            stock.Inventory().reserve(sku, n)
            print("done")
            mystery(sku)
            return inv.reserve(sku, n)

        def late_import():
            from shop.stock import available as av
            return av("x")
    ''')
    snap = index_repository(tmp_path)
    submit = snap.unit("src/shop/orders.py::submit")
    assert set(submit.static_links) == {
        "src/shop/stock.py::Inventory.__init__",
        "src/shop/stock.py::available",
    }
    assert "json.dumps" in submit.unresolved_calls and "mystery" in submit.unresolved_calls
    assert "print" not in submit.unresolved_calls  # builtins are not noise
    assert "inv.reserve" in submit.unresolved_calls  # instance-type inference is out of scope (documented)
    assert snap.unit("src/shop/stock.py::Inventory.reserve").static_links == ["src/shop/stock.py::Inventory._check"]
    assert snap.unit("src/shop/stock.py::Inventory._check").static_links == ["src/shop/stock.py::available"]
    assert snap.unit("src/shop/orders.py::late_import").static_links == ["src/shop/stock.py::available"]


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junctions")
def test_windows_junction_not_followed(tmp_path):
    import subprocess

    outside = tmp_path / "outside"
    write(outside, "stolen.py", "def stolen():\n    return 1\n")
    repo = tmp_path / "repo"
    write(repo, "app.py", "def f():\n    return 1\n")
    proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(repo / "jdir"), str(outside)], capture_output=True)
    assert proc.returncode == 0, proc.stderr
    assert (repo / "jdir" / "stolen.py").exists()  # junction really points outside
    snap = index_repository(repo)
    assert ids(snap) == ["app.py::f"]
    assert reasons(snap) == {"jdir/": "symlink"}
