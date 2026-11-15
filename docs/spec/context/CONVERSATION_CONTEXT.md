# RepoMedic — Full Project Conversation Context for the Next Agent

**Prepared:** November 14, 2026 (America/Toronto)
**Latest approved specification:** RepoMedic v4, *Functionality + Visibility MVP*
**Target:** A credible local MVP by Sunday, November 22, 2026
**Purpose of this document:** Transfer the reasoning, motivation, requirements, design disagreements, and current decisions from a long exploratory conversation. This is a **structured, detailed conversation brief**, not a word-for-word export of every prior assistant response. The user's crucial requests are also preserved in `USER_REQUESTS_AND_DECISION_HISTORY.md`. Source screenshots appear in `screenshots/`.

> **Read this before touching any code.** The owner has repeatedly corrected feature creep, premature stack selection, and misinterpretations of the word “scheduler.” Do not restart the discussion from the first proposal and do not silently resurrect rejected features.

## 1. Why the user is building this

The user is a software developer pursuing a **Forward Deployed Engineer (FDE)** opportunity through a friend's referral. A job is expected to be posted toward the end of November 2026. The user wants a strong, explainable, interview-ready portfolio project that showcases **AI systems engineering and problem solving**, not another consumer app or a restatement of their existing bank developer work.

Previous personal projects discussed included a ChatGPT Wrapped tool, a golf application, and a Pokémon card tool. The friend's feedback was that a **work-forward/productivity-oriented application** would be much more relevant for the target role. The user proposed identifying bugs in repositories because conventional general-purpose LLM repository investigation may miss bugs in unfamiliar, large codebases.

The user expects to build primarily through **vibe coding with an AI coding agent**. They are willing to use technologies they do not know already, provided they can understand the architecture, trade-offs, and core logic well enough to explain and defend them. Avoid choosing a framework only because they have used it before. Their main evaluation criterion is **real working functionality**, especially whether the system correctly identifies actual bugs.

The user has AI subscriptions, but **does not want to pay additional money for APIs, hosted compute, databases, or other services**. They no longer care about a public demo: the application should run **locally**, initiated explicitly by them, and have a local dashboard they can open when they choose. A subscription-backed Codex CLI adapter was recommended in v4 if entitlement/authentication allow it. No paid API must ever be invoked without explicit approval. Do not imply ChatGPT subscription access guarantees unlimited/free API inference.

## 2. The user's original product idea

Build a tool that can inspect an unfamiliar code repository and **discover unknown bugs**, rather than only diagnosing a bug report provided by a human. Conventional search-based agents retrieve code deemed relevant to a prompt, but the open-ended command “find any bugs” has no known target. Large portions of the codebase may never be examined.

There are two very different product modes:

- **Bug investigation:** Given a bug report, locate, reproduce and optionally fix it. This was the assistant's original proposal.
- **Autonomous bug discovery:** Given a repository *without bug locations*, systematically look for potential bugs and attempt to verify them. This is what the user ultimately chose.

**Do not substitute the first for the second.** Guided bug reports can be a later feature or internal debugging method, but cannot be the main showcase.

## 3. Friend's proposal and original architecture (from user-provided screenshots)

The friend described an allegedly observed Claude experiment that hid ~100 bugs in a ~60,000-line codebase, with finding rates of roughly 13%–27%. **This is a user-provided anecdote, not an independently verified scientific benchmark**, and must not be repeated as proven fact. The underlying hypothesis is that relevance-based searching leaves parts of the repository unexplored.

The friend suggested:

1. **Systematic scanning** throughout the repo, perhaps with sub-agents scanning one section at a time, instead of opportunistic code retrieval alone.
2. **Coverage heat map:** Code begins “cold” and becomes “hot” as it gets inspected/tested. The user's interface should show an entire repository's inspection state.
3. **Coverage/evidence ledger:** Persist per-function progress and evidence outside the model context window. Agents should not carry the entire repository in context.
4. **Dependency sensitivity:** Changing code may make previous checks for dependent code stale; rescan affected areas.
5. **Graded testing evidence:** “Tested” is not a binary property: running a function is different from testing dependencies, edge cases, or related vulnerabilities.
6. **Context-window engineering:** Divide work into bounded context packages so a scanning agent sees its target and relevant callers/callees, not the full repository.
7. A proposed architecture diagram: `Repository -> Indexer (functions + call graph) -> Coverage ledger (unseen/read/tested/confirmed/cleared) -> Planner (pick uncovered) -> Scan agents (one unit + callees) -> Verifier (proof in sandbox) -> Coverage ledger -> Coverage map (reads ledger live)`. User clicks a cold area to influence subsequent prioritization. Changed functions become unseen/stale again.

