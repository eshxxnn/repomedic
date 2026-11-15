# Build Plan — Working Bug Discovery + Heat Map by November 22, 2026

## Success definition
One on-demand local demo: select repo -> start -> function-by-function AI inspection -> potential defect -> Docker attempt -> inspect real evidence -> see truthful coverage heat map. Functionality means both **accurate reasoning** and **visible, inspectable outcomes**.

| Milestone | Days | Build | Acceptance gate |
|---|---|---|---|
| 0 — setup | Nov 14–15 | Python env, Codex sign-in probe, Docker probe, CLI skeleton | Real provider supported or explicitly unavailable; no paid fallback |
| 1 — inventory | Nov 15 | AST function inventory, scope cap, source hashes, safe file traversal | Exact counts on sample repo, no target imports |
| 2 — AI reasoning | Nov 16–18 | Bounded context and structured Codex hypotheses, sequential loop | Real Codex call; suspected locations and triggers valid; statuses saved |
| 3 — reproduction | Nov 18–19 | Sandboxed test generator/runner, evidence classification | One meaningful reproduction attempt with preserved outputs; no host execution |
| 4 — heat map + drilldown | Nov 20–21 | Local Streamlit launch, Start Scan, progress, per-function grid, detail panel | Dashboard operates on actual run artifacts; selecting function shows its evidence |
| 5 — QA + demo | Nov 21–22 | Independent holdout test, fix blockers, final demo | Known bug recall/precision reported; UI accuracy and safe verification tested |

## Cut order (if late)
1. Cut aesthetic polish, animations, fancy charts, and advanced graph displays.
2. Cut multi-run comparison and nonessential filters; retain ability to reopen saved run.
3. Cut patch generation and comparison baseline.
4. Simplify interactive heat map to a basic coloured cell grid + dropdown detail. **Do not remove heat map.**
5. **Do not cut** real-model reasoning, honesty of findings, evidence/sandbox verification, or heat map accuracy. If blocked, report what is unavailable rather than faking it.

## Day-to-day coding-agent procedure

- Work one milestone at a time. State design decisions in `DECISIONS.md`.
- Run deterministic tests with fake provider for mechanics, a real model smoke for actual AI functionality.
- Report changed files, actual commands, exit codes, progress screenshots when UI exists, and outstanding defects.
- Keep independent QA fixture and ground truth outside scanner inputs.
- Only after a working scan loop and verifier, build the required lightweight UI. That is dependency order, not an excuse to drop the UI.

## Demo script

1. Open `streamlit run app/dashboard.py` locally.
2. Choose demo repo and explicitly press Start Scan.
3. Watch coverage grid cells change from unseen to inspected, suspected, or reproduced.
4. Select a suspect/reproduced function and show its source + test transcript + verdict.
5. Open the run after reload to prove evidence persistence.
6. Show separate QA accuracy report with found/missed bugs and false positives.
