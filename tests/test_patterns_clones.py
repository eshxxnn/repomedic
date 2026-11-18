"""Majority-rule mining (D71) and near-copy detection (D72)."""
from __future__ import annotations

from pathlib import Path

from repomedic.clones import build_clones, minhash, normalise, shingles
from repomedic.context import build_batch_context
from repomedic.engine import ScanConfig, scan_repository
from repomedic.index import index_repository
from repomedic.patterns import build_patterns
from repomedic.provider import FakeProvider


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


USERS = '''
def find_user(db, uid):
    return db.get(uid)


def show(db, uid):
    u = find_user(db, uid)
    if u is None:
        return "?"
    return u.name


def email(db, uid):
    u = find_user(db, uid)
    if not u:
        return ""
    return u.email


def age(db, uid):
    u = find_user(db, uid)
    return u.age if u else 0


def banner(db, uid):
    u = find_user(db, uid)
    return "Hello " + u.name
'''

LOCKS = '''
def a(lock, q):
    lock.acquire()
    q.append(1)
    lock.release()


def b(lock, q):
    lock.acquire()
    q.pop()
    lock.release()


def c(lock, q):
    lock.acquire()
    q.clear()
    lock.release()


def d(lock, q):
    lock.acquire()
    return q[0]
'''


def test_result_check_majority_flags_the_unchecked_site(tmp_path):
    write(tmp_path, "users.py", USERS)
    snap = index_repository(tmp_path)
    idx = build_patterns(snap, tmp_path)
    assert any("find_user" in r and "3 of 4" in r for r in idx.rules)
    leads = idx.for_unit("users.py::banner")
    assert leads and "3 of 4 call sites" in leads[0].text and leads[0].line is not None
    assert not idx.for_unit("users.py::show") and not idx.for_unit("users.py::age")


def test_paired_call_majority_flags_missing_release(tmp_path):
    write(tmp_path, "locks.py", LOCKS)
    snap = index_repository(tmp_path)
    idx = build_patterns(snap, tmp_path)
    assert [ld.unit_id for leads in idx.leads.values() for ld in leads] == ["locks.py::d"]
    assert "acquire()" in idx.for_unit("locks.py::d")[0].text and "3 of 4" in idx.for_unit("locks.py::d")[0].text


def test_no_rule_without_enough_evidence(tmp_path):
    write(tmp_path, "m.py", "def a(l):\n    l.acquire()\n    l.release()\n\n\ndef b(l):\n    l.acquire()\n    return 1\n")
    assert build_patterns(index_repository(tmp_path), tmp_path).rules == []  # 2 sites < MIN_SUPPORT


def test_patterns_reach_the_prompt(tmp_path):
    write(tmp_path, "users.py", USERS)
    snap = index_repository(tmp_path)
    ctx = build_batch_context(snap, tmp_path, [snap.unit("users.py::banner")], patterns=build_patterns(snap, tmp_path))
    assert "REPO PATTERNS" in ctx.text and "3 of 4 call sites" in ctx.text


# --------------------------------------------------------------------------- clones

ORIGINAL = '''
def total_price(items, discount):
    """Sum item prices and apply a percentage discount."""
    total = 0
    for item in items:
        if item.price is None:
            continue
        total += item.price * item.quantity
    if discount:
        total = total - total * discount / 100
    return round(total, 2)
'''
RENAMED = ORIGINAL.replace("total_price", "order_sum").replace("items", "lines").replace("total", "acc") \
    .replace("discount", "pct").replace("if item.price is None:\n            continue\n", "")
DIFFERENT = '''
def parse_header(raw):
    """Split an HTTP header line into a name and a value."""
    name, _, value = raw.partition(":")
    name = name.strip().lower()
    if not name:
        raise ValueError("empty header name")
    return name, value.strip()
'''


def test_normalisation_makes_renamed_copies_identical():
    assert normalise("def f(a, b):\n    return a + 1") == normalise("def g(x, y):\n    return x + 2")


def test_minhash_estimates_similarity():
    a, b = shingles(normalise(ORIGINAL)), shingles(normalise(RENAMED))
    exact = len(a & b) / len(a | b)
    est = sum(x == y for x, y in zip(minhash(a), minhash(b))) / 64
    assert abs(exact - est) < 0.2


def test_renamed_drifted_copy_is_found_unrelated_code_is_not(tmp_path):
    write(tmp_path, "a.py", ORIGINAL)
    write(tmp_path, "b.py", RENAMED)
    write(tmp_path, "c.py", DIFFERENT)
    snap = index_repository(tmp_path)
    idx = build_clones(snap, tmp_path)
    assert [c for c, _ in idx.for_unit("a.py::total_price")] == ["b.py::order_sum"]
    assert idx.for_unit("c.py::parse_header") == []


def test_copy_shown_in_prompt_and_listed_on_findings(tmp_path):
    write(tmp_path, "a.py", ORIGINAL)
    write(tmp_path, "b.py", RENAMED)
    snap = index_repository(tmp_path)
    ctx = build_batch_context(snap, tmp_path, [snap.unit("b.py::order_sum")], clones=build_clones(snap, tmp_path))
    assert "NEAR-COPY ELSEWHERE IN THE REPO: a.py::total_price" in ctx.text

    def responder(system_prompt, user_prompt, schema):
        if "unit: order_sum" in user_prompt:
            return {"summary": "s", "hypotheses": [{
                "line_number": 6, "code_snippet": "acc += item.price * item.quantity", "category": "null_or_none_handling",
                "title": "None price crashes", "trigger": "price=None", "expected_behavior": "skipped",
                "predicted_actual_behavior": "TypeError", "oracle_basis": "the copy skips None", "oracle_source": "other",
                "confidence": "medium", "impact": "crash", "suggested_fix": "skip None prices"}]}
        return {"summary": "fine", "hypotheses": []}

    store = scan_repository(ScanConfig(repo_path=tmp_path, runs_dir=tmp_path / "runs"), provider=FakeProvider(responder))
    f = store.read_findings()[0]
    assert any(n.startswith("near-copies that may share this bug: a.py::total_price") for n in f.validation_notes)