Original screenshot references:
- `screenshots/friend_heatmap_messages.png`
- `screenshots/friend_testing_messages.png`
- `screenshots/friend_architecture.png`

**Important:** The user asked for critical thinking, not automatic agreement with the friend's plan. It is appropriate to improve or reject elements when justified.

## 4. Architectural critiques and conclusions from earlier discussion

### 4.1 Line-by-line scanning is not equivalent to effective bug discovery

The friend suggested scanning every line, but bugs may depend on cross-function behavior, concurrency, invariants, and assumptions. Function/method-level units with dependency-aware context are a more useful initial reasoning granularity. Indexing and traversing all eligible functions provides a meaningful observable coverage denominator. **Completing inspection does not mean the function is bug-free.**

### 4.2 Keep deterministic control around genuinely agentic reasoning

Code inventory, traversal, file reference validation, state recording, and test execution control should be deterministic. LLM reasoning is used to form detailed bug hypotheses, request bounded additional context where supported, and propose reproductions. The assistant originally called the traversal component a “deterministic scheduler.” The user objected because they did **not** request time-based scheduling or a scheduler tool. The correct MVP is simply an **on-demand sequential scan loop** triggered by pressing Start Scan or issuing a CLI command. Do not build a scheduling service, cron job, daemon, queue infrastructure, recurring scan, or background monitor.

### 4.3 Inspecting, finding, and verifying are distinct

A code unit may have been inspected yet contain unresolved hypotheses. A discovered suspected bug is not a reproduced bug. A generated failing test does not by itself establish a legitimate defect because the test's oracle may be wrong. Report meaningful evidence tiers (suspected, reproduced, independently confirmed, not reproduced, inconclusive, error) and preserve output and rationale. Test execution problems are not automatically application bugs.

### 4.4 Heat map is a core functional feature, not visual fluff

At one point the assistant reacted to “functionality first” by removing the dashboard and heat map. **The user explicitly rejected that overcorrection.** A real interactive heat map that reveals which functions the system examined and links to findings/evidence is part of MVP acceptance. It is an **observability and accountability mechanism**, not merely cosmetic. Don't drop it to create a CLI-only tool.

### 4.5 Defer complexity rather than deleting necessary capabilities

For the first working version, do not build a multi-agent swarm, graph-database system, auto-patching PR system, elaborate dependency invalidation, cloud deployment, real-time hosted SaaS, or cross-language compiler infrastructure. A single model worker, sequential function traversal, bounded context, and honest evidence is enough to prove or disprove the core thesis. The user did not ask for scheduling. Dependency invalidation on future commits remains a possible extension, not a P0.

## 5. The evolution of the design and what was rejected

The conversation included multiple successive designs. **Only v4 is current.** The earlier versions explain choices but are superseded:

1. **Initial assistant pitch:** A bug-report-driven investigation/repair agent, with FastAPI, NiceGUI, LangGraph/custom orchestration, Docker, pytest, possible patches, and an evaluation harness. User then introduced the friend’s different ambition: unknown-bug discovery and a heat map.
2. **Coverage-guided architecture:** Inventory functions, dependency-aware context, ledger, scanning agent, verifier, and coverage heat map. The discussion initially proposed SQLite, dedicated scheduling, multi-agent scanning later, and fairly elaborate infrastructure.
3. **First full handoff (v1/v2):** Large implementation and QA packages with the above components. User pushed back against technology being selected because of their prior experience.
4. **Stack-neutral reevaluation:** The user emphasized the FDE portfolio value, modern AI-system practices, vibe coding, free/no-additional-spend operation, and no fixed preference for their existing tools. Assistant briefly proposed local scanner + publicly hosted React results dashboard, then fully local React + FastAPI + SQLite.
5. **Local-only change:** User stated public hosting was unnecessary; a dashboard should run locally when invoked. Hosting and deployment were removed. Assistant still kept React/API/database infrastructure temporarily.
6. **Core-first v3:** User objected to “deterministic scheduler,” unnecessary infrastructure, and focus on extras. Assistant removed scheduler/database/API/frontend and focused on `scan repo -> reason about bugs -> verify -> local report`. This **went too far** by removing the heat map.
7. **Current v4:** User clarified that functionality-first still includes the heat map. Current implementation is a **local, user-triggered scanning engine + real interactive function coverage heat map and findings drilldown**, light on infrastructure.

Do not reintroduce v1/v2 architectures because they look more impressive. FDE-readiness here comes from a technically justified, effective AI system, reliable evidence, and intelligent tradeoffs—not stacking frameworks.

