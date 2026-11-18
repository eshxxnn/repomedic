"""Unit extractors. Each returns RawUnits for one file; the indexer assigns IDs, hashes and links.

* ``extract_tree_sitter``: function-level units for languages with a rule set in TS_SPECS.
  Parsing only (tree-sitter builds a syntax tree from text; nothing is executed).
* ``extract_chunks``: line-range units for code we can't split into functions, so it is still
  inspected rather than skipped.
* Python uses ``extract_python`` (stdlib ``ast``) in ``extract_python.py``, which gives more
  precise cross-module links. Different precision, same treatment and same traversal order.

Rule for all extractors: functions nested inside another function are part of that unit
(not separate cells); functions inside classes/structs/impls/namespaces are separate units
named ``Container.name``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

CHUNK_LINES = 80
MIN_CHUNK_NONBLANK = 5


@dataclass
class RawUnit:
    qualified_name: str
    kind: str
    start_line: int
    def_line: int
    end_line: int
    class_name: str | None = None
    container_header: str | None = None
    calls: list[str] = field(default_factory=list)  # callee names as written (best effort)
    exclude_reason: str | None = None  # "stub" | "declaration_only" -> excluded, not a unit


@dataclass
class LangSpec:
    functions: frozenset[str]
    containers: frozenset[str] = frozenset()
    calls: frozenset[str] = frozenset()
    imports: frozenset[str] = frozenset()
    anonymous_ok: frozenset[str] = frozenset()  # function node types that may be anonymous (callbacks)


def _s(*a: str) -> frozenset[str]:
    return frozenset(a)


_JS = LangSpec(
    functions=_s("function_declaration", "generator_function_declaration", "method_definition", "arrow_function",
                 "function_expression", "function"),
    containers=_s("class_declaration", "abstract_class_declaration", "class", "internal_module", "module"),
    calls=_s("call_expression", "new_expression"),
    imports=_s("import_statement"),
    anonymous_ok=_s("arrow_function", "function_expression", "function"),
)
TS_SPECS: dict[str, LangSpec] = {
    "javascript": _JS, "typescript": _JS, "tsx": _JS,
    "java": LangSpec(_s("method_declaration", "constructor_declaration", "compact_constructor_declaration"),
                     _s("class_declaration", "interface_declaration", "enum_declaration", "record_declaration"),
                     _s("method_invocation", "object_creation_expression"), _s("import_declaration")),
    "go": LangSpec(_s("function_declaration", "method_declaration"), _s(), _s("call_expression"), _s("import_declaration")),
    "rust": LangSpec(_s("function_item"), _s("impl_item", "trait_item", "mod_item"), _s("call_expression"), _s("use_declaration")),
    "c": LangSpec(_s("function_definition"), _s(), _s("call_expression"), _s("preproc_include")),
    "cpp": LangSpec(_s("function_definition"), _s("namespace_definition", "class_specifier", "struct_specifier"),
                    _s("call_expression"), _s("preproc_include", "using_declaration")),
    "csharp": LangSpec(_s("method_declaration", "constructor_declaration", "local_function_statement", "operator_declaration"),
                       _s("namespace_declaration", "file_scoped_namespace_declaration", "class_declaration",
                          "struct_declaration", "interface_declaration", "record_declaration"),
                       _s("invocation_expression", "object_creation_expression"), _s("using_directive")),
    "ruby": LangSpec(_s("method", "singleton_method"), _s("class", "module"), _s("call")),
    "php": LangSpec(_s("function_definition", "method_declaration"), _s("class_declaration", "trait_declaration", "interface_declaration"),
                    _s("function_call_expression", "member_call_expression", "scoped_call_expression"), _s("namespace_use_declaration")),
    "kotlin": LangSpec(_s("function_declaration"), _s("class_declaration", "object_declaration"), _s("call_expression"), _s("import_header")),
    "swift": LangSpec(_s("function_declaration", "init_declaration"), _s("class_declaration", "protocol_declaration"),
                      _s("call_expression"), _s("import_declaration")),
    "scala": LangSpec(_s("function_definition"), _s("class_definition", "object_definition", "trait_definition"),
                      _s("call_expression"), _s("import_declaration")),
    "bash": LangSpec(_s("function_definition"), _s(), _s("command")),
    "lua": LangSpec(_s("function_declaration"), _s(), _s("function_call")),
    "sql": LangSpec(_s("create_function")),
    "r": LangSpec(_s("function_definition"), _s(), _s("call"), anonymous_ok=_s("function_definition")),
    "objc": LangSpec(_s("method_definition", "function_definition"), _s("class_implementation"), _s("call_expression"), _s("preproc_include")),
    "julia": LangSpec(_s("function_definition"), _s(), _s("call_expression")),
    "zig": LangSpec(_s("function_declaration"), _s(), _s("call_expression")),
    "powershell": LangSpec(_s("function_statement"), _s(), _s("command")),
}

NAME_LEAVES = {"identifier", "field_identifier", "qualified_identifier", "destructor_name", "operator_name",
               "property_identifier", "simple_identifier", "type_identifier", "constant", "name", "function_name"}


@lru_cache(maxsize=None)
def get_parser(language: str):
    from tree_sitter_language_pack import get_parser as _gp

    return _gp(language)


def parser_available(language: str) -> bool:
    try:
        get_parser(language)
        return True
    except Exception:  # noqa: BLE001
        return False


def _text(node, src: bytes) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _first_line(node, src: bytes, max_lines: int = 2) -> str:
    return "\n".join(_text(node, src).splitlines()[:max_lines])


def _declarator_name(node, src: bytes) -> str | None:
    d = node.child_by_field_name("declarator")
    for _ in range(8):
        if d is None:
            return None
        if d.type in NAME_LEAVES:
            return _text(d, src)
        nxt = d.child_by_field_name("declarator")
        if nxt is None:
            nxt = next((c for c in d.named_children if c.type in NAME_LEAVES or "declarator" in c.type), None)
        d = nxt
    return None


def _node_name(node, lang: str, src: bytes) -> str | None:
    n = node.child_by_field_name("name")
    if n is not None:
        name = _text(n, src)
        if lang == "go" and node.type == "method_declaration":
            recv = node.child_by_field_name("receiver")
            types = [c for c in _walk(recv) if c.type == "type_identifier"] if recv is not None else []
            if types:
                return f"{_text(types[-1], src)}.{name}"
        return name
    if lang in ("c", "cpp", "objc"):
        dn = _declarator_name(node, src)
        if dn:
            return dn
    if node.type == "method_definition" and lang == "objc":
        sel = [c for c in node.named_children if c.type in ("identifier", "method_parameter")]
        if sel:
            return _text(sel[0], src).split(":")[0]
    if node.type == "function_statement":  # powershell
        fn = next((c for c in node.named_children if c.type == "function_name"), None)
        if fn is not None:
            return _text(fn, src)
    if node.type == "create_function":  # sql
        ref = next((c for c in node.named_children if c.type == "object_reference"), None)
        if ref is not None:
            return _text(ref, src)
    p = node.parent
    if p is not None:
        if p.type == "variable_declarator":
            nn = p.child_by_field_name("name")
            return _text(nn, src) if nn is not None else None
        if p.type == "pair":
            k = p.child_by_field_name("key")
            return _text(k, src) if k is not None else None
        if p.type in ("assignment_expression", "augmented_assignment_expression", "assignment"):
            left = p.child_by_field_name("left")
            return _text(left, src) if left is not None else None
        if p.type in ("public_field_definition", "field_definition"):
            nn = p.child_by_field_name("name") or p.child_by_field_name("property")
            return _text(nn, src) if nn is not None else None
        if p.type == "binary_operator" and lang == "r":
            lhs = p.child_by_field_name("lhs")
            return _text(lhs, src) if lhs is not None else None
    return None


def _container_name(node, src: bytes) -> str | None:
    for fld in ("name", "type"):
        n = node.child_by_field_name(fld)
        if n is not None:
            return _text(n, src)
    first = next((c for c in node.named_children if c.type in NAME_LEAVES), None)
    return _text(first, src) if first is not None else None


def _walk(node):
    yield node
    for c in node.children:
        yield from _walk(c)


def _body_reason(node) -> str | None:
    body = node.child_by_field_name("body")
    if body is None:
        # Some grammars put the body as an unnamed child (e.g. Ruby methods); treat a single-line
        # definition with no statements as a stub, a signature-only node as a declaration.
        named = [c for c in node.named_children if c.type not in ("comment",)]
        if node.type in ("method", "singleton_method"):
            return "stub" if len(named) <= 2 else None
        if any(c.type in ("compound_statement", "block", "statement_block", "function_body", "do_block") for c in named):
            return None
        if node.type in ("method_declaration", "function_declaration", "function_definition", "function_item"):
            return "declaration_only"
        return None
    stmts = [c for c in body.named_children if c.type not in ("comment", "line_comment", "block_comment")]
    if body.type in ("statement_block", "block", "compound_statement", "constructor_body", "function_body", "declaration_list", "body_statement") and not stmts:
        return "stub"
    return None


def _call_name(node, src: bytes) -> str | None:
    target = node.child_by_field_name("function") or node.child_by_field_name("name") \
        or node.child_by_field_name("method") or node.child_by_field_name("constructor") or node.child_by_field_name("type")
    if target is None:
        target = next(iter(node.named_children), None)
    if target is None:
        return None
    text = _text(target, src).strip()
    if not text or len(text) > 120 or "\n" in text:
        return None
    return text


def extract_tree_sitter(src: bytes, lang: str) -> tuple[list[RawUnit], list[str]]:
    """Return (units incl. excluded stubs, import statements)."""
    spec = TS_SPECS[lang]
    tree = get_parser(lang).parse(src)
    root = tree.root_node
    imports = [_text(c, src).strip() for c in root.children if c.type in spec.imports][:60]
    units: list[RawUnit] = []

    def visit(node, containers: list[tuple[str, str]]):
        for child in node.children:
            if child.type in spec.functions:
                name = _node_name(child, lang, src)
                if name is None:  # e.g. a callback passed at top level: app.get('/x', (req, res) => {...})
                    name = f"<anonymous@L{child.start_point[0] + 1}>"
                cls = ".".join(n for n, _ in containers) or None
                qual = f"{cls}.{name}" if cls and not name.startswith(cls + ".") else name
                calls = []
                for n in _walk(child):
                    if n.type in spec.calls:
                        cn = _call_name(n, src)
                        if cn:
                            calls.append(cn)
                start = child.start_point[0] + 1
                prev = child.prev_named_sibling  # include attached decorators/annotations
                while prev is not None and prev.type in ("decorator", "annotation", "attribute_item", "marker_annotation"):
                    start = prev.start_point[0] + 1
                    prev = prev.prev_named_sibling
                kind = "method" if containers else "function"
                units.append(RawUnit(
                    qualified_name=qual, kind=kind, start_line=start, def_line=child.start_point[0] + 1,
                    end_line=child.end_point[0] + 1, class_name=cls,
                    container_header=containers[-1][1] if containers else None,
                    calls=calls, exclude_reason=_body_reason(child),
                ))
                continue  # nested functions belong to this unit
            if child.type in spec.containers:
                cname = _container_name(child, src) or child.type
                visit(child, containers + [(cname, _first_line(child, src))])
                continue
            visit(child, containers)

    visit(root, [])
    return units, imports


def extract_chunks(text: str) -> list[RawUnit]:
    """Split a file into <= CHUNK_LINES line chunks, preferring to break at blank lines."""
    lines = text.splitlines()
    if sum(1 for line in lines if line.strip()) < MIN_CHUNK_NONBLANK:
        return []
    units: list[RawUnit] = []
    start = 0
    n = len(lines)
    while start < n:
        end = min(start + CHUNK_LINES, n)
        if end < n:
            back = next((i for i in range(end, max(start + CHUNK_LINES // 2, start + 1), -1) if not lines[i - 1].strip()), None)
            end = back or end
        while start < end and not lines[start].strip():
            start += 1
        if start < end:
            last = end
            while last > start and not lines[last - 1].strip():
                last -= 1
            units.append(RawUnit(qualified_name=f"<chunk L{start + 1}-{last}>", kind="chunk",
                                 start_line=start + 1, def_line=start + 1, end_line=last))
        start = end
    return units


def container_spans(src: bytes, lang: str) -> dict[str, tuple[int, int]]:
    """{container qualified name (as used in CodeUnit.class_name): (start_line, end_line)}, 1-based."""
    spec = TS_SPECS.get(lang)
    if spec is None or not spec.containers:
        return {}
    root = get_parser(lang).parse(src).root_node
    spans: dict[str, tuple[int, int]] = {}

    def visit(node, names: list[str]):
        for child in node.children:
            if child.type in spec.functions:
                continue
            if child.type in spec.containers:
                full = names + [_container_name(child, src) or child.type]
                spans.setdefault(".".join(full), (child.start_point[0] + 1, child.end_point[0] + 1))
                visit(child, full)
                continue
            visit(child, names)

    visit(root, [])
    return spans
