# DECISIONS

Terse log of design decisions and deviations from the v4 spec (`docs/spec/`).
The teaching narrative behind each one lives in `docs/BUILD_JOURNAL.md`.

| # | Date | Decision | Why | Spec deviation? |
|---|---|---|---|---|
| D1 | 2026-11-14 | LLM provider is **Claude Code headless (`claude -p`)** on the owner's claude.ai subscription, not Codex CLI. | Owner's only meaningful AI subscription is Claude. Zero additional spend. | Yes: replaces v4's Codex recommendation. Provider abstraction unchanged. |
| D2 | 2026-11-14 | Every model call: `--tools ""`, `--json-schema`, `--setting-sources ""`, `--strict-mcp-config`, `--no-session-persistence`, system prompt from file, empty temp cwd. | Model sees only the bounded context we send; output is schema-enforced; no settings/memory/CLAUDE.md leakage. | No |
| D3 | 2026-11-14 | Billing guards: preflight requires `authMethod=claude.ai` + `apiProvider=firstParty`; strip `ANTHROPIC_API_KEY` & cloud-provider env vars; never `--bare`. | `--bare` and API-key env vars switch Claude Code to billable API auth. Fail closed with `ProviderUnavailable`. | No |
| D4 | 2026-11-14 | `total_cost_usd` recorded as `notional_cost_usd`. | It is a list-price estimate; subscription usage is not billed per call. | No |
| D5 | 2026-11-14 | Default scan model `sonnet`; `haiku` for smoke tests; configurable. | Scans share the subscription's usage limits with development sessions. | No |
| D6 | 2026-11-14 | Toolchain: `uv` + project-local CPython 3.12.16, hatchling build, Typer CLI, Pydantic models, pytest. | Reproducible env without touching system Python. | No |
| D7 | 2026-11-14 | Sandbox image `repomedic-sandbox:0.1` (python:3.12-slim + pytest 8.3.4, uid 10001). Run flags: `--network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --user 10001 --memory/--cpus/--pids-limit`, read-only bind mounts, host timeout + `docker kill`. | Spec security invariants. `doctor --docker-probe` verifies each from inside a container. | No |
| D8 | 2026-11-14 | Unit of inspection = function/method defined at module or class level (incl. inside `if`/`try`). Nested functions/closures belong to their enclosing unit. Lambdas are not units. | Nested functions can't be called independently; inspecting them with their parent keeps context coherent. | Clarifies "eligible" |
| D9 | 2026-11-14 | **Stub** functions (only `pass` / `...` / docstring / `raise NotImplementedError`) are excluded and reported as `stub`. | Nothing to inspect; would waste model calls. Reported so the denominator stays honest. | Clarifies "eligible" |
| D10 | 2026-11-14 | Test code (`test_*.py`, `*_test.py`, `conftest.py`, `tests/`, `test/`, `testing/`) excluded by default; `--include-tests` opts in. | Target is product code; tests are later useful as context/oracles, not scan targets. | Clarifies scope |
| D11 | 2026-11-14 | Unit IDs: `path::Qual.name`; duplicate qualnames after the first get `@L<def line>` (e.g. property setter). Unit range includes decorators. | Unique, stable, human-readable cell IDs. | No |
| D12 | 2026-11-14 | Secret handling: skip files by credential-like **filename** and by high-signal **content** patterns (private key block, AWS key, GitHub token, `sk-` keys, Slack token). Only the pattern name is recorded. Generic `password = "..."` heuristics deliberately omitted (too many false positives). | Code placed in model context leaves the machine. | No |
| D13 | 2026-11-14 | Symlinks **and Windows junctions** are never followed (not just ones pointing outside root); every file is also checked with `resolve().is_relative_to(root)`. | Simpler and stricter than "outside root only"; avoids duplicate units. | Stricter than spec |
| D14 | 2026-11-14 | One-hop links: same-file functions, `self.`/`cls.` methods, imported functions/modules (absolute, relative, aliased, function-local), `ClassName()` → `__init__`; `src/` layout supported. No type inference (`obj.method()` stays unresolved). Builtins not listed as unresolved. | Best-effort per spec; type inference is a P1 rabbit hole. | No |
| D15 | 2026-11-14 | Hashes: per-unit sha256 of exact source text; per-file sha256 of raw bytes; snapshot hash over sorted (path, file hash). | Lets the heat map refuse to mix evidence from a different code version. | No |
