"""Repo fact index (D64): deterministic facts the model can't see from one function.

A model reading one method at a time can't know that ``self.handler`` is only ever assigned in
``connect()``, or that a stored callback is never called anywhere in the repository. Those are
facts about the WHOLE class / repo, and a parser can compute them exactly (within its limits), so
we compute them once and hand them to the model as leads.

Per class we build a field table:

    field -> written in [methods], read in [methods], called in [methods],
             declared at class level?, set during construction?, used outside the class?

and derive warnings with simple set arithmetic:

* **read before it is guaranteed to be set** (dynamic languages): read in m(), never set during
  construction (constructor + the methods it calls) nor declared at class level, but assigned in
  some other method -> calling m() before that method may fail.
* **never assigned**: read in the class, never assigned in the class or a known base class, and no
  unknown base class or dynamic attribute magic that could explain it.
* **stored but never used**: assigned in the class, never read or called in the class, and the
  name appears nowhere else in the scanned repository (e.g. a callback that is never invoked).

Python uses the stdlib ``ast`` (precise). JavaScript/TypeScript, Ruby and PHP use receiver
patterns (``this.x``, ``@x``, ``$this->x``) inside each method plus tree-sitter class spans.
Statically-typed languages (Java, C#, Go, Rust, ...) are not covered: their fields are usually
accessed without a receiver and the compiler already catches most of these problems.

Facts are leads, not proof: dynamic code (setattr, reflection, mixins) can defeat any parser, so
the prompt says so, and nothing here becomes a finding by itself.
"""

from __future__ import annotations

import ast
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .extract import container_spans, parser_available
from .models import CodeUnit, Snapshot

INIT_NAMES = {
    "python": {"__init__", "__new__", "__post_init__", "setUp", "setup_method", "__attrs_post_init__"},
    "javascript": {"constructor"}, "typescript": {"constructor"}, "tsx": {"constructor"},
    "ruby": {"initialize"}, "php": {"__construct"},
}
RECEIVER = {  # field access patterns inside a method body; group 1 = field name
    "javascript": r"\bthis\.(#?[A-Za-z_$][\w$]*)", "typescript": r"\bthis\.(#?[A-Za-z_$][\w$]*)",
    "tsx": r"\bthis\.(#?[A-Za-z_$][\w$]*)", "ruby": r"(?<![@\w])@([A-Za-z_]\w*)", "php": r"\$this->([A-Za-z_]\w*)",
}
SUPPORTED = {"python", *RECEIVER}
_ASSIGN_AFTER = re.compile(r"\s*(?:=(?!=|>)|\+=|-=|\*=|/=|%=|\|\|=|&&=|\?\?=|\|=|&=|<<=|>>=|\*\*=|\+\+|--)")
_CALL_AFTER = re.compile(r"\s*(?:\?\.)?\(")
_WORD = re.compile(r"[A-Za-z_$][\w$]*")
MAX_FIELDS_SHOWN = 25
MAX_WARNINGS = 12


@dataclass
class FieldFacts:
    name: str
    written_in: set[str] = field(default_factory=set)
    read_in: set[str] = field(default_factory=set)
    called_in: set[str] = field(default_factory=set)
    updated_in: set[str] = field(default_factory=set)  # x += ... : reads the old value before writing
    declared: bool = False  # class-level declaration / attribute / constructor-parameter property


@dataclass
class ClassFacts:
    file: str
    name: str
    language: str
    bases: list[str] = field(default_factory=list)
    unknown_bases: list[str] = field(default_factory=list)  # not found in the scanned repo
    methods: list[str] = field(default_factory=list)
    init_methods: set[str] = field(default_factory=set)  # constructor + methods it calls (transitively)
    fields: dict[str, FieldFacts] = field(default_factory=dict)
    dynamic: bool = False  # setattr / __getattr__ / __dict__ / method_missing / __get: attributes may appear by magic
    span: tuple[int, int] = (0, 0)  # first and last line of the class
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- Python (ast)


