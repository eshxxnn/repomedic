"""RepoMedic local dashboard.

Run:  uv run repomedic dashboard     (or: uv run streamlit run app/dashboard.py)

Rules this page follows (docs/spec/HEATMAP_SPEC.md):
* Opening, refreshing or interacting with the page NEVER starts a scan. Only the Start Scan
  button does, and it launches one scan process (same engine as the CLI).
* Everything shown is read from run artifacts on disk (run.json, snapshot.json,
  inspections.jsonl, findings.json, verifications/). No hardcoded or simulated values.
* While a run is in progress the page re-reads those files every 2 seconds (reading only).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))  # for heatmap.py

from heatmap import build_figure, build_treemap, legend_items, section_table  # noqa: E402

from repomedic.artifacts import RunStore, list_runs  # noqa: E402
from repomedic.launch import launch_scan  # noqa: E402
from repomedic.remote import RemoteError, looks_remote, parse_remote  # noqa: E402
from repomedic.view import STATUS_LABEL, RunView, UnitView, build_run_view  # noqa: E402

RUNS_DIR = Path(os.environ.get("REPOMEDIC_RUNS_DIR", Path(__file__).resolve().parents[1] / "runs"))
POLL_SECONDS = 2.0

st.set_page_config(page_title="RepoMedic", page_icon="🩺", layout="wide")
ss = st.session_state
ss.setdefault("run_id", None)
ss.setdefault("selected_unit", None)
ss.setdefault("launch", None)
ss.setdefault("last_chart_pick", None)


def theme_mode() -> str:
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:  # noqa: BLE001
        return "light"


MODE = theme_mode()

# --------------------------------------------------------------------------- scan controls

st.title("RepoMedic")
st.caption("On-demand, coverage-guided AI bug discovery. A scan starts only when you press Start Scan.")

launch = ss.launch
scan_active = launch is not None and launch.running()

with st.form("scan_form", border=True):
    c1, c1b, c2, c3, c4 = st.columns([4, 1.6, 1.2, 1.2, 1.6])
    repo = c1.text_input("Repository (local path or URL)", placeholder=r"C:\path\to\repo  or  https://github.com/owner/repo")
    section = c1b.text_input("Section (optional)", placeholder="e.g. frontend", help="Scan only this folder of the repo")
    max_units = c2.number_input("Max units", min_value=0, value=0, step=1, help="0 = all eligible functions/chunks")
    model = c3.selectbox("Model", ["sonnet", "haiku", "opus"], help="Claude model used via your subscription")
    provider = c4.selectbox("Provider", ["Claude (subscription)", "FAKE (plumbing test)"])
    c5, c6 = st.columns([3, 1])
    verify = c5.checkbox("Verify findings in the Docker sandbox", help="Runs generated experiments against the target code inside a locked-down container (no network, read-only).")
    submitted = c6.form_submit_button("Start Scan", type="primary", disabled=scan_active, width="stretch")
    st.caption("Selected source code is sent to Claude through your subscription. Only scan code you're authorized to share.")

if submitted and not scan_active:
    target = repo.strip()
    problem = None
    if not target:
        problem = "Enter a local folder path or a repository URL."
    elif looks_remote(target):
        try:
            parse_remote(target)
        except RemoteError as e:
            problem = str(e)
    elif not Path(target).expanduser().is_dir():
        problem = "Enter the path of an existing local folder (or a repository URL)."
    if problem:
        st.error(problem)
    else:
        ss.launch = launch_scan(
            repo.strip(), RUNS_DIR, model=model, verify=verify, max_units=int(max_units) or None,
            fake=provider.startswith("FAKE"), section=section.strip() or None,
        )
        ss.run_id = ss.launch.run_id
        ss.selected_unit = None
        st.rerun()

launch = ss.launch
if launch is not None:
    run_dir_exists = (RUNS_DIR / launch.run_id / "run.json").exists()
    if launch.running() and not run_dir_exists:
        st.info(f"Starting scan {launch.run_id}: checking Claude subscription auth and indexing…")
    elif not launch.running() and not run_dir_exists:
        st.error("The scan process exited before creating a run (nothing was scanned):")
        st.code(launch.log_tail() or "(no output)")

# --------------------------------------------------------------------------- run picker

runs = list_runs(RUNS_DIR)
if not runs:
    st.info("No runs yet. Enter a repository path and press **Start Scan**, or run `repomedic scan <path>`.")
    if launch is not None and launch.running():
        st.fragment(lambda: st.rerun() if (RUNS_DIR / launch.run_id / "run.json").exists() else None, run_every=POLL_SECONDS)()
    st.stop()

run_ids = [r.run_id for r in runs]
if ss.run_id not in run_ids:
    ss.run_id = run_ids[0]
labels = {
    r.run_id: f"{r.run_id} · {r.repo_root} · {r.status} · {r.completed_units}/{r.selected_units} inspected"
    + (" · FAKE PROVIDER" if r.provider_kind == "fake" else "")
    for r in runs
}
picked = st.selectbox("Run", run_ids, index=run_ids.index(ss.run_id), format_func=labels.get)
if picked != ss.run_id:
    ss.run_id, ss.selected_unit, ss.last_chart_pick = picked, None, None
    st.rerun()


# --------------------------------------------------------------------------- detail rendering


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def render_detail(uv: UnitView, store: RunStore) -> None:
    u = uv.unit
    st.subheader(u.qualified_name)
    st.markdown(f"`{u.source_path}:{u.start_line}-{u.end_line}` · {u.kind}")
    st.markdown(f"**View status:** {uv.status} — {STATUS_LABEL[uv.status]}")
    rec = uv.inspection
    st.markdown(f"**Inspection:** {rec.inspection_status if rec else 'unseen'}")
    if uv.stale_evidence:
        st.warning(f"{uv.stale_evidence} evidence record(s) ignored: they belong to a different code version.")
    if rec is not None:
        if rec.error_reason:
            st.error(rec.error_reason)
        if rec.summary:
            st.markdown(f"**Inspector's summary:** {rec.summary}")
        mi = rec.model_info or {}
        if mi:
            st.caption(
                f"model: {', '.join(mi.get('models_used') or [mi.get('requested_model', '?')])} · {mi.get('duration_s', '?')}s · "
                f"prompt {mi.get('prompt_version', '?')} · context: {', '.join(mi.get('context_included', []))}"
                + (f" · omitted: {', '.join(mi['context_omitted'])}" if mi.get("context_omitted") else "")
            )
        for cid in rec.context_ids:
            p = store.context_path(cid)
            if p.exists():
                with st.expander("Exact context sent to the model (includes the function source)"):
                    st.code(p.read_text(encoding="utf-8"), language="python")
    elif u.static_links or u.unresolved_calls:
        st.caption(f"links: {', '.join(u.static_links) or 'none'}")

    st.markdown(f"#### Findings ({len(uv.findings)})")
    if rec is not None and rec.inspection_status == "completed" and not uv.findings:
        st.markdown("No hypothesis was reported. *Inspected does not mean bug-free.*")
    for f in uv.findings:
        badge = {"reproduced": "🔴", "confirmed": "🔴", "suspected": "🟠", "inconclusive": "🟠", "error": "🟠", "not_reproduced": "⚪"}.get(f.status, "")
        with st.container(border=True):
            st.markdown(f"{badge} **{f.status.upper()}** · line {f.line_number} · {f.category} · confidence {f.confidence}")
            st.markdown(f"**{f.description}**")
            st.code(f.code_snippet, language="python")
            st.markdown(f"- **Trigger:** {f.trigger}\n- **Expected:** {f.expected_behavior}\n- **Predicted actual:** {f.predicted_actual_behavior}\n"
                        f"- **Oracle ({f.oracle_source}):** {f.oracle_basis}")
            for note in f.validation_notes:
                st.caption(note)
            if f.verification_dir:
                render_verification(store.dir / f.verification_dir)
    if rec is not None and rec.rejected:
        with st.expander(f"Rejected hypotheses ({len(rec.rejected)}) — failed source validation"):
            for r in rec.rejected:
                st.markdown(f"- line {r.hypothesis.line_number}: {r.hypothesis.title} — *{r.reason}*")


def render_verification(vdir: Path) -> None:
    verdict = read_json(vdir / "verdict.json") or {}
    st.markdown(f"**Verification verdict:** `{verdict.get('verdict', '?')}`, decided by {verdict.get('decided_by', '?')}")
    if verdict.get("reason"):
        st.markdown(f"> {verdict['reason']}")
    tabs = st.tabs(["Experiment", "Observed", "Blind oracle", "Sandbox run", "pytest equivalent"])
    with tabs[0]:
        spec = read_json(vdir / "probe_spec.json")
        st.json(spec) if spec else st.caption("no experiment (see verdict)")
    with tabs[1]:
        obs = read_json(vdir / "observations.json")
        st.json(obs) if obs else st.caption("not executed")
    with tabs[2]:
        blind = read_json(vdir / "blind_oracle.json")
        if blind:
            st.markdown(f"status: **{blind.get('status')}**")
            st.json(blind.get("response") or {})
            with st.expander("What the blind judge saw"):
                st.code(blind.get("prompt", ""))
        else:
            st.caption("only run when a result would be marked reproduced")
    with tabs[3]:
        ex = read_json(vdir / "execution.json")
        if ex:
            st.code(" ".join(ex.get("command", [])), language="bash")
            st.caption(f"exit code {ex.get('returncode')} · timed out: {ex.get('timed_out')}")
            st.text_area("stdout", ex.get("stdout_tail", ""), height=120, disabled=True)
            st.text_area("stderr", ex.get("stderr_tail", ""), height=80, disabled=True)
        else:
            st.caption("not executed")
    with tabs[4]:
        t = vdir / "test_repro.py"
        st.code(t.read_text(encoding="utf-8"), language="python") if t.exists() else st.caption("n/a")


# --------------------------------------------------------------------------- run view (re-reads artifacts)


def show_run() -> None:
    store = RunStore(RUNS_DIR / ss.run_id)
    try:
        view: RunView = build_run_view(store)
    except (OSError, ValueError) as e:
        st.warning(f"Run files not readable yet ({type(e).__name__}); retrying…")
        return
    m = view.manifest
    if ss.get("_was_running") and m.status != "running":
        ss._was_running = False
        st.rerun()  # stop polling once the run finishes
    ss._was_running = m.status == "running"

    if m.provider_kind == "fake":
        st.error("TEST/FAKE PROVIDER: these results are canned plumbing output, NOT AI bug discovery.")
    if m.status == "running":
        st.info(f"Scan in progress… (page re-reads run files every {POLL_SECONDS:.0f}s)")
    elif m.status in ("aborted", "failed", "interrupted"):
        st.error(f"Run {m.status}: {m.status_detail}")

    c = view.counts
    sel = m.selected_units or 1
    cols = st.columns(6)
    cols[0].metric("Inspected", f"{c['completed_units']}/{m.selected_units}", help="Completed AI inspections out of selected functions. Coverage, not correctness.")
    cols[1].metric("Errors", c["failed_units"])
    cols[2].metric("Eligible", m.eligible_units, help="All eligible functions; 'selected' may be capped.")
    cols[3].metric("Findings", c["findings_total"])
    cols[4].metric("Reproduced", c["findings_by_status"].get("reproduced", 0) + c["findings_by_status"].get("confirmed", 0))
    cols[5].metric("Notional $", f"{m.notional_cost_usd:.3f}", help="List-price estimate reported by Claude Code. Subscription usage is not billed per call.")
    st.progress(min(1.0, (c["completed_units"] + c["failed_units"]) / sel),
                text=f"{c['attempted_units']} attempted · {c['completed_units']} inspected · {c['failed_units']} failed · "
                     f"inspection coverage {100 * c['completed_units'] / sel:.0f}% (not a correctness score)")
    st.caption(
        f"{m.repo_root} · snapshot {m.snapshot_hash[:12]} · {m.provider} ({m.provider_kind}) · model {m.model} · "
        f"verify {'on' if m.verify_enabled else 'off'} · findings by status {c['findings_by_status'] or '{}'} · "
        f"rejected hypotheses {c['rejected_hypotheses']}"
    )

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown("#### Coverage map")
        st.markdown(" ".join(
            f"<span style='display:inline-block;padding:1px 7px;margin:2px;border-radius:4px;background:{color};"
            f"color:{'#0b0b0b' if s in ('S',) or (MODE == 'dark' and s in ('R', 'X')) else ('#52514e' if s == 'U' and MODE == 'light' else '#ffffff')};"
            f"font-size:12px'><b>{s}</b> {label}</span>"
            for s, color, label in legend_items(MODE)
        ), unsafe_allow_html=True)
        st.caption(" · ".join(f"{s}: {n}" for s, n in view.status_counts.items()) + f"  (one block per selected function/chunk, {len(view.units)} total)")
        layout = st.radio("Map layout", ["Treemap (sized by lines of code)", "Grid (one row per file)"], horizontal=True,
                          label_visibility="collapsed", key="map_layout")
        if layout.startswith("Treemap"):
            st.caption("Click a section/folder/file to zoom in; use the path bar to zoom out. Pick a function on the right for details.")
            st.plotly_chart(build_treemap(view, MODE, ss.selected_unit), key=f"tree-{m.run_id}", width="stretch",
                            config={"displayModeBar": False})
        else:
            event = st.plotly_chart(
                build_figure(view, MODE, ss.selected_unit), key=f"map-{m.run_id}", on_select="rerun",
                selection_mode="points", width="stretch", config={"displayModeBar": False},
            )
            points = (event or {}).get("selection", {}).get("points", []) if isinstance(event, dict) else getattr(getattr(event, "selection", None), "points", [])
            if points:
                pick = points[0].get("customdata")
                pick = pick[0] if isinstance(pick, list) else pick
                if pick and pick != ss.last_chart_pick:
                    ss.last_chart_pick = pick
                    ss.selected_unit = pick
        if len({uv.unit.section for uv in view.units}) > 1:
            st.markdown("##### Coverage by section")
            st.dataframe(section_table(view), width="stretch", hide_index=True,
                         column_order=["section", "units", "inspected", "coverage", "S", "R", "X", "languages"])
        excl = view.snapshot.exclusions
        with st.expander(f"Not in the map: {len(excl)} exclusion(s), {m.eligible_units - m.selected_units} eligible but outside scope cap"):
            if excl:
                st.dataframe(
                    [{"path": e.path, "function": e.unit_name or "", "reason": e.reason, "detail": e.detail} for e in excl],
                    width="stretch", hide_index=True,
                )
            else:
                st.caption("No exclusions.")
        with st.expander("Table view of all functions"):
            st.dataframe(
                [{"status": uv.status, "function": uv.unit.unit_id, "lines": f"{uv.unit.start_line}-{uv.unit.end_line}",
                  "inspection": uv.inspection.inspection_status if uv.inspection else "unseen",
                  "findings": ", ".join(f.status for f in uv.findings)} for uv in view.units],
                width="stretch", hide_index=True,
            )
    with right:
        st.markdown("#### Function detail")
        ids = [uv.unit.unit_id for uv in view.units]
        if not ids:
            st.caption("No functions selected in this run.")
            return
        if ss.selected_unit not in ids:
            priority = {"R": 0, "S": 1, "X": 2, "P": 3, "I": 4, "U": 5}
            ss.selected_unit = sorted(view.units, key=lambda v: priority[v.status])[0].unit.unit_id
        by_id = {uv.unit.unit_id: uv for uv in view.units}
        choice = st.selectbox("Function", ids, index=ids.index(ss.selected_unit),
                              format_func=lambda i: f"[{by_id[i].status}] {i}", help="Or click a cell in the map.")
        if choice != ss.selected_unit:
            ss.selected_unit = choice
            st.rerun()
        render_detail(by_id[ss.selected_unit], store)


current = next((r for r in runs if r.run_id == ss.run_id), None)
is_running = current is not None and current.status == "running"
st.fragment(show_run, run_every=POLL_SECONDS if is_running else None)()
