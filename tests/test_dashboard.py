"""Milestone 4 gate: heat-map fidelity (pure view derivation) and dashboard behavior (Streamlit AppTest)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from repomedic.artifacts import RunStore, list_runs
from repomedic.engine import ScanConfig, scan_repository
from repomedic.provider import FakeProvider, ProviderCallError
from repomedic.view import build_run_view, derive_status

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "dev"
APP = ROOT / "app" / "dashboard.py"
sys.path.insert(0, str(ROOT / "app"))


def hyp(line, snippet, title="t"):
    return {"line_number": line, "code_snippet": snippet, "category": "boundary_condition", "title": title,
            "trigger": "x", "expected_behavior": "a", "predicted_actual_behavior": "b", "oracle_basis": "doc",
            "oracle_source": "docstring", "confidence": "high"}


def responder_map(m):
    import re

    def r(system_prompt, user_prompt, schema):
        name = re.search(r"unit: (\S+)", user_prompt).group(1)
        out = m.get(name, {"summary": "fine", "hypotheses": []})
        return out

    return r


def make_run(tmp_path, mapping, **kw) -> RunStore:
    return scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs", **kw), provider=FakeProvider(responder_map(mapping)))


# --------------------------------------------------------------------------- view derivation (spec acceptance)


def test_zero_findings_shows_full_inspection_coverage_as_I(tmp_path):
    v = build_run_view(make_run(tmp_path, {}))
    assert [u.status for u in v.units] == ["I", "I", "I"]
    assert v.counts["completed_units"] == v.manifest.selected_units == 3  # 100% inspected, NOT 100% correct


def test_counts_equal_artifacts(tmp_path):
    store = make_run(tmp_path, {"is_passing": {"summary": "s", "hypotheses": [hyp(6, "return score > 50")]},
                                "report_grade": ProviderCallError("boom")})
    v = build_run_view(store)
    m = store.read_manifest()
    assert v.counts["completed_units"] == m.completed_units == 2
    assert v.counts["failed_units"] == m.failed_units == 1
    assert v.counts["findings_total"] == m.findings_total == len(store.read_findings()) == 1
    assert sum(v.status_counts.values()) == m.selected_units
    assert v.status_counts["S"] == 1 and v.status_counts["X"] == 1 and v.status_counts["I"] == 1


def test_failed_model_call_is_X_not_I(tmp_path):
    v = build_run_view(make_run(tmp_path, {"is_passing": ProviderCallError("rate limited")}))
    assert {u.unit.qualified_name: u.status for u in v.units}["is_passing"] == "X"


def test_reproduced_cell_preserves_other_hypotheses(tmp_path):
    store = make_run(tmp_path, {"is_passing": {"summary": "s", "hypotheses": [
        hyp(6, "return score > 50", "boundary"), hyp(4, "def is_passing", "second claim")]}})
    fs = store.read_findings()
    fs[0].status = "reproduced"
    store.write_findings(fs)
    uv = next(u for u in build_run_view(store).units if u.unit.qualified_name == "is_passing")
    assert uv.status == "R"
    assert sorted(f.status for f in uv.findings) == ["reproduced", "suspected"]


def test_not_reproduced_does_not_keep_cell_amber(tmp_path):
    store = make_run(tmp_path, {"is_passing": {"summary": "s", "hypotheses": [hyp(6, "return score > 50")]}})
    fs = store.read_findings()
    fs[0].status = "not_reproduced"
    store.write_findings(fs)
    uv = next(u for u in build_run_view(store).units if u.unit.qualified_name == "is_passing")
    assert uv.status == "I" and len(uv.findings) == 1  # finding still visible in drilldown


def test_stale_evidence_from_other_code_version_is_ignored(tmp_path):
    store = make_run(tmp_path, {"is_passing": {"summary": "s", "hypotheses": [hyp(6, "return score > 50")]}})
    fs = store.read_findings()
    fs[0].unit_sha256 = "0" * 64
    fs[0].status = "reproduced"
    store.write_findings(fs)
    uv = next(u for u in build_run_view(store).units if u.unit.qualified_name == "is_passing")
    assert uv.status == "I" and uv.stale_evidence == 1 and uv.findings == []


def test_unseen_and_in_progress_cells(tmp_path):
    store = make_run(tmp_path, {}, max_units=2)
    v = build_run_view(store)
    assert len(v.units) == 2  # cells only for selected units
    unit = v.units[0].unit
    assert derive_status(unit, None, []) == "U"
    rec = store.latest_inspections()[unit.unit_id].model_copy(update={"inspection_status": "in_progress"})
    assert derive_status(unit, rec, []) == "P"


def test_heatmap_figure_one_cell_per_function(tmp_path):
    from heatmap import build_figure

    v = build_run_view(make_run(tmp_path, {"is_passing": {"summary": "s", "hypotheses": [hyp(6, "return score > 50")]}}))
    fig = build_figure(v, "light")
    trace = fig.data[0]
    assert list(trace.customdata) == [u.unit.unit_id for u in v.units]
    assert list(trace.text) == [u.status for u in v.units]  # letter encoding, not color alone
    assert all("demo_math/grades.py" in h for h in trace.hovertext)


# --------------------------------------------------------------------------- dashboard behavior (AppTest)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("REPOMEDIC_RUNS_DIR", str(tmp_path / "runs"))
    return tmp_path / "runs"


def app_test():
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(APP), default_timeout=60)


def test_page_load_and_reruns_never_start_a_scan(app_env):
    at = app_test()
    at.run()
    assert not at.exception
    at.run()
    at.run()
    assert list_runs(app_env) == []
    assert any("No runs yet" in i.value for i in at.info)


def test_existing_run_renders_from_artifacts_and_reload_is_side_effect_free(tmp_path, app_env):
    store = scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=app_env),
                            provider=FakeProvider(responder_map({"is_passing": {"summary": "s", "hypotheses": [hyp(6, "return score > 50")]}})))
    at = app_test()
    at.run()
    assert not at.exception
    metrics = {mt.label: mt.value for mt in at.metric}
    assert metrics["Inspected"] == "3/3" and metrics["Findings"] == "1" and metrics["Errors"] == "0"
    assert any("TEST/FAKE PROVIDER" in e.value for e in at.error)
    # detail panel auto-selects the most informative function (the suspected one)
    assert any("is_passing" in s.value for s in at.subheader)
    for _ in range(3):
        at.run()
    assert [r.run_id for r in list_runs(app_env)] == [store.run_id]


def test_selecting_function_shows_its_detail(app_env):
    scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=app_env), provider=FakeProvider(responder_map({})))
    at = app_test()
    at.run()
    fn_box = next(sb for sb in at.selectbox if sb.label == "Function")
    fn_box.set_value("demo_math/grades.py::is_valid_score").run()
    assert not at.exception
    assert any(s.value == "is_valid_score" for s in at.subheader)
    assert any("not a guarantee there are no bugs" in m.value for m in at.success)


def test_start_scan_button_launches_exactly_one_scan(app_env):
    at = app_test()
    at.run()
    at.text_input[0].input(str(FIXTURE))
    next(sb for sb in at.selectbox if sb.label == "Provider").set_value("FAKE (plumbing test)")
    at.button[0].click().run()
    assert not at.exception
    launch = at.session_state["launch"]
    launch.process.wait(timeout=120)
    assert launch.process.returncode == 0, launch.log_tail()
    runs = list_runs(app_env)
    assert len(runs) == 1 and runs[0].run_id == launch.run_id and runs[0].status == "completed"
    assert runs[0].provider_kind == "fake"
    at.run()  # rerun after completion: no new scan
    at.run()
    assert len(list_runs(app_env)) == 1


def test_start_scan_rejects_missing_path(app_env):
    at = app_test()
    at.run()
    at.text_input[0].input(str(app_env / "does-not-exist"))
    at.button[0].click().run()
    assert any("existing local folder" in e.value for e in at.error)
    assert at.session_state["launch"] is None


def test_treemap_layout_clickable_blocks_sized_and_zoomable(tmp_path):
    import treemap
    from heatmap import CONTAINER_FILL, PALETTE
    from polyglot_fixture import build as build_poly

    repo = build_poly(tmp_path / "poly")
    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=FakeProvider(lambda *a: {"summary": "ok", "hypotheses": []}))
    v = build_run_view(store)

    data = treemap.layout(v, "light", treemap.ROOT, selected=v.units[0].unit.unit_id)
    rects = {r["id"]: r for r in data["rects"]}
    units = [r for r in data["rects"] if r["kind"] == "unit"]
    assert {r["id"] for r in units} == {uv.unit.unit_id for uv in v.units}  # every function is a clickable block
    for r in data["rects"]:  # inside the canvas
        assert -0.01 <= r["left"] and r["left"] + r["width"] <= 100.01 and r["top"] >= 0 and r["top"] + r["height"] <= treemap.HEIGHT + 0.01
    assert rects["frontend"]["kind"] == "dir" and rects["frontend"]["color"] == CONTAINER_FILL["light"]["dir"]  # neutral containers
    assert rects[v.units[0].unit.unit_id]["selected"] is True
    status = {uv.unit.unit_id: uv.status for uv in v.units}
    by_status = treemap.layout(v, "light", treemap.ROOT, color_by="status")
    assert all(r["color"] == PALETTE["light"][status[r["id"]]] for r in by_status["rects"] if r["kind"] == "unit")
    # risk mode: no finding anywhere -> neutral "checked" grey, never green (no finding is not a safety claim)
    assert all(r["color"] == treemap.RISK["light"]["clean"] for r in units if status[r["id"]] == "I")

    # area is proportional to lines of code (within one parent the squarify layout preserves ratios)
    cart = {r["id"]: r["width"] * r["height"] for r in units if r["id"].startswith("frontend/src/cart.ts::")}
    loc = {uv.unit.unit_id: uv.unit.end_line - uv.unit.start_line + 1 for uv in v.units if uv.unit.unit_id in cart}
    a, b = sorted(cart)[:2]
    assert abs(cart[a] / cart[b] - loc[a] / loc[b]) < 0.35 * (loc[a] / loc[b])

    zoomed = treemap.layout(v, "light", "frontend/src")
    assert [c["path"] for c in zoomed["crumbs"]] == [treemap.ROOT, "frontend", "frontend/src"]
    assert {r["id"].split("::")[0] for r in zoomed["rects"] if r["kind"] == "unit"} == {"frontend/src/cart.ts", "frontend/src/fmt.ts", "frontend/src/routes.js"}
    assert treemap.layout(v, "light", "no/such/folder")["crumbs"] == [{"label": "poly", "path": treemap.ROOT}]


def test_squarify_fills_rectangle_exactly():
    import treemap

    rects = treemap.squarify([("a", 6), ("b", 6), ("c", 4), ("d", 3), ("e", 2), ("f", 2), ("g", 1)], 0, 0, 600, 400)
    assert len(rects) == 7
    assert abs(sum(w * h for _, _, _, w, h in rects) - 600 * 400) < 1e-6
    areas = {k: w * h for k, _, _, w, h in rects}
    assert abs(areas["a"] / areas["g"] - 6) < 1e-6



def test_units_stopped_by_a_pause_show_as_not_checked_not_failed(tmp_path):
    def responder(system_prompt, user_prompt, schema):
        import re as _re

        name = _re.search(r"unit: (\S+)", user_prompt).group(1)
        if name == "report_grade":
            from repomedic.provider import ProviderLimitReached

            return ProviderLimitReached("You've hit your 5-hour limit")
        return {"summary": "ok", "hypotheses": []}

    store = scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs", batch_size=1), provider=FakeProvider(responder))
    v = build_run_view(store)
    status = {u.unit.qualified_name: u.status for u in v.units}
    assert status == {"is_passing": "I", "report_grade": "U", "is_valid_score": "U"}
    assert v.counts["failed_units"] == 0 and store.read_manifest().status == "aborted"


def test_risk_map_shows_bug_text_badges_stripes_and_hotspots(tmp_path):
    import re

    import treemap

    def responder(system_prompt, user_prompt, schema):
        m = re.search(r"unit: (\S+)", user_prompt)
        if m and m.group(1) == "is_passing":
            return {"summary": "b", "hypotheses": [{
                "line_number": 6, "code_snippet": "return score > 50", "category": "boundary_condition",
                "title": "A score of exactly 50 fails", "trigger": "is_passing(50)", "expected_behavior": "True",
                "predicted_actual_behavior": "False", "oracle_basis": "docstring", "oracle_source": "docstring",
                "confidence": "high", "impact": "i", "suggested_fix": "use >="}]}
        return {"summary": "ok", "hypotheses": []}

    store = scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs"), provider=FakeProvider(responder))
    v = build_run_view(store)
    data = treemap.layout(v, "light", treemap.ROOT)
    blk = next(r for r in data["rects"] if r["id"].endswith("::is_passing"))
    assert blk["desc"] == "A score of exactly 50 fails"                      # the bug is written on the block
    assert "stripes" in blk["cls"]                                            # not yet proven -> striped
    texts = [b["text"] for b in blk["badges"]]
    assert "1 bug" in texts and any(t.endswith("%") for t in texts)
    assert blk["color"] in treemap.RISK["light"]["fill"]                      # coloured by likely-real score
    assert data["hotspots"][0]["id"].endswith("::is_passing")                 # top of the hotspot strip
    folder = next(r for r in data["rects"] if r["kind"] != "unit" and r["id"] == "demo_math")
    assert "1 bug" in folder["tally"] and folder["accent"] in treemap.RISK["light"]["fill"]
    assert data["legend"]["title"] == "Likely a real bug" and len(data["legend"]["scale"]) == 5
