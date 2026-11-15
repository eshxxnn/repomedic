"""Plotly function-coverage map: one square per selected function, one row per file.

Every cell carries its status LETTER as text, so status is never encoded by color alone
(the palette's colorblind separation is only legal with that secondary encoding).
Colors: validated with the dataviz skill's palette validator (see DECISIONS.md D31).
"""

from __future__ import annotations

import plotly.graph_objects as go

from repomedic.view import STATUS_LABEL, STATUS_ORDER, RunView

MAX_COLS = 30  # long files wrap onto continuation rows

PALETTE = {
    "light": {
        "U": "#e1e0d9", "P": "#2a78d6", "I": "#1baf7a", "S": "#eda100", "R": "#d03b3b", "X": "#52514e",
        "ink": {"U": "#52514e", "P": "#ffffff", "I": "#ffffff", "S": "#0b0b0b", "R": "#ffffff", "X": "#ffffff"},
        "text": "#0b0b0b",
    },
    "dark": {
        "U": "#383835", "P": "#3987e5", "I": "#199e70", "S": "#fab219", "R": "#e66767", "X": "#c3c2b7",
        "ink": {"U": "#c3c2b7", "P": "#ffffff", "I": "#ffffff", "S": "#0b0b0b", "R": "#0b0b0b", "X": "#0b0b0b"},
        "text": "#f0efec",
    },
}


def build_figure(view: RunView, mode: str = "light", selected_unit_id: str | None = None) -> go.Figure:
    pal = PALETTE.get(mode, PALETTE["light"])
    rows: list[str] = []
    xs, ys, colors, inks, letters, hover, ids, lines = [], [], [], [], [], [], [], []
    for path, units in view.by_file.items():
        for chunk_start in range(0, len(units), MAX_COLS):
            row_label = path if chunk_start == 0 else f"{path} (cont.)"
            rows.append(row_label)
            for col, uv in enumerate(units[chunk_start : chunk_start + MAX_COLS]):
                xs.append(col)
                ys.append(row_label)
                colors.append(pal[uv.status])
                inks.append(pal["ink"][uv.status])
                letters.append(uv.status)
                ids.append(uv.unit.unit_id)
                selected = uv.unit.unit_id == selected_unit_id
                lines.append(pal["text"] if selected else "rgba(0,0,0,0)")
                n_f = len(uv.findings)
                hover.append(
                    f"<b>{uv.unit.qualified_name}</b><br>{uv.unit.source_path}:{uv.unit.start_line}-{uv.unit.end_line}"
                    f"<br>{STATUS_LABEL[uv.status]}"
                    + (f"<br>{n_f} finding(s): " + ", ".join(sorted({f.status for f in uv.findings})) if n_f else "")
                )

    fig = go.Figure(
        go.Scatter(
            x=xs, y=ys, mode="markers+text", text=letters, customdata=ids,
            textfont={"color": inks, "size": 11},
            marker={"symbol": "square", "size": 24, "color": colors, "line": {"color": lines, "width": 2.5}},
            hovertemplate="%{hovertext}<extra></extra>", hovertext=hover,
        )
    )
    height = max(160, 34 * len(rows) + 60)
    fig.update_layout(
        height=height, margin={"l": 10, "r": 10, "t": 10, "b": 10},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        xaxis={"visible": False, "range": [-0.7, MAX_COLS - 0.3], "fixedrange": True},
        yaxis={"categoryorder": "array", "categoryarray": list(reversed(rows)), "fixedrange": True,
               "tickfont": {"color": pal["text"], "size": 12}, "showgrid": False, "automargin": True},
        showlegend=False, dragmode=False, clickmode="event+select",
    )
    return fig


def legend_items(mode: str = "light") -> list[tuple[str, str, str]]:
    pal = PALETTE.get(mode, PALETTE["light"])
    return [(s, pal[s], STATUS_LABEL[s]) for s in STATUS_ORDER]


# --------------------------------------------------------------------------- treemap (default view)

CONTAINER_FILL = {"light": {"section": "#f3f2ee", "dir": "#ebeae4", "file": "#e1e0d9"},
                  "dark": {"section": "#262624", "dir": "#2c2c2a", "file": "#383835"}}


def _short(name: str) -> str:
    return name if len(name) <= 28 else name[:25] + "…"


