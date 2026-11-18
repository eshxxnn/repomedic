"""Near-duplicate ("clone") detection with MinHash + locality-sensitive hashing (D72).

Copy-pasted code carries copy-pasted bugs, and copies drift: a fix lands in one copy but not the other.
Two uses:

1. When inspecting a function that has a near-copy elsewhere, the copy is shown as context, so the model
   can notice where the two disagree (one checks for None and the other doesn't, one calls ``send`` and
   the other ``invoke``).
2. Every finding lists the near-copies of its function, so a reviewer knows where else the same bug may live.

How it works, language-agnostically:

* **Normalise:** tokenise the function and replace every identifier with ``ID`` and every literal with
  ``LIT`` (keywords and operators stay). Renamed copies now look identical.
* **Shingle:** the set of all runs of K consecutive tokens. Similar code shares most shingles.
* **MinHash:** compress a shingle set into NUM_PERM numbers. The chance that two sets agree on one
  number equals their Jaccard similarity (|A ∩ B| / |A ∪ B|), so the share of agreeing numbers estimates it.
* **LSH:** split the numbers into bands; two functions become candidates only if a whole band matches.
  That finds near-copies without comparing every pair (n² would be too slow for big repos).
* **Confirm:** candidates are kept only if their exact Jaccard similarity is at least ``THRESHOLD``.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .index import read_unit_source
from .models import CodeUnit, Snapshot

K = 4
NUM_PERM = 64
BANDS = 16  # 16 bands x 4 rows: pairs above ~0.7 similarity almost always collide
THRESHOLD = 0.7  # a copy that lost a guard clause still scores ~0.75; unrelated code ~0.1
MIN_TOKENS = 30  # tiny functions (getters, one-liners) are similar by nature, not copies
_MASK = (1 << 61) - 1

KEYWORDS = set("""
and as assert async await break case catch class const continue def default del delete do elif else
except export extends false finally for from func function go if import in instanceof interface is
lambda let match new nil none not null or pass private protected public raise return self static struct
super switch this throw true try type typeof var void while with yield fn impl pub mut use mod end
""".split())
_TOKEN = re.compile(r"[A-Za-z_$][\w$]*|\d[\w.]*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`|==|!=|<=|>=|=>|->|&&|\|\||[^\s\w]")
_COMMENT = re.compile(r"(#|//)[^\n]*|/\*.*?\*/", re.DOTALL)


def normalise(source: str) -> list[str]:
    out = []
    for tok in _TOKEN.findall(_COMMENT.sub(" ", source)):
        low = tok.lower()
        if low in KEYWORDS:
            out.append(low)
        elif tok[0].isalpha() or tok[0] in "_$":
            out.append("ID")
        elif tok[0].isdigit() or tok[0] in "\"'`":
            out.append("LIT")
        else:
            out.append(tok)
    return out


def shingles(tokens: list[str], k: int = K) -> set[int]:
    return {int.from_bytes(hashlib.blake2b(" ".join(tokens[i:i + k]).encode(), digest_size=8).digest(), "big")
            for i in range(max(0, len(tokens) - k + 1))}


_PARAMS = [((i * 0x9E3779B97F4A7C15) | 1, (i * 0xC2B2AE3D27D4EB4F + 0x165667B1) & _MASK) for i in range(1, NUM_PERM + 1)]


def minhash(sh: set[int]) -> tuple[int, ...]:
    return tuple(min(((a * x + b) & _MASK) for x in sh) for a, b in _PARAMS)


@dataclass
class CloneIndex:
    groups: dict[str, list[tuple[str, float]]] = field(default_factory=dict)  # unit_id -> [(clone unit_id, similarity)]

    def for_unit(self, unit_id: str) -> list[tuple[str, float]]:
        return self.groups.get(unit_id, [])


def build_clones(snapshot: Snapshot, repo_root: Path | str, threshold: float = THRESHOLD) -> CloneIndex:
    root = Path(repo_root)
    sets: dict[str, set[int]] = {}
    for u in snapshot.units:
        if u.kind == "chunk":
            continue
        try:
            toks = normalise(read_unit_source(root, u))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if len(toks) >= MIN_TOKENS:
            sets[u.unit_id] = shingles(toks)
    rows = NUM_PERM // BANDS
    buckets: dict[tuple[int, tuple[int, ...]], list[str]] = defaultdict(list)
    for uid, sh in sets.items():
        sig = minhash(sh)
        for b in range(BANDS):
            buckets[(b, sig[b * rows:(b + 1) * rows])].append(uid)
    candidates: set[tuple[str, str]] = set()
    for ids in buckets.values():
        if 1 < len(ids) <= 50:  # a huge bucket means boilerplate, not copies
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    candidates.add((a, b) if a < b else (b, a))
    idx = CloneIndex()
    found: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for a, b in candidates:
        sa, sb = sets[a], sets[b]
        sim = len(sa & sb) / len(sa | sb)
        if sim >= threshold:
            found[a].append((b, round(sim, 2)))
            found[b].append((a, round(sim, 2)))
    # ties broken by name: set order changes between processes, and the prompt (and its cache key) must not
    idx.groups = {k: sorted(v, key=lambda x: (-x[1], x[0])) for k, v in found.items()}
    return idx


def render_clone(snapshot: Snapshot, repo_root: Path | str, unit: CodeUnit, clones: CloneIndex, numbered, max_chars: int = 3000) -> str | None:
    """Context section showing the most similar near-copy of `unit` (if any)."""
    hits = clones.for_unit(unit.unit_id)
    if not hits:
        return None
    other_id, sim = hits[0]
    other = snapshot.unit(other_id)
    src = read_unit_source(Path(repo_root), other)
    if len(src) > max_chars:
        src = src[:max_chars] + "\n      ... [truncated]"
    more = f" (also similar: {', '.join(i for i, _ in hits[1:4])})" if len(hits) > 1 else ""
    return (f"### NEAR-COPY ELSEWHERE IN THE REPO: {other_id}  ({int(sim * 100)}% similar after renaming){more}\n"
            "Copies often drift: compare it with the target. Where they differ, one of them may be wrong "
            "(report only a defect in the TARGET).\n"
            f"```\n{numbered(src, other.start_line)}\n```")
