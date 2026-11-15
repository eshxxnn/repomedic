"""Deterministic, language-neutral code inventory.

* **Folder walk** (DECISIONS D37): root-level files first, then each folder completed depth-first
  before the next, alphabetical throughout. Language never affects order.
* **Sections** (D38): the nearest ancestor folder with a manifest (package.json, go.mod, ...);
  if a repo has no manifests at all, each top-level folder is a section.
* **Every file gets an outcome** (D39): code → units via python_ast / tree_sitter / chunk
  extractor; everything else is an exclusion with a reason. Nothing is silently skipped.
* Target code is only ever *parsed*, never imported or executed.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .extract import TS_SPECS, RawUnit, extract_chunks, extract_tree_sitter, parser_available
from .extract_python import PyFile, parse_python, resolve_python_links
from .languages import (
    SKIP_DIRS, TEST_DIR_NAMES, VENDORED_DIRS, classify, is_test_file, manifest_toolchain,
)
from .models import CodeUnit, Exclusion, FileRecord, Section, Snapshot

MAX_FILE_BYTES = 1_000_000
MAX_UNRESOLVED_PER_UNIT = 50

SECRET_FILENAME_RE = re.compile(
    r"(^|[_.\-])(secrets?|credentials?|passwords?|api_?keys?|private_?keys?|local_settings)([_.\-]|$)", re.IGNORECASE,
)
SECRET_CONTENT_PATTERNS = {
    "private_key_block": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "llm_api_key": re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{32,}\b"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
}


class IndexError_(ValueError):
    """Raised when the repository path itself is unusable."""


# --------------------------------------------------------------------------- paths


def display_path(root: Path) -> str:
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


@dataclass
class _Candidate:
    path: Path
    rel: str


def _walk(root: Path, include_tests: bool, exclusions: list[Exclusion], manifests: dict[str, list[str]]):
    """os.walk top-down with sorted, pruned dirs = root files first, then folders depth-first, alphabetical."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        d = Path(dirpath)
        rel_dir = d.relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        kept: list[str] = []
        for name in sorted(dirnames):
            p = d / name
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if _is_link(p):
                exclusions.append(Exclusion(path=rel + "/", reason="symlink"))
            elif name in VENDORED_DIRS:
                exclusions.append(Exclusion(path=rel + "/", reason="vendored"))
            elif name.startswith(".") or name in SKIP_DIRS or name.endswith(".egg-info"):
                exclusions.append(Exclusion(path=rel + "/", reason="skipped_dir"))
            elif not include_tests and name in TEST_DIR_NAMES:
                exclusions.append(Exclusion(path=rel + "/", reason="test_code"))
            else:
                kept.append(name)
        dirnames[:] = kept

        found = [n for n in sorted(filenames) if manifest_toolchain(n)]
        if found:
            manifests[rel_dir] = found
        for name in sorted(filenames):
            p = d / name
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if _is_link(p):
                exclusions.append(Exclusion(path=rel, reason="symlink"))
                continue
            if not p.resolve().is_relative_to(root):
                exclusions.append(Exclusion(path=rel, reason="outside_root"))
                continue
            yield _Candidate(p, rel)


def _section_of(rel: str, manifest_dirs: list[str]) -> str:
    parent = PurePosixPath(rel).parent.as_posix()
    parent = "" if parent == "." else parent
    if manifest_dirs:
        best = ""
        for m in manifest_dirs:
            if m == "" or parent == m or parent.startswith(m + "/"):
                if len(m) >= len(best):
                    best = m
        if best or "" in manifest_dirs:
            return best
    return parent.split("/")[0] if parent else ""


# --------------------------------------------------------------------------- main entry


