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

import treemap  # noqa: E402
from heatmap import build_figure, legend_items  # noqa: E402

from repomedic import metrics  # noqa: E402
from repomedic.artifacts import RunStore, is_paused, list_runs  # noqa: E402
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
    c1, c2, c3, c4 = st.columns([5, 1.4, 1.2, 1.6])
    repo = c1.text_input("Repository (local path or URL)", placeholder=r"C:\path\to\repo  or  https://github.com/owner/repo")
    max_units = c2.number_input("Limit (functions)", min_value=0, value=0, step=1,
                                help="Inspect only the first N functions/chunks, in folder order. 0 = all. Use it to keep a scan short.")
    model = c3.selectbox("Model", ["sonnet", "haiku", "opus"], help="Claude model used via your subscription")
    provider = c4.selectbox("Provider", ["Claude (subscription)", "FAKE (plumbing test)"])
    c5, c5b, c6 = st.columns([2, 2, 1])
    verify = c5.checkbox("Verify findings in the Docker sandbox", help="Runs an experiment for each bug inside a locked-down container (no network) on a throwaway copy of the repo.")
    install_deps = c5b.checkbox("Install project dependencies for verification", value=True,
                                help="Builds a cached sandbox image from the project's manifests (package.json, requirements.txt, ...). Network is used only while installing, never while experiments run.")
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
            fake=provider.startswith("FAKE"), install_deps=install_deps,
        )
        ss.run_id = ss.launch.run_id
        ss.selected_unit = None
        st.rerun()

launch = ss.launch
if launch is not None:
    run_dir_exists = (RUNS_DIR / launch.run_id / "run.json").exists()
    if launch.running() and not run_dir_exists:
        # The scan process is still authenticating / cloning / indexing. Wait for its run folder,
        # then switch to it automatically (reading files only; nothing is started here).
        st.info(f"Starting scan {launch.run_id}: checking Claude subscription auth, fetching and indexing…")

        def _wait_for_run() -> None:
            if (RUNS_DIR / launch.run_id / "run.json").exists() or not launch.running():
                st.rerun()

        st.fragment(_wait_for_run, run_every=1.0)()
        st.stop()
    elif not launch.running() and not run_dir_exists:
        st.error("The scan process exited before creating a run (nothing was scanned):")
        st.code(launch.log_tail() or "(no output)")

# --------------------------------------------------------------------------- run picker

runs = list_runs(RUNS_DIR)
if not runs:
    st.info("No runs yet. Enter a repository path or URL and press **Start Scan**, or run `repomedic scan <path>`.")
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


HEADLINE = {
    "U": ("Not looked at yet.", "info"),
    "P": ("Being inspected right now…", "info"),
    "I": ("Inspected. The AI found nothing it could back up with evidence. This is not a guarantee there are no bugs.", "success"),
    "S": ("Bug reported, not yet proven. The AI found a specific problem by reading the code; RepoMedic has not run the code to confirm it.", "warning"),
    "R": ("Proven bug: RepoMedic ran the code and it misbehaved exactly as reported.", "error"),
    "X": ("The inspection failed, so this code was not actually checked.", "error"),
}
FINDING_STATUS = {
    "reproduced": ("🔴", "PROVEN: RepoMedic ran the code and it failed exactly as reported"),
    "confirmed": ("🔴", "CONFIRMED by an independent check"),
    "suspected": ("🟠", "NOT YET PROVEN: verification was off for this scan"),
    "inconclusive": ("🟠", "NOT YET PROVEN: RepoMedic couldn't run a test for this one"),
    "error": ("🟠", "NOT YET PROVEN: the test attempt failed to run"),
    "not_reproduced": ("⚪", "DISPROVEN: RepoMedic ran the code and it behaved correctly"),
}
ORACLE_SOURCE = {
    "docstring": "the function's documentation", "comment": "a code comment", "type_hint": "the declared types",
    "function_name": "the function's name (weak evidence)", "caller_usage": "how other code calls it",
    "callee_contract": "what the functions it calls promise", "language_semantics": "how the language works",
    "other": "other reasoning (weak evidence)",
}