class _PyMethodScan(ast.NodeVisitor):
    def __init__(self, fields: dict[str, FieldFacts], method: str, selfname: str):
        self.fields, self.method, self.selfname = fields, method, selfname
        self.self_calls: set[str] = set()
        self.dynamic = False

    def _f(self, name: str) -> FieldFacts:
        return self.fields.setdefault(name, FieldFacts(name))

    def _is_self(self, node) -> bool:
        return isinstance(node, ast.Name) and node.id == self.selfname

    def visit_Call(self, node: ast.Call):
        fn = node.func
        if isinstance(fn, ast.Attribute) and self._is_self(fn.value):
            self._f(fn.attr).called_in.add(self.method)
            self.self_calls.add(fn.attr)
            for a in node.args:
                self.visit(a)
            for k in node.keywords:
                self.visit(k.value)
            return
        if isinstance(fn, ast.Name) and fn.id in ("setattr", "getattr", "delattr", "hasattr", "vars") and node.args \
                and self._is_self(node.args[0]):
            if fn.id == "setattr":
                self.dynamic = True
            if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                f = self._f(node.args[1].value)
                (f.written_in if fn.id in ("setattr", "delattr") else f.read_in).add(self.method)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        if self._is_self(node.value):
            if node.attr == "__dict__":
                self.dynamic = True
            f = self._f(node.attr)
            (f.written_in if isinstance(node.ctx, (ast.Store, ast.Del)) else f.read_in).add(self.method)
            return
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign):
        t = node.target
        if isinstance(t, ast.Attribute) and self._is_self(t.value):
            f = self._f(t.attr)
            f.read_in.add(self.method)
            f.written_in.add(self.method)
            f.updated_in.add(self.method)
            self.visit(node.value)
            return
        self.generic_visit(node)


def _python_classes(rel: str, text: str) -> list[ClassFacts]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    out: list[ClassFacts] = []

    def visit(node, prefix: list[str]):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                out.append(_python_class(rel, child, ".".join(prefix + [child.name])))
                visit(child, prefix + [child.name])
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue  # classes defined inside functions belong to that function
            else:
                visit(child, prefix)

    visit(tree, [])
    return out


def _python_class(rel: str, cls: ast.ClassDef, qual: str) -> ClassFacts:
    start = min([d.lineno for d in cls.decorator_list] + [cls.lineno])
    cf = ClassFacts(file=rel, name=qual, language="python", span=(start, cls.end_lineno or cls.lineno),
                    bases=[b for b in (ast.unparse(x) for x in cls.bases) if b not in ("object",)])
    calls_by_method: dict[str, set[str]] = {}
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            cf.methods.append(stmt.name)
            decos = {ast.unparse(d) for d in stmt.decorator_list}
            if stmt.name in ("__getattr__", "__getattribute__", "__setattr__"):
                cf.dynamic = True
            if "staticmethod" in decos or not stmt.args.args:
                continue
            selfname = stmt.args.args[0].arg
            scan = _PyMethodScan(cf.fields, stmt.name, selfname)
            for s in stmt.body:
                scan.visit(s)
            cf.dynamic |= scan.dynamic
            calls_by_method[stmt.name] = scan.self_calls
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for t in targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        cf.fields.setdefault(n.id, FieldFacts(n.id)).declared = True
        elif isinstance(stmt, ast.ClassDef):
            cf.fields.setdefault(stmt.name, FieldFacts(stmt.name)).declared = True
    # __slots__ / methods are names, not data that must be assigned
    for m in cf.methods:
        cf.fields.setdefault(m, FieldFacts(m)).declared = True
    cf.init_methods = _closure(INIT_NAMES["python"] & set(cf.methods), calls_by_method)
    return cf


def _closure(start: set[str], calls: dict[str, set[str]], depth: int = 3) -> set[str]:
    seen = set(start)
    frontier = set(start)
    for _ in range(depth):
        nxt = {c for m in frontier for c in calls.get(m, set()) if c in calls and c not in seen}
        if not nxt:
            break
        seen |= nxt
        frontier = nxt
    return seen


# --------------------------------------------------------------------------- receiver languages