def index_repository(
    repo_root: Path | str, scope_cap: int | None = None, include_tests: bool = False, section: str | None = None,
) -> Snapshot:
    if scope_cap is not None and scope_cap < 1:
        raise IndexError_("scope_cap must be >= 1")
    root = _validate_root(Path(repo_root))
    section = (section or "").strip().strip("/").replace("\\", "/") or None
    exclusions: list[Exclusion] = []
    manifests: dict[str, list[str]] = {}

    # Pass 1: walk + classify + read (walk order is preserved in `files_in_order`).
    files_in_order: list[tuple[_Candidate, str, str, bytes]] = []  # (cand, language, text, raw)
    for cand in _walk(root, include_tests, exclusions, manifests):
        name = PurePosixPath(cand.rel).name
        if not include_tests and is_test_file(name):
            exclusions.append(Exclusion(path=cand.rel, reason="test_code"))
            continue
        if SECRET_FILENAME_RE.search(name) and not name.endswith((".md", ".txt")):
            exclusions.append(Exclusion(path=cand.rel, reason="possible_secret", detail="filename"))
            continue
        size = cand.path.stat().st_size
        with cand.path.open("rb") as fh:
            head = fh.read(8192)
        outcome, value = classify(cand.rel, head)
        if outcome == "excluded":
            exclusions.append(Exclusion(path=cand.rel, reason=value))
            continue
        if size > MAX_FILE_BYTES:
            exclusions.append(Exclusion(path=cand.rel, reason="too_large", detail=f"{size} bytes"))
            continue
        raw = cand.path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            exclusions.append(Exclusion(path=cand.rel, reason="decode_error"))
            continue
        hit = next((n for n, rx in SECRET_CONTENT_PATTERNS.items() if rx.search(text)), None)
        if hit:
            exclusions.append(Exclusion(path=cand.rel, reason="possible_secret", detail=hit))
            continue
        if _looks_minified(text):
            exclusions.append(Exclusion(path=cand.rel, reason="generated", detail="minified/bundled (very long lines)"))
            continue
        files_in_order.append((cand, value, text, raw))

    manifest_dirs = sorted(manifests)

    # Pass 2: extract units per file.
    files: list[FileRecord] = []
    units: list[CodeUnit] = []
    pyfiles: list[PyFile] = []
    py_units_by_node: dict[int, CodeUnit] = {}
    ts_calls: dict[str, list[str]] = {}  # unit_id -> raw call names (non-Python)

    for cand, lang, text, raw in files_in_order:
        rel = cand.rel
        sec = _section_of(rel, manifest_dirs)
        lines = text.splitlines()
        record = FileRecord(source_path=rel, sha256=hashlib.sha256(raw).hexdigest(), line_count=len(lines),
                            language=lang, section=sec)
        raw_units: list[RawUnit] = []
        py_nodes: list = []
        pf: PyFile | None = None
        if lang == "python":
            try:
                pf = parse_python(text, rel)
                record.extractor = "python_ast"
                record.imports = pf.imports
                raw_units = [r for r, _ in pf.raw]
                py_nodes = [n for _, n in pf.raw]
            except SyntaxError as e:
                exclusions.append(Exclusion(path=rel, reason="syntax_error", detail=f"line {e.lineno}: {e.msg}"))
                continue
            except (ValueError, RecursionError, MemoryError) as e:
                exclusions.append(Exclusion(path=rel, reason="parse_error", detail=type(e).__name__))
                continue
        elif lang in TS_SPECS and parser_available(lang):
            try:
                raw_units, record.imports = extract_tree_sitter(raw.removeprefix(b"\xef\xbb\xbf"), lang)
                record.extractor = "tree_sitter"
            except Exception as e:  # noqa: BLE001 - a parser crash must not abort the inventory
                exclusions.append(Exclusion(path=rel, reason="parse_error", detail=f"tree-sitter: {type(e).__name__}"))
                continue
        else:
            record.extractor = "chunk"

        eligible_raw = [r for r in raw_units if not r.exclude_reason]
        if not eligible_raw and record.extractor != "chunk":
            # File with no (non-stub) functions, e.g. a script, migration or config-as-code: chunk it.
            for r in raw_units:
                exclusions.append(Exclusion(path=rel, reason=r.exclude_reason, unit_name=r.qualified_name, detail=f"line {r.def_line}"))
            raw_units, py_nodes = extract_chunks(text), []
            if raw_units:
                record.extractor = "chunk"
        elif record.extractor == "chunk":
            raw_units = extract_chunks(text)

        seen: dict[str, int] = {}
        for i, r in enumerate(raw_units):
            node = py_nodes[i] if py_nodes else None
            if r.exclude_reason:
                exclusions.append(Exclusion(path=rel, reason=r.exclude_reason, unit_name=r.qualified_name, detail=f"line {r.def_line}"))
                continue
            seen[r.qualified_name] = seen.get(r.qualified_name, 0) + 1
            unique = r.qualified_name if seen[r.qualified_name] == 1 else f"{r.qualified_name}@L{r.def_line}"
            src = "\n".join(lines[r.start_line - 1 : r.end_line])
            unit = CodeUnit(
                unit_id=f"{rel}::{unique}", source_path=rel, qualified_name=unique, kind=r.kind, language=lang,
                section=sec, class_name=r.class_name, container_header=r.container_header,
                start_line=r.start_line, def_line=r.def_line, end_line=r.end_line,
                sha256=hashlib.sha256(src.encode("utf-8")).hexdigest(),
            )
            units.append(unit)
            record.unit_ids.append(unit.unit_id)
            if node is not None and pf is not None:
                py_units_by_node[id(node)] = unit
                if seen[r.qualified_name] == 1:
                    if r.class_name:
                        pf.classes.setdefault(r.class_name, {})[r.qualified_name.split(".")[-1]] = unit.unit_id
                    else:
                        pf.top_level[r.qualified_name] = unit.unit_id
            elif r.calls:
                ts_calls[unit.unit_id] = r.calls
        if pf is not None:
            pyfiles.append(pf)
        files.append(record)

    # Pass 3: links. Python: module-aware. Others: name match, same file first, then same section+language.
    resolve_python_links(pyfiles, py_units_by_node, MAX_UNRESOLVED_PER_UNIT)
    _resolve_by_name(units, ts_calls)

    # Section filter (scan one area of the repo); paths stay repo-relative.
    if section:
        in_sec = lambda p: p == section or p.startswith(section + "/")  # noqa: E731
        files = [f for f in files if in_sec(f.source_path)]
        units = [u for u in units if in_sec(u.source_path)]
        exclusions = [e for e in exclusions if in_sec(e.path.rstrip("/"))]

    sections = _build_sections(units, files, manifests)
    selected = [u.unit_id for u in (units[:scope_cap] if scope_cap else units)]
    snap_hasher = hashlib.sha256()
    for f in files:
        snap_hasher.update(f"{f.source_path}:{f.sha256}\n".encode())

    return Snapshot(
        repo_root_display=display_path(root),
        snapshot_hash=snap_hasher.hexdigest(),
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        include_tests=include_tests,
        scope_cap=scope_cap,
        section_filter=section,
        sections=sections,
        files=files,
        units=units,
        selected_unit_ids=selected,
        exclusions=exclusions,
    )


