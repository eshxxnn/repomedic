# Implementation Agent Rules — v4

**Current scope:** Build an **on-demand AI bug discovery engine** AND **a connected interactive coverage heat map**. Both are P0. The earlier v3 instruction to avoid a heat map is obsolete.

1. Read `PRODUCT_SCOPE.md`, `ARCHITECTURE.md`, `HEATMAP_SPEC.md`, `IMPLEMENTATION_PLAN.md`, `SCHEMAS.md` before writing code.
2. No scheduler service/cron, cloud hosting, auth, FastAPI, separate React app, SQL database, or multi-agent swarm.
3. Scanning begins on CLI invocation or explicit UI button, never implicitly on Streamlit rerenders.
4. One sequential function loop is sufficient; index first, preserve bounded context and recorded outcomes.
5. Use Codex CLI when subscription authentication is available; no silent paid API fallback. Fake provider only proves mechanics, always clearly labeled.
6. Never trust generated findings or test results without validating source references, scenario, oracle rationale, and execution outcome.
7. No host execution of target repo or model-generated tests. Docker restricted environment or explicit inconclusive state.
8. Persist JSON/JSONL artifacts before building visuals. UI must read same run files and provide real counts, heat map, and detail panel.
9. Keep separate QA ground truth out of scanner inputs. Never hardcode bug answers.
10. Gate reports show changed files, commands run and observed outputs, pass/fail, limitations, and next objective. Keep `DECISIONS.md` up to date.