def _receiver_classes(rel: str, text: str, lang: str, units: list[CodeUnit]) -> list[ClassFacts]:
    if not parser_available(lang):
        return []
    try:
        spans = container_spans(text.encode("utf-8"), lang)
    except Exception:  # noqa: BLE001 - a parser crash only costs us facts
        return []
    lines = text.splitlines()
    rx = re.compile(RECEIVER[lang])
    by_class: dict[str, list[CodeUnit]] = defaultdict(list)
    for u in units:
        if u.class_name and u.class_name in spans:
            by_class[u.class_name].append(u)
    out = []
    for cname, members in by_class.items():
        start, end = spans[cname]
        cf = ClassFacts(file=rel, name=cname, language=lang, span=(start, end))
        header = lines[start - 1] if start - 1 < len(lines) else ""
        m = re.search(r"\b(?:extends|<)\s*([A-Z][\w.:]*)", header)
        if m:
            cf.bases = [m.group(1)]
        calls_by_method: dict[str, set[str]] = {}
        method_lines: set[int] = set()
        for u in members:
            short = u.qualified_name.split(".")[-1].split("@")[0]
            cf.methods.append(short)
            body = lines[u.start_line - 1 : u.end_line]
            method_lines.update(range(u.start_line, u.end_line + 1))
            calls_by_method[short] = set()
            for line in body:
                for mt in rx.finditer(line):
                    f = cf.fields.setdefault(mt.group(1), FieldFacts(mt.group(1)))
                    rest = line[mt.end():]
                    if _CALL_AFTER.match(rest):
                        f.called_in.add(short)
                        calls_by_method[short].add(mt.group(1))
                    elif _ASSIGN_AFTER.match(rest):
                        f.written_in.add(short)
                        if re.match(r"\s*(?:\+=|-=|\*=|/=|%=|\|=|&=|\+\+|--)", rest):  # read-modify-write
                            f.read_in.add(short)
                            f.updated_in.add(short)
                        elif re.match(r"\s*(?:\|\|=|&&=|\?\?=)", rest):  # x ||= v is safe when x is unset
                            f.read_in.add(short)
                    else:
                        f.read_in.add(short)
            if short in INIT_NAMES[lang]:  # TS constructor parameter properties: constructor(private x: T)
                sig = " ".join(body[:3])
                for pm in re.finditer(r"\b(?:private|public|protected|readonly)\s+(?:readonly\s+)?(\w+)", sig):
                    cf.fields.setdefault(pm.group(1), FieldFacts(pm.group(1))).declared = True
        # anything named in the class body outside methods counts as declared (conservative)
        for ln in range(start, end + 1):
            if ln not in method_lines and ln - 1 < len(lines):
                for w in _WORD.findall(lines[ln - 1]):
                    if w in cf.fields:
                        cf.fields[w].declared = True
        for meth in cf.methods:
            cf.fields.setdefault(meth, FieldFacts(meth)).declared = True
        if lang == "ruby":  # attr_accessor :x defines x (and @x) -- treat as declared
            body_text = "\n".join(lines[start - 1 : end])
            for am in re.finditer(r"attr_(?:accessor|reader|writer)\s+([^\n]+)", body_text):
                for sym in re.findall(r":(\w+)", am.group(1)):
                    cf.fields.setdefault(sym, FieldFacts(sym)).declared = True
            cf.dynamic = "method_missing" in cf.methods or "instance_variable_set" in body_text
        if lang == "php":
            cf.dynamic = "__get" in cf.methods or "__set" in cf.methods
        cf.init_methods = _closure(INIT_NAMES[lang] & set(cf.methods), calls_by_method)
        out.append(cf)
    return out


# --------------------------------------------------------------------------- index


