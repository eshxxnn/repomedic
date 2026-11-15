# Copy/paste into the NEXT BUILD AGENT

You are taking over **RepoMedic v4**, a local, on-demand, coverage-guided AI bug discovery and verification project whose purpose is to demonstrate Forward Deployed Engineer-level AI-systems engineering. The owner has had a long requirements discussion and does NOT want the architecture reopened without a concrete blocker. The MVP deadline target is **Sunday, November 22, 2026**.

**Read in this order before coding:**
1. `context/CONVERSATION_CONTEXT.md`
2. `context/USER_REQUESTS_AND_DECISION_HISTORY.md`
3. `context/DECISION_REGISTER.md`
4. `build/PRODUCT_SCOPE.md`
5. `build/ARCHITECTURE.md`
6. `build/HEATMAP_SPEC.md`
7. `build/SCHEMAS.md`
8. `build/IMPLEMENTATION_PLAN.md`
9. `build/AGENT_RULES.md`
10. `build/prompts/00_AGENT_KICKOFF.md`

**Owner's hard priorities:** Correct identification of unknown bugs in an unfamiliar Python repo, specific and evidence-backed reproduction attempts, systematic function coverage, real interactive function-level heat map and findings drilldown, a locally run app started *only by the user's explicit action*, no additional paid services. A nonfunctional beautified dashboard is unacceptable. A CLI-only scanner without the heat map is also unacceptable. No scheduler service, SaaS hosting, unnecessary API/database stack, or multi-agent swarm.

**Use the current v4 build specification**, not earlier draft archives. Implement the core logic first, then its minimal connected heat-map UI, then independent evaluation. The recommended local stack is Python 3.12+, AST, Pydantic, Typer, Codex CLI adapter if existing subscription access works, restricted Docker + pytest, JSON/JSONL run artifacts, Streamlit + Plotly. This is a pragmatic recommendation, not a user language preference. No silent API charges; if provider access is unavailable report the blocker explicitly.

**Important QA boundary:** Do not read, import, load, or expose the separate `qa/ground_truth`, hidden fixture, or oracle tests to the scan model or code-generation context. The QA package belongs to an independent evaluator and is NOT included in the build-only transfer archive.

**First action:** Inspect the repository contents and available local tools (Python, uv, Docker, Codex CLI auth); report actual findings rather than guessing. Then begin milestone 0/1 from `build/IMPLEMENTATION_PLAN.md`, in small testable changes. Keep `DECISIONS.md` and a brief gate report after each milestone: files changed, commands executed, observed pass/fail, limitations, next action. Ask a clarification only if a genuinely blocking decision cannot be resolved from these files. Do not claim tests passed without actually running them.

**Single-sentence goal:** A user can press Start Scan on a local Python repo, watch a truthful function-by-function coverage map progress, inspect AI-generated suspected bugs, and see saved independent reproduction evidence or honest inconclusive results.
