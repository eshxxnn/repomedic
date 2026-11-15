"""Clickable coverage treemap (custom Streamlit component, no external JS libraries).

Why custom: Plotly treemaps only zoom on click; Streamlit can't report which block was clicked.
Here the layout is computed in Python (squarified treemap), the browser just draws absolutely
positioned boxes, and clicks come back as trigger values:
  * click a function block   -> ("select", unit_id)  -> detail panel shows it
  * click a folder/file block -> ("zoom", path)       -> map re-renders that subtree
  * click a breadcrumb        -> ("zoom", path)

Security: every label/tooltip is repo-derived (untrusted) text and is inserted with
``textContent``/``title``, never ``innerHTML``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import streamlit as st

from heatmap import CONTAINER_FILL, PALETTE
from repomedic.view import STATUS_LABEL, RunView, UnitView

ROOT = "__root__"
WIDTH = 1000.0  # layout coordinate space; converted to % horizontally
HEIGHT = 560.0  # px
HEADER = 18.0
PAD = 3.0
MIN_RECURSE_W, MIN_RECURSE_H = 46.0, HEADER + 14.0

CSS = """
.rm-tm { font-family: "Source Sans Pro", sans-serif; font-size: 12px; }
.rm-crumbs { margin: 0 0 6px 0; color: var(--st-text-color); }
.rm-crumb { cursor: pointer; text-decoration: underline; opacity: .85; }
.rm-crumb.cur { text-decoration: none; font-weight: 600; opacity: 1; cursor: default; }
.rm-area { position: relative; width: 100%; }
.rm-box { position: absolute; box-sizing: border-box; overflow: hidden; cursor: pointer; border-radius: 3px;
          border: 1px solid rgba(0,0,0,.18); }
