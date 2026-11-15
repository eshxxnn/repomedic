# Data Contracts — Source of Truth for Scanner & Heat Map

## Code unit

```json
{
  "unit_id": "src/orders.py::submit_order",
  "source_path": "src/orders.py",
  "qualified_name": "submit_order",
  "start_line": 12,
  "end_line": 27,
  "sha256": "...",
  "static_links": ["src/stock.py::available_stock"],
  "unresolved_calls": ["external_service"]
}
```

## Immutable-ish scan manifest `runs/<id>/run.json`

```json
{
  "run_id": "run_...",
  "repo_root": "<sanitized display path>",
  "snapshot_hash": "...",
  "provider": "codex",
  "provider_kind": "real",
  "eligible_units": 62,
  "selected_units": 62,
  "attempted_units": 34,
  "completed_units": 30,
  "failed_units": 4,
  "status": "running",
  "verify_enabled": true
}
```

Counts are derived from per-function status records, never independently estimated by the UI. `selected_units <= eligible_units`; `completed_units + failed_units <= attempted_units <= selected_units`.

## Inspection records `inspections.jsonl` / `units.json`

One record per unit's most recent recorded inspection attempt, append-only event log permitted. Fields: `unit_id`, `snapshot_hash`, `started_at`, `finished_at`, `inspection_status` (`unseen|in_progress|completed|error`), `context_ids`, `model_info`, `hypothesis_ids`, `error_reason`.

## Hypothesis record `findings.json`

```json
{
  "finding_id": "f-123",
  "unit_id": "src/orders.py::submit_order",
  "file_path": "src/orders.py",
  "line_number": 18,
  "category": "boundary_condition",
  "description": "Exact available stock is rejected",
  "trigger": "available=5, requested=5",
  "expected_behavior": "Order succeeds when requested equals available",
  "predicted_actual_behavior": "Order is rejected",
  "oracle_basis": "Function contract specifies requested <= available",
  "status": "suspected"
}
```

**Statuses:** `suspected` (AI hypothesis), `reproduced` (test demonstrated claimed failure with justified oracle), `confirmed` (independent oracle/human validation), `not_reproduced`, `inconclusive`, `error`. Do not equate an arbitrary generated test failure with confirmation.

## Verification evidence

`runs/<id>/verifications/<finding_id>/` contains test source, restricted Docker execution manifest, stdout/stderr, return code, oracle rationale, and verdict. No host execution.

## Heat map derivation (important)

For each selected unit, derive view status by precedence:

1. If there is verified reproduction evidence -> `R` reproduced
2. Else if one or more suspected findings -> `S` suspected
3. Else if inspection_status=`error` -> `X` failed/incomplete
4. Else if inspection_status=`completed` -> `I` inspected
5. Else if inspection_status=`in_progress` -> `P` progress
6. Else -> `U` unseen

However, **never obscure an inspection failure by a stale finding**: verify all source hashes match the same scanned snapshot before applying precedence. Display inspection status and finding statuses separately in function drilldown.

## Security invariants

No path or finding outside index snapshot. Refuse secret/credential files. Use allowlisted context reads. Store sanitized paths in UI. Fake-provider demos prominently marked. Write JSON artifacts atomically (temp file + rename) where practical so Streamlit never reads half-written JSON.
