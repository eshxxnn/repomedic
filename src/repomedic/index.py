"""Deterministic Python function inventory.

Key property: target code is only ever *parsed* (``ast.parse``), never imported or
executed. Importing a module runs its top-level code, which for an untrusted repo
could do anything. Parsing reads the text and builds a syntax tree, nothing more.

Output is a ``Snapshot``: every eligible function/method (the coverage denominator),
everything we excluded and why, per-unit source hashes, and best-effort one-hop
call links used later to build bounded model context.
"""

from __future__ import annotations

import ast
import builtins
import hashlib
import os
import re
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .models import CodeUnit, Exclusion, FileRecord, Snapshot

SKIP_DIRS = {
    "__pycache__", "node_modules", "venv", "env", "build", "dist", "site-packages",
    "runs", "htmlcov",
}
TEST_DIR_NAMES = {"tests", "test", "testing"}
MAX_FILE_BYTES = 1_000_000
MAX_UNRESOLVED_PER_UNIT = 50

# Filenames that conventionally hold credentials. We refuse to read or send them.
SECRET_FILENAME_RE = re.compile(
    r"(^|_)(secrets?|credentials?|passwords?|api_?keys?|private_?keys?|local_settings)(_|\.py$)",
    re.IGNORECASE,
)
# High-signal credential patterns. A match excludes the whole file so its contents
# are never placed into model context (which leaves the machine).
SECRET_CONTENT_PATTERNS = {
    "private_key_block": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "llm_api_key": re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{32,}\b"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
}
BUILTIN_NAMES = set(dir(builtins))


class IndexError_(ValueError):
    """Raised when the repository path itself is unusable."""


@dataclass
class _ParsedFile:
    rel: str
    module_names: list[str]
    tree: ast.Module
    lines: list[str]
    record: FileRecord
    import_table: dict[str, str] = field(default_factory=dict)  # local alias -> dotted target
    top_level: dict[str, str] = field(default_factory=dict)  # function name -> unit_id
    classes: dict[str, dict[str, str]] = field(default_factory=dict)  # class -> {method -> unit_id}


# --------------------------------------------------------------------------- paths


def display_path(root: Path) -> str:
    """Sanitized path for UI/artifacts: home directory collapsed to '~'."""
    try:
        return "~/" + root.relative_to(Path.home()).as_posix()
    except ValueError:
        return root.as_posix()


def _validate_root(repo_root: Path) -> Path:
    root = Path(repo_root).expanduser()
    if not root.exists():
        raise IndexError_(f"Repository path does not exist: {root}")
    if not root.is_dir():
        raise IndexError_(f"Repository path is not a directory: {root}")
    root = root.resolve()
    if root.parent == root:
        raise IndexError_("Refusing to index a filesystem root.")
    if root == Path.home().resolve():
        raise IndexError_("Refusing to index the whole home directory; pick a repository folder.")
    return root


def _is_link(p: Path) -> bool:
    return p.is_symlink() or p.is_junction()


