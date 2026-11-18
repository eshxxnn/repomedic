"""Finding score (D73): prior ranking, logistic fit, calibration command."""
from __future__ import annotations

import json
import random
from pathlib import Path

from typer.testing import CliRunner

from repomedic.cli import app
from repomedic.engine import ScanConfig, scan_repository
from repomedic.models import Finding
from repomedic.provider import FakeProvider
from repomedic.scoring import FEATURES, Model, brier, features, fit


def finding(**kw) -> Finding:
    base = dict(finding_id="f-1", unit_id="m.py::f", unit_sha256="x", snapshot_hash="y", file_path="m.py", line_number=1,
                code_snippet="x", category="logic_error", description="d", trigger="t", expected_behavior="a",
                predicted_actual_behavior="b", oracle_basis="o", oracle_source="docstring", confidence="medium")
    base.update(kw)
    return Finding(**base)


def test_prior_ranks_evidence_sensibly():
    m = Model()
    p = lambda **kw: m.probability(features(finding(**kw)))  # noqa: E731
    proven = p(status="reproduced", confidence="high")
    weak_proven = p(status="reproduced", proof_qualifier="inferred_oracle_confirmed", oracle_source="function_name")
    suspected = p()
    guess = p(oracle_source="function_name", confidence="low")
    disproven = p(status="not_reproduced")
    assert proven > weak_proven > suspected > guess > disproven
    assert proven > 0.9 and disproven < 0.1
    assert m.probability(features(finding(), static_lead=True)) > suspected


def test_fit_moves_weights_toward_the_data():
    rng = random.Random(0)
    rows = []
    for _ in range(300):  # synthetic world where a static lead is very predictive, high confidence is not
        x = dict.fromkeys(FEATURES, 0.0)
        x["static_lead"] = float(rng.random() < 0.5)
        x["conf_high"] = float(rng.random() < 0.5)
        y = int(rng.random() < (0.9 if x["static_lead"] else 0.2))
        rows.append((x, y))
    w = fit(rows)
    assert w["static_lead"] > 1.5 and abs(w["conf_high"]) < 0.4
    assert brier(rows, Model(weights=w)) < brier(rows, Model())


def test_scan_scores_and_cli_calibrates(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "m.py").write_text("".join(f"def f{i}(x):\n    \"\"\"Return x.\"\"\"\n    return x + {i}\n\n\n" for i in range(24)))

    def responder(system_prompt, user_prompt, schema):
        import re

        n = int(re.search(r"unit: f(\d+)", user_prompt).group(1))
        line = int(re.search(rf"^\s*(\d+) \|     return x \+ {n}$", user_prompt, re.MULTILINE).group(1))
        return {"summary": "s", "hypotheses": [{
            "line_number": line, "code_snippet": f"return x + {n}", "category": "logic_error", "title": f"t{n}",
            "trigger": "x", "expected_behavior": "a", "predicted_actual_behavior": "b", "oracle_basis": "o",
            "oracle_source": "docstring", "confidence": "high" if n % 2 else "low", "impact": "i", "suggested_fix": "s"}]}

    store = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=FakeProvider(responder))
    fs = store.read_findings()
    assert len(fs) == 24 and all(f.score is not None and "uncalibrated prior" in f.score_basis for f in fs)
    hi = next(f for f in fs if f.confidence == "high")
    lo = next(f for f in fs if f.confidence == "low")
    assert hi.score > lo.score

    labels = tmp_path / "labels.jsonl"
    labels.write_text("\n".join(json.dumps({"run": str(store.dir), "finding_id": f.finding_id, "real": f.confidence == "high"})
                                for f in fs), encoding="utf-8")
    res = CliRunner().invoke(app, ["calibrate", str(labels), "--runs-dir", str(tmp_path / "runs")])
    assert res.exit_code == 0, res.output
    assert "held-out" in res.output and (tmp_path / "runs" / "_calibration.json").is_file()
    again = scan_repository(ScanConfig(repo_path=repo, runs_dir=tmp_path / "runs"), provider=FakeProvider(responder))
    assert all("calibrated on 24 labelled findings" in f.score_basis for f in again.read_findings())


def test_calibrate_refuses_too_few_labels(tmp_path):
    labels = tmp_path / "l.jsonl"
    labels.write_text("", encoding="utf-8")
    res = CliRunner().invoke(app, ["calibrate", str(labels), "--runs-dir", str(tmp_path)])
    assert res.exit_code == 2 and "at least 20" in res.output