## 6. Current approved MVP requirements (P0)

See `build/PRODUCT_SCOPE.md`, `build/HEATMAP_SPEC.md`, `build/SCHEMAS.md` for exact acceptance conditions. The essence:

**P0 — Core bug discovery**

- User picks an authorized local Python repository and explicitly starts a scan, either through UI Start Scan or CLI.
- Deterministically enumerate **eligible Python functions/methods** using AST without importing or executing target code during indexing. Record scope exclusions/failures and honest denominator.
- Sequentially visit selected functions (no scheduler service), assembling source, imports, best-effort relevant one-hop dependencies, and bounded LLM context.
- Obtain structured bug hypotheses with specific file/line, triggering input/conditions, predicted actual behavior, expected behavior, and rationale/oracle basis. Validate references against the actual scanned snapshot.
- Attempt to reproduce findings using generated focused tests **only** in a resource-limited, network-disabled, nonprivileged Docker sandbox after user approval. Distinguish environmental errors, inconclusive verification, and actual reproduction.
- Persist real, local run artifacts (`JSON`/`JSONL`) sufficient to re-open the run. No requirement for SQL database or a hosted API.

**P0 — Functional visibility**

- A **locally opened dashboard** with repository path, Start Scan button, optional verification control, and actual scan progress.
- Real **function-level coverage heat map** grouped by file: one cell per selected eligible function. Cells accurately reflect artifacts from the specific scanned snapshot. Selecting a cell/function displays source location, inspection outcome, suspected issues, reproduction test and output, plus oracle rationale.
- Honest categories: unseen, in-progress, inspected, suspected, reproduced, error/incomplete. **Blue/inspected does not imply safe; red/reproduced denotes a demonstrated claimed failure, not a general vulnerability rating.**
- Can reopen prior local run after restart. No automatic scan just because dashboard loads or rerenders.

**P0 — Credibility and constraints**

- A real AI inference path, not fixture hardcoding or fake model output passed off as performance. Fake provider is allowed to test infrastructure but must be plainly marked and excluded from claims of AI bug-finding quality.
- No unexpected service bills. Check whether subscription-backed Codex CLI access is available; if not, surface provider-unavailable rather than silently calling paid model APIs. Access is online and can have usage limits.
- Untrusted repositories, prompts, and generated tests must be sandboxed/validated; do not run arbitrary repository code on the host; do not transmit private, sensitive repository content to cloud inference without authorization.
- The **QA plan and answer key stay separate from implementation and the scanner model**, to avoid contaminating results.

## 7. Latest v4 preferred implementation (subject to better justified choices)

Current v4 handoff recommends a very light architecture:

- **Python 3.12+**, `uv`, `ast`, Typer, Pydantic.
- **Codex CLI** via eligible ChatGPT subscription authentication, if available. Abstract provider details and support a clearly marked fake provider for mechanical tests; never silently use a billable API.
- **Docker + pytest** for restricted, disposable test execution only. Fail closed if Docker is unavailable.
- **Streamlit + Plotly** for a minimal interactive local UI and function-level coverage map. Streamlit is chosen for delivery speed and low infrastructure burden, **not because the user previously knew it**. The user remains open to other technically justified technologies, but any change must preserve MVP behavior and deadline.
- **Per-run JSON/JSONL** persistence, instead of a separate database service.
- A single `scan_repository(config, progress_callback)` Python engine shared by CLI and Streamlit; no standalone FastAPI web server or deployed back end needed.

Current v4 conceptual path:

```
User clicks Start Scan / invokes CLI
    -> Python AST inventory
    -> sequential function traversal
    -> bounded dependency-aware context
    -> AI bug hypotheses
    -> test generator + restricted Docker verification (if approved)
    -> local run artifacts (JSON / JSONL)
    -> Streamlit heat map + findings drilldown
```

This diagram is conceptual, not a demand for a specific framework. The order of development can put the core engine and reproducibility before dashboard polish, but the dashboard is required in the delivered MVP.

## 8. Timing, development style, and definition of done

The latest target is **Sunday, November 22, 2026**. The user wants a working MVP quickly, with **functionality first**, not months of engineering. Preferred implementation strategy:

1. Verify local runtime / authentication / Docker requirements; do not assume available model usage or silently spend money.
2. Implement deterministic AST inventory and honest coverage accounting.
3. Implement one real model scan path with bounded context and strict structured hypotheses.
4. Implement focused sandboxed reproduction attempts, preserving evidence.
5. Implement a small **real** local heat map with progress and per-function drilldown, driven by saved artifacts.
6. Use independent QA to measure known-bug recall, false positives, sandbox safety, and UI fidelity. Report limitations honestly.