def _looks_minified(text: str) -> bool:
    """Bundled/minified output: a few enormous lines. Hand-written code essentially never looks like this."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    longest = max(len(line) for line in lines)
    avg = sum(len(line) for line in lines) / len(lines)
    return longest > 2000 or (avg > 300 and len(text) > 5000)


def _last_segment(name: str) -> str:
    name = name.split("(")[0].split("<")[0].strip()
    return re.split(r"\.|::|->|:", name)[-1].strip().lstrip("$@&*")


def _resolve_by_name(units: list[CodeUnit], calls: dict[str, list[str]]) -> None:
    by_file: dict[tuple[str, str], list[CodeUnit]] = {}
    by_section: dict[tuple[str, str, str], list[CodeUnit]] = {}
    for u in units:
        if u.kind == "chunk":
            continue
        simple = u.qualified_name.split("@L")[0].split(".")[-1]
        by_file.setdefault((u.source_path, simple), []).append(u)
        by_section.setdefault((u.section, u.language, simple), []).append(u)
    index = {u.unit_id: u for u in units}
    for uid, names in calls.items():
        unit = index[uid]
        links: list[str] = []
        unresolved: list[str] = []
        for raw in names:
            simple = _last_segment(raw)
            if not simple:
                continue
            cands = by_file.get((unit.source_path, simple)) or by_section.get((unit.section, unit.language, simple)) or []
            cands = [c for c in cands if c.unit_id != uid]
            if len(cands) == 1:
                if cands[0].unit_id not in links:
                    links.append(cands[0].unit_id)
            elif raw not in unresolved:
                unresolved.append(raw)
        unit.static_links = links
        unit.unresolved_calls = unresolved[:MAX_UNRESOLVED_PER_UNIT]


def _build_sections(units: list[CodeUnit], files: list[FileRecord], manifests: dict[str, list[str]]) -> list[Section]:
    order: list[str] = []
    for f in files:
        if f.section not in order:
            order.append(f.section)
    out = []
    for sec in order:
        found = manifests.get(sec, [])
        toolchains = [manifest_toolchain(m) for m in found]
        langs = Counter(u.language for u in units if u.section == sec)
        out.append(Section(
            path=sec, manifests=found, toolchain=next((t for t in toolchains if t), None),
            languages=dict(langs.most_common()), unit_count=sum(langs.values()),
        ))
    return out


def read_unit_source(repo_root: Path | str, unit: CodeUnit) -> str:
    """Re-read a unit's source from disk (used by context builder). Path is validated against root."""
    root = _validate_root(Path(repo_root))
    path = (root / unit.source_path).resolve()
    if not path.is_relative_to(root) or _is_link(root / unit.source_path):
        raise IndexError_(f"Unit path escapes repository root: {unit.source_path}")
    lines = path.read_bytes().decode("utf-8-sig").splitlines()
    return "\n".join(lines[unit.start_line - 1 : unit.end_line])
