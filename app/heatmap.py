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

CONTAINER_FILL = {"light": {"root": "#f3f2ee", "dir": "#ebeae4", "file": "#e1e0d9"},
                  "dark": {"root": "#262624", "dir": "#2c2c2a", "file": "#383835"}}
