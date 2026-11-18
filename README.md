# RepoMedic

On-demand, local, coverage-guided AI bug discovery for **any repository**, with each finding
**proven or not** by running it in a locked-down Docker sandbox, plus an interactive heat map.

- **Any repo:** 20 languages at function level (Python via `ast`, others via tree-sitter), and
  everything else in ≤80-line chunks. Walks from the repo root down. Every skipped file is listed
  with a reason.
- **Actionable findings:** each one has its impact, the smallest example that triggers it and a
  suggested fix, labelled **Proven**, **Not yet proven** or **Disproven**.
- **Verification that resists false positives:** control probe, prediction written before running,
  blind oracle check, anti-tamper checks. The model never sees the results.
- **Subscription only:** uses Claude Code (`claude -p`) on a claude.ai subscription. Never an API key.

**Status (2026-11-15):** Milestones 0–4 done, plus the language-agnostic inventory, universal
verification, GitHub URLs, clickable treemap, and pause/resume on usage limits. On a real repo:
42/42 functions inspected, 9/9 findings executed, 5 proven. **Next:** independent QA with the
evaluator kit, a baseline comparison, a review of the provisional PROVEN\* rule (D60), and stronger
Docker readiness handling.

## Quick start

**New here? Follow [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)**: prerequisites, setup check, first scan and troubleshooting.

```powershell
uv sync
uv run repomedic doctor --docker-probe        # Claude subscription auth + sandbox isolation check
uv run repomedic doctor --smoke               # one tiny model call (no code sent)
uv run repomedic index fixtures/polyglot --list   # inventory only, no AI
uv run repomedic scan fixtures/dev             # AI scan (uses your Claude subscription)
uv run repomedic scan fixtures/dev --verify    # + prove findings in the Docker sandbox (starts Docker Desktop if needed)
uv run repomedic scan https://github.com/owner/repo --max-units 20 --verify   # GitHub repo, first 20 functions
uv run repomedic scan --resume <run_id>        # continue after a usage limit / interruption
uv run repomedic replay <run_id> --against C:\path\to\fixed\version   # re-run saved experiments on other code (no AI)
uv run repomedic calibrate labels.jsonl          # fit the 'likely real' score to judged findings (dev repos only)
uv run repomedic usage <run_id>                # where a run's time and tokens went, phase by phase
uv run repomedic scan fixtures/dev --fake      # plumbing test only, no AI
uv run repomedic dashboard                     # http://localhost:8501 (Start Scan / Resume from the page)
uv run pytest -q
```

Useful scan options: `--max-units N` (inspect only the first N functions), `--no-cache` (ask again even for prompts answered before; by default identical prompts reuse saved answers), `--parallel N` (calls in flight; off by default, no speed-up on a subscription in our test), `--batch-size N` (economy mode: up to N functions of one class/file per model call; default 1, the most thorough; batching halves cost but found fewer bugs in our A/B), `--include-tests`,
`--model sonnet|opus`, `--no-install-deps` (with `--verify`: don't build a dependencies image).

**Requirements:** Claude Code signed in with a claude.ai subscription, and Docker Desktop
**running** (for `--verify`).

## How it works

Index → bounded context per function → Claude inspection → validation against the source →
(optional) sandboxed verification → artifacts in `runs/<run_id>/` → dashboard.
See **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** for diagrams.

## Docs
- [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md): install, first scan, reading results, troubleshooting
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): system diagrams, verification flow, security boundaries
- [docs/BUILD_JOURNAL.md](docs/BUILD_JOURNAL.md): what was built and why (learning log)
- [DECISIONS.md](DECISIONS.md): decision log D1–D60 and deviations from the spec
- `docs/spec/`: the v4 specification and project context