def _is_test_file(name: str) -> bool:
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def _iter_candidate_files(root: Path, include_tests: bool, exclusions: list[Exclusion]):
    """Walk the tree deterministically, yielding (abs_path, rel_posix) for .py files we may read."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        d = Path(dirpath)
        rel_dir = d.relative_to(root)
        kept: list[str] = []
        for name in sorted(dirnames):
            p = d / name
            rel = (rel_dir / name).as_posix()
            if _is_link(p):
                exclusions.append(Exclusion(path=rel + "/", reason="symlink"))
            elif name.startswith(".") or name in SKIP_DIRS or name.endswith(".egg-info"):
                exclusions.append(Exclusion(path=rel + "/", reason="skipped_dir"))
            elif not include_tests and name in TEST_DIR_NAMES:
                exclusions.append(Exclusion(path=rel + "/", reason="test_code"))
            else:
                kept.append(name)
        dirnames[:] = kept  # prune in place: os.walk will not descend into excluded dirs

        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            p = d / name
            rel = (rel_dir / name).as_posix()
            if _is_link(p):
                exclusions.append(Exclusion(path=rel, reason="symlink"))
                continue
            if not p.resolve().is_relative_to(root):
                exclusions.append(Exclusion(path=rel, reason="outside_root"))
                continue
            if not include_tests and _is_test_file(name):
                exclusions.append(Exclusion(path=rel, reason="test_code"))
                continue
            if SECRET_FILENAME_RE.search(name):
                exclusions.append(Exclusion(path=rel, reason="possible_secret", detail="filename"))
                continue
            size = p.stat().st_size
            if size > MAX_FILE_BYTES:
                exclusions.append(Exclusion(path=rel, reason="too_large", detail=f"{size} bytes"))
                continue
            yield p, rel


def _module_names(rel: str) -> list[str]:
    """'src/pkg/mod.py' -> ['src.pkg.mod', 'pkg.mod']; '__init__.py' maps to its package."""
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []
    names = [".".join(parts)]
    if parts[0] == "src" and len(parts) > 1:
        names.append(".".join(parts[1:]))
    return names


# --------------------------------------------------------------------------- units


def _is_stub(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]  # drop docstring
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


def _collect_functions(node: ast.AST, class_stack: list[str], out: list):
    """Find functions at module/class level (incl. inside if/try blocks).

    We do NOT descend into function bodies: nested functions/closures are part of
    their enclosing unit and are inspected with it.
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            _collect_functions(child, class_stack + [child.name], out)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((child, class_stack))
        elif isinstance(child, ast.stmt) or isinstance(child, (ast.excepthandler, ast.match_case)):
            _collect_functions(child, class_stack, out)


def _import_entries(node: ast.Import | ast.ImportFrom, current_module: str, is_package: bool) -> dict[str, str]:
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
            return table  # relative import escapes the repo; leave unresolved
        pkg_parts = pkg_parts[: len(pkg_parts) - up] if up else pkg_parts
        base = ".".join(pkg_parts + ([base] if base else []))
    for a in node.names:
        if a.name == "*":
            continue
        table[a.asname or a.name] = f"{base}.{a.name}" if base else a.name
    return table


def _walk_outside_functions(node: ast.AST):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield child
        yield from _walk_outside_functions(child)


def _dotted(expr: ast.expr) -> str | None:
    parts: list[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name):
        parts.append(expr.id)
        return ".".join(reversed(parts))
    return None


# --------------------------------------------------------------------------- main entry


