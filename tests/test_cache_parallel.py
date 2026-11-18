"""Result cache and parallel prefetch (D69)."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from repomedic.engine import ScanConfig, scan_repository
from repomedic.provider import FakeProvider, ProviderLimitReached


def write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def repo_with(tmp_path, n=8) -> Path:
    root = tmp_path / "repo"
    body = "\n\n".join(f"def f{i}(x):\n    \"\"\"Return x plus {i}.\"\"\"\n    return x + {i}" for i in range(n))
    write(root, "m.py", body + "\n\n\ndef caller(x):\n    return f0(x)\n")
    return root


def flag_even(system_prompt, user_prompt, schema):
    name = re.search(r"unit: (\S+)", user_prompt).group(1)
    if name.startswith("f") and int(name[1:]) % 2 == 0:
        n = int(name[1:])
        line = re.search(rf"^\s*(\d+) \|     return x \+ {n}$", user_prompt, re.MULTILINE)
        return {"summary": "s", "hypotheses": [{
            "line_number": int(line.group(1)), "code_snippet": f"return x + {n}", "category": "other", "title": f"flag {name}",
            "trigger": "x=1", "expected_behavior": "a", "predicted_actual_behavior": "b", "oracle_basis": "doc",
            "oracle_source": "docstring", "confidence": "low", "impact": "i", "suggested_fix": "s"}]}
    return {"summary": "fine", "hypotheses": []}


class SlowFake(FakeProvider):
    """Each call sleeps, so parallelism is observable; tracks peak concurrency."""

    def __init__(self, responder, delay=0.05):
        super().__init__(responder)
        self.delay, self.active, self.peak = delay, 0, 0
        self._lock = threading.Lock()

    def call_structured(self, system_prompt, user_prompt, schema):
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.delay)
            return super().call_structured(system_prompt, user_prompt, schema)
        finally:
            with self._lock:
                self.active -= 1


class RealishFake(FakeProvider):
    """Pretends to be a real provider so the cache is used (the cache is never used for fake runs)."""

    kind = "real"
    name = "realish"
    model = "m"


def test_parallel_scan_gives_identical_results_in_order(tmp_path):
    repo = repo_with(tmp_path)
    seq = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "a"), provider=SlowFake(flag_even))
    prov = SlowFake(flag_even)
    par = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "b", parallel=4), provider=prov)
    assert prov.peak > 1  # calls really overlapped
    key = lambda s: [(f.unit_id, f.line_number, f.description) for f in s.read_findings()]  # noqa: E731
    assert key(seq) == key(par) and len(key(par)) == 4
    assert [r.unit_id for r in seq.read_inspections()] == [r.unit_id for r in par.read_inspections()]  # same order
    assert par.read_manifest().completed_units == 9


def test_usage_limit_during_parallel_calls_pauses_cleanly(tmp_path):
    repo = repo_with(tmp_path)

    def responder(system_prompt, user_prompt, schema):
        if "unit: f3" in user_prompt:
            return ProviderLimitReached("You've hit your 5-hour limit")
        return flag_even(system_prompt, user_prompt, schema)

    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "r", parallel=3), provider=SlowFake(responder))
    m = store.read_manifest()
    assert m.status == "aborted" and "usage limit" in m.status_detail
    latest = store.latest_inspections()
    assert [u for u in ("m.py::f0", "m.py::f1", "m.py::f2") if latest[u].inspection_status == "completed"] == \
        ["m.py::f0", "m.py::f1", "m.py::f2"]
    assert m.failed_units == 0  # the cut-off units are "not checked yet", never failed
    again = scan_repository(ScanConfig(repo_path="", resume_run_id=store.run_id, runs_dir=tmp_path / "r", parallel=3),
                            provider=SlowFake(flag_even))
    assert again.read_manifest().status == "completed" and again.read_manifest().completed_units == 9


def test_cache_reuses_identical_prompts_and_never_stale_ones(tmp_path):
    repo = repo_with(tmp_path)
    runs = tmp_path / "runs"
    first = RealishFake(flag_even)
    s1 = scan_repository(ScanConfig(repo_path=repo, runs_dir=runs), provider=first)
    assert first.calls == 9

    second = RealishFake(flag_even)
    s2 = scan_repository(ScanConfig(repo_path=repo, runs_dir=runs), provider=second)
    assert second.calls == 0  # every prompt identical: all answers reused
    assert [(f.unit_id, f.line_number) for f in s1.read_findings()] == [(f.unit_id, f.line_number) for f in s2.read_findings()]
    assert all(r.model_info.get("cache_hit") for r in s2.latest_inspections().values())
    assert s2.read_manifest().usage["phases"]["inspection_cache_hits"]["calls"] == 9

    # Change f0: f0 is re-asked, AND caller (whose prompt shows f0 as a callee) is re-asked too.
    text = (repo / "m.py").read_text(encoding="utf-8").replace("return x + 0", "return x + 0  # changed")
    (repo / "m.py").write_text(text, encoding="utf-8")
    third = RealishFake(flag_even)
    scan_repository(ScanConfig(repo_path=repo, runs_dir=runs), provider=third)
    assert third.calls == 2

    fourth = RealishFake(flag_even)
    scan_repository(ScanConfig(repo_path=repo, runs_dir=runs, use_cache=False), provider=fourth)
    assert fourth.calls == 9  # --no-cache asks again


def test_fake_provider_runs_never_use_the_cache(tmp_path):
    repo = repo_with(tmp_path, n=2)
    runs = tmp_path / "runs"
    scan_repository(ScanConfig(repo_path=repo, runs_dir=runs), provider=FakeProvider(flag_even))
    p = FakeProvider(flag_even)
    scan_repository(ScanConfig(repo_path=repo, runs_dir=runs), provider=p)
    assert p.calls == 3 and not (runs / "_cache").exists()


def test_prompts_are_identical_across_processes(tmp_path):
    """The cache key is the prompt text, so prompts must not depend on hash randomisation (set order)."""
    import os
    import subprocess
    import sys

    src = Path(__file__).resolve().parents[1] / "fixtures" / "facts"
    code = ("import sys, hashlib\n"
            "from repomedic.index import index_repository\nfrom repomedic.context import build_batch_context\n"
            "from repomedic.facts import FactIndex\nfrom repomedic.patterns import build_patterns\n"
            "from repomedic.clones import build_clones\n"
            "p = sys.argv[1]; s = index_repository(p); fi = FactIndex.build(s, p)\n"
            "pi = build_patterns(s, p); ci = build_clones(s, p, threshold=0.3)\n"
            "h = hashlib.sha256()\n"
            "for u in s.units: h.update(build_batch_context(s, p, [u], fi, patterns=pi, clones=ci).text.encode())\n"
            "print(h.hexdigest())\n")
    outs = set()
    for seed in ("1", "2", "3"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        outs.add(subprocess.run([sys.executable, "-c", code, str(src)], capture_output=True, text=True, env=env,
                                check=True).stdout.strip())
    assert len(outs) == 1