def read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def render_detail(uv: UnitView, store: RunStore) -> None:
    u = uv.unit
    rec = uv.inspection
    st.subheader(u.qualified_name)
    st.caption(f"{u.source_path} · lines {u.start_line}–{u.end_line} · {u.language} · {u.kind}")

    text, kind = HEADLINE[uv.status]
    paused = is_paused(rec)
    if paused:
        text, kind = ("Not checked yet: the scan was paused before this code was inspected "
                      "(Claude usage limit or interruption). Resume the run to check it.", "info")
    getattr(st, kind)(f"**{uv.status}: {text}**")
    if rec is not None and rec.error_reason and not paused:
        st.markdown(f"Reason: `{rec.error_reason}`")
    if uv.stale_evidence:
        st.warning(f"{uv.stale_evidence} older evidence record(s) were ignored because the code has changed since.")

    leads, copies = treemap.unit_leads(uv), treemap.unit_copies(uv)
    if leads or copies:
        with st.container(border=True):
            st.markdown("**◆ What the whole-repo analysis noticed here**")
            st.caption("Computed from the entire repository (facts about the class, conventions the rest of the code "
                       "follows, copied code). Leads to check, not proof; the AI checked them against the code.")
            for ld in leads:
                st.markdown(f"- {ld}")
            if copies:
                st.markdown("- ⧉ Near-copy of " + ", ".join(f"`{c}`" for c in copies)
                            + " — copies often drift; a bug here may exist there too.")

    lang = u.language if u.language in ("python", "javascript", "typescript", "java", "go", "rust", "c", "cpp") else None
    for n, f in enumerate(sorted(uv.findings, key=lambda x: -(x.score or 0.0)), start=1):  # most likely real first
        icon, label = FINDING_STATUS.get(f.status, ("", f.status))
        if f.status == "reproduced" and f.proof_qualifier == "inferred_oracle_confirmed":
            label = ("PROVEN*: RepoMedic ran the code and it failed as reported. *The correct behavior was inferred from the "
                     "function's name (no documentation) and independently confirmed by a blind check. Provisional rule, under review.")
        with st.container(border=True):
            st.markdown(f"{icon} **Bug {n}: {f.description}**")
            likely = (f" · likely real: {int(round(f.score * 100))}%" if f.score is not None else "")
            st.caption(f"{label} · confidence: {f.confidence}{likely}",
                       help=(f"How likely this is a real bug, from all the evidence: {f.score_basis}" if f.score_basis else None))
            if f.impact:
                st.markdown(f"**What goes wrong:** {f.impact}")
            st.markdown(
                f"**Example:** `{f.trigger}` → should **{f.expected_behavior.rstrip('.')}**, "
                f"actually **{f.predicted_actual_behavior.rstrip('.')}**."
            )
            st.markdown(f"**Where:** line {f.line_number}")
            st.code(f.code_snippet, language=lang)
            if f.suggested_fix:
                st.markdown(f"**How to fix:** {f.suggested_fix}")
            st.markdown(f"**Why this is a bug:** {f.oracle_basis}  \n*(based on {ORACLE_SOURCE.get(f.oracle_source, f.oracle_source)})*")
            if f.verification_dir:
                render_verification(store.dir / f.verification_dir)
            elif f.status == "suspected":
                st.caption("To prove or disprove it, start a scan with \"Verify findings\" ticked.")

    if rec is not None and rec.summary:
        with st.expander("What the AI checked in this function"):
            st.markdown(rec.summary)

    if rec is not None and rec.rejected:
        with st.expander(f"{len(rec.rejected)} claim(s) thrown out: they didn't match the real source code"):
            for r in rec.rejected:
                st.markdown(f"- line {r.hypothesis.line_number}: {r.hypothesis.title}  \n  *why rejected: {r.reason}*")

    if rec is not None:
        for cid in rec.context_ids:
            cp = store.context_path(cid)
            if cp.exists():
                with st.expander("What the AI was shown (the code and its surroundings)"):
                    st.code(cp.read_text(encoding="utf-8"))
        mi = rec.model_info or {}
        if mi:
            st.caption(
                f"Model: {', '.join(mi.get('models_used') or [mi.get('requested_model', '?')])} · {mi.get('duration_s', '?')}s · "
                f"prompt {mi.get('prompt_version', '?')}"
            )


def _outcome(o: dict | None) -> str:
    if not o:
        return "—"
    if o.get("kind"):  # an expectation from the experiment
        return f"returns {o.get('value')}" if o["kind"] == "value" else f"raises {o.get('value')}"
    if o.get("outcome") == "value":
        return f"returned {o.get('repr')}"
    if o.get("outcome") == "raised":
        return f"raised {o.get('exc_type')}"
    if o.get("outcome") == "setup_error":
        return f"setup failed ({o.get('exc_type')})"
    return str(o.get("outcome", "—"))


