"""Bounded, dependency-aware context for one code unit.

The model never browses the repo. For each function we assemble a small package,
in priority order, until a character budget is reached:

1. the target function, with real line numbers (always included)
2. the file's import statements
3. module-level constants/assignments the target actually references
4. for methods: the class header, docstring, class attributes and ``__init__``
5. one-hop callees (functions the target calls), with line numbers
6. a few callers (show how the function is used, i.e. its de-facto contract)
7. a list of calls we could not resolve, so the model knows what it can't see

Everything sent is recorded (``contexts/<context_id>.txt``) so a reviewer can see
exactly what the model saw when it made a claim.
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .index import read_unit_source
from .models import CodeUnit, Snapshot

DEFAULT_BUDGET_CHARS = 24_000  # roughly 6k tokens
MAX_TARGET_CHARS = 12_000
MAX_SECTION_CHARS = 4_000
MAX_CALLERS = 3
FENCE = {"python": "python", "javascript": "javascript", "typescript": "typescript", "tsx": "tsx", "java": "java",
         "go": "go", "rust": "rust", "c": "c", "cpp": "cpp", "csharp": "csharp", "ruby": "ruby", "php": "php",
         "kotlin": "kotlin", "swift": "swift", "scala": "scala", "bash": "bash", "lua": "lua", "sql": "sql"}


@dataclass
class ContextPackage:
    context_id: str
    unit_id: str
    text: str
    included: list[str] = field(default_factory=list)  # section labels actually included
    omitted: list[str] = field(default_factory=list)  # sections dropped for budget
    target_truncated: bool = False


def _numbered(source: str, first_line: int) -> str:
    return "\n".join(f"{first_line + i:>5} | {line}" for i, line in enumerate(source.splitlines()))


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n      ... [truncated for context budget]", True


def _file_lines(root: Path, rel: str) -> list[str]:
    path = (root / rel).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"path escapes root: {rel}")
    return path.read_bytes().decode("utf-8-sig").splitlines()


_DOC_LINE = re.compile(r"^\s*(//|/\*|\*|#(?!!)|--|///|\"\"\"|''')")


def leading_doc(lines: list[str], unit: CodeUnit, max_lines: int = 40) -> tuple[int, list[str]]:
    """The comment block directly above a unit (JSDoc, Javadoc, ///, Ruby/shell #, ...).

    In most languages the documentation of a function sits ABOVE it, outside the unit's lines, so
    without this the inspector would never see the strongest oracle. Python docstrings are inside the
    function and need nothing extra. Returns (first line number, lines); empty when there is none.
    """
    if unit.kind == "chunk" or unit.language == "python":
        return unit.start_line, []
    doc: list[str] = []
    i = unit.start_line - 2
    while i >= 0 and len(doc) < max_lines and _DOC_LINE.match(lines[i]):
        doc.insert(0, lines[i])
        i -= 1
    return unit.start_line - len(doc), doc


def _module_constants(tree: ast.Module, lines: list[str], target_node: ast.AST) -> list[str]:
    used = {n.id for n in ast.walk(target_node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    out = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if names & used:
                seg = "\n".join(lines[node.lineno - 1 : (node.end_lineno or node.lineno)])
                out.append(_numbered(seg, node.lineno))
    return out


def _find_node(tree: ast.Module, unit: CodeUnit):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.lineno == unit.def_line:
            return n
    return None


def _class_header(tree: ast.Module, lines: list[str], unit: CodeUnit) -> str | None:
    """Class line, docstring, class-level attributes and __init__ (if the target isn't __init__)."""
    if not unit.class_name:
        return None
    innermost = unit.class_name.split(".")[-1]
    for cls in ast.walk(tree):
        if not (isinstance(cls, ast.ClassDef) and cls.name == innermost):
            continue
        if not (cls.lineno <= unit.def_line <= (cls.end_lineno or 0)):
            continue
        parts: list[str] = []
        head_start = min([d.lineno for d in cls.decorator_list] + [cls.lineno])
        parts.append(_numbered("\n".join(lines[head_start - 1 : cls.lineno]), head_start))
        for stmt in cls.body:
            is_doc = isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
            is_attr = isinstance(stmt, (ast.Assign, ast.AnnAssign))
            is_init = isinstance(stmt, ast.FunctionDef) and stmt.name in ("__init__", "__post_init__") and stmt.lineno != unit.def_line
            if is_doc or is_attr or is_init:
                start = min([d.lineno for d in getattr(stmt, "decorator_list", [])] + [stmt.lineno])
                parts.append(_numbered("\n".join(lines[start - 1 : (stmt.end_lineno or stmt.lineno)]), start))
        others = [
            f"{s.name}(...)" for s in cls.body
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.lineno != unit.def_line
            and s.name not in ("__init__", "__post_init__")
        ]
        if others:
            parts.append("      # other methods in this class: " + ", ".join(others))
        return "\n".join(parts)
    return None


def build_bounded_context(
    snapshot: Snapshot, repo_root: Path | str, unit: CodeUnit, budget_chars: int = DEFAULT_BUDGET_CHARS
) -> ContextPackage:
    root = Path(repo_root).resolve()
    lines = _file_lines(root, unit.source_path)
    is_py = unit.language == "python" and unit.kind != "chunk"
    tree = ast.parse("\n".join(lines)) if is_py else None  # parse only; never import
    node = _find_node(tree, unit) if tree is not None else None
    file_rec = next(f for f in snapshot.files if f.source_path == unit.source_path)
    fence = FENCE.get(unit.language, "")

    included: list[str] = []
    omitted: list[str] = []
    sections: list[str] = []
    used = 0

    target_src, truncated = _clip(read_unit_source(root, unit), MAX_TARGET_CHARS)
    doc_start, doc = leading_doc(lines, unit)  # doc comment above the function (non-Python languages)
    shown = "\n".join(doc + [target_src]) if doc else target_src
    what = "TARGET CODE CHUNK (part of a file with no function-level split)" if unit.kind == "chunk" else "TARGET FUNCTION"
    target = (
        f"### {what}  (inspect this one)\n"
        f"file: {unit.source_path}\nlanguage: {unit.language}\nunit: {unit.qualified_name}  lines {unit.start_line}-{unit.end_line}\n"
        f"```{fence}\n{_numbered(shown, doc_start)}\n```"
    )
    sections.append(target)
    used += len(target)
    included.append("target")

    def add(label: str, body: str | None) -> None:
        nonlocal used
        if not body:
            return
        body, _ = _clip(body, MAX_SECTION_CHARS)
        if used + len(body) > budget_chars:
            omitted.append(label)
            return
        sections.append(body)
        used += len(body)
        included.append(label)

    if file_rec.imports:
        add("imports", f"### IMPORTS in {unit.source_path}\n```{fence}\n" + "\n".join(file_rec.imports) + "\n```")
    if node is not None:
        consts = _module_constants(tree, lines, node)
        if consts:
            add("module_constants", "### MODULE-LEVEL NAMES USED BY TARGET\n```python\n" + "\n".join(consts) + "\n```")
    header = _class_header(tree, lines, unit) if tree is not None else unit.container_header
    if header:
        add("class_context", f"### ENCLOSING CONTAINER {unit.class_name}\n```{fence}\n{header}\n```")

    by_id = {u.unit_id: u for u in snapshot.units}
    for link in unit.static_links:
        callee = by_id.get(link)
        if callee is None:
            continue
        src = read_unit_source(root, callee)
        add(f"callee:{link}", f"### CALLEE {link}  (called by target)\n```{FENCE.get(callee.language, '')}\n{_numbered(src, callee.start_line)}\n```")

    callers = [u for u in snapshot.units if unit.unit_id in u.static_links][:MAX_CALLERS]
    for caller in callers:
        src = read_unit_source(root, caller)
        add(f"caller:{caller.unit_id}", f"### CALLER {caller.unit_id}  (calls target)\n```{FENCE.get(caller.language, '')}\n{_numbered(src, caller.start_line)}\n```")

    if unit.unresolved_calls:
        add("unresolved", "### CALLS NOT SHOWN (external, dynamic or unresolved)\n" + ", ".join(unit.unresolved_calls))

    text = "\n\n".join(sections)
    cid = "ctx-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return ContextPackage(context_id=cid, unit_id=unit.unit_id, text=text, included=included, omitted=omitted, target_truncated=truncated)


# --------------------------------------------------------------------------- batches (D65)

MAX_BATCH_UNITS = 8
MAX_BATCH_LINES = 300
BATCH_NEIGHBOUR_BUDGET = 16_000  # chars for context beyond the targets themselves
MAX_BATCH_CALLERS = 8


def plan_batches(units: list[CodeUnit], max_units: int = MAX_BATCH_UNITS, max_lines: int = MAX_BATCH_LINES) -> list[list[CodeUnit]]:
    """Group consecutive units that share a file and container (class, or the file's free functions).

    Order is preserved (the folder-walk order), so batching never changes WHAT is inspected or in
    which order, only how many functions share one model call. Chunks are always alone.
    ``max_units=1`` reproduces one call per function.
    """
    batches: list[list[CodeUnit]] = []
    cur: list[CodeUnit] = []
    cur_lines = 0
    for u in units:
        n = u.end_line - u.start_line + 1
        same = bool(cur) and u.kind != "chunk" and cur[0].kind != "chunk" and \
            (u.source_path, u.class_name) == (cur[0].source_path, cur[0].class_name)
        if same and len(cur) < max_units and cur_lines + n <= max_lines:
            cur.append(u)
            cur_lines += n
            continue
        if cur:
            batches.append(cur)
        cur, cur_lines = [u], n
    if cur:
        batches.append(cur)
    return batches


@dataclass
class BatchContext:
    context_id: str
    text: str
    refs: dict[str, str]  # "T1" -> unit_id
    included: list[str] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    truncated: list[str] = field(default_factory=list)  # unit_ids whose source was clipped


def _class_header_excluding(tree, lines, unit: CodeUnit, target_lines: set[int]) -> str | None:
    """Like _class_header, but never repeats code that is itself a target in this batch."""
    if not unit.class_name:
        return None
    innermost = unit.class_name.split(".")[-1]
    for cls in ast.walk(tree):
        if not (isinstance(cls, ast.ClassDef) and cls.name == innermost and cls.lineno <= unit.def_line <= (cls.end_lineno or 0)):
            continue
        head_start = min([d.lineno for d in cls.decorator_list] + [cls.lineno])
        parts = [_numbered("\n".join(lines[head_start - 1 : cls.lineno]), head_start)]
        others = []
        for stmt in cls.body:
            is_doc = isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
            is_fn = isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_fn and stmt.lineno in target_lines:
                continue
            if is_doc or isinstance(stmt, (ast.Assign, ast.AnnAssign)) or (is_fn and stmt.name in ("__init__", "__post_init__")):
                start = min([d.lineno for d in getattr(stmt, "decorator_list", [])] + [stmt.lineno])
                parts.append(_numbered("\n".join(lines[start - 1 : (stmt.end_lineno or stmt.lineno)]), start))
            elif is_fn:
                others.append(f"{stmt.name}(...)")
        if others:
            parts.append("      # other methods in this class (not shown): " + ", ".join(others))
        return "\n".join(parts)
    return None


def build_batch_context(snapshot: Snapshot, repo_root: Path | str, units: list[CodeUnit], facts=None,
                        neighbour_budget: int = BATCH_NEIGHBOUR_BUDGET, patterns=None, clones=None) -> BatchContext:
    """One prompt context for several targets from the same file and container.

    Shared material (imports, constants, class header, facts) is sent once; callees and callers
    outside the batch are de-duplicated. Every target is always included in full (up to
    MAX_TARGET_CHARS each); only the surrounding material competes for the budget.
    """
    root = Path(repo_root).resolve()
    first = units[0]
    lines = _file_lines(root, first.source_path)
    is_py = first.language == "python" and first.kind != "chunk"
    tree = ast.parse("\n".join(lines)) if is_py else None
    file_rec = next(f for f in snapshot.files if f.source_path == first.source_path)
    fence = FENCE.get(first.language, "")
    batch_ids = {u.unit_id for u in units}
    target_lines = {u.def_line for u in units}

    refs: dict[str, str] = {}
    target_blocks, truncated = [], []
    for i, u in enumerate(units, 1):
        ref = f"T{i}"
        refs[ref] = u.unit_id
        src, cut = _clip(read_unit_source(root, u), MAX_TARGET_CHARS)
        doc_start, doc = leading_doc(lines, u)  # doc comment above the function (non-Python languages)
        if doc:
            src = "\n".join(doc + [src])
        if cut:
            truncated.append(u.unit_id)
        what = "code chunk (part of a file with no function-level split)" if u.kind == "chunk" else u.kind.replace("_", " ")
        target_blocks.append(f"### TARGET {ref}  (inspect this one)\nunit: {u.qualified_name}  lines {u.start_line}-{u.end_line}  ({what})\n"
                             f"```{fence}\n{_numbered(src, doc_start)}\n```")

    header = (f"### FILE {first.source_path}  (language: {first.language})\n"
              f"{len(units)} target(s) to inspect: " + ", ".join(f"{r} = {snapshot.unit(uid).qualified_name}" for r, uid in refs.items()))
    sections: list[str] = [header]
    included, omitted = ["targets"], []
    used = 0

    def add(label: str, body: str | None, limit: int = MAX_SECTION_CHARS) -> None:
        nonlocal used
        if not body:
            return
        body, _ = _clip(body, limit)
        if used + len(body) > neighbour_budget:
            omitted.append(label)
            return
        sections.append(body)
        used += len(body)
        included.append(label)

    if file_rec.imports:
        add("imports", f"### IMPORTS in {first.source_path}\n```{fence}\n" + "\n".join(file_rec.imports) + "\n```")
    if tree is not None:
        consts: list[str] = []
        for u in units:
            node = _find_node(tree, u)
            if node is not None:
                consts += [c for c in _module_constants(tree, lines, node) if c not in consts]
        if consts:
            add("module_constants", "### MODULE-LEVEL NAMES USED BY THE TARGETS\n```python\n" + "\n".join(consts) + "\n```")
    if first.class_name:
        hdr = _class_header_excluding(tree, lines, first, target_lines) if tree is not None else first.container_header
        if hdr:
            add("class_context", f"### ENCLOSING CONTAINER {first.class_name}\n```{fence}\n{hdr}\n```")
        cf = facts.for_unit(first) if facts is not None else None
        if cf is not None:
            focus = {u.qualified_name.split(".")[-1].split("@")[0] for u in units}
            add("facts", facts.render(cf, focus), limit=6_000)

    if patterns is not None:
        add("patterns", patterns.render([u.unit_id for u in units]), limit=3_000)
    pre_end = len(sections)  # shared material goes before the targets, neighbours after
    if clones is not None:
        from .clones import render_clone

        for u in units:
            add(f"clone:{u.unit_id}", render_clone(snapshot, root, u, clones, _numbered), limit=3_500)
    by_id = {u.unit_id: u for u in snapshot.units}
    shown: set[str] = set()
    for ref, uid in refs.items():
        for link in by_id[uid].static_links:
            callee = by_id.get(link)
            if callee is None or link in batch_ids or link in shown:
                continue
            shown.add(link)
            src = read_unit_source(root, callee)
            add(f"callee:{link}", f"### CALLEE {link}  (called by {ref})\n```{FENCE.get(callee.language, '')}\n"
                                  f"{_numbered(src, callee.start_line)}\n```")
    callers_added = 0
    for ref, uid in refs.items():
        callers = [u for u in snapshot.units if uid in u.static_links and u.unit_id not in batch_ids and u.unit_id not in shown]
        for caller in callers[:MAX_CALLERS]:
            if callers_added >= MAX_BATCH_CALLERS:
                break
            shown.add(caller.unit_id)
            callers_added += 1
            src = read_unit_source(root, caller)
            add(f"caller:{caller.unit_id}", f"### CALLER {caller.unit_id}  (calls {ref})\n```{FENCE.get(caller.language, '')}\n"
                                            f"{_numbered(src, caller.start_line)}\n```")
    unresolved = sorted({c for u in units for c in u.unresolved_calls})
    if unresolved:
        add("unresolved", "### CALLS NOT SHOWN (external, dynamic or unresolved)\n" + ", ".join(unresolved))

    text = "\n\n".join(sections[:pre_end] + target_blocks + sections[pre_end:])
    cid = "ctx-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return BatchContext(context_id=cid, text=text, refs=refs, included=included, omitted=omitted, truncated=truncated)