def build_treemap(view: RunView, mode: str = "light", selected_unit_id: str | None = None) -> go.Figure:
    """Section → folder → file → unit, leaves sized by line count and colored by status letter.

    Containers stay neutral (status lives on the leaves only) so a red block always means a
    reproduced finding in THAT function, never "something somewhere below".
    """
    pal = PALETTE.get(mode, PALETTE["light"])
    fills = CONTAINER_FILL.get(mode, CONTAINER_FILL["light"])
    ids: list[str] = []
    labels: list[str] = []
    parents: list[str] = []
    values: list[float] = []
    colors: list[str] = []
    hover: list[str] = []
    custom: list[str] = []
    line_colors: list[str] = []
    node_index: dict[str, int] = {}

    def add(node_id: str, label: str, parent: str, color: str, text: str, unit_id: str = "", value: float = 0.0, line: str = "rgba(0,0,0,0)"):
        node_index[node_id] = len(ids)
        ids.append(node_id)
        labels.append(label)
        parents.append(parent)
        values.append(value)
        colors.append(color)
        hover.append(text)
        custom.append(unit_id)
        line_colors.append(line)

    counts: dict[str, dict[str, int]] = {}

    def bump(node_id: str, status: str, size: float) -> None:
        c = counts.setdefault(node_id, {"n": 0})
        c["n"] += 1
        c[status] = c.get(status, 0) + 1
        values[node_index[node_id]] += size

    for uv in view.units:
        u = uv.unit
        sec = u.section
        sec_id = f"sec:{sec}"
        if sec_id not in node_index:
            add(sec_id, sec or "(root)", "", fills["section"], "")
        rel_in_sec = u.source_path[len(sec) + 1 :] if sec and u.source_path.startswith(sec + "/") else u.source_path
        parts = rel_in_sec.split("/")
        parent = sec_id
        chain = [sec_id]
        acc = sec
        for folder in parts[:-1]:
            acc = f"{acc}/{folder}" if acc else folder
            dir_id = f"dir:{acc}"
            if dir_id not in node_index:
                add(dir_id, folder + "/", parent, fills["dir"], "")
            parent = dir_id
            chain.append(dir_id)
        file_id = f"file:{u.source_path}"
        if file_id not in node_index:
            add(file_id, parts[-1], parent, fills["file"], "")
        chain.append(file_id)
        size = float(max(1, u.end_line - u.start_line + 1))
        selected = u.unit_id == selected_unit_id
        add(
            f"unit:{u.unit_id}", f"{uv.status} {_short(u.qualified_name)}", file_id, pal[uv.status],
            f"<b>{u.qualified_name}</b><br>{u.source_path}:{u.start_line}-{u.end_line} · {u.language}"
            f"<br>{STATUS_LABEL[uv.status]}"
            + (f"<br>{len(uv.findings)} finding(s): " + ", ".join(sorted({f.status for f in uv.findings})) if uv.findings else ""),
            unit_id=u.unit_id, value=size, line=(pal["text"] if selected else "rgba(0,0,0,0)"),
        )
        for node_id in chain:
            bump(node_id, uv.status, size)

    for node_id, c in counts.items():
        i = node_index[node_id]
        done = c.get("I", 0) + c.get("S", 0) + c.get("R", 0)
        tally = " · ".join(f"{s} {c[s]}" for s in STATUS_ORDER if c.get(s))
        hover[i] = f"<b>{ids[i].split(':', 1)[1] or '(root)'}</b><br>{done}/{c['n']} units inspected<br>{tally}"
        labels[i] = f"{labels[i]}  ({done}/{c['n']})"

    leaf_ink = [pal["ink"].get(lbl.split(" ", 1)[0], pal["text"]) if cid else pal["text"] for lbl, cid in zip(labels, custom)]
    fig = go.Figure(go.Treemap(
        ids=ids, labels=labels, parents=parents, values=values, branchvalues="total", customdata=custom,
        marker={"colors": colors, "line": {"color": line_colors, "width": 2}, "pad": {"t": 22, "l": 3, "r": 3, "b": 3}},
        textfont={"color": leaf_ink, "size": 12}, hovertext=hover, hovertemplate="%{hovertext}<extra></extra>",
        textinfo="label", tiling={"packing": "squarify", "pad": 2}, pathbar={"visible": True, "thickness": 20},
        root={"color": "rgba(0,0,0,0)"}, sort=False,
    ))
    fig.update_layout(height=max(420, min(900, 18 * len(view.units) + 300)), margin={"l": 4, "r": 4, "t": 28, "b": 4},
                      paper_bgcolor="rgba(0,0,0,0)")
    return fig


def section_table(view: RunView) -> list[dict]:
    rows: dict[str, dict] = {}
    for uv in view.units:
        r = rows.setdefault(uv.unit.section or "(root)", {"section": uv.unit.section or "(root)", "units": 0, "inspected": 0,
                                                          "S": 0, "R": 0, "X": 0, "languages": set()})
        r["units"] += 1
        r["inspected"] += uv.status in ("I", "S", "R")
        r["S"] += uv.status == "S"
        r["R"] += uv.status == "R"
        r["X"] += uv.status == "X"
        r["languages"].add(uv.unit.language)
    out = []
    for r in rows.values():
        r["coverage"] = f"{100 * r['inspected'] / r['units']:.0f}%"
        r["languages"] = ", ".join(sorted(r["languages"]))
        out.append(r)
    return out
