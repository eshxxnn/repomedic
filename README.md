# RepoMedic

On-demand, local, coverage-guided AI bug discovery for Python repositories, with
evidence-based reproduction in a locked-down Docker sandbox and a function-level heat map.

**Status:** Milestone 0 (environment) and Milestone 1 (inventory) are done. Next is Milestone 2 (AI scan loop).

## Quick start

```powershell
uv sync
uv run repomedic doctor --docker-probe        # Claude Code subscription auth + sandbox isolation check
uv run repomedic doctor --smoke               # one tiny model call (no code sent)
uv run repomedic index fixtures/dev --list    # import-free function inventory
uv run pytest -q
```

Requirements: Claude Code signed in with a claude.ai subscription (never an API key), and Docker Desktop.

## Docs
- `docs/BUILD_JOURNAL.md`: what was built and why (learning log)
- `DECISIONS.md`: decision log and deviations from spec
- `docs/spec/`: the v4 specification and project context
