"""Risk map: a clickable treemap of the scanned code (custom Streamlit component, no external JS libraries).

What it shows (D75):
  * size     = lines of code (squarified treemap, folders > files > functions)
  * colour   = how likely the function's top finding is a real bug (one red ramp, 5 validated steps);
               functions with no finding are neutral grey, never green (no finding is not a safety claim)
  * texture  = diagonal stripes on NOT-yet-proven findings; proven ones are solid and badged "PROVEN"
  * text     = function name, the top bug in plain words, and badges: bug count, likely-real %, ◆ whole-repo
               lead (fact/pattern), ⧉ near-copy, ⚠ error
  * folders/files carry a tally (bugs · proven · leads) and an accent stripe in their riskiest colour
  * a "hotspots" strip above the map lists the five most likely real bugs; click one to open it
  Every encoding is redundant with text (badges, tooltip), so colour never carries meaning alone.

Clicks come back as trigger values: ("select", unit_id) opens the detail panel, ("zoom", path) zooms.
Security: all labels are repo-derived (untrusted) text, inserted with textContent/title, never innerHTML.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import streamlit as st

from heatmap import CONTAINER_FILL, PALETTE
from repomedic.view import REPRODUCED_STATUSES, STATUS_LABEL, RunView, UnitView

ROOT = "__root__"
WIDTH = 1000.0  # layout coordinate space; converted to % horizontally
HEIGHT = 600.0  # px
HEADER = 22.0
PAD = 3.0
MIN_RECURSE_W, MIN_RECURSE_H = 46.0, HEADER + 14.0

# Validated with the dataviz palette validator (--ordinal, both modes): one hue, monotone lightness,
# visible step gaps, light end >= 2:1 against the surface. Index = likely-real bin (<20%, <40%, <60%, <80%, >=80%).
RISK = {
    "light": {"fill": ["#e9997f", "#e0755b", "#d0523d", "#b3342c", "#82201f"],
              "ink": ["#0b0b0b", "#0b0b0b", "#ffffff", "#ffffff", "#ffffff"],
              "clean": "#e4e3dc", "clean_ink": "#3d3c39", "unseen": "#f3f2ee", "error": "#52514e", "running": "#cde2fb"},
    "dark": {"fill": ["#7f3429", "#a33f33", "#c94f41", "#e46b5d", "#f59e92"],
             "ink": ["#ffffff", "#ffffff", "#ffffff", "#0b0b0b", "#0b0b0b"],
             "clean": "#33332f", "clean_ink": "#d8d7cf", "unseen": "#232321", "error": "#8a8980", "running": "#1c5cab"},
}
BIN_LABELS = ["under 20%", "20-40%", "40-60%", "60-80%", "80%+"]

CSS = """
.rm-tm { font-family: "Source Sans Pro", sans-serif; font-size: 12px; color: var(--st-text-color); }
.rm-hot { display: flex; gap: 6px; flex-wrap: wrap; margin: 0 0 8px 0; align-items: center; }
.rm-hot-title { font-weight: 700; margin-right: 2px; }
.rm-chip { cursor: pointer; border-radius: 12px; padding: 2px 9px 2px 3px; display: inline-flex; gap: 6px; align-items: center;
           border: 1px solid rgba(127,127,127,.35); max-width: 330px; }
