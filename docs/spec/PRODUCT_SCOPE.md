# Product Requirements — Core Discovery + Observable Coverage

## User story
As a developer, I select an authorized local Python repo, explicitly click **Start Scan** (or use the CLI), and observe where an AI scanner has inspected code, where it suspects bugs, and which suspected issues have reproducible evidence. I do **not** provide bug locations.

## P0: required for MVP acceptance

1. **User-triggered scanning only.** Click Start Scan or run CLI. No cron, scheduling service, automatic scans on app startup, polling for Git changes, or continuous background analyses.
2. **Deterministic inventory and traversal.** Parse Python files without importing target code. Enumerate eligible functions/methods and attempts/skips/errors. The sequential traversal is an ordinary `for` loop, not a scheduler component. Explicit scope caps must be reported honestly.
3. **Context-aware AI scan.** Provide target code, imports and relevant best-effort one-hop relationships under a token/call budget. Ask for precise scenarios and structured JSON hypotheses. Validate paths, line numbers, and snippets.
4. **Verification.** Generate focused tests; execute only in an isolated, restricted Docker container after user approval (`--verify` or UI checkbox). Preserve test evidence; distinguish suspected, reproduced, independently confirmed, inconclusive, and errors. No automated code modifications.
5. **Coverage heat map.** **Required.** Render one cell per eligible function grouped by file; each cell shows the latest inspection and finding outcome on the selected run. Include legend and accurate denominator. This map is a view over recorded scan artifacts, not an AI-generated diagram.
6. **Drilldown.** Selecting a function displays file + line range, inspection status, linked hypotheses, expected/observed behavior, test status, and raw evidence when available.
7. **Simple scan lifecycle UI.** Local repo path input, **Start Scan** button, verification toggle, live count/progress during the scan, completed-run selection, summary of findings. Avoid complex navigation and design-system work.
8. **Local run persistence.** Use JSON/JSONL per run (and optionally index manifest) to support refreshing/reopening reports. No database required. No saved secrets in artifacts or UI.
9. **No paid mandatory services.** Use subscription-backed Codex CLI where available; explicit provider-unavailable failure, fake provider only for engineering tests. Never silently use a billable API.
10. **Security.** Treat repo as untrusted input; do not import code during indexing; reject unsafe paths, symlinks outside root, credential files. Never execute code on host. Docker verifier with network disabled, no privileges/caps, resource/time limits, non-root, readonly repo mount and isolated test files. Fail closed.

## P1: after end-to-end P0 is demonstrated

- Improve graph resolution and scanning priority, and support targeted re-runs
- Compare to search-based baseline with fixed budget
- More polished heat map grouping/filtering or historical comparison
- Optional incremental source change invalidation

## Explicitly NOT the MVP

- Scheduled or recurring scans, autonomous daemon, task queue, multi-agent parallelism
- Fully hosted app, accounts, cloud database, FastAPI + React stack
- Autofix PRs, all-language support, comprehensive vulnerability certification
- 100% bug detection claims or green = safe claims

## Definition of done

A real model scans a selected repo via a user-triggered local run; every scoped function receives a truthful inspection outcome. At least one realistic defect is **attempted** for test-based verification (with actual result reported; do not hardcode benchmark findings). Heat map accurately reflects persisted evidence and each function is inspectable in the UI. The separate QA process evaluates real bug detection, false positives, and sandbox safety.
