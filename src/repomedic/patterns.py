"""Majority-rule mining: learn the repository's own conventions and flag code that breaks them (D71).

Idea (from "Bugs as Deviant Behavior", Engler et al., 2001): a codebase encodes its own rules. If 9 of
10 places that call ``find_user()`` check the result for None, the 10th is suspicious, even though no
single function looks wrong on its own. A model inspecting one function can't see the other nine; a
whole-repo pass can, cheaply and deterministically.

Two rule families:

* **Result checking** (Python, via ``ast``): for ``v = f(...)`` sites, is ``v`` tested (``if v``,
  ``v is None``, ``if not v``, ...) before use? If most sites of ``f`` check it, the unchecked ones are
  deviant.
* **Paired calls** (every language with call extraction): complementary operations such as
  acquire/release, open/close, subscribe/unsubscribe, setInterval/clearInterval. If most functions that
  call the first also call the second, the ones that don't are deviant.

A rule needs enough evidence (``MIN_SUPPORT`` sites) and a clear majority (``MIN_CONFIDENCE``). The output
is a lead with its numbers ("8 of 9 call sites check ..."), never a finding by itself: the model must
still show that the deviation causes wrong behavior.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .models import CodeUnit, Snapshot

MIN_SUPPORT = 3
MIN_CONFIDENCE = 0.75

COMPLEMENTS: dict[str, tuple[str, ...]] = {
    "acquire": ("release",), "lock": ("unlock",), "open": ("close",), "fopen": ("fclose",),
    "connect": ("disconnect", "close"), "begin": ("commit", "rollback", "end"), "start": ("stop", "join", "cancel"),
    "subscribe": ("unsubscribe",), "register": ("unregister",), "attach": ("detach",), "push": ("pop",),
    "malloc": ("free",), "calloc": ("free",), "alloc": ("free", "dealloc"), "create": ("destroy", "close", "delete"),
    "addeventlistener": ("removeeventlistener",), "add_listener": ("remove_listener",), "on": ("off", "removelistener"),
    "settimeout": ("cleartimeout",), "setinterval": ("clearinterval",), "mkdtemp": ("rmtree", "cleanup"),
    "pause": ("resume",), "disable": ("enable",), "save": ("restore",), "enter": ("exit", "leave"),
}


@dataclass
class Lead:
    unit_id: str
    line: int | None
    text: str


@dataclass
class PatternIndex:
    leads: dict[str, list[Lead]] = field(default_factory=lambda: defaultdict(list))
    rules: list[str] = field(default_factory=list)  # human-readable rules that were found (for the journal/debug)

    def for_unit(self, unit_id: str) -> list[Lead]:
        return self.leads.get(unit_id, [])

    def render(self, unit_ids: list[str]) -> str | None:
        rows = [ld for uid in unit_ids for ld in self.for_unit(uid)]
        if not rows:
            return None
        out = ["### REPO PATTERNS (majority rules learned from the whole repository)",
               "Each line compares this code with how the rest of the repository does the same thing. A deviation "
               "is a lead to check, not proof: report it only if it causes wrong behavior a caller can hit."]
        out += [f"  ! {ld.text}" for ld in rows[:10]]
        return "\n".join(out)


def _last(name: str) -> str:
    return name.replace("::", ".").replace("->", ".").split("(")[0].split(".")[-1].strip().lower()


# --------------------------------------------------------------------------- result checking (Python)


def _callee(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def _tests_name(test: ast.AST, name: str) -> bool:
    """True if `test` checks `name` for truthiness / None (directly, negated, or inside and/or)."""
    if isinstance(test, ast.Name) and test.id == name:
        return True
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _tests_name(test.operand, name)
    if isinstance(test, ast.BoolOp):
        return any(_tests_name(v, name) for v in test.values)
    if isinstance(test, ast.Compare):
        sides = [test.left, *test.comparators]
        has_name = any(isinstance(s, ast.Name) and s.id == name for s in sides)
        has_none = any(isinstance(s, ast.Constant) and s.value is None for s in sides)
        return has_name and has_none
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and test.func.id in ("isinstance", "bool", "len", "callable"):
        return any(isinstance(a, ast.Name) and a.id == name for a in test.args)
    return False


def _result_sites(fn: ast.AST) -> list[tuple[str, int, bool]]:
    """[(callee, line, checked)] for `v = callee(...)` where v is later dereferenced."""
    assigns: list[tuple[str, str, int]] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.Call):
            callee = _callee(node.value)
            if callee:
                assigns.append((node.targets[0].id, callee, node.lineno))
    out = []
    for var, callee, line in assigns:
        checked = deref = False
        for node in ast.walk(fn):
            if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)) and getattr(node, "lineno", 0) >= line:
                if _tests_name(node.test, var):
                    checked = True
            elif isinstance(node, ast.BoolOp) and getattr(node, "lineno", 0) >= line and _tests_name(node, var):
                checked = True
            elif isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.value, ast.Name) \
                    and node.value.id == var and getattr(node, "lineno", 0) > line:
                deref = True
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == var:
                deref = True
        if deref or checked:
            out.append((callee, line, checked))
    return out


def _python_result_rules(units: list[CodeUnit], trees: dict[str, ast.Module], idx: PatternIndex) -> None:
    sites: dict[str, list[tuple[str, int, bool]]] = defaultdict(list)
    for u in units:
        tree = trees.get(u.source_path)
        if tree is None or u.kind == "chunk":
            continue
        fn = next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.lineno == u.def_line), None)
        if fn is None:
            continue
        for callee, line, checked in _result_sites(fn):
            sites[callee].append((u.unit_id, line, checked))
    for callee, rows in sites.items():
        if len(rows) < MIN_SUPPORT:
            continue
        n_checked = sum(1 for _, _, c in rows if c)
        conf = n_checked / len(rows)
        if conf < MIN_CONFIDENCE or n_checked == len(rows):
            continue
        idx.rules.append(f"result of {callee}() is checked at {n_checked} of {len(rows)} sites")
        for uid, line, checked in rows:
            if not checked:
                idx.leads[uid].append(Lead(uid, line, f"line {line}: the result of `{callee}()` is used without a None/empty "
                                                       f"check, but {n_checked} of {len(rows)} call sites in this repository "
                                                       f"check it first"))


# --------------------------------------------------------------------------- paired calls (any language)


def _calls_by_unit(snapshot: Snapshot) -> dict[str, set[str]]:
    by_id = {u.unit_id: u for u in snapshot.units}
    out: dict[str, set[str]] = {}
    for u in snapshot.units:
        names = {_last(c) for c in u.unresolved_calls}
        names |= {_last(by_id[link].qualified_name) for link in u.static_links if link in by_id}
        out[u.unit_id] = {n for n in names if n}
    return out


def _pair_rules(snapshot: Snapshot, idx: PatternIndex) -> None:
    calls = _calls_by_unit(snapshot)
    for first, seconds in COMPLEMENTS.items():
        callers = [uid for uid, names in calls.items() if first in names]
        if len(callers) < MIN_SUPPORT:
            continue
        both = [uid for uid in callers if calls[uid] & set(seconds)]
        conf = len(both) / len(callers)
        if conf < MIN_CONFIDENCE or len(both) == len(callers):
            continue
        partner = "/".join(f"{s}()" for s in seconds)
        idx.rules.append(f"{first}() is paired with {partner} in {len(both)} of {len(callers)} functions")
        for uid in callers:
            if uid not in both:
                idx.leads[uid].append(Lead(uid, None, f"this function calls `{first}()` but not {partner}; {len(both)} of "
                                                      f"{len(callers)} functions in this repository that call `{first}()` "
                                                      f"also call {partner}"))


def build_patterns(snapshot: Snapshot, repo_root: Path | str) -> PatternIndex:
    idx = PatternIndex()
    root = Path(repo_root)
    trees: dict[str, ast.Module] = {}
    for f in snapshot.files:
        if f.language == "python" and f.extractor == "python_ast":
            try:
                trees[f.source_path] = ast.parse((root / f.source_path).read_text(encoding="utf-8-sig"))
            except (OSError, SyntaxError, ValueError, RecursionError):
                continue
    _python_result_rules(snapshot.units, trees, idx)
    _pair_rules(snapshot, idx)
    return idx
