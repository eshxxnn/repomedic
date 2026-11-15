# RepoMedic — Decisions and Non-Goals (Current State)

| Topic | Decision | Rationale / boundary |
|---|---|---|
| Purpose | FDE portfolio project demonstrating AI-systems engineering | Real work-forward value, not a toy wrapper |
| Bug discovery | No bug-location hints required | Autonomous discovery is the core challenge |
| Execution | Local, manually triggered | User does not need hosting, scheduled work, or SaaS infrastructure |
| Scan control | Sequential deterministic function traversal | Explicit action only, no separate scheduler or task queue |
| Language | Python first | Feasible AST indexing and reproducible test environment by deadline |
| AI | Structured LLM bug hypotheses, preferably subscription-backed Codex CLI if supported | Must validate references; no automatic paid API fallback |
| Code context | Target function + bounded neighboring/dependency context | Line-by-line alone misses interactions; full repo in context is expensive |
| Verification | Test-based attempt in a restricted Docker sandbox | Failure != proof without justified oracle; never execute untrusted code on host |
| Persistence | Per-run JSON/JSONL | Truthful progress/evidence with no database service overhead |
| UI | Local interactive dashboard with actual heat map | User specifically said keep heat map in MVP |
| UI implementation | Streamlit + Plotly preferred in v4 | Selected for speed of delivery; not irrevocable if a leaner justified approach works |
| Heat map meaning | Function-level inspection/findings state | Not a bug-free certification or arbitrary confidence score |
| QA | Independent evaluation with isolated ground truth | Avoid model contamination, measure recall/precision honestly |
| Deadline | November 22, 2026 target | Cut polish and optional feature breadth before cutting core pipeline/map |

## Avoid these misleading summaries

- NOT "A tool that only diagnoses known issues provided in a bug report."
- NOT "A scheduled code review service." 
- NOT "An AI code editor / automatic PR fixer."
- NOT "A pretty heat map with fake scanner output."
- NOT "A model that can certify functions safe after reading them."
- NOT "A requirement to use the owner's existing workplace tech stack."
- NOT "Free hosted SaaS with unlimited inference."

## Things that may be reasonably changed by the implementer

- Exact Python CLI and UI libraries, when the alternative materially improves simplicity/reliability before the deadline.
- LLM provider adapter implementation, provided it stays within available subscription access and makes inference provenance explicit.
- Specific database-free artifact format and file layout if the new format maintains auditability, atomic writes, and dashboard compatibility.
- Simple heat-map visualization mechanics (Plotly click, Streamlit cells + selector, etc.), provided one actual function maps to one meaningful cell and drilldown works.

## Things that must not be changed silently

- On-demand initiation, unknown-bug discovery, real model calls, bounded context, accurate scope/coverage, optional safe reproduction, truthful evidence statuses, interactive heat map, separate QA, zero additional spend.
