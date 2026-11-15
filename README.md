# RepoMedic

On-demand, local, coverage-guided AI bug discovery for Python repositories, with
evidence-based reproduction in a locked-down Docker sandbox and a function-level heat map.

**Status:** Milestones 0–4 done (environment, inventory, real AI scan loop, Docker reproduction, dashboard and heat map). Next is Milestone 5 (independent QA).

## Quick start

```powershell
uv sync
uv run repomedic doctor --docker-probe        # Claude Code subscription auth + sandbox isolation check
uv run repomedic doctor --smoke               # one tiny model call (no code sent)
uv run repomedic index fixtures/dev --list    # import-free function inventory
uv run repomedic scan fixtures/dev             # real AI scan (uses your Claude subscription)
uv run repomedic scan fixtures/dev --verify    # + reproduce findings in the locked-down Docker sandbox
uv run repomedic scan fixtures/dev --fake      # plumbing test only, no AI
uv run repomedic dashboard                     # local dashboard at http://localhost:8501 (never auto-scans)
uv run pytest -q
```

Requirements: Claude Code signed in with a claude.ai subscription (never an API key), and Docker Desktop.

## Docs
- `docs/BUILD_JOURNAL.md`: what was built and why (learning log)
- `DECISIONS.md`: decision log and deviations from spec
- `docs/spec/`: the v4 specification and project context
