"""Heat-map view model: derives one display status per selected unit from saved artifacts.

Pure functions, no Streamlit, so the derivation rules are unit-tested and the dashboard
can't invent state. Precedence (docs/spec/SCHEMAS.md):

    R reproduced  >  S suspected  >  X error  >  I inspected  >  P in progress  >  U unseen

Evidence is only applied if it belongs to the same code version: a finding counts only if
its unit hash and snapshot hash match the unit in this run's snapshot; an inspection record
only if its hashes match. Mismatches are reported as ``stale`` and ignored.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .artifacts import RunStore, derive_counts, is_paused
from .models import CodeUnit, Finding, InspectionRecord, RunManifest, Snapshot

STATUS_ORDER = ["R", "S", "X", "I", "P", "U"]
STATUS_LABEL = {
    "U": "Unseen",
    "P": "In progress",
    "I": "Inspected (no finding; NOT a safety claim)",
    "S": "Not yet proven (AI-reported bug, not run yet)",
    "R": "Proven (code was run and failed)",
    "X": "Error / incomplete",
}
REPRODUCED_STATUSES = {"reproduced", "confirmed"}
OPEN_STATUSES = {"suspected", "inconclusive", "error"}  # hypothesis still unresolved
# "not_reproduced": tested and the code behaved as the oracle expects → does not keep the cell amber.


@dataclass
class UnitView:
    unit: CodeUnit
    status: str  # one of STATUS_ORDER
    inspection: InspectionRecord | None
    findings: list[Finding] = field(default_factory=list)
    stale_evidence: int = 0


@dataclass
class RunView:
    manifest: RunManifest
    snapshot: Snapshot
    units: list[UnitView]  # selected units only, snapshot order
    counts: dict
    status_counts: dict[str, int]
    verification: dict = field(default_factory=dict)  # {"total", "executed", "blockers": {label: n}}

    @property
    def by_file(self) -> dict[str, list[UnitView]]:
        out: dict[str, list[UnitView]] = {}
        for uv in self.units:
            out.setdefault(uv.unit.source_path, []).append(uv)
        return out


def derive_status(unit: CodeUnit, rec: InspectionRecord | None, findings: list[Finding]) -> str:
    statuses = {f.status for f in findings}
    if statuses & REPRODUCED_STATUSES:
        return "R"
    if statuses & OPEN_STATUSES:
        return "S"
    if rec is None or is_paused(rec):
        return "U"
    return {"error": "X", "completed": "I", "in_progress": "P"}.get(rec.inspection_status, "U")


def build_run_view(store: RunStore) -> RunView:
    manifest = store.read_manifest()
    snapshot = store.read_snapshot()
    latest = store.latest_inspections()
    all_findings = store.read_findings()

    by_unit: dict[str, list[Finding]] = {}
    for f in all_findings:
        by_unit.setdefault(f.unit_id, []).append(f)

    views: list[UnitView] = []
    for uid in snapshot.selected_unit_ids:
        unit = snapshot.unit(uid)
        stale = 0
        rec = latest.get(uid)
        if rec is not None and (rec.unit_sha256 != unit.sha256 or rec.snapshot_hash != snapshot.snapshot_hash):
            rec, stale = None, stale + 1
        good: list[Finding] = []
        for f in by_unit.get(uid, []):
            if f.unit_sha256 == unit.sha256 and f.snapshot_hash == snapshot.snapshot_hash:
                good.append(f)
            else:
                stale += 1
        views.append(UnitView(unit=unit, status=derive_status(unit, rec, good), inspection=rec, findings=good, stale_evidence=stale))

    status_counts = {s: 0 for s in STATUS_ORDER}
    for v in views:
        status_counts[v.status] += 1
    counts = derive_counts(snapshot.selected_unit_ids, latest, all_findings)
    return RunView(manifest=manifest, snapshot=snapshot, units=views, counts=counts, status_counts=status_counts,
                   verification=verification_summary(store, all_findings) if manifest.verify_enabled else {})


def verification_summary(store: RunStore, findings: list[Finding]) -> dict:
    """How many findings were actually executed in the sandbox, and why the rest weren't."""
    import json

    total = executed = 0
    blockers: dict[str, int] = {}
    for f in findings:
        if not f.verification_dir:
            continue
        total += 1
        try:
            v = json.loads((store.dir / f.verification_dir / "verdict.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            blockers["no verdict recorded"] = blockers.get("no verdict recorded", 0) + 1
            continue
        if v.get("executed"):
            executed += 1
        label = v.get("blocker_label") or (None if v.get("executed") else (v.get("reason") or "not executed")[:80])
        if label:
            blockers[label] = blockers.get(label, 0) + 1
    return {"total": total, "executed": executed, "blockers": blockers}
