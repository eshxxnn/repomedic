"""Where a run's time and tokens go (D63).

A ``Meter`` keeps one bucket per phase:

* ``inspection``          model calls that read code and propose bugs
* ``verification_model``  model calls that design / repair / judge experiments
* ``sandbox``             Docker containers running experiments (wall-clock)
* ``dependency_setup``    building or pulling the cached dependency images
* ``workspace``           copying the repo into a throwaway folder for an experiment

plus the run's total wall-clock time, so "everything else" (indexing, bookkeeping, waiting) is
visible as the remainder instead of being silently missing.

The meter is found through context variables, so the provider and the sandbox can report what they
spent without every function in between having to pass a meter along. With no active meter
(e.g. replay, doctor, unit tests) reporting is a no-op.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field

PHASES = ("inspection", "inspection_cache_hits", "verification_model", "sandbox", "dependency_setup", "workspace")
TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")


@dataclass
class Bucket:
    calls: int = 0
    seconds: float = 0.0
    input_tokens: int = 0  # all input, including cached
    cache_read_tokens: int = 0  # input served from the prompt cache (cheaper, faster)
    cache_write_tokens: int = 0  # input written into the cache
    output_tokens: int = 0
    notional_cost_usd: float = 0.0


@dataclass
class Meter:
    buckets: dict[str, Bucket] = field(default_factory=lambda: {p: Bucket() for p in PHASES})
    wall_seconds: float = 0.0  # summed over every attempt (a resumed run adds to it)
    _started: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    # ---------------------------------------------------------------- wall clock
    def start(self) -> None:
        self._started = time.monotonic()

    def checkpoint(self) -> None:
        """Fold elapsed wall time into the total (called whenever the manifest is written)."""
        if self._started is not None:
            now = time.monotonic()
            self.wall_seconds += now - self._started
            self._started = now

    # ---------------------------------------------------------------- recording
    def add(self, phase: str, seconds: float = 0.0, calls: int = 1, **tokens) -> None:
        with self._lock:  # parallel model calls report from worker threads
            self._add(phase, seconds, calls, **tokens)

    def _add(self, phase: str, seconds: float = 0.0, calls: int = 1, **tokens) -> None:
        b = self.buckets.setdefault(phase, Bucket())
        b.calls += calls
        b.seconds += float(seconds or 0.0)
        for k in (*TOKEN_FIELDS, "notional_cost_usd"):
            if tokens.get(k):
                setattr(b, k, getattr(b, k) + tokens[k])

    # ---------------------------------------------------------------- persistence
    def to_dict(self) -> dict:
        d = {"wall_seconds": round(self.wall_seconds, 2), "phases": {}}
        for name, b in self.buckets.items():
            row = asdict(b)
            row["seconds"] = round(row["seconds"], 2)
            row["notional_cost_usd"] = round(row["notional_cost_usd"], 6)
            d["phases"][name] = row
        measured = sum(b.seconds for n, b in self.buckets.items())
        d["other_seconds"] = round(max(0.0, self.wall_seconds - measured), 2)
        d["note"] = ("phase seconds are summed per call; when work runs in parallel they can add up to more than "
                     "the wall-clock time")
        return d

    @classmethod
    def from_dict(cls, d: dict | None) -> "Meter":
        m = cls()
        if not d:
            return m
        m.wall_seconds = float(d.get("wall_seconds") or 0.0)
        for name, row in (d.get("phases") or {}).items():
            m.buckets[name] = Bucket(**{k: v for k, v in row.items() if k in Bucket.__dataclass_fields__})
        return m


_meter: ContextVar[Meter | None] = ContextVar("repomedic_meter", default=None)
_phase: ContextVar[str] = ContextVar("repomedic_phase", default="inspection")


@contextmanager
def metering(meter: Meter):
    token = _meter.set(meter)
    try:
        yield meter
    finally:
        _meter.reset(token)


@contextmanager
def phase(name: str):
    token = _phase.set(name)
    try:
        yield
    finally:
        _phase.reset(token)


def activate(meter: Meter):
    """Make ``meter`` the active one; returns a token for ``deactivate``."""
    return _meter.set(meter)


def deactivate(token) -> None:
    _meter.reset(token)


def current() -> Meter | None:
    return _meter.get()


def record_model_call(model_info: dict) -> None:
    """Called by providers after every model call. The bucket follows the current phase."""
    m = _meter.get()
    if m is None:
        return
    bucket = "verification_model" if _phase.get() == "verification" else "inspection"
    m.add(bucket, seconds=model_info.get("duration_s") or 0.0,
          input_tokens=model_info.get("input_tokens") or 0,
          cache_read_tokens=model_info.get("cache_read_tokens") or 0,
          cache_write_tokens=model_info.get("cache_write_tokens") or 0,
          output_tokens=model_info.get("output_tokens") or 0,
          notional_cost_usd=model_info.get("notional_cost_usd") or 0.0)


def record_seconds(bucket: str, seconds: float) -> None:
    m = _meter.get()
    if m is not None:
        m.add(bucket, seconds=seconds)


@contextmanager
def timed(bucket: str):
    """Time a block into a bucket (one call)."""
    t0 = time.monotonic()
    try:
        yield
    finally:
        record_seconds(bucket, time.monotonic() - t0)


def estimate_from_records(inspection_infos: list[dict], started_at: str | None, finished_at: str | None) -> dict:
    """Rebuild a partial report for runs made before the meter existed (inspection calls only)."""
    from datetime import datetime

    m = Meter()
    seen_batches: set[str] = set()
    for info in inspection_infos:
        if info.get("batch_id"):  # one call shared by several functions: count it once
            if info["batch_id"] in seen_batches:
                continue
            seen_batches.add(info["batch_id"])
        m.add("inspection", seconds=info.get("duration_s") or 0.0, input_tokens=info.get("input_tokens") or 0,
              output_tokens=info.get("output_tokens") or 0, notional_cost_usd=info.get("notional_cost_usd") or 0.0)
    if started_at and finished_at:
        m.wall_seconds = (datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds()
    d = m.to_dict()
    d["estimated"] = ("run made before usage metering: only inspection calls were recorded; verification, sandbox "
                      "and setup time are inside 'Everything else'")
    return d


def format_report(usage: dict) -> list[str]:
    """Plain-text table for the CLI."""
    if not usage or not usage.get("phases"):
        return ["(no usage recorded for this run)"]
    wall = usage.get("wall_seconds") or 0.0
    labels = {"inspection": "Inspection (model)", "verification_model": "Verification (model)",
              "sandbox": "Sandbox runs (Docker)", "dependency_setup": "Dependency images", "inspection_cache_hits": "Reused (cache hits)",
              "workspace": "Workspace copies"}
    lines = [f"{'phase':<24}{'calls':>7}{'time':>10}{'share':>7}{'tokens in':>12}{'cached':>8}{'tokens out':>12}"]
    for name, row in usage["phases"].items():
        if not row.get("calls"):
            continue
        share = f"{100 * row['seconds'] / wall:.0f}%" if wall else "-"
        cached = (f"{100 * row['cache_read_tokens'] / row['input_tokens']:.0f}%" if row.get("input_tokens") else "-")
        if usage.get("estimated"):
            cached = "?"  # older runs didn't record cache hits
        tok_in = f"{row['input_tokens']:,}" if row.get("input_tokens") else "-"
        tok_out = f"{row['output_tokens']:,}" if row.get("output_tokens") else "-"
        lines.append(f"{labels.get(name, name):<24}{row['calls']:>7}{_dur(row['seconds']):>10}{share:>7}"
                     f"{tok_in:>12}{cached:>8}{tok_out:>12}")
    other = usage.get("other_seconds") or 0.0
    lines.append(f"{'Everything else':<24}{'':>7}{_dur(other):>10}{(f'{100 * other / wall:.0f}%' if wall else '-'):>7}")
    lines.append(f"{'Total (wall clock)':<24}{'':>7}{_dur(wall):>10}")
    if usage.get("estimated"):
        lines.append(f"note: {usage['estimated']}")
    return lines


def _dur(s: float) -> str:
    s = int(round(s))
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"
