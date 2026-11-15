"""Per-run artifacts on disk: the single source of truth for CLI, dashboard and QA.

Layout of ``runs/<run_id>/``::

    run.json             RunManifest (atomically rewritten after every unit)
    snapshot.json        the index Snapshot (coverage denominator)
    inspections.jsonl    append-only InspectionRecord log; latest record per unit wins
    findings.json        list[Finding] (atomically rewritten)
    contexts/<id>.txt    exact context text sent to the model
    verifications/<finding_id>/   reproduction evidence (Milestone 3)

Atomic writes (temp file + ``os.replace``) mean the dashboard can never read a
half-written JSON file. JSONL readers skip a torn final line.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .models import Finding, InspectionRecord, RunManifest, Snapshot


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_run_id() -> str:
    return "run_" + datetime.now().strftime("%Y%m%d-%H%M%S") + "_" + secrets.token_hex(3)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(20):  # Windows: a concurrent reader can briefly lock the target
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    os.replace(tmp, path)


class RunStore:
    def __init__(self, run_dir: Path):
        self.dir = Path(run_dir)

    # ---- paths
    @property
    def manifest_path(self) -> Path:
        return self.dir / "run.json"

    @property
    def snapshot_path(self) -> Path:
        return self.dir / "snapshot.json"

    @property
    def inspections_path(self) -> Path:
        return self.dir / "inspections.jsonl"

    @property
    def findings_path(self) -> Path:
        return self.dir / "findings.json"

    def context_path(self, context_id: str) -> Path:
        return self.dir / "contexts" / f"{context_id}.txt"

    def verification_dir(self, finding_id: str) -> Path:
        return self.dir / "verifications" / finding_id

    # ---- create
    @classmethod
    def create(cls, runs_dir: Path, run_id: str | None = None) -> "RunStore":
        run_id = run_id or new_run_id()
        d = Path(runs_dir) / run_id
        d.mkdir(parents=True, exist_ok=False)
        return cls(d)

    @property
    def run_id(self) -> str:
        return self.dir.name

    # ---- writes
    def write_manifest(self, m: RunManifest) -> None:
        atomic_write_text(self.manifest_path, m.model_dump_json(indent=2))

    def write_snapshot(self, s: Snapshot) -> None:
        atomic_write_text(self.snapshot_path, s.model_dump_json(indent=2))

    def append_inspection(self, rec: InspectionRecord) -> None:
        with self.inspections_path.open("a", encoding="utf-8") as f:
            f.write(rec.model_dump_json() + "\n")
            f.flush()
            os.fsync(f.fileno())

    def write_findings(self, findings: list[Finding]) -> None:
        atomic_write_text(self.findings_path, json.dumps([f.model_dump() for f in findings], indent=2))

    def write_context(self, context_id: str, text: str) -> None:
        p = self.context_path(context_id)
        if not p.exists():
            atomic_write_text(p, text)

    # ---- reads
    def read_manifest(self) -> RunManifest:
        return RunManifest.model_validate_json(self.manifest_path.read_text(encoding="utf-8"))

    def read_snapshot(self) -> Snapshot:
        return Snapshot.model_validate_json(self.snapshot_path.read_text(encoding="utf-8"))

    def read_findings(self) -> list[Finding]:
        if not self.findings_path.exists():
            return []
        return [Finding.model_validate(x) for x in json.loads(self.findings_path.read_text(encoding="utf-8"))]

    def read_inspections(self) -> list[InspectionRecord]:
        if not self.inspections_path.exists():
            return []
        out = []
        for line in self.inspections_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(InspectionRecord.model_validate_json(line))
            except ValueError:
                continue  # torn last line while the scanner is mid-write
        return out

    def latest_inspections(self) -> dict[str, InspectionRecord]:
        latest: dict[str, InspectionRecord] = {}
        for rec in self.read_inspections():
            latest[rec.unit_id] = rec
        return latest


PAUSE_MARKERS = ("usage limit", "api_error=429", "hit your", "scan interrupted", "stopped by user")


def is_paused(rec: InspectionRecord | None) -> bool:
    """An 'error' that only means the scan was paused (usage limit / interruption): the unit was never
    really checked, so it counts as not-yet-attempted, not as a failed inspection (D59)."""
    if rec is None or rec.inspection_status != "error" or not rec.error_reason:
        return False
    reason = rec.error_reason.lower()
    return reason.startswith("stopped:") or any(m in reason for m in PAUSE_MARKERS)


def derive_counts(selected_unit_ids: list[str], latest: dict[str, InspectionRecord], findings: list[Finding]) -> dict:
    """Counts shown in run.json and the UI. Derived from records, never estimated."""
    selected = set(selected_unit_ids)
    recs = [r for uid, r in latest.items() if uid in selected and not is_paused(r)]
    completed = sum(1 for r in recs if r.inspection_status == "completed")
    failed = sum(1 for r in recs if r.inspection_status == "error")
    attempted = sum(1 for r in recs if r.inspection_status in ("completed", "error", "in_progress"))
    rejected = sum(len(r.rejected) for r in recs)
    by_status = Counter(f.status for f in findings if f.unit_id in selected)
    return {
        "attempted_units": attempted,
        "completed_units": completed,
        "failed_units": failed,
        "findings_total": sum(by_status.values()),
        "findings_by_status": dict(sorted(by_status.items())),
        "rejected_hypotheses": rejected,
    }


def list_runs(runs_dir: Path) -> list[RunManifest]:
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return []
    out = []
    for d in sorted(runs_dir.iterdir(), reverse=True):
        if (d / "run.json").is_file():
            try:
                out.append(RunStore(d).read_manifest())
            except ValueError:
                continue
    return out