.rm-chip:hover { border-color: var(--st-text-color); }
.rm-chip .pct { border-radius: 10px; padding: 0 6px; font-weight: 700; font-size: 11px; white-space: nowrap; flex: none; }
.rm-chip .txt { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rm-crumbs { margin: 0 0 6px 0; }
.rm-crumb { cursor: pointer; text-decoration: underline; opacity: .85; }
.rm-crumb.cur { text-decoration: none; font-weight: 600; opacity: 1; cursor: default; }
.rm-area { position: relative; width: 100%; }
.rm-box { position: absolute; box-sizing: border-box; overflow: hidden; cursor: pointer; border-radius: 4px;
          transition: box-shadow .12s, filter .12s; }
.rm-unit { border: 1px solid rgba(0,0,0,.10); }
.rm-unit:hover { filter: brightness(1.07) saturate(1.05); box-shadow: 0 2px 10px rgba(0,0,0,.28); z-index: 5; }
.rm-unit.stripes { background-image: repeating-linear-gradient(45deg, rgba(255,255,255,.30) 0 4px, rgba(255,255,255,0) 4px 10px); }
.rm-unit.unseen { border: 1px dashed rgba(127,127,127,.6); }
.rm-unit .nm { display: block; padding: 3px 5px 0 5px; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rm-unit .ds { display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden; padding: 1px 5px 0 5px;
               font-size: 11px; line-height: 13px; opacity: .95; }
.rm-unit .bd { position: absolute; left: 4px; bottom: 3px; right: 4px; display: flex; gap: 3px; flex-wrap: nowrap; overflow: hidden; }
.rm-badge { font-size: 10px; font-weight: 700; padding: 0 4px; border-radius: 3px; background: rgba(0,0,0,.22); color: inherit;
            white-space: nowrap; line-height: 14px; }
.rm-badge.proven { background: rgba(255,255,255,.92); color: #82201f; }
.rm-dir, .rm-file { border: 1px solid rgba(127,127,127,.28); }
.rm-dir > .hd, .rm-file > .hd { display: flex; gap: 6px; align-items: center; padding: 2px 6px; height: 18px; font-weight: 600;
          white-space: nowrap; overflow: hidden; }
.rm-dir > .hd .t, .rm-file > .hd .t { overflow: hidden; text-overflow: ellipsis; }
.rm-dir > .hd .tally, .rm-file > .hd .tally { font-weight: 400; opacity: .8; font-size: 11px; }
.rm-dir:hover > .hd, .rm-file:hover > .hd { text-decoration: underline; }
.rm-box.sel { outline: 3px solid var(--st-text-color); outline-offset: -3px; z-index: 6; }
.rm-legend { display: flex; gap: 14px; flex-wrap: wrap; align-items: center; margin: 8px 0 0 0; font-size: 11px; }
.rm-scale { display: inline-flex; align-items: center; gap: 2px; }
.rm-sw { display: inline-block; width: 26px; height: 12px; border-radius: 2px; }
.rm-key { display: inline-flex; align-items: center; gap: 4px; }
"""

JS = """
export default function(component) {
  const { data, setTriggerValue, parentElement } = component;
  let root = parentElement.querySelector('.rm-tm');
  if (!root) { root = document.createElement('div'); root.className = 'rm-tm'; parentElement.appendChild(root); }
  root.replaceChildren();
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };

  if (data.hotspots.length) {
    const hot = el('div', 'rm-hot');
    hot.appendChild(el('span', 'rm-hot-title', 'Hotspots:'));
    for (const h of data.hotspots) {
      const c = el('span', 'rm-chip');
      const p = el('span', 'pct', h.badge); p.style.backgroundColor = h.color; p.style.color = h.ink;
      c.appendChild(p); c.appendChild(el('span', 'txt', h.label));
      c.title = h.title;
      c.onclick = () => setTriggerValue('select', h.id);
      hot.appendChild(c);
    }
    root.appendChild(hot);
  }

  const crumbs = el('div', 'rm-crumbs');
  data.crumbs.forEach((c, i) => {
    const last = i === data.crumbs.length - 1;
    const s = el('span', 'rm-crumb' + (last ? ' cur' : ''), c.label);
    if (!last) s.onclick = () => setTriggerValue('zoom', c.path);
    crumbs.appendChild(s);
    if (!last) crumbs.appendChild(el('span', '', '  /  '));
  });
  root.appendChild(crumbs);

  const area = el('div', 'rm-area'); area.style.height = data.height + 'px';
  root.appendChild(area);
  const W = Math.max(300, parentElement.clientWidth || 800);
  for (const r of data.rects) {
    const d = el('div', 'rm-box rm-' + r.kind + (r.selected ? ' sel' : '') + (r.cls ? ' ' + r.cls : ''));
    d.style.left = r.left + '%'; d.style.width = r.width + '%';
    d.style.top = r.top + 'px'; d.style.height = r.height + 'px';
    d.style.backgroundColor = r.color; d.style.color = r.ink;  // backgroundColor, not background: keeps the stripes
    if (r.accent) d.style.borderLeft = '4px solid ' + r.accent;
    d.title = r.title;
    const pxW = W * r.width / 100, pxH = r.height;
    if (r.kind === 'unit') {
      if (pxH >= 14 && pxW >= 22) d.appendChild(el('span', 'nm', r.label));
      const roomForBadges = pxH >= 34 && pxW >= 60;
      const descLines = Math.floor((pxH - 18 - (roomForBadges ? 18 : 0)) / 13);
      if (r.desc && descLines >= 1 && pxW >= 70) {
        const ds = el('span', 'ds', r.desc); ds.style.webkitLineClamp = String(Math.min(descLines, 5));
        d.appendChild(ds);
      }
      if (roomForBadges && r.badges.length) {
        const bd = el('div', 'bd');
        for (const b of r.badges) bd.appendChild(el('span', 'rm-badge' + (b.cls ? ' ' + b.cls : ''), b.text));
        d.appendChild(bd);
      }
    } else {
      const hd = el('div', 'hd');
      hd.appendChild(el('span', 't', r.label));
      if (r.tally && pxW >= 140) hd.appendChild(el('span', 'tally', r.tally));
      d.appendChild(hd);
    }
    d.onclick = (e) => { e.stopPropagation(); setTriggerValue(r.kind === 'unit' ? 'select' : 'zoom', r.id); };
    area.appendChild(d);
  }

  const lg = el('div', 'rm-legend');
  const sc = el('span', 'rm-scale');
  sc.appendChild(el('span', '', data.legend.title + ':\\u00a0'));
  for (const s of data.legend.scale) {
    const sw = el('span', 'rm-sw'); sw.style.backgroundColor = s.color; sw.title = s.label;
    if (s.cls) sw.className += ' ' + s.cls;
    sc.appendChild(sw);
  }
  sc.appendChild(el('span', '', '\\u00a0' + data.legend.low_high));
  lg.appendChild(sc);
  for (const k of data.legend.keys) {
    const kk = el('span', 'rm-key');
    const sw = el('span', 'rm-sw' + (k.cls ? ' ' + k.cls : '')); sw.style.backgroundColor = k.color;
    if (k.border) sw.style.border = k.border;
    kk.appendChild(sw); kk.appendChild(el('span', '', k.label));
    lg.appendChild(kk);
  }
  root.appendChild(lg);
}
"""

_component = st.components.v2.component("repomedic_treemap", html="", css=CSS + """
.rm-sw.stripes { background-image: repeating-linear-gradient(45deg, rgba(255,255,255,.4) 0 3px, rgba(255,255,255,0) 3px 6px); }
""", js=JS)


@dataclass
class Node:
    name: str
    path: str
    kind: str  # dir | file | unit
    children: dict[str, "Node"] = field(default_factory=dict)
    uv: UnitView | None = None
    size: float = 0.0
    counts: dict[str, int] = field(default_factory=dict)
    bugs: int = 0
    proven: int = 0
    leads: int = 0
    max_score: float | None = None


def open_findings(uv: UnitView) -> list:
    """Findings that still count as bugs (not disproven), most likely real first."""
    fs = [f for f in uv.findings if f.status != "not_reproduced"]
    return sorted(fs, key=lambda f: -(f.score if f.score is not None else 0.5))


def unit_score(uv: UnitView) -> float | None:
    fs = open_findings(uv)
    if not fs:
        return None
    s = fs[0].score
    if s is None:  # runs scored before D73: fall back on status (proven high, unproven middling)
        return 0.9 if fs[0].status in REPRODUCED_STATUSES else 0.5
    return s


def unit_leads(uv: UnitView) -> list[str]:
    mi = (uv.inspection.model_info if uv.inspection else None) or {}
    return list(mi.get("leads") or [])


def unit_copies(uv: UnitView) -> list[str]:
    mi = (uv.inspection.model_info if uv.inspection else None) or {}
    return list(mi.get("copies") or [])


def score_bin(score: float) -> int:
    return min(4, max(0, int(score * 5)))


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
        n_bugs = len(open_findings(uv))
        n_proven = sum(1 for f in uv.findings if f.status in REPRODUCED_STATUSES)
        has_lead = 1 if unit_leads(uv) else 0
        sc = unit_score(uv)
        for n in chain:
            n.size += size
            n.counts[uv.status] = n.counts.get(uv.status, 0) + 1
            n.bugs += n_bugs
            n.proven += n_proven
            n.leads += has_lead
            if sc is not None and (n.max_score is None or sc > n.max_score):
                n.max_score = sc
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


def unit_style(uv: UnitView, mode: str, color_by: str) -> dict:
    """Fill, ink, CSS classes, badges and the one-line bug description for a function block."""
    risk = RISK.get(mode, RISK["light"])
    pal = PALETTE.get(mode, PALETTE["light"])
    fs = open_findings(uv)
    sc = unit_score(uv)
    proven = any(f.status in REPRODUCED_STATUSES for f in fs)
    leads, copies = unit_leads(uv), unit_copies(uv)
    badges: list[dict] = []
    cls = ""
    if color_by == "status":
        color, ink = pal[uv.status], pal["ink"][uv.status]
    elif sc is not None:
        b = score_bin(sc)
        color, ink = risk["fill"][b], risk["ink"][b]
    elif uv.status == "X":
        color, ink = risk["error"], "#ffffff"
    elif uv.status == "U":
        color, ink, cls = risk["unseen"], risk["clean_ink"], "unseen"
    elif uv.status == "P":
        color, ink = risk["running"], risk["clean_ink"] if mode == "light" else "#ffffff"
    else:
        color, ink = risk["clean"], risk["clean_ink"]
    if fs:
        if proven:
            badges.append({"text": "✔ PROVEN", "cls": "proven"})
        else:
            cls = (cls + " stripes").strip()
        badges.append({"text": f"{len(fs)} bug{'s' if len(fs) > 1 else ''}"})
        if sc is not None:
            badges.append({"text": f"{int(round(sc * 100))}%"})
    if uv.status == "X":
        badges.append({"text": "⚠ error"})
    if leads:
        badges.append({"text": f"◆ {len(leads)}"})
    if copies:
        badges.append({"text": "⧉ copy"})
    desc = fs[0].description if fs else ""
    if not desc and uv.status == "X" and uv.inspection and uv.inspection.error_reason:
        desc = uv.inspection.error_reason
    if not desc and leads:
        desc = "Lead: " + leads[0]
    return {"color": color, "ink": ink, "cls": cls, "badges": badges, "desc": desc, "score": sc, "proven": proven}


def _tooltip(uv: UnitView, st_: dict) -> str:
    u = uv.unit
    lines = [u.qualified_name, f"{u.source_path}:{u.start_line}-{u.end_line} · {u.language}", STATUS_LABEL[uv.status]]
    for f in open_findings(uv)[:3]:
        pct = f" ({int(round(f.score * 100))}% likely real)" if f.score is not None else ""
        lines.append(f"• {f.description}{pct}")
    for ld in unit_leads(uv)[:3]:
        lines.append(f"◆ {ld}")
    if unit_copies(uv):
        lines.append("⧉ near-copy of " + ", ".join(unit_copies(uv)[:2]))
    lines.append("Click for details")
    return "\n".join(lines)


def layout(view: RunView, mode: str = "light", focus: str = ROOT, selected: str | None = None, color_by: str = "risk") -> dict:
    fills = CONTAINER_FILL.get(mode, CONTAINER_FILL["light"])
    pal = PALETTE.get(mode, PALETTE["light"])
    risk = RISK.get(mode, RISK["light"])
    tree = build_tree(view)
    node = find(tree, focus) or tree
    rects: list[dict] = []

    def emit(n: Node, x: float, y: float, w: float, h: float) -> None:
        geo = {"left": x / WIDTH * 100, "width": w / WIDTH * 100, "top": y, "height": h}
        if n.kind == "unit":
            s = unit_style(n.uv, mode, color_by)
            name = f"{n.uv.unit.source_path.split('/')[-1]} L{n.uv.unit.start_line}-{n.uv.unit.end_line}" if n.uv.unit.kind == "chunk" else n.name
            rects.append({"id": n.path, "kind": "unit", "label": name, "desc": s["desc"], "badges": s["badges"],
                          "color": s["color"], "ink": s["ink"], "cls": s["cls"], "selected": n.path == selected,
                          "title": _tooltip(n.uv, s), **geo})
            return
        total = sum(n.counts.values())
        tally = " · ".join(p for p in (
            f"{n.bugs} bug{'s' if n.bugs != 1 else ''}" if n.bugs else "",
            f"{n.proven} proven" if n.proven else "",
            f"◆ {n.leads}" if n.leads else "",
            f"{_done(n.counts)}/{total} checked" if _done(n.counts) < total else "") if p)
        accent = risk["fill"][score_bin(n.max_score)] if (n.max_score is not None and color_by == "risk") else None
        rects.append({
            "id": n.path, "kind": n.kind, "label": f"{n.name}{'/' if n.kind == 'dir' else ''}", "tally": tally,
            "color": fills["dir" if n.kind == "dir" else "file"], "ink": pal["text"], "selected": False, "accent": accent,
            "cls": "", "badges": [], "desc": "",
            "title": f"{n.path}\n{_done(n.counts)}/{total} functions checked · {n.bugs} open bug(s) · {n.proven} proven"
                     f" · {n.leads} with whole-repo leads\nClick to zoom in",
            **geo,
        })
        if w >= MIN_RECURSE_W and h >= MIN_RECURSE_H:
            layout_children(n, x + PAD + (4 if accent else 0), y + HEADER, w - 2 * PAD - (4 if accent else 0), h - HEADER - PAD)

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

    # Hotspots: the most likely real open findings in the current view (zoomed subtree), one per function.
    scope = [uv for uv in view.units if focus == ROOT or uv.unit.source_path == node.path
             or uv.unit.source_path.startswith(node.path + "/")]
    ranked = sorted((uv for uv in scope if open_findings(uv)), key=lambda uv: -(unit_score(uv) or 0))[:5]
    hotspots = []
    for uv in ranked:
        s = unit_style(uv, mode, "risk")
        f = open_findings(uv)[0]
        where = uv.unit.source_path.split("/")[-1] if uv.unit.kind == "chunk" else uv.unit.qualified_name
        hotspots.append({"id": uv.unit.unit_id, "label": f"{where}: {f.description}",
                         "badge": ("✔ " if s["proven"] else "") + (f"{int(round(s['score'] * 100))}%" if s["score"] is not None else "?"),
                         "color": s["color"], "ink": s["ink"], "title": _tooltip(uv, s)})

    if color_by == "risk":
        legend = {"title": "Likely a real bug", "low_high": "less → more likely",
                  "scale": [{"color": c, "label": lab} for c, lab in zip(risk["fill"], BIN_LABELS)],
                  "keys": [{"color": risk["fill"][3], "label": "✔ proven (code was run)"},
                           {"color": risk["fill"][3], "cls": "stripes", "label": "striped = not yet proven"},
                           {"color": risk["clean"], "label": "checked, no finding (not a safety claim)"},
                           {"color": risk["unseen"], "border": "1px dashed rgba(127,127,127,.7)", "label": "not checked yet"},
                           {"color": risk["error"], "label": "⚠ error"},
                           {"color": "transparent", "label": "◆ whole-repo lead · ⧉ near-copy"}]}
    else:
        legend = {"title": "Status", "low_high": "",
                  "scale": [], "keys": [{"color": pal[s], "label": f"{s}: {STATUS_LABEL[s]}"} for s in ("U", "P", "I", "S", "R", "X")]}
    return {"rects": rects, "crumbs": crumbs, "height": HEIGHT, "hotspots": hotspots, "legend": legend}


def render(view: RunView, mode: str, focus: str, selected: str | None, key: str, color_by: str = "risk"):
    """Draw the map; returns (selected_unit_id or None, zoom_path or None) for this rerun."""
    result = _component(data=layout(view, mode, focus, selected, color_by), key=key,
                        on_select_change=lambda: None, on_zoom_change=lambda: None)
    return getattr(result, "select", None), getattr(result, "zoom", None)