If time is tight, cut visual flourish, auto-fixing, fancy dependency graphs, advanced charts, multiple model providers, history comparisons, and parallel scanning. **Do not cut actual AI discovery, honest verification, heat-map fidelity, or independent evaluation.**

Success means a user can start a scan of an unfamiliar small Python repository, see which eligible functions were inspected, browse genuine AI-generated bug hypotheses, review attempted reproductions (including failures or inconclusives), and reopen the results locally. The real model's bug detection performance must be measured; **no promise that any model will find all planted bugs**.

## 9. Independent QA and evaluation strategy

QA lives in a **separate package**. Its hidden bug fixture includes planted bugs, a ground-truth JSON, negative controls, and independent oracle tests. Give **only the build package + context** to the implementation agent. Provide QA package to a separate evaluator or inspect it yourself; do not feed its known answers into the scanner or coding agent in advance. The latest v4 QA docs define tests for inventory, path validation, model failures, provenance, Docker isolation, map accuracy, UI side effects, and saved-run loading.

Metrics are per known *root cause*: bug recall, adjudicated precision, reproduction rate, model calls/cost if measurable, inspection coverage, skips/errors, and heat-map fidelity. Distinguish real model from fake provider, hypothesis from independently confirmed bug, and missed bug from failed infrastructure.

## 10. Important technical and product boundaries

- “Deterministic traversal” does **not** mean “scheduled scanning.” Scanning only occurs on explicit user action.
- “100% of functions inspected” does **not** mean “100% of bugs found” or “100% code correctness.”
- A model-generated test failing does **not** prove a bug unless the expected behavior has a justified oracle.
- Dependency graph resolution is best-effort for dynamic Python, not guaranteed perfect.
- One function may have multiple issues and multiple statuses; the heat map is a simplified projection, not the complete evidence model.
- Heat map is **not optional**, even if a CLI works.
- No requirement to be publicly hosted; the user explicitly prefers local invocation.
- No requirement to use previous work technologies such as NiceGUI, FastAPI, PySpark, or Azure. Do not choose tools for familiarity alone.
- No new paid services or paid API fallback without explicit authorization.
- Prior assistant files are a **design handoff**, not a completed application or verified working benchmark.

## 11. Questions the next agent should answer through implementation, not unnecessary user reconfirmation

- Can Codex CLI authenticate locally with the user's available subscription? If not, can the system fail explicitly while mock-driven development and static plumbing proceed?
- What minimal method safely passes only authorized bounded code to an LLM runtime?
- Can generated tests execute safely in the chosen local Docker restrictions? If unsupported, mark reproduction inconclusive rather than running on host.
- How will the dashboard truthfully and promptly reflect newly saved inspection states, without reruns causing duplicate scans?
- How will the system distinguish a *real* bug from an invalid generated oracle or environmental failure?

Work through those engineering questions and document decisions rather than starting another sprawling framework-selection exercise.

## 12. The user's own most important directives (paraphrased)

> Build a productive, work-forward project that demonstrates understanding of AI systems for a Forward Deployed Engineer opportunity.

> AI agents struggle to discover bugs in large repos with open-ended search. Systematic inspection plus evidence may be a worthwhile solution.

> Do not pick technologies because I happen to have used them; this is vibe coded and should expand my profile.

> I have no additional paid service budget, and I prefer it to run locally.

> It should scan **when I tell it to**, not on a schedule.

> Most important is whether it can **correctly identify real bugs**.

> Keep the heat map and function-level evidence inspection in the MVP; they are part of functionality, not nice-to-have decoration.

## 13. Exactly what to do next

1. Read this file and `context/USER_REQUESTS_AND_DECISION_HISTORY.md`.
2. Read the current v4 `build/` specifications in the package; v4 supersedes older attempts.
3. Inspect your machine's available tools (Python, uv, Docker, Codex CLI) without making chargeable calls.
4. Implement **one milestone at a time**, stating files changed, commands executed, observed results, and blockers.
5. Do not claim that a fabricated fixture or fake provider represents live bug discovery.
6. Keep a lightweight `DECISIONS.md` and document deviations from v4 when justified.
7. Complete an end-to-end local scan + interactive heat-map demo before adding anything nonessential.

**One-sentence product brief:** *RepoMedic is an on-demand, local, coverage-guided AI tool that systematically examines unfamiliar Python repositories for unknown bugs, attempts evidence-based reproduction, and shows exactly where it looked and what it found in an interactive function-level heat map.*
