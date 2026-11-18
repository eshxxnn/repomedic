"""Per-phase time/token metering (D63)."""
from __future__ import annotations

from pathlib import Path

from repomedic import metrics
from repomedic.engine import ScanConfig, scan_repository
from repomedic.provider import FakeProvider

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dev"


def test_model_calls_go_to_the_current_phase():
    m = metrics.Meter()
    with metrics.metering(m):
        metrics.record_model_call({"duration_s": 2.0, "input_tokens": 100, "cache_read_tokens": 60, "output_tokens": 10})
        with metrics.phase("verification"):
            metrics.record_model_call({"duration_s": 1.0, "input_tokens": 50, "output_tokens": 5})
            metrics.record_seconds("sandbox", 4.0)
    d = m.to_dict()["phases"]
    assert d["inspection"]["calls"] == 1 and d["inspection"]["cache_read_tokens"] == 60
    assert d["verification_model"]["input_tokens"] == 50 and d["sandbox"]["seconds"] == 4.0


def test_no_active_meter_is_a_no_op():
    metrics.record_model_call({"duration_s": 1.0, "input_tokens": 5})
    metrics.record_seconds("sandbox", 1.0)
    assert metrics.current() is None


def test_round_trip_keeps_totals_for_resume():
    m = metrics.Meter()
    m.add("inspection", seconds=3, input_tokens=10)
    m.wall_seconds = 20
    again = metrics.Meter.from_dict(m.to_dict())
    again.add("inspection", seconds=1, input_tokens=5)
    d = again.to_dict()
    assert d["phases"]["inspection"]["calls"] == 2 and d["phases"]["inspection"]["input_tokens"] == 15
    assert d["wall_seconds"] == 20 and d["other_seconds"] == 16


def test_report_formats_rows():
    m = metrics.Meter()
    m.add("inspection", seconds=90, input_tokens=1000, cache_read_tokens=500, output_tokens=100)
    m.wall_seconds = 120
    text = "\n".join(metrics.format_report(m.to_dict()))
    assert "Inspection (model)" in text and "1m30s" in text and "50%" in text and "Everything else" in text


def test_scan_writes_usage_into_the_manifest(tmp_path):
    store = scan_repository(ScanConfig(repo_path=FIXTURE, runs_dir=tmp_path / "runs", max_units=3),
                            provider=FakeProvider(lambda s, u, sc: {"summary": "fine", "hypotheses": []}))
    usage = store.read_manifest().usage
    assert usage["phases"]["inspection"]["calls"] == 3  # default: one call per function
    assert usage["wall_seconds"] >= 0 and "other_seconds" in usage
