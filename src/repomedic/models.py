"""Typed data contracts shared by the scanner, artifacts and dashboard.

See docs/spec/SCHEMAS.md. Pydantic validates every record we create or load, so a
malformed artifact (or malformed model output) fails loudly instead of silently
corrupting the heat map.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

UnitKind = Literal["function", "async_function", "method", "async_method"]

ExclusionReason = Literal[
    "skipped_dir",  # tooling / vendored / virtualenv / hidden directories
    "test_code",  # test files and test directories (excluded unless --include-tests)
    "symlink",  # symlinks and junctions are never followed
    "outside_root",  # resolved path escapes the repository root
    "too_large",  # file above the size cap
    "decode_error",  # not valid UTF-8
    "possible_secret",  # filename or content looks like a credential
    "syntax_error",  # ast.parse failed
    "parse_error",  # other parser failure (recursion depth, etc.)
    "stub",  # function body is only pass / ... / docstring / raise NotImplementedError
]


class CodeUnit(BaseModel):
    """One eligible function or method: the unit of inspection and one heat-map cell."""

    unit_id: str  # "<source_path>::<qualified_name>", unique within a snapshot
    source_path: str  # repo-relative, forward slashes
    qualified_name: str  # e.g. "Cart.add_item"
    kind: UnitKind
    class_name: str | None = None
    start_line: int  # first line incl. decorators (1-based)
    def_line: int  # line of the `def` keyword
    end_line: int
    sha256: str  # hash of the unit's exact source text
    static_links: list[str] = Field(default_factory=list)  # best-effort one-hop callees (unit_ids)
    unresolved_calls: list[str] = Field(default_factory=list)  # calls we could not map to a unit


class FileRecord(BaseModel):
    source_path: str
    sha256: str
    line_count: int
    unit_ids: list[str] = Field(default_factory=list)
    imports: list[str] = Field(default_factory=list)  # module-level import statements (context for the model)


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
    units: list[CodeUnit]  # all eligible units, deterministic order (path, line)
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
