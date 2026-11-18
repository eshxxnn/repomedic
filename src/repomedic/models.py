"""Typed data contracts shared by the scanner, artifacts and dashboard.

See docs/spec/SCHEMAS.md. Pydantic validates every record we create or load, so a
malformed artifact (or malformed model output) fails loudly instead of silently
corrupting the heat map.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

UnitKind = Literal["function", "async_function", "method", "async_method", "chunk"]
# "chunk": a line range of a file whose language has no function-level extractor (or a script with
# no functions). Lets ANY code file be inspected instead of silently skipped.

ExclusionReason = Literal[
    "skipped_dir",  # tooling / build output / virtualenv / hidden directories
    "vendored",  # third-party code checked into the repo (vendor/, third_party/, node_modules/)
    "test_code",  # test files and test directories (excluded unless --include-tests)
    "symlink",  # symlinks and junctions are never followed
    "outside_root",  # resolved path escapes the repository root
    "too_large",  # file above the size cap
    "decode_error",  # not valid UTF-8 text
    "binary",  # binary file / asset
    "non_code",  # config, data, docs, markup, styles
    "lockfile",  # dependency lockfiles
    "generated",  # generated or minified code
    "unrecognized",  # text file that is not a known code type
    "possible_secret",  # filename or content looks like a credential
    "syntax_error",  # parser failed (Python ast)
    "parse_error",  # other parser failure
    "stub",  # function body is empty / only pass / ... / raise NotImplementedError
    "declaration_only",  # signature without a body (abstract/interface/prototype)
]


class CodeUnit(BaseModel):
    """One eligible function, method or code chunk: the unit of inspection and one heat-map cell."""

    unit_id: str  # "<source_path>::<qualified_name>", unique within a snapshot
    source_path: str  # repo-relative, forward slashes
    qualified_name: str  # e.g. "Cart.add_item", "<anonymous@L12>", "<chunk L1-80>"
    kind: UnitKind
    language: str = "python"
    class_name: str | None = None  # enclosing class/struct/impl/module path, if any
    container_header: str | None = None  # first line(s) of the enclosing container, for context
    start_line: int  # first line incl. decorators/annotations (1-based)
    def_line: int  # line where the definition starts
    end_line: int
    sha256: str  # hash of the unit's exact source text
    static_links: list[str] = Field(default_factory=list)  # best-effort one-hop callees (unit_ids)
    unresolved_calls: list[str] = Field(default_factory=list)  # calls we could not map to a unit


class FileRecord(BaseModel):
    source_path: str
    sha256: str
    line_count: int
    language: str = "python"
    extractor: Literal["python_ast", "tree_sitter", "chunk"] = "python_ast"
    unit_ids: list[str] = Field(default_factory=list)
    imports: list[str] = Field(default_factory=list)  # import/include/use statements (context for the model)


class Exclusion(BaseModel):
    path: str
    reason: ExclusionReason
    detail: str = ""
    unit_name: str | None = None  # set for unit-level exclusions (e.g. stubs)


class Snapshot(BaseModel):
    """Immutable result of indexing: the honest denominator for coverage."""

    repo_root_display: str  # sanitized for display; never used to read files
    snapshot_hash: str
    created_at: str
    include_tests: bool
    scope_cap: int | None
    files: list[FileRecord]
    units: list[CodeUnit]  # all eligible units in folder-walk order (root files, then folders depth-first)
    selected_unit_ids: list[str]  # first `scope_cap` eligible units (or all)
    exclusions: list[Exclusion]

    @property
    def eligible_count(self) -> int:
        return len(self.units)

    @property
    def selected_count(self) -> int:
        return len(self.selected_unit_ids)

    def unit(self, unit_id: str) -> CodeUnit:
        for u in self.units:
            if u.unit_id == unit_id:
                return u
        raise KeyError(unit_id)


# --------------------------------------------------------------------------- scan records

InspectionStatus = Literal["unseen", "in_progress", "completed", "error"]
FindingStatus = Literal["suspected", "reproduced", "confirmed", "not_reproduced", "inconclusive", "error"]
Category = Literal[
    "logic_error", "boundary_condition", "off_by_one", "wrong_operator", "null_or_none_handling",
    "exception_handling", "type_error", "state_mutation", "resource_handling", "concurrency",
    "contract_violation", "security", "other",
]
OracleSource = Literal[
    "docstring", "type_hint", "function_name", "caller_usage", "callee_contract",
    "language_semantics", "comment", "other",
]
Confidence = Literal["high", "medium", "low"]


class ModelHypothesis(BaseModel):
    """Exactly what the model returns for one suspected bug (untrusted until validated)."""

    line_number: int
    code_snippet: str  # verbatim text from that line, used to validate the citation
    category: Category
    title: str
    trigger: str  # concrete input / state that exposes the bug
    expected_behavior: str
    predicted_actual_behavior: str
    oracle_basis: str  # WHY the expected behavior is correct
    oracle_source: OracleSource
    confidence: Confidence
    impact: str = ""  # what goes wrong for a user/caller, one plain sentence
    suggested_fix: str = ""  # plain-language direction for the fix (RepoMedic never edits code)


class ModelInspection(BaseModel):
    summary: str  # what the model checked, even when it found nothing
    hypotheses: list[ModelHypothesis] = Field(default_factory=list)


class Finding(BaseModel):
    """A validated hypothesis persisted in findings.json."""

    finding_id: str
    unit_id: str
    unit_sha256: str  # ties the finding to the exact code version inspected
    snapshot_hash: str
    file_path: str
    line_number: int
    code_snippet: str
    category: Category
    description: str
    trigger: str
    expected_behavior: str
    predicted_actual_behavior: str
    oracle_basis: str
    oracle_source: OracleSource
    confidence: Confidence
    impact: str = ""
    suggested_fix: str = ""
    status: FindingStatus = "suspected"
    proof_qualifier: str = ""  # "inferred_oracle_confirmed" = PROVEN* (provisional rule D60)
    validation_notes: list[str] = Field(default_factory=list)
    verification_dir: str | None = None
    score: float | None = None  # probability this is a real bug, for ranking (D73); never used to hide findings
    score_basis: str = ""  # "uncalibrated prior ..." or "calibrated on N labelled findings ..." + top reasons
    score_features: dict[str, float] = Field(default_factory=dict)  # kept so labelled findings can calibrate later


class RejectedHypothesis(BaseModel):
    hypothesis: ModelHypothesis
    reason: str


class InspectionRecord(BaseModel):
    """One line of inspections.jsonl. Latest record per unit_id wins."""

    unit_id: str
    unit_sha256: str
    snapshot_hash: str
    inspection_status: InspectionStatus
    started_at: str
    finished_at: str | None = None
    context_ids: list[str] = Field(default_factory=list)
    model_info: dict = Field(default_factory=dict)
    summary: str | None = None
    hypothesis_ids: list[str] = Field(default_factory=list)
    rejected: list[RejectedHypothesis] = Field(default_factory=list)
    error_reason: str | None = None


RunStatus = Literal["running", "completed", "aborted", "interrupted", "failed"]


class RunManifest(BaseModel):
    """runs/<run_id>/run.json. Counts are always derived from inspection records."""

    run_id: str
    repo_root: str  # sanitized display path, or "<host>/<owner>/<repo>@<commit>" for cloned repos
    source: dict = Field(default_factory=lambda: {"kind": "local"})  # {"kind": "git", "url", "commit", "ref"} for URLs
    snapshot_hash: str
    provider: str
    provider_kind: Literal["real", "fake"]
    model: str
    eligible_units: int
    selected_units: int
    attempted_units: int = 0
    completed_units: int = 0
    failed_units: int = 0
    findings_total: int = 0
    findings_by_status: dict[str, int] = Field(default_factory=dict)
    rejected_hypotheses: int = 0
    notional_cost_usd: float = 0.0
    exclusion_counts: dict[str, int] = Field(default_factory=dict)
    status: RunStatus = "running"
    status_detail: str | None = None
    verify_enabled: bool = False
    install_deps: bool = True
    resumes: int = 0  # how many times this run was resumed (e.g. after a usage limit)
    usage: dict = Field(default_factory=dict)  # time and tokens per phase (metrics.Meter.to_dict), D63
    started_at: str
    finished_at: str | None = None