def index_repository(repo_root: Path | str, scope_cap: int | None = None, include_tests: bool = False) -> Snapshot:
    if scope_cap is not None and scope_cap < 1:
        raise IndexError_("scope_cap must be >= 1")
    root = _validate_root(Path(repo_root))
    exclusions: list[Exclusion] = []
    parsed: list[_ParsedFile] = []

    for path, rel in _iter_candidate_files(root, include_tests, exclusions):
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            exclusions.append(Exclusion(path=rel, reason="decode_error"))
            continue
        hit = next((name for name, rx in SECRET_CONTENT_PATTERNS.items() if rx.search(text)), None)
        if hit:
            # Record only the pattern name, never the matched value.
            exclusions.append(Exclusion(path=rel, reason="possible_secret", detail=hit))
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # e.g. SyntaxWarning for invalid escapes
                tree = ast.parse(text, filename=rel)
        except SyntaxError as e:
            exclusions.append(Exclusion(path=rel, reason="syntax_error", detail=f"line {e.lineno}: {e.msg}"))
            continue
        except (ValueError, RecursionError, MemoryError) as e:
            exclusions.append(Exclusion(path=rel, reason="parse_error", detail=type(e).__name__))
            continue
        lines = text.splitlines()
        imports = [
            ast.get_source_segment(text, n) or ""
            for n in tree.body
            if isinstance(n, (ast.Import, ast.ImportFrom))
        ]
        record = FileRecord(
            source_path=rel,
            sha256=hashlib.sha256(raw).hexdigest(),
            line_count=len(lines),
            imports=[i for i in imports if i],
        )
        parsed.append(_ParsedFile(rel=rel, module_names=_module_names(rel), tree=tree, lines=lines, record=record))

    # Pass 1: units and per-file symbol tables.
    module_index: dict[str, _ParsedFile] = {}
    unit_nodes: list[tuple[CodeUnit, ast.AST, _ParsedFile]] = []
    for pf in parsed:
        for m in pf.module_names:
            module_index.setdefault(m, pf)
        current = pf.module_names[-1] if pf.module_names else ""
        is_pkg = pf.rel.endswith("__init__.py")
        for n in _walk_outside_functions(pf.tree):  # module-level imports, incl. inside if/try
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                pf.import_table.update(_import_entries(n, current, is_pkg))

        found: list = []
        _collect_functions(pf.tree, [], found)
        seen: dict[str, int] = {}
        for fn, class_stack in found:
            qual = ".".join(class_stack + [fn.name])
            if _is_stub(fn):
                exclusions.append(Exclusion(path=pf.rel, reason="stub", unit_name=qual, detail=f"line {fn.lineno}"))
                continue
            seen[qual] = seen.get(qual, 0) + 1
            unique = qual if seen[qual] == 1 else f"{qual}@L{fn.lineno}"  # e.g. property getter + setter
            start = min([d.lineno for d in fn.decorator_list] + [fn.lineno])
            end = fn.end_lineno or fn.lineno
            src = "\n".join(pf.lines[start - 1 : end])
            is_async = isinstance(fn, ast.AsyncFunctionDef)
            kind = ("async_method" if is_async else "method") if class_stack else ("async_function" if is_async else "function")
            unit = CodeUnit(
                unit_id=f"{pf.rel}::{unique}",
                source_path=pf.rel,
                qualified_name=unique,
                kind=kind,
                class_name=".".join(class_stack) if class_stack else None,
                start_line=start,
                def_line=fn.lineno,
                end_line=end,
                sha256=hashlib.sha256(src.encode("utf-8")).hexdigest(),
            )
            unit_nodes.append((unit, fn, pf))
            pf.record.unit_ids.append(unit.unit_id)
            if seen[qual] == 1:
                if class_stack:
                    pf.classes.setdefault(".".join(class_stack), {})[fn.name] = unit.unit_id
                else:
                    pf.top_level[fn.name] = unit.unit_id
        # Classes without eligible methods still matter for constructor resolution.
        for n in ast.walk(pf.tree):
            if isinstance(n, ast.ClassDef):
                pf.classes.setdefault(n.name, {})

    # Pass 2: best-effort one-hop call links.
    def resolve_in_file(pf: _ParsedFile, rest: list[str]) -> str | None:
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
        for i in range(len(parts) - 1, 0, -1):  # longest module prefix first
            pf = module_index.get(".".join(parts[:i]))
            if pf is not None:
                return resolve_in_file(pf, parts[i:])
        return None

    for unit, fn, pf in unit_nodes:
        local_imports = dict(pf.import_table)
        current = pf.module_names[-1] if pf.module_names else ""
        for n in ast.walk(fn):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                local_imports.update(_import_entries(n, current, pf.rel.endswith("__init__.py")))
        links: list[str] = []
        unresolved: list[str] = []
        for n in ast.walk(fn):
            if not isinstance(n, ast.Call):
                continue
            name = _dotted(n.func)
            if name is None:
                continue
            parts = name.split(".")
            target: str | None = None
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
        unit.unresolved_calls = unresolved[:MAX_UNRESOLVED_PER_UNIT]

    units = [u for u, _, _ in unit_nodes]  # already deterministic: files sorted, defs in source order
    selected = [u.unit_id for u in (units[:scope_cap] if scope_cap else units)]
    snap_hasher = hashlib.sha256()
    for pf in parsed:
        snap_hasher.update(f"{pf.rel}:{pf.record.sha256}\n".encode())

    return Snapshot(
        repo_root_display=display_path(root),
        snapshot_hash=snap_hasher.hexdigest(),
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        include_tests=include_tests,
        scope_cap=scope_cap,
        files=[pf.record for pf in parsed],
        units=units,
        selected_unit_ids=selected,
        exclusions=exclusions,
    )


def read_unit_source(repo_root: Path | str, unit: CodeUnit) -> str:
    """Re-read a unit's source from disk (used by context builder). Path is validated against root."""
    root = _validate_root(Path(repo_root))
    path = (root / unit.source_path).resolve()
    if not path.is_relative_to(root) or _is_link(root / unit.source_path):
        raise IndexError_(f"Unit path escapes repository root: {unit.source_path}")
    lines = path.read_bytes().decode("utf-8-sig").splitlines()
    return "\n".join(lines[unit.start_line - 1 : unit.end_line])