def render_verification(vdir: Path) -> None:
    verdict = read_json(vdir / "verdict.json") or {}
    st.markdown(f"**Verification:** {verdict.get('reason', 'no verdict recorded')}")
    spec = read_json(vdir / "probe_spec.json")
    obs = read_json(vdir / "observations.json") or {}
    probes = {p.get("name"): p for p in obs.get("probes", [])}
    if spec and spec.get("testable") and spec.get("bug", {}).get("call"):
        rows = [
            {"check": "Sanity check (should be fine)", "call": spec["control"]["call"],
             "docs say": _outcome(spec["control"]["expected"]), "if the bug is real": "same", "actually": _outcome(probes.get("control"))},
            {"check": "Bug check", "call": spec["bug"]["call"], "docs say": _outcome(spec["bug"]["expected"]),
             "if the bug is real": _outcome(spec["bug"]["predicted_actual"]), "actually": _outcome(probes.get("bug"))},
        ]
        st.dataframe(rows, hide_index=True, width="stretch")
        st.caption("\"Proven\" requires: the sanity check matches the docs, AND the bug check does exactly what the claim "
                   "predicted, AND an independent reading of the docs agrees with the expected result.")
    with st.expander("Technical evidence"):
        blind = read_json(vdir / "blind_oracle.json")
        if blind:
            st.markdown(f"**Independent docs check:** {blind.get('status')}. A separate AI saw only the function's "
                        "signature and documentation (not the code, not the claim) and was asked what the call should return.")
            st.json(blind.get("response") or {})
        ex = read_json(vdir / "execution.json")
        if ex:
            st.markdown("**Sandbox run** (Docker: no network, read-only code, not root, time-limited)")
            st.code(" ".join(ex.get("command", [])), language="bash")
            st.caption(f"exit code {ex.get('returncode')} · timed out: {ex.get('timed_out')}")
            if ex.get("stderr_tail"):
                st.text(ex["stderr_tail"][-1500:])
        if spec:
            st.markdown("**Experiment as written by the AI**")
            st.json(spec)
        t = vdir / "test_repro.py"
        if t.exists():
            st.markdown("**Equivalent test file** (for a human to re-run)")
            st.code(t.read_text(encoding="utf-8"), language="python")


# --------------------------------------------------------------------------- run view (re-reads artifacts)


def c_findings(view: RunView) -> int:
    return int(view.counts.get("findings_total", 0))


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
        busy = ss.launch is not None and ss.launch.running()
        if st.button("Resume this run", key=f"resume-{m.run_id}", disabled=busy,
                     help="Continues where it stopped: only unfinished functions and cut-off verifications are redone."):
            ss.launch = launch_scan("", RUNS_DIR, resume_run_id=m.run_id)
            st.rerun()
    vs = view.verification
    if m.verify_enabled and vs.get("total"):
        why = " · ".join(f"{n} {label}" for label, n in sorted(vs["blockers"].items(), key=lambda kv: -kv[1]))
        msg = f"**Verification: {vs['executed']} of {vs['total']} findings were actually run in the sandbox.**"
        (st.success if vs["executed"] == vs["total"] else st.warning)(msg + (f"  Not run: {why}" if why else ""))
    elif not m.verify_enabled and c_findings(view):
        st.info("Verification was off for this scan, so no finding has been proven or disproven. Tick \"Verify findings\" to run them.")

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
    if m.usage:
        with st.expander("Where the time and tokens went"):
            st.code("\n".join(metrics.format_report(m.usage)), language=None)

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown("#### Risk map")
        c1, c2 = st.columns([3, 2])
        with c1:
            layout = st.radio("Map layout", ["Treemap (sized by lines of code)", "Grid (one row per file)"], horizontal=True,
                              label_visibility="collapsed", key="map_layout")
        with c2:
            color_by = st.radio("Colour by", ["Likely real", "Status"], horizontal=True, key="map_color",
                                help="Likely real: red intensity = how likely the function's top finding is a real bug "
                                     "(stripes = not yet proven). Status: the original six-status colours.")
        if layout.startswith("Treemap"):
            st.caption(f"{len(view.units)} functions, sized by lines of code · click a function for details → · click a "
                       "folder/file to zoom in · click a hotspot to jump to it · use the path above the map to zoom out.")
            if ss.get("tm_run") != m.run_id:
                ss.tm_run, ss.tm_focus = m.run_id, treemap.ROOT
            picked_unit, zoom_to = treemap.render(view, MODE, ss.tm_focus, ss.selected_unit, key=f"tm-{m.run_id}",
                                                  color_by="risk" if color_by == "Likely real" else "status")
            if picked_unit and picked_unit != ss.selected_unit:
                ss.selected_unit = picked_unit
                st.rerun()
            if zoom_to and zoom_to != ss.tm_focus:
                ss.tm_focus = zoom_to
                st.rerun()
        else:
            st.markdown(" ".join(
                f"<span style='display:inline-block;padding:1px 7px;margin:2px;border-radius:4px;background:{color};"
                f"color:{'#0b0b0b' if s in ('S',) or (MODE == 'dark' and s in ('R', 'X')) else ('#52514e' if s == 'U' and MODE == 'light' else '#ffffff')};"
                f"font-size:12px'><b>{s}</b> {label}</span>"
                for s, color, label in legend_items(MODE)
            ), unsafe_allow_html=True)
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
