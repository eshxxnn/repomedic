"""Python extractor using the stdlib ``ast`` (parse only, never import).

Same unit rules as the tree-sitter extractor, but Python gets module-aware call resolution
(imports, relative imports, aliases, ``self.method``, ``Class()`` → ``__init__``), because the
Python verification harness also depends on module paths.
"""

from __future__ import annotations

import ast
import builtins
import warnings
from dataclasses import dataclass, field

from .extract import RawUnit

BUILTIN_NAMES = set(dir(builtins))


@dataclass
class PyFile:
    rel: str
    module_names: list[str]
    tree: ast.Module
    imports: list[str]
    raw: list[tuple[RawUnit, ast.AST]] = field(default_factory=list)
    import_table: dict[str, str] = field(default_factory=dict)
    top_level: dict[str, str] = field(default_factory=dict)  # name -> unit_id (filled by indexer)
    classes: dict[str, dict[str, str]] = field(default_factory=dict)  # class -> {method -> unit_id}


def module_names(rel: str) -> list[str]:
    """'src/pkg/mod.py' -> ['src.pkg.mod', 'pkg.mod']; '__init__.py' maps to its package."""
    parts = rel[: -len(rel.rsplit(".", 1)[-1]) - 1].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []
    names = [".".join(parts)]
    if parts[0] == "src" and len(parts) > 1:
        names.append(".".join(parts[1:]))
    return names


def _is_stub(fn) -> bool:
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    if not body:
        return True
    if len(body) != 1:
        return False
    s = body[0]
    if isinstance(s, ast.Pass):
        return True
    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
        return True
    if isinstance(s, ast.Raise) and s.exc is not None:
        exc = s.exc.func if isinstance(s.exc, ast.Call) else s.exc
        return isinstance(exc, ast.Name) and exc.id == "NotImplementedError"
    return False


def _collect(node, class_stack: list[str], out: list) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            _collect(child, class_stack + [child.name], out)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((child, class_stack))  # nested functions stay inside this unit
        elif isinstance(child, ast.stmt) or isinstance(child, (ast.excepthandler, ast.match_case)):
            _collect(child, class_stack, out)


def walk_outside_functions(node):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield child
        yield from walk_outside_functions(child)


def import_entries(node, current_module: str, is_package: bool) -> dict[str, str]:
    table: dict[str, str] = {}
    if isinstance(node, ast.Import):
        for a in node.names:
            if a.asname:
                table[a.asname] = a.name
            else:
                head = a.name.split(".")[0]
                table[head] = head
        return table
    base = node.module or ""
    if node.level:
        pkg_parts = current_module.split(".") if current_module else []
        if not is_package:
            pkg_parts = pkg_parts[:-1]
        up = node.level - 1
        if up > len(pkg_parts):
            return table
        pkg_parts = pkg_parts[: len(pkg_parts) - up] if up else pkg_parts
        base = ".".join(pkg_parts + ([base] if base else []))
    for a in node.names:
        if a.name == "*":
            continue
        table[a.asname or a.name] = f"{base}.{a.name}" if base else a.name
    return table


def dotted(expr) -> str | None:
    parts: list[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name):
        parts.append(expr.id)
        return ".".join(reversed(parts))
    return None


def parse_python(text: str, rel: str) -> PyFile:
    """Raises SyntaxError / ValueError / RecursionError on unparsable input."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(text, filename=rel)
    imports = [ast.get_source_segment(text, n) or "" for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    pf = PyFile(rel=rel, module_names=module_names(rel), tree=tree, imports=[i for i in imports if i])
    current = pf.module_names[-1] if pf.module_names else ""
    is_pkg = rel.endswith("__init__.py")
    for n in walk_outside_functions(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            pf.import_table.update(import_entries(n, current, is_pkg))
    found: list = []
    _collect(tree, [], found)
    for fn, class_stack in found:
        qual = ".".join(class_stack + [fn.name])
        start = min([d.lineno for d in fn.decorator_list] + [fn.lineno])
        is_async = isinstance(fn, ast.AsyncFunctionDef)
        kind = ("async_method" if is_async else "method") if class_stack else ("async_function" if is_async else "function")
        pf.raw.append((RawUnit(
            qualified_name=qual, kind=kind, start_line=start, def_line=fn.lineno, end_line=fn.end_lineno or fn.lineno,
            class_name=".".join(class_stack) if class_stack else None,
            exclude_reason="stub" if _is_stub(fn) else None,
        ), fn))
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef):
            pf.classes.setdefault(n.name, {})
    return pf


def resolve_python_links(pyfiles: list[PyFile], units_by_node: dict[int, object], max_unresolved: int = 50) -> None:
    """Fill static_links / unresolved_calls on Python CodeUnits (keyed by id(ast node))."""
    module_index: dict[str, PyFile] = {}
    for pf in pyfiles:
        for m in pf.module_names:
            module_index.setdefault(m, pf)

    def resolve_in_file(pf: PyFile, rest: list[str]) -> str | None:
        if len(rest) == 1:
            if rest[0] in pf.top_level:
                return pf.top_level[rest[0]]
            if rest[0] in pf.classes:
                return pf.classes[rest[0]].get("__init__")
        if len(rest) == 2 and rest[0] in pf.classes:
            return pf.classes[rest[0]].get(rest[1])
        return None

    def resolve_dotted(full: str) -> str | None:
        parts = full.split(".")
        for i in range(len(parts) - 1, 0, -1):
            pf = module_index.get(".".join(parts[:i]))
            if pf is not None:
                return resolve_in_file(pf, parts[i:])
        return None

    for pf in pyfiles:
        current = pf.module_names[-1] if pf.module_names else ""
        for raw, fn in pf.raw:
            unit = units_by_node.get(id(fn))
            if unit is None:
                continue
            local_imports = dict(pf.import_table)
            for n in ast.walk(fn):
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    local_imports.update(import_entries(n, current, pf.rel.endswith("__init__.py")))
            links: list[str] = []
            unresolved: list[str] = []
            for n in ast.walk(fn):
                if not isinstance(n, ast.Call):
                    continue
                name = dotted(n.func)
                if name is None:
                    continue
                parts = name.split(".")
                if parts[0] in ("self", "cls") and unit.class_name and len(parts) == 2:
                    target = pf.classes.get(unit.class_name, {}).get(parts[1])
                elif parts[0] in local_imports:
                    target = resolve_dotted(".".join([local_imports[parts[0]]] + parts[1:]))
                else:
                    target = resolve_in_file(pf, parts)
                if target and target != unit.unit_id:
                    if target not in links:
                        links.append(target)
                elif target is None and not (len(parts) == 1 and parts[0] in BUILTIN_NAMES):
                    if name not in unresolved:
                        unresolved.append(name)
            unit.static_links = links
            unit.unresolved_calls = unresolved[:max_unresolved]