class FactIndex:
    def __init__(self) -> None:
        self.classes: dict[tuple[str, str], ClassFacts] = {}  # (file, class qualified name) -> facts
        self.word_counts: Counter[str] = Counter()  # identifier -> occurrences across all scanned files
        self.by_short_name: dict[str, list[ClassFacts]] = defaultdict(list)

    @classmethod
    def build(cls, snapshot: Snapshot, repo_root: Path | str) -> "FactIndex":
        root = Path(repo_root)
        idx = cls()
        units_by_file: dict[str, list[CodeUnit]] = defaultdict(list)
        for u in snapshot.units:
            units_by_file[u.source_path].append(u)
        texts: dict[str, str] = {}
        for f in snapshot.files:
            try:
                texts[f.source_path] = (root / f.source_path).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            idx.word_counts.update(_WORD.findall(texts[f.source_path]))
        for f in snapshot.files:
            text = texts.get(f.source_path)
            if text is None or f.language not in SUPPORTED:
                continue
            found = (_python_classes(f.source_path, text) if f.language == "python"
                     else _receiver_classes(f.source_path, text, f.language, units_by_file[f.source_path]))
            for cf in found:
                idx.classes[(cf.file, cf.name)] = cf
                idx.by_short_name[cf.name.split(".")[-1]].append(cf)
        for cf in idx.classes.values():
            idx._derive(cf, texts.get(cf.file, ""))
        return idx

    def _resolve_bases(self, cf: ClassFacts, depth: int = 4) -> tuple[list[ClassFacts], list[str]]:
        known, unknown, todo, seen = [], [], list(cf.bases), set()
        while todo and depth:
            depth -= 1
            nxt = []
            for b in todo:
                short = re.split(r"[.:]", b)[-1].split("[")[0]
                if short in seen:
                    continue
                seen.add(short)
                cands = self.by_short_name.get(short, [])
                if len(cands) == 1:
                    known.append(cands[0])
                    nxt += cands[0].bases
                else:
                    unknown.append(b)  # external library class or ambiguous name
            todo = nxt
        return known, unknown

    def _derive(self, cf: ClassFacts, file_text: str) -> None:
        bases, cf.unknown_bases = self._resolve_bases(cf)
        inherited_set = set()  # fields any known base declares or sets during ITS construction
        inherited_any = set()  # fields a known base assigns anywhere / declares / defines as methods
        for b in bases:
            for name, bf in b.fields.items():
                if bf.declared or bf.written_in & b.init_methods:
                    inherited_set.add(name)
                if bf.declared or bf.written_in or bf.called_in:
                    inherited_any.add(name)
        lo, hi = cf.span
        self_occurrences = Counter(_WORD.findall("\n".join(file_text.splitlines()[lo - 1 : hi])))
        warnings: list[tuple[int, str]] = []
        dunder = re.compile(r"^__\w+__$")
        for f in cf.fields.values():
            if dunder.match(f.name) or f.declared:
                continue
            uses = sorted(f.read_in | f.called_in)
            set_during_init = bool(f.written_in & cf.init_methods) or f.name in inherited_set
            # 1) read/called, assigned only outside construction
            if uses and f.written_in and not set_during_init and not cf.dynamic and cf.init_methods:
                outside = sorted(set(uses) - (f.written_in - f.updated_in))
                if outside:
                    warnings.append((0, f"`{f.name}` is used in {_ms(outside)} but only assigned in "
                                        f"{_ms(f.written_in)}, not during construction ({_ms(cf.init_methods)}); "
                                        f"calling {_ms(outside[:1])} first may fail"
                                        + (f" (unless an external base class {', '.join(cf.unknown_bases)} sets it)"
                                           if cf.unknown_bases else "")))
            # 2) never assigned at all
            elif uses and not f.written_in and f.name not in inherited_any and not cf.unknown_bases and not cf.dynamic:
                warnings.append((1, f"`{f.name}` is used in {_ms(uses)} but never assigned in this class"
                                    + (" or its base classes" if cf.bases else "")))
            # 3) stored but never used anywhere
            if f.written_in and not uses:
                elsewhere = self.word_counts[f.name] - self_occurrences[f.name]
                if elsewhere == 0:
                    warnings.append((2, f"`{f.name}` is assigned in {_ms(f.written_in)} but never read or called "
                                        f"anywhere in the scanned repository"))
        cf.warnings = [w for _, w in sorted(warnings, key=lambda x: x[0])][:MAX_WARNINGS]

    # ------------------------------------------------------------------ queries
    def for_unit(self, unit: CodeUnit) -> ClassFacts | None:
        return self.classes.get((unit.source_path, unit.class_name)) if unit.class_name else None

    def render(self, cf: ClassFacts, focus_methods: set[str] | None = None) -> str:
        """Plain-text facts block for the prompt. Fields touched by the focus methods come first."""
        prefix = "self" if cf.language == "python" else {"ruby": "@", "php": "$this->"}.get(cf.language, "this")
        sep = "" if prefix in ("@", "$this->") else "."
        rows = []
        data_fields = [f for f in cf.fields.values()
                       if f.written_in or f.read_in or (f.called_in and f.name not in cf.methods)]
        focus = focus_methods or set()
        data_fields.sort(key=lambda f: (not ((f.written_in | f.read_in | f.called_in) & focus), f.name))
        for f in data_fields[:MAX_FIELDS_SHOWN]:
            parts = []
            if f.declared:
                parts.append("declared at class level")
            if f.written_in:
                parts.append(f"set in {_ms(f.written_in)}")
            if f.read_in:
                parts.append(f"read in {_ms(f.read_in)}")
            if f.called_in:
                parts.append(f"called in {_ms(f.called_in)}")
            rows.append(f"- {prefix}{sep}{f.name}: " + "; ".join(parts))
        if len(data_fields) > MAX_FIELDS_SHOWN:
            rows.append(f"- ... {len(data_fields) - MAX_FIELDS_SHOWN} more fields not shown")
        out = [f"### FACTS ABOUT {cf.name} (computed by static analysis of the whole class and repository)",
               "These are exact for ordinary code but can miss dynamic tricks (setattr, reflection, mixins, "
               "framework magic). Treat them as leads to check against the code, not as proof."]
        if cf.bases:
            out.append("Base classes: " + ", ".join(cf.bases)
                       + (f" (not in the scanned repo: {', '.join(cf.unknown_bases)})" if cf.unknown_bases else ""))
        if cf.init_methods:
            out.append("Runs during construction: " + _ms(cf.init_methods))
        if cf.warnings:
            out.append("Possible problems found by these facts:")
            out += [f"  ! {w}" for w in cf.warnings]
        if rows:
            out.append("Field usage:")
            out += rows
        return "\n".join(out)


def _ms(names) -> str:
    names = sorted(names)
    shown = ", ".join(f"{n}()" for n in names[:6])
    return shown + (f" and {len(names) - 6} more" if len(names) > 6 else "")
