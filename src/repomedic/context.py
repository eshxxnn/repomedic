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
    what = "TARGET CODE CHUNK (part of a file with no function-level split)" if unit.kind == "chunk" else "TARGET FUNCTION"
    target = (
        f"### {what}  (inspect this one)\n"
        f"file: {unit.source_path}\nlanguage: {unit.language}\nunit: {unit.qualified_name}  lines {unit.start_line}-{unit.end_line}\n"
        f"```{fence}\n{_numbered(target_src, unit.start_line)}\n```"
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