.rm-box:hover { filter: brightness(1.08); outline: 2px solid var(--st-text-color); z-index: 5; }
.rm-unit .rm-label { display: block; padding: 2px 4px; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.rm-dir > .rm-label, .rm-file > .rm-label { display: block; padding: 1px 4px; font-weight: 600; white-space: nowrap;
          text-overflow: ellipsis; overflow: hidden; height: 17px; }
.rm-box.sel { outline: 3px solid var(--st-text-color); outline-offset: -3px; z-index: 6; }
"""

JS = """
export default function(component) {
  const { data, setTriggerValue, parentElement } = component;
  let root = parentElement.querySelector('.rm-tm');
  if (!root) { root = document.createElement('div'); root.className = 'rm-tm'; parentElement.appendChild(root); }
  root.replaceChildren();
  const crumbs = document.createElement('div'); crumbs.className = 'rm-crumbs';
  data.crumbs.forEach((c, i) => {
    const s = document.createElement('span');
    s.textContent = c.label;
    const last = i === data.crumbs.length - 1;
    s.className = 'rm-crumb' + (last ? ' cur' : '');
    if (!last) s.onclick = () => setTriggerValue('zoom', c.path);
    crumbs.appendChild(s);
    if (!last) { const sep = document.createElement('span'); sep.textContent = '  /  '; crumbs.appendChild(sep); }
  });
  root.appendChild(crumbs);
  const area = document.createElement('div'); area.className = 'rm-area'; area.style.height = data.height + 'px';
  root.appendChild(area);
  for (const r of data.rects) {
    const d = document.createElement('div');
    d.className = 'rm-box rm-' + r.kind + (r.selected ? ' sel' : '');
    d.style.left = r.left + '%'; d.style.width = r.width + '%';
    d.style.top = r.top + 'px'; d.style.height = r.height + 'px';
    d.style.background = r.color; d.style.color = r.ink;
    d.title = r.title;
    const lab = document.createElement('span'); lab.className = 'rm-label'; lab.textContent = r.label;
    d.appendChild(lab);
    d.onclick = (e) => { e.stopPropagation(); setTriggerValue(r.kind === 'unit' ? 'select' : 'zoom', r.id); };
    area.appendChild(d);
  }
}
"""

_component = st.components.v2.component("repomedic_treemap", html="", css=CSS, js=JS)


@dataclass
class Node:
    name: str
    path: str
    kind: str  # dir | file | unit
    children: dict[str, "Node"] = field(default_factory=dict)
    uv: UnitView | None = None
    size: float = 0.0
    counts: dict[str, int] = field(default_factory=dict)


def build_tree(view: RunView) -> Node:
    root = Node("", ROOT, "dir")
    for uv in view.units:
        u = uv.unit
        size = float(max(1, u.end_line - u.start_line + 1))
        parts = u.source_path.split("/")
        chain = [root]
        node = root
        acc = ""
        for i, part in enumerate(parts):
            acc = f"{acc}/{part}" if acc else part
            kind = "file" if i == len(parts) - 1 else "dir"
            node = node.children.setdefault(part, Node(part, acc, kind))
            chain.append(node)
        leaf = Node(u.qualified_name, u.unit_id, "unit", uv=uv, size=size)
        node.children[u.unit_id] = leaf
        for n in chain:
            n.size += size
            n.counts[uv.status] = n.counts.get(uv.status, 0) + 1
    return root


def find(node: Node, path: str) -> Node | None:
    if node.path == path:
        return node
    for c in node.children.values():
        if c.kind != "unit" and (path == c.path or path.startswith(c.path + "/")):
            return find(c, path)
    return None


def squarify(items: list[tuple[object, float]], x: float, y: float, w: float, h: float):
    """Squarified treemap (Bruls et al.): returns [(key, x, y, w, h)] filling the rectangle."""
    items = [(k, a) for k, a in items if a > 0]
    total = sum(a for _, a in items)
    if not items or w <= 0 or h <= 0:
        return []
    scale = (w * h) / total
    rest = sorted(((k, a * scale) for k, a in items), key=lambda t: -t[1])
    out = []

    def worst(row, length):
        s = sum(row)
        return max(length * length * max(row) / (s * s), (s * s) / (length * length * min(row)))

    while rest:
        length = min(w, h)
        row = [rest.pop(0)]
        while rest and worst([a for _, a in row] + [rest[0][1]], length) <= worst([a for _, a in row], length):
            row.append(rest.pop(0))
        s = sum(a for _, a in row)
        if w >= h:
            cw = s / h if h else 0
            cy = y
            for k, a in row:
                rh = a / cw if cw else 0
                out.append((k, x, cy, cw, rh))
                cy += rh
            x, w = x + cw, w - cw
        else:
            rh = s / w if w else 0
            cx = x
            for k, a in row:
                cw = a / rh if rh else 0
                out.append((k, cx, y, cw, rh))
                cx += cw
            y, h = y + rh, h - rh
    return out


def _done(counts: dict[str, int]) -> int:
    return counts.get("I", 0) + counts.get("S", 0) + counts.get("R", 0)


def layout(view: RunView, mode: str = "light", focus: str = ROOT, selected: str | None = None) -> dict:
    pal = PALETTE.get(mode, PALETTE["light"])
    fills = CONTAINER_FILL.get(mode, CONTAINER_FILL["light"])
    tree = build_tree(view)
    node = find(tree, focus) or tree
    rects: list[dict] = []

    def emit(n: Node, x: float, y: float, w: float, h: float) -> None:
        if n.kind == "unit":
            uv = n.uv
            findings = f"\n{len(uv.findings)} finding(s): " + ", ".join(sorted({f.status for f in uv.findings})) if uv.findings else ""
            rects.append({
                "id": n.path, "kind": "unit", "label": f"{uv.status} {n.name}", "color": pal[uv.status],
                "ink": pal["ink"][uv.status], "selected": n.path == selected,
                "title": f"{n.name}\n{uv.unit.source_path}:{uv.unit.start_line}-{uv.unit.end_line} · {uv.unit.language}\n"
                         f"{STATUS_LABEL[uv.status]}{findings}\nClick for details",
                "left": x / WIDTH * 100, "width": w / WIDTH * 100, "top": y, "height": h,
            })
            return
        tally = " · ".join(f"{s} {c}" for s, c in sorted(n.counts.items()))
        rects.append({
            "id": n.path, "kind": n.kind, "label": f"{n.name}{'/' if n.kind == 'dir' else ''}  ({_done(n.counts)}/{sum(n.counts.values())})",
            "color": fills["dir" if n.kind == "dir" else "file"], "ink": pal["text"], "selected": False,
            "title": f"{n.path}\n{_done(n.counts)}/{sum(n.counts.values())} inspected · {tally}\nClick to zoom in",
            "left": x / WIDTH * 100, "width": w / WIDTH * 100, "top": y, "height": h,
        })
        if w >= MIN_RECURSE_W and h >= MIN_RECURSE_H:
            layout_children(n, x + PAD, y + HEADER, w - 2 * PAD, h - HEADER - PAD)

    def layout_children(n: Node, x: float, y: float, w: float, h: float) -> None:
        kids = list(n.children.values())
        for child, cx, cy, cw, ch in squarify([(c, c.size) for c in kids], x, y, w, h):
            emit(child, cx + 1, cy + 1, max(0.0, cw - 2), max(0.0, ch - 2))

    layout_children(node, 0, 0, WIDTH, HEIGHT)
    crumbs = [{"label": view.manifest.repo_root.rstrip("/").split("/")[-1] or "repository", "path": ROOT}]
    if node is not tree:
        acc = ""
        for part in node.path.split("/"):
            acc = f"{acc}/{part}" if acc else part
            crumbs.append({"label": part, "path": acc})
    return {"rects": rects, "crumbs": crumbs, "height": HEIGHT}


def render(view: RunView, mode: str, focus: str, selected: str | None, key: str):
    """Draw the treemap; returns (selected_unit_id or None, zoom_path or None) for this rerun."""
    result = _component(data=layout(view, mode, focus, selected), key=key,
                        on_select_change=lambda: None, on_zoom_change=lambda: None)
    return getattr(result, "select", None), getattr(result, "zoom", None)
