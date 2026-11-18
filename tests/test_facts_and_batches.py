"""Fact index (D64) and batched inspection (D65)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from repomedic.context import build_batch_context, plan_batches
from repomedic.engine import ScanConfig, scan_repository
from repomedic.facts import FactIndex
from repomedic.index import index_repository
from repomedic.provider import FakeProvider, ProviderCallError
from repomedic.scanner import parse_model_output, split_targets

FACTS = Path(__file__).resolve().parents[1] / "fixtures" / "facts"


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------- facts


def _facts():
    snap = index_repository(FACTS)
    return snap, FactIndex.build(snap, FACTS)


def test_python_field_set_outside_construction_is_flagged():
    _, fi = _facts()
    cf = fi.classes[("pkg/client.py", "Client")]
    assert cf.init_methods == {"__init__", "_reset"}  # methods called by __init__ count as construction
    sock = [w for w in cf.warnings if w.startswith("`sock`")]
    assert sock and "only assigned in connect()" in sock[0]
    assert not any(w.startswith("`buffer`") for w in cf.warnings)  # set in _reset(), which __init__ calls
    assert not any(w.startswith("`retries`") for w in cf.warnings)  # inherited from Base's __init__


def test_stored_callback_never_used_is_flagged_but_used_one_is_not():
    _, fi = _facts()
    w = fi.classes[("pkg/client.py", "Client")].warnings
    assert any(x.startswith("`on_close`") and "never read or called" in x for x in w)
    assert not any(x.startswith("`on_message`") for x in w)


def test_javascript_receiver_facts_and_read_modify_write():
    _, fi = _facts()
    w = fi.classes[("pkg/widget.js", "Widget")].warnings
    assert any(x.startswith("`count`") and "render()" in x for x in w)  # this.count += 1 before mount()
    assert any(x.startswith("`onDone`") for x in w)


def test_unknown_base_class_suppresses_never_assigned(tmp_path):
    write(tmp_path, "m.py", "import threading\n\nclass W(threading.Thread):\n    def __init__(self):\n"
                            "        super().__init__()\n\n    def go(self):\n        return self.name\n")
    snap = index_repository(tmp_path)
    cf = FactIndex.build(snap, tmp_path).classes[("m.py", "W")]
    assert cf.unknown_bases == ["threading.Thread"] and cf.warnings == []


def test_dynamic_setattr_suppresses_order_warnings(tmp_path):
    write(tmp_path, "m.py", "class C:\n    def __init__(self, **kw):\n        for k, v in kw.items():\n"
                            "            setattr(self, k, v)\n\n    def late(self):\n        self.x = 1\n\n"
                            "    def use(self):\n        return self.x\n")
    snap = index_repository(tmp_path)
    cf = FactIndex.build(snap, tmp_path).classes[("m.py", "C")]
    assert cf.dynamic and not any(w.startswith("`x`") for w in cf.warnings)


def test_facts_render_into_the_batch_prompt():
    snap, fi = _facts()
    units = [u for u in snap.units if u.class_name == "Client"]
    ctx = build_batch_context(snap, FACTS, units, fi)
    assert "FACTS ABOUT Client" in ctx.text and "! `sock`" in ctx.text and "leads" in ctx.text
    # shared material comes before the targets; each target appears exactly once
    assert ctx.text.index("FACTS ABOUT Client") < ctx.text.index("### TARGET T1")
    assert all(ctx.text.count(f"### TARGET {r} ") == 1 for r in ctx.refs)


# --------------------------------------------------------------------------- batching


def test_plan_batches_groups_by_file_and_container_and_keeps_order():
    snap = index_repository(FACTS)
    batches = plan_batches(snap.units, max_units=8)
    flat = [u.unit_id for b in batches for u in b]
    assert flat == [u.unit_id for u in snap.units]  # nothing dropped, nothing reordered
    for b in batches:
        assert len({(u.source_path, u.class_name) for u in b}) == 1
    assert all(len(b) == 1 for b in plan_batches(snap.units, max_units=1))


def test_split_targets_round_trip():
    snap, fi = _facts()
    units = [u for u in snap.units if u.class_name == "Client"]
    ctx = build_batch_context(snap, FACTS, units, fi)
    shared, blocks = split_targets(ctx.text)
    assert [r for r, _ in blocks] == list(ctx.refs)
    assert "### TARGET" not in shared and "FACTS ABOUT Client" in shared


def test_parse_keeps_good_entries_when_one_is_malformed():
    raw = {"targets": [
        {"target": "T1", "summary": "ok", "hypotheses": []},
        {"target": "T2", "summary": "bad", "hypotheses": [{"line_number": "two"}]},
        {"target": "T9", "summary": "unknown ref", "hypotheses": []},
    ]}
    parsed, errors = parse_model_output(raw, ["T1", "T2", "T3"])
    assert set(parsed) == {"T1"} and set(errors) == {"T2"}


class BatchModel(FakeProvider):
    """Answers batch prompts directly (no per-target fan-out) with a scripted behaviour."""

    def __init__(self, behave):
        super().__init__(per_target=False)
        self.behave = behave
        self.prompts: list[list[str]] = []

    def call_structured(self, system_prompt, user_prompt, schema):
        self.calls += 1
        if "targets" not in schema.get("properties", {}):
            raise AssertionError("only scan calls expected")
        names = re.findall(r"^unit: (\S+)", user_prompt, re.MULTILINE)
        refs = re.findall(r"^### TARGET (T\d+)", user_prompt, re.MULTILINE)
        self.prompts.append(names)
        out = self.behave(self.calls, dict(zip(refs, names)))
        if isinstance(out, Exception):
            raise out
        from repomedic.provider import StructuredResult

        return StructuredResult(output=out, model_info={"provider": "fake", "provider_kind": "fake"})


def _three(tmp_path):
    write(tmp_path / "r", "m.py", "def a():\n    return 1\n\n\ndef b():\n    return 2\n\n\ndef c():\n    return 3\n")
    return tmp_path / "r"


def test_every_function_gets_a_verdict_skipped_ones_are_asked_again(tmp_path):
    def behave(n, refmap):  # first call skips c(); second call is asked only for c()
        return {"targets": [{"target": r, "summary": f"checked {name}", "hypotheses": []}
                            for r, name in refmap.items() if not (n == 1 and name == "c")]}

    prov = BatchModel(behave)
    store = scan_repository(ScanConfig(repo_path=_three(tmp_path), runs_dir=tmp_path / "runs", batch_size=8), provider=prov)
    assert prov.prompts == [["a", "b", "c"], ["c"]]
    latest = store.latest_inspections()
    assert {u: r.inspection_status for u, r in latest.items()} == {"m.py::a": "completed", "m.py::b": "completed", "m.py::c": "completed"}
    assert latest["m.py::a"].model_info["batch_size"] == 3 and latest["m.py::c"].model_info["batch_size"] == 1


def test_function_never_answered_is_an_error_with_reason(tmp_path):
    def behave(n, refmap):
        return {"targets": [{"target": r, "summary": "x", "hypotheses": []} for r, name in refmap.items() if name != "b"]}

    store = scan_repository(ScanConfig(repo_path=_three(tmp_path), runs_dir=tmp_path / "runs", batch_size=8), provider=BatchModel(behave))
    rec = store.latest_inspections()["m.py::b"]
    assert rec.inspection_status == "error" and "no verdict" in rec.error_reason
    assert store.read_manifest().status == "completed"


def test_failed_batch_falls_back_to_one_call_per_function(tmp_path):
    def behave(n, refmap):
        if len(refmap) > 1:
            return ProviderCallError("response too large")
        return {"targets": [{"target": r, "summary": "solo", "hypotheses": []} for r in refmap]}

    prov = BatchModel(behave)
    store = scan_repository(ScanConfig(repo_path=_three(tmp_path), runs_dir=tmp_path / "runs", batch_size=8), provider=prov)
    assert prov.prompts == [["a", "b", "c"], ["a", "b", "c"], ["a"], ["b"], ["c"]]  # batch + retry, then singles
    assert store.read_manifest().completed_units == 3


def test_batch_call_cost_and_usage_counted_once(tmp_path):
    def behave(n, refmap):
        return {"targets": [{"target": r, "summary": "x", "hypotheses": []} for r in refmap]}

    store = scan_repository(ScanConfig(repo_path=_three(tmp_path), runs_dir=tmp_path / "runs", batch_size=8), provider=BatchModel(behave))
    from repomedic import metrics

    est = metrics.estimate_from_records([r.model_info for r in store.latest_inspections().values()], None, None)
    assert est["phases"]["inspection"]["calls"] == 1
    ctx_files = list((store.dir / "contexts").glob("*.txt"))
    assert len(ctx_files) == 1 and "### TARGET T3" in ctx_files[0].read_text(encoding="utf-8")
    assert json.loads((store.dir / "run.json").read_text(encoding="utf-8"))["completed_units"] == 3
