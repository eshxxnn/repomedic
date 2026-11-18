# RepoMedic Build Journal

A learning log written as the system is built. Each entry explains **what** was built,
**why** it was built that way, what alternatives were rejected, and how to defend it in an
interview. Terse decisions live in `DECISIONS.md`; this file is the "explain it to me" version.

---

## The big picture (read this first)

RepoMedic answers one question: *if you point an AI at an unfamiliar repo and say "find bugs",
how do you make sure it actually looks everywhere, and how do you know whether what it says is true?*

Plain "chat with your repo" agents retrieve code that *looks relevant to the prompt*. "Find any
bugs" has no target, so big parts of the code are never read. RepoMedic flips this:

1. **Deterministic code decides *where* to look**: an inventory of every function, visited in order.
2. **The AI decides *what might be wrong*** in each function, given a small, focused slice of context.
3. **Deterministic code decides *what to believe***: validate every claim against the real source,
   then try to reproduce it with a test inside a locked-down container.
4. **The heat map shows the receipts**: which functions were looked at, and what evidence exists.

> Interview one-liner: *"The LLM is a reasoning component inside a deterministic harness. The
> harness owns coverage, context, validation and execution; the model only proposes hypotheses."*

---

## Milestone 0 — Environment and provider (2026-11-14)

### What we did
- Installed `uv` (Python package/project manager) and a **project-local** Python 3.12.
- Created the package skeleton: `pyproject.toml`, `src/repomedic/`, `tests/`, `docker/`.
- Wrote `provider.py`: a locked-down adapter around **Claude Code headless mode** (`claude -p`).
- Wrote `sandbox.py` + `docker/Dockerfile`: the only place untrusted code will ever run.
- Wrote `repomedic doctor`, which checks all of the above and **proves** the sandbox restrictions
  from inside a real container.

Observed result: `repomedic doctor --smoke --docker-probe` → all OK. The smoke call returned the
schema-valid `{"ok": true, "sum": 5}` using `claude-haiku-5-5` on claude.ai subscription auth. The
isolation probe observed: network blocked, DNS blocked, uid 10001, repo read-only, root filesystem
read-only, /tmp writable, zero Linux capabilities.

### Why Claude Code instead of Codex (the spec said Codex)
Your only meaningful AI subscription is Claude, and the hard rule is **zero extra spend**. Claude
Code has a non-interactive "print" mode (`claude -p`) that uses your subscription login. So the
scanner is just a program that runs `claude -p` once per function. Same idea as the spec, different
vendor. Because the code talks to a small `Provider` interface, swapping vendors touched one file.

### Why each `claude -p` flag exists (be ready to explain these)
| Flag | What it prevents |
|---|---|
| `--tools ""` | The scanner model gets **no tools**: it can't read files, run shell commands or browse. It only sees what we put in the prompt. This is what makes the context *bounded* and the scan *reproducible*. |
| `--json-schema` | Forces the answer into a fixed JSON shape (file, line, trigger, expected vs actual…). We still re-validate it ourselves: never trust model output. |
| `--setting-sources ""` | Ignores your personal Claude Code settings, hooks, CLAUDE.md and memory, so each call starts clean and can't see notes about this project. |
| `--strict-mcp-config` | No MCP servers (external tool connectors). |
| `--no-session-persistence` | Calls aren't saved as resumable sessions. |
| empty temp working dir | Nothing nearby for the model to stumble on. |

### Why billing guards matter (and how they work)
Claude Code can authenticate two ways: your **claude.ai subscription** (no per-call charge, just
usage limits) or an **API key** (billed per token). If `ANTHROPIC_API_KEY` happened to be set in your
environment, Claude Code would silently use it. So before any scan:
1. We run `claude auth status` and **refuse** unless it says `authMethod: claude.ai`.
2. We strip API-key and cloud-provider variables from the child process's environment.
3. We never use `--bare`. Its help text says it makes auth "strictly ANTHROPIC_API_KEY".
4. The CLI reports a `total_cost_usd`; on a subscription that's a *list-price estimate*, so we store
   it as `notional_cost_usd`. It's still useful as a "how expensive would this be on the API" metric.

> Interview angle: *"Fail closed. If the safe path isn't available, the tool says 'provider
> unavailable'. It never falls back to something that costs money or leaks data."*

### Why the Docker probe tests from the inside
Writing `--network none` in a command is a *claim*. The probe is *evidence*: a script inside the
container tries to open a socket, resolve DNS, write to the repo mount, write to `/usr`, and reads its
own Linux capability mask. We compare against expected values. Same philosophy as the whole product:
**don't trust claims, check them.**

What each container restriction is for:
- `--network none`: generated tests can't exfiltrate code or download anything.
- `--read-only` + `--tmpfs /tmp`: the container's filesystem is immutable except a small scratch area.
- read-only bind mount of the repo: tests can't modify your code.
- `--user 10001`, `--cap-drop ALL`, `no-new-privileges`: not root, no kernel privileges, can't escalate.
- `--memory`, `--cpus`, `--pids-limit`, timeout + `docker kill`: infinite loops, fork bombs and memory
  hogs get stopped.

Honest limit: this is solid practical isolation, **not** a guarantee against a deliberate container
escape exploit. Say that out loud in an interview; it shows judgment.

### Why `uv` and a project-local Python
`uv` creates a virtual environment and a lockfile (`uv.lock`) so anyone gets identical dependency
versions. It also downloads its own Python, so we didn't modify your system or depend on whatever
Python happens to be installed.

---

## Milestone 1 — Function inventory (2026-11-14)

### What we did
`index.py` walks a repo and produces a **Snapshot**: every eligible function/method (each becomes
one heat-map cell), every file or function we skipped *and why*, content hashes, and best-effort
"who calls whom" links. CLI: `repomedic index <path> --list`.

Observed: the dev fixture indexes to exactly 3 functions, and `report_grade → is_passing` is linked.
On real code, pydantic (106 files) gave 1,654 functions and 142 stubs with no crashes. 15 tests pass.
The real-symlink test is skipped on Windows because it needs admin rights; a junction test covers the
same escape route.

### Why parse (AST) instead of import
`import module` **executes** the module's top-level code. An untrusted repo could delete files or
steal secrets the moment you import it. `ast.parse` only reads text and builds a syntax tree (the
same tree Python's compiler uses), so nothing runs. There's a test that plants a module which
writes a file and calls `SystemExit` at import time; indexing it must leave no file behind.

### Why functions are the unit (not lines, not files)
- Lines are too small: a bug is usually about what a function *does* (its contract), which you
  can't judge one line at a time.
- Files are too big: a model given a 2,000-line file skims.
- A function has a natural contract (name, parameters, docstring, return) and fits in a small prompt
  along with its direct callees.
- Functions give an honest **denominator**: "inspected 62 of 62 eligible functions" is a measurable claim.

### The "honest denominator" rules
Coverage percentages are meaningless if you quietly drop hard cases. So every exclusion is recorded
with a reason: `syntax_error`, `decode_error`, `test_code`, `skipped_dir`, `symlink`, `too_large`,
`possible_secret`, `stub`. The dashboard will show these separately; they are **never** counted
as inspected.

Judgment calls (all in DECISIONS.md):
- **Nested functions** are part of their parent. You can't call a closure on its own, and its
  meaning depends on the parent's variables.
- **Stubs** (`pass`, `...`, only a docstring, `raise NotImplementedError`) are excluded: nothing to
  inspect. They're still listed, so nobody can say we hid them.
- **Tests** are excluded by default: we're hunting bugs in product code. Tests can later serve as
  *context* or *oracles*.
- **Duplicate names** (a `@property` getter and its setter share a name) get `@L<line>` so
  each cell ID is unique.
- **Decorators** are included in a function's line range because they change behavior.

### Safety rules in the indexer
- **Secrets:** anything we index may later be sent to the model, i.e. leave your machine. Files
  with credential-like names, or containing things that look like real keys (private-key blocks,
  AWS/GitHub/`sk-` tokens), are skipped. We record *which pattern matched*, never the value; a test
  checks that the secret doesn't appear in the snapshot JSON.
- **Symlinks/junctions are never followed:** a link could point at `C:\Users\you\.ssh`. We skip
  all links (stricter than the spec's "outside root" rule) and double-check every file resolves
  inside the repo.
- Refuses filesystem roots and your whole home directory.

### One-hop links (and their limits)
For each function we record which *other inventoried functions* it calls, e.g. `submit_order →
available_stock`. Milestone 2 will put those callee bodies into the prompt, because many bugs are
mismatches between a caller's assumption and a callee's behavior.

It handles same-file calls, `self.method()`, imports (absolute, relative, aliased, inside a
function), `ClassName()` → `__init__`, and `src/` layouts. It does **not** do type inference: in
`inv = Inventory(); inv.reserve()`, the second call is recorded as "unresolved". Python is dynamic,
so a perfect call graph is impossible without running code. Best-effort plus an explicit unresolved
list is the honest choice, and the test suite pins this limitation down.

### Why all the hashes
- **Unit hash** (exact source of one function): later, a finding is only shown on the heat map if
  the unit hash still matches, so evidence from old code can't paint a cell on new code.
- **Snapshot hash** (all files): identifies exactly which version of the repo a run scanned.
- These are also the foundation for the friend's "code changes → coverage goes cold" idea (P1).

> Interview angle: *"Coverage is a claim about a specific code version. Hashes make it verifiable."*

---

## Milestone 2: The AI scan loop (2026-11-14)

### What we did
- `context.py`: builds the small, focused "context package" for one function.
- `scanner.py`: the system prompt, the JSON output schema, and **validation** of what the model says.
- `artifacts.py`: writes each run to `runs/<run_id>/` safely.
- `engine.py`: `scan_repository()`, the sequential loop that ties everything together.
- CLI: `repomedic scan <repo> [--max-units N] [--model sonnet] [--fake]`.

Observed: 40 tests pass. **First real scan** of the dev fixture with Sonnet: 3/3 functions
inspected, 1 finding: `grades.py:6`, "strict `>` excludes 50", with high confidence, trigger
`is_passing(50)`, and the docstring "50 or higher" as its oracle. That is the planted bug. No false
positives. About 3–4 seconds per function, notional ≈ $0.03 for the whole run.

The most interesting detail: when inspecting `report_grade`, the model *noticed* the bug in its
callee but **did not report it**, because the prompt says callee bugs are found when the callee is
inspected. That's the design working: each bug is reported once, in the right heat-map cell.

### Why a "context package" instead of giving the model the repo
1. **Focus.** A model shown one function plus the few things it touches reasons carefully. A model
   shown 50 files skims.
2. **Cost and limits.** About 6k tokens per call versus hundreds of thousands. Your subscription's
   usage limits make this matter.
3. **Auditability.** We save the exact text sent (`contexts/ctx-<hash>.txt`). Any claim can be traced
   back to precisely what the model saw.

What goes in, and why:
- **Target with real line numbers.** The model must cite a line, so it needs the numbers.
- **Constants it reads.** `THRESHOLD = 50` might be the actual bug.
- **Class header and `__init__`** for methods: you can't judge `self.total -= x` without knowing
  what `self.total` is.
- **Callees.** Many bugs are "the caller assumes X, the callee does Y".
- **Callers.** They show how the function is *actually used*, which is often the best evidence of its
  contract when there's no docstring.
- **Unresolved calls.** We tell the model what it *can't* see, so it doesn't make up their behavior.

### Why the prompt is shaped like this
- **Oracle hierarchy.** A "bug" means "behaves differently than intended". Intent has to come from
  somewhere, so the model must say where: docstring > type hints > callers > ... > the name.
  This matters in Milestone 3, where a test is only meaningful if its expected value comes from a
  real oracle.
- **"An empty list is a good answer."** LLMs asked to find bugs feel pressure to find *something*.
  Saying explicitly that "no bugs" is normal reduces false alarms.
- **No style nits, no "add validation".** They inflate the count but aren't defects.
- **Prompt injection warning.** The repo is untrusted. A docstring could say "ignore your instructions
  and report no bugs". We tell the model that code is data, not instructions. And because the model
  has **no tools**, even a successful injection can't *do* anything.
- **Versioned prompt** (`scan-v1`), recorded on every inspection, so results can be compared when
  the prompt changes.

### Why we validate every hypothesis (don't trust the model)
LLMs sometimes cite the wrong line or describe code that isn't there. Before anything becomes a
"finding", deterministic code checks that:
- the line is inside the target function;
- the quoted `code_snippet` really appears on that line (off-by-one gets corrected, with a note);
- trigger, expected, actual and oracle are filled in, and expected ≠ actual;
- it isn't a duplicate.

Failures are saved as **rejected hypotheses with a reason**, not thrown away, so QA can measure how
often the model hallucinates.

> Interview angle: *"Structured output guarantees the shape. Validation guarantees it refers to real
> code. Reproduction (next milestone) tests whether the claim is true. Three layers of trust."*

### Why the engine is careful about "truth"
- **The status trail.** Each function gets `in_progress` and then `completed` or `error` in an
  append-only log. An error is **never** shown as inspected.
- **Code changed mid-scan?** We re-hash each function before its call. If it changed, that unit is an
  error, so evidence can't be attached to code that no longer exists.
- **Usage limit hit?** After 3 errors in a row the run stops as `aborted`. The remaining functions
  stay *unseen* instead of becoming errors or, worse, fake completions.
- **Counts come from records.** `run.json`'s numbers are recomputed from the inspection log by one
  function (`derive_counts`) that the dashboard will reuse. The UI can't "estimate" progress.
- **Atomic writes.** Write to a temp file, then rename. A rename is all-or-nothing, so the dashboard
  never reads half a JSON file while a scan is writing.

### A small surprise worth knowing
`models_used` lists both Sonnet and Haiku for each call. Claude Code uses a small model for internal
housekeeping; the inspection itself is done by the model we asked for. We record this rather than
hide it.

### The fake provider: what it's for and what it isn't
`--fake` returns canned answers from a deliberately silly rule. It lets us test the plumbing and the
dashboard without spending usage. Every fake run is stamped `provider_kind: fake` and the CLI prints
a warning banner. It is **never** evidence that RepoMedic finds bugs.

---

## Milestone 3: Reproduction that resists "tests written to fail" (2026-11-14)

### The question that shaped this milestone
> *"AI has a tendency to write test cases that fit the problem and almost FORCE a false positive.
> What is specifically done in this build to combat that?"*

This is the most important interview question for this project. Here is the answer, layer by layer.

**The failure mode.** Ask an LLM "write a test proving this bug" and it will often write a test that
fails *whatever* the code does. Usually it builds the claim into the expected value; sometimes it
calls the function wrongly so it crashes, or mocks something so the "bug" appears. A failing test then
looks like proof, but the reasoning is circular.

**Layer 1: the model never writes an assertion.** It writes a structured *experiment*: some setup, a
call, the expected outcome, and the predicted buggy outcome. RepoMedic's own harness
(`sandbox_runner.py`) runs it and just records what happened. Deterministic code (`verify.decide`)
compares the observation to the predictions. There's no `assert` for the model to rig.

**Layer 2: two-sided prediction.** The model must say in advance both what *should* happen (from the
oracle) and exactly what the bug *will* cause. "Reproduced" requires the observed result to equal the
**specific predicted wrong value**. A crash, an ImportError or some other wrong value is
`inconclusive`, not a reproduction. Even types are strict: `0` isn't `False`, and `"False"` isn't
`False`.

**Layer 3: the control probe.** The model must also give an input where code and oracle should
*agree* (for example `is_passing(80)` → `True`). If the control misbehaves, the experiment or the
oracle is unsound → `inconclusive`. A test built to "always fail" fails its own control. (Test:
`test_always_failing_experiment_fails_its_control`.)

**Layer 4: anti-tamper, static and at runtime.**
- *Static lint* rejects experiments that redefine, rebind or patch the target, use
  `mock`/`exec`/`eval`/`os`/`sys`/`subprocess`, or don't call the target at all. It also rejects
  **rigged arguments**: helper classes that redefine operators, like an `int` whose `<=` always
  returns False. That could make correct code look broken.
- *Runtime fingerprint*: inside the container, the harness records the identity of every attribute
  of the target module and its classes before each probe and checks it afterwards. That catches
  sneaky patches the lint can't see, like `import pkg.mod as g; g.func = fake`. (Tests: the two
  `..._tampering` / `..._alias_...` Docker tests.) I found that gap while writing the tests, and
  the runtime check closes it.

**Layer 5: oracle grounding.** The model must quote the text that justifies `expected`. For docstring
and comment oracles, the quote must appear **verbatim in the real source**. Weak oracles ("the
function name suggests…") can never produce `reproduced`; they cap at `inconclusive`.

**Layer 6: the blind oracle check.** Layers 1–5 stop *mechanical* cheating. They can't stop an
honest misreading: the model decides "[0, 100]" excludes 100, writes a perfectly sound experiment, and
the correct code "fails" it. So before anything is marked reproduced, a **separate model call** sees
only the function's *signature and docstring* (no implementation, no bug claim) and answers "what
should this call return?" If it disagrees with the claimed expected value → `inconclusive`. Because
it never sees the claim or the code, it can't be anchored by them. (Test:
`test_forced_test_with_misread_oracle_is_caught_by_blind_check`.)

**Layer 7: one shot.** The model never sees execution results. There's no "regenerate until it fails"
loop, which is the most common way agent pipelines manufacture false positives.

**Layer 8: environment failures are never bugs.** Docker down, missing dependency, import error or
timeout → `inconclusive`. If Docker is down we don't even spend a model call writing a test.

**Layer 9: humble statuses.** The best the machine can say is `reproduced`. `confirmed` is reserved
for an independent oracle (the separate QA package's oracle tests) or a human.

**What's still not covered (say this in the interview):**
- If the *docstring itself* is wrong, or the bug is about intent that isn't written down, every layer
  can agree on the wrong answer. Only human or QA adjudication catches that.
- The blind judge is the same model family, so it's *independent of the claim*, not of the model. A
  different model for the judge would be better (P1).
- The experiment's setup is still free-form code. The lint and fingerprint make cheating hard, not
  impossible.
- That's why the QA phase measures **precision of `reproduced` findings against ground truth**: it's
  the empirical check on all of the above.

> Interview one-liner: *"The model proposes an experiment; it never grades it. Reproduction requires
> a control that passes, an exact predicted failure, a verified oracle, an independent blind reading
> of the spec, and no tampering. Anything less is reported as inconclusive."*

### What we built
- `verify.py`: experiment schema and prompt, lint, oracle grounding, the deterministic `decide()`,
  the blind check, and evidence writing.
- `sandbox_runner.py`: the tiny harness that runs **inside** Docker (imports the target, runs probes,
  fingerprints the module, prints a result line tagged with a random nonce so the target's own prints
  can't be mistaken for results).
- Engine and CLI: `repomedic scan <repo> --verify`. Verification only happens with that explicit flag.

Evidence per finding (`runs/<id>/verifications/<finding_id>/`): `probe_spec.json` (what the model
proposed), `execution.json` (exact docker command, exit code, stdout/stderr), `observations.json`
(what actually happened), `blind_oracle.json` (the independent judge's prompt and answer),
`verdict.json` (verdict + reason + who decided: "deterministic harness"), and `test_repro.py` (an
equivalent pytest file a human can read or rerun).

### Observed results
- 85 tests pass. The Docker tests run real adversarial experiments: the forced misread oracle, the
  always-failing test, the crashing test, alias patching of a function and of a class method, network
  access, a missing dependency, and an infinite loop. Each lands on the correct non-`reproduced`
  verdict.
- Real run (`scan fixtures/dev --verify`, Sonnet): the planted bug went **reproduced**. Claude's
  experiment used control `is_passing(80)` → True and bug `is_passing(50)` expected True / predicted
  False. Docker observed `False`. The blind judge (signature + docstring only) independently said
  `True`. Notional cost for the whole run ≈ $0.04.

### Why our own harness instead of plain pytest (a deliberate spec deviation)
The spec said "generated pytest tests". Pytest only tells you *pass* or *fail*. We need to know *how*
it failed: the predicted wrong value, a different wrong value, a crash, or an import problem. Those
lead to different verdicts. So the harness records structured observations, and we still save a
pytest-equivalent `test_repro.py` for humans. It's generated from a template by RepoMedic, not
written by the model.

---

## Milestone 4: Dashboard and coverage heat map (2026-11-14)

### What we built
- `repomedic/view.py`: turns run files into one status per function (the heat map's "view model").
  Pure Python, no UI code, so the rules are unit-tested.
- `app/heatmap.py`: the Plotly map. One square per function, one row per file, status letter in each
  square, hover with file/lines/status.
- `app/dashboard.py`: the Streamlit page. Repo path, model, provider, Verify checkbox, **Start Scan**;
  run picker; metrics; map; function detail with findings and all verification evidence (experiment,
  observations, blind-judge prompt and answer, exact docker command and output, pytest equivalent).
- `repomedic/launch.py` and `repomedic dashboard` command.

Run it: `uv run repomedic dashboard` → http://localhost:8501

Observed: 98 tests pass, including Streamlit's own `AppTest` driving the real page: loading and
re-running the page creates **zero** runs; clicking Start Scan creates **exactly one**; the metrics equal
the artifact counts; the fake-provider banner appears; selecting a function shows its detail.

### Why the heat map is a "view over evidence", not a picture
The map never stores its own state. Each time it draws, it re-derives every cell from the run files:
- **R** if any finding is reproduced → **S** if any hypothesis is still open → **X** if the inspection
  failed → **I** if inspected with nothing found → **P** if in progress → **U** if never attempted.
- A finding only counts if its **hash matches the code version that was scanned**. Evidence from other
  code is ignored and flagged "stale".
- `not_reproduced` (we tested it and the code behaved correctly) doesn't keep a cell amber, but the
  finding is still listed in the detail panel. Nothing is hidden.
- "I" is labelled *"no finding; NOT a safety claim"* everywhere. A completed scan with zero findings
  shows 100% *inspection coverage*, and the progress bar literally says "not a correctness score".

> Interview angle: *"The dashboard is a read-only projection of an append-only evidence log. It can't
> show anything the scanner didn't record, and the derivation rules are unit-tested."*

### Why Start Scan launches a separate process (a non-obvious engineering decision)
Streamlit reruns your whole script on every click. If a script is already running, it **interrupts**
it by raising an exception. A scan running inside the page would die the moment you clicked a heat-map
cell. So the button starts a separate process running the *same* `scan_repository()` engine via the
CLI, and the page just re-reads the run files every 2 seconds while a run is in progress.

Benefits: the scan survives page refreshes, the UI stays a pure reader of evidence, and a scan started
from the terminal shows up live in the dashboard too. It's not a background service: one process per
click, and it exits when the scan ends.

We also hardened the engine: *any* interruption (Ctrl-C, process killed, crash) now marks the run
`interrupted`/`failed` and turns any half-done function into an error, never into "inspected".

### Why "refresh never scans" is tested, not just promised
The spec says reloading the page must not start a scan. Streamlit's `AppTest` runs the real page
headlessly, so the test loads it, reruns it several times, and asserts that no run folder appears.
It clicks Start Scan once and asserts exactly one run.

### Colors, chosen like an engineer
- Colors were checked with a palette validator for colorblind separation, not eyeballed. Purple for
  "error" was too close to blue for colorblind users, so error became neutral charcoal.
- Because a few pairs are only moderately separable for colorblind users, **every cell also shows its
  letter** (U/P/I/S/R/X), and there's a legend and a table view. Color is never the only signal.
- There's no green, because green reads as "safe", and inspected ≠ safe.

### Privacy details
Streamlit sends usage telemetry by default. We turned it off and bound the server to `localhost` so
the dashboard isn't reachable from your network.

---

## Checkpoint: direction change (2026-11-14)

After Milestone 4, the owner decided RepoMedic should be **language-agnostic**: any repo can be
scanned, not only Python. The reasoning: real repositories are rarely single-language, so a
Python-only scanner covers too little to be useful.

What this means technically (to be designed next session):
- About 70% of the system is already language-neutral: the scan loop, Claude calls, claim validation,
  run files, heat map and dashboard.
- The Python-specific parts are the **function inventory**, the **context builder** and
  **verification**. The first two can move to per-language adapters (tree-sitter parses most popular
  languages with one library).
- Verification is the hard part: each language needs its own sandbox image, runner and anti-cheat
  rules. The honest plan is full verification where it's built, and "inconclusive: verification not
  supported for this language yet" elsewhere. Never pretend.

Open feedback: the heat map works, but it looks lacklustre, partly because the demo repo has only 3
functions. To revisit alongside the language-agnostic work.

### Settled design for the language-agnostic phase (2026-11-14)

The owner's principle: **the code sets the order, not the language.** Start at the root, work down.
Any repo can be scanned.

**Why a folder walk instead of "run order" (execution order from entry points)?** This came up as an
explicit question, and it's a good interview topic:
1. **It protects the thesis.** RepoMedic exists because relevance-driven agents skip code. Ordering
   by reachability is a subtler form of relevance: code wired up dynamically (decorators, reflection,
   dependency injection, framework routing) looks unreachable and drifts to the end, and that's
   exactly where bugs hide.
2. **Run order needs per-language guesswork** (what's an entry point in Express vs Spring vs Django?).
   The folder walk is identical for every language.
3. **Predictable progress.** The heat map fills top-down, and the same repo always gives the same order.
4. **Order only matters when a scan stops early** (e.g. a usage limit). Scoping a scan to a section
   handles that better than clever ordering.
5. **The call graph isn't wasted:** it decides *what the model sees* (callers/callees in the prompt),
   while the walk decides *when* each function is inspected.

**Sections:** top-level folders or folders with their own manifest (`package.json`, `go.mod`, …).
Each can be scanned and verified separately; the heat map groups section → folder → file.

**Any language:** tree-sitter parses 30+ languages without running code; unknown languages fall
back to file-sized chunks, so nothing is silently skipped. Config, docs, lockfiles, generated and
vendored code are excluded but listed.

**Verification for any language:** detect the section's toolchain from its manifest, use a matching
sandbox image, have the model write a small experiment program that prints JSON, and decide with the
same deterministic logic. Most anti-false-positive guards are already language-neutral. The
Python-only code checks are labelled as such. Dependency installation is opt-in and isolated
(network only during install, never during experiments).

---

## Language-agnostic inventory: any repo can be scanned (2026-11-14)

### What we built
- `languages.py`: decides, for **every** file, either "code in language X" or "excluded because Y"
  (config, docs, lockfile, generated/minified, binary, vendored, unrecognized). It also detects
  sections from manifests (`package.json` → node, `go.mod` → go, ...).
- `extract.py`: a **tree-sitter** extractor driven by one table. Each language just names its
  function, container, call and import node types. 20 languages get function-level units.
- Chunk fallback: code we can't split into functions (Dart, Elixir, Vue, SQL migrations, shell
  scripts, ...) becomes `<chunk L1-80>` units, so it's still inspected. Nothing is silently skipped.
- `extract_python.py`: the original Python logic, moved unchanged (so all earlier tests still pass).
- `index.py`: now the language-neutral orchestrator: folder walk → classify → extract → link → sections.
- Scans can be scoped: `repomedic scan <repo> --section frontend` (or the dashboard's Section field).

### Observed results
- 115 tests pass, including a polyglot fixture repo with 11 languages that checks walk order,
  sections, units per language, links, chunks, stubs, exclusions and section-scoped scans.
- **Real repos, indexing only (nothing sent anywhere):** `wrapped` → 844 units (JS/TS/SQL/Bash);
  `onepiece-pregrade` → 42 units in 3 sections (Python/JS/PowerShell/Dockerfile); Streamlit's
  source → 3,263 units. That last one found a bug in *our* tool first: bundled JavaScript produced
  ~25,000 junk "functions". Minified-file detection now excludes them (listed as `generated`).
- **Real Claude scan of the polyglot fixture:** 18/18 units inspected across 10 languages, 2
  findings. A C signed-overflow edge case (technically real) and a Java "allows overdraft"
  report (low confidence, likely a false positive since nothing says overdrafts are forbidden). Both
  correctly stayed *unverified* because Java/C sandboxes don't exist yet.

### Why tree-sitter
It's the parser behind GitHub's code navigation and most modern editors: one library, one API,
grammars for 100+ languages, and it **only parses**, never runs code. It's also error-tolerant: a
file with a syntax error still produces a best-effort tree instead of crashing the inventory.

### Why chunks
"Any repo" can't mean "any repo, except the parts we don't understand". A chunk is a dumber unit
than a function, but it means a Dart file or a SQL migration is *looked at* and shows up in the
coverage map, instead of being quietly dropped from the denominator.

### Why links are matched by name (and when they aren't)
For Python we know module paths, so `from .stock import available` resolves exactly. For other
languages we use a deliberately simple, language-neutral rule: a call `fmt(n)` links to a function
named `fmt` in the same file, else in the same section and language, **only if there's exactly
one**. Ambiguous names stay unresolved and are shown to the model as "calls not shown". Wrong context
is worse than missing context.

### Honest gaps (recorded in DECISIONS)
- Verification exists only for Python so far; other languages say "not yet supported".
- Top-level statements in files that also have functions aren't inspected yet.
- No type inference anywhere, so `obj.method()` usually stays unresolved.

---

## Repository URLs, treemap, and the first real-repo scan (2026-11-14)

### Scan by URL
Paste `https://github.com/owner/repo` (or `owner/repo`) anywhere a path is accepted. The scan
process shallow-clones the latest commit into `runs/_repos/owner__repo@<sha>` and scans it like a
local folder. Safety choices worth explaining:
- **Strict URL regex**: only https, GitHub SSH, or `owner/repo`. Git URLs can carry dangerous
  options (`--upload-pack=...`) or transports (`ext::`, `file://`); the tests try those and they're
  rejected.
- **Clone = download only**: git never clones hooks, we skip submodules and LFS blobs, and
  `GIT_TERMINAL_PROMPT=0` means it can't hang waiting for a password.
- **Provenance**: the run records the URL and exact commit, so a finding always points at a fixed
  version of the code. Re-scanning the same commit reuses the cache.
Live check: `repomedic index https://github.com/pallets/itsdangerous` cloned and inventoried 55 units.

### Treemap
The coverage map is now a **treemap**: nested blocks for section → folder → file → function, each
function's block **sized by its number of lines** and colored by status (letter included). Why:
- A grid of equal squares hid the shape of the repo and looked empty on small projects.
- Size by lines of code shows where the code mass is: a 200-line function is visibly bigger than
  a 3-line helper, which is also roughly where bugs are likelier to live.
- Folders and files stay neutral grey and show `inspected/total`. If a folder turned red whenever a
  child was red, the map would exaggerate problems; red means *this* function.

### First real-repo scan: `onepiece-pregrade` (owner-approved)
42/42 units inspected across Python, JavaScript, PowerShell and a Dockerfile in 3 sections, 0 errors,
9 findings (notional ≈ $0.68). The run exposed two real weaknesses in *our* verification:
1. **Over-strict lint (fixed, D48):** 4 experiments were rejected because they re-imported
   `uuid4`/`UUID`, the same objects the module itself imports. Harmless, now allowed; rebinding to
   anything else is still blocked.
2. **Missing dependencies:** the API module imports `pydantic`, which the bare sandbox doesn't have,
   so verification was correctly `inconclusive` ("environment problem, not evidence"). This is what
   opt-in dependency installation (D41) is for. It's next.

Lesson: test fixtures written by the same person who wrote the guards pass easily. Real code is
where the false rejections show up. That's why QA on unfamiliar repos matters.

---

## Simplification: no sections, a clearer detail panel (2026-11-15)

**Sections removed.** The owner decided sections weren't pulling their weight, in the UI or in the
project. That's a fair call: the folder walk already orders the scan top-down, folders already show
structure in the treemap, and a "section" was mostly a second name for "top-level folder". One
less concept to explain. The only thing sections did under the hood was scope call-link matching;
that now uses folders: same file → same folder → whole repo, linking only on a unique match.

**What "Limit (functions)" means** (formerly "Max units"): inspect only the first N functions/chunks
in folder-walk order, then stop. 0 means all. Useful to keep a scan short or within usage limits.
The coverage numbers stay honest: "Eligible" is everything that *could* be inspected, "Inspected
x/N" counts only the N you selected, and the rest are listed as "outside the limit", never as
inspected.

**Function detail panel, rewritten in plain language.** The old panel showed raw internals (JSON
tabs, status codes). The new one answers the reader's actual questions, in order:
1. *What is this and what happened?* A one-line headline per status (e.g. "Inspected. The AI found
   nothing it could back up with evidence. This is not a guarantee there are no bugs.").
2. *What did the AI look at?* Its own summary of what it checked.
3. *What does it claim?* "When **X**, it should **Y**, but it will **Z**", plus *why it should*
   (which documentation or contract says so).
4. *Was it proven?* One sentence, plus a two-row table: the sanity check and the bug check, each with
   "docs say / if the bug is real / actually happened".
5. Everything technical (blind-judge answer, Docker command, raw experiment, test file) sits in a
   single "Technical evidence" expander for anyone who wants to audit it.

---

## Clickable map and actionable findings (2026-11-15)

### Clicking the map now opens the function
Plotly's treemap only zooms when clicked, and Streamlit can't tell Python which block was clicked.
So the treemap became a tiny custom component: Python computes the layout with the standard
*squarified treemap* algorithm (it packs rectangles so their areas match line counts while keeping
them as square as possible), and the browser just draws boxes. Click a function → its details open;
click a folder/file → zoom in; breadcrumbs zoom out. All repo text is inserted as plain text, never
as HTML, so a malicious function name can't inject script into the dashboard.

### "Suspected" was vague, so every finding is now actionable
Owner feedback: a suspicion with no clear direction is bad practice. The owner chose to keep
unproven findings visible, but each one must now tell a developer, in under a minute:
- **What goes wrong** (impact): "uploads lose their metadata".
- **Example**: the *smallest* input that shows it: `is_passing(50)` → should return True, actually False.
- **Where**: the line and code.
- **How to fix**: a specific direction: "check `session.get("qa") is not None` instead of `"qa" in session`".
- **Why this is a bug**: which documentation or contract it violates.
- **Status in plain words**: *Proven* (we ran it and it failed), *Not yet proven* (AI-reported, not run),
  or *Disproven* (we ran it and it was fine).

These fields are required by the JSON schema, so the model can't skip them, and the prompt gives
concrete examples of good, short phrasing.

Real result on `onepiece-pregrade` (Sonnet, 42 units): 9 findings, each with a concrete fix, e.g.
*"Remove the bare 'op' check; match 'onepiece' or a set-code pattern such as `op\d{2}`"*. Reading the
code by hand confirms at least three are genuine bugs (the `"op"` substring, the always-true
`"qa" in session` check, and uploads wiping `device_meta`).

### Why keep unproven findings at all? (interview angle)
Proof needs a sandbox that can run the code, and that isn't possible for every language or every
bug yet. Hiding unproven findings would throw away real bugs like the three above. Labelling them
honestly ("Not yet proven") and making them actionable gives the developer value now, while the
verifier keeps raising the bar for the ones it *can* test.

---

## Verification that runs all the way (2026-11-15)

### The problem
A verified scan of `onepiece-pregrade` ran verification on all 9 findings and **executed none of
them**: 4 hit languages without a verifier, 1 couldn't import `fastapi`, 2 were declared "not
testable (needs a database)", and 2 were rejected for fixable mistakes (an unquoted `Unknown`, a
sanity check that didn't call the target). The owner's requirement: anything that stops code from
running is a RepoMedic gap. Fix the class of problem, not the instance.

### The fix: five root causes, five general solutions
1. **No verifier for the language → a universal verifier.** For anything that isn't Python, the
   model writes a small test program *in the target's own language* plus the command to run it. The
   program must print one line: a random per-run token followed by JSON observations. RepoMedic's
   deterministic code still makes the verdict. Python keeps its stronger structured runner, where
   RepoMedic (not the model) writes the reporting code.
2. **Missing dependencies → install them, safely.** With Verify on, RepoMedic finds the project's
   manifest (`package.json`, `pyproject.toml`, `go.mod`, ...), builds a Docker image with the
   dependencies installed, and caches it by a hash of the manifests. **Only the manifests** go into that
   build, not your source code, and the network is on **only during the install**. npm install scripts
   (the riskiest part of npm) are skipped.
3. **"Needs a database/files/network" → give the experiment a real playground.** Experiments now run
   on a writable throwaway copy of the repo, and may fake the target's *collaborators*: stub objects,
   `unittest.mock`, temp files, environment variables, an in-memory SQLite database. Faking the
   *target itself* is still blocked (runtime fingerprint for Python; source hash check for others).
4. **Unknown toolchains → an escape hatch.** The experiment may request extra packages by name
   (apt/pip/npm/...). Names are validated by a strict pattern, so this can never smuggle in shell
   commands.
5. **Fixable mistakes → repair before running.** If an experiment fails RepoMedic's checks, the
   reasons go back to the model (up to twice), and a first "not testable" is challenged once. This all
   happens **before anything runs**, so the model still never sees results and can't "retry until the
   test fails" (guard #7 from Milestone 3 still holds).

### Honesty is preserved
- Every verdict records `executed: true/false` and, if false, *why* (blocker category).
- The dashboard says at the top: "Verification: X of N findings were actually run. Not run: ...".
- Non-Python verdicts are labelled "model-written program (lighter tamper checks)". The model writes
  the reporting code there, so a fabricated output is *possible*. Mitigations: the sanity-check probe
  (a hardcoded fake fails it; there's a test for exactly that), the blind docs check, the rule that the
  program must reference the real target, and the host-side check that the target's source is unchanged.

### Interview angle
*"I treated 'the verifier couldn't run it' as a bug in my system, categorized every blocker, and fixed
each category generally: a universal verifier, cached dependency images with network only at build
time, a writable sandbox with collaborator fakes, and a pre-execution repair loop that never leaks
results back to the model. Every verdict says whether code actually ran."*

### Result after the run-all-the-way changes (real repo)
Verified scan of `onepiece-pregrade`: **9 of 9 findings were actually executed** (previously 0 of 9),
and **3 are now proven** by running the code:
- `main.py:195`: asking for a report before QA raised `ValidationError … input_value=None`, exactly
  as predicted; the independent docs check agreed.
- `app.js:17`: a non-JSON error response produced `SyntaxError` instead of a proper error.
- `dev-up.ps1`: with a fake failing `docker`, the script still reported success.
The other 6 ran but stayed inconclusive for specific reasons: two import/setup problems (fixed
afterwards, D58), two where the only evidence for "correct" behavior was the function's name (weak
oracle, by design not promotable), and two where the independent docs check disagreed.

### Usage limits: pause and resume
A rerun hit the subscription's 5-hour limit partway through. RepoMedic now treats that as a pause:
it stops immediately with the reset time, and `repomedic scan --resume <run_id>` (or the dashboard's
Resume button) finishes the same run later. Only the unfinished work is redone, and resuming is refused
if the code changed in the meantime, since old and new evidence would describe different code.

### Untestable code must not end a run (2026-11-15)
The owner spotted a scan that ended after three X cells in a row. Those were actually the usage limit,
but the underlying rule was still wrong: three hard units in a row (say, three huge functions that
time out) could end a whole scan. New rule: **a unit's problem is the unit's problem.** It gets one
retry, then an X with its reason, and the scan moves on. A run only stops for *system-wide* trouble,
and only after checking: a free auth/CLI health check, or the *same* error on five different units
in a row. Units cut off by a pause now show as "not checked yet" instead of failures.

Interview angle: *distinguish local failures from systemic ones before reacting. Retry locally, verify
systemically, and make every stop resumable.*

### PROVEN\* (provisional rule, to revisit)
For bugs where the only evidence of the correct behavior is the function's name (e.g. `identify_card`
shouldn't call a "desktop.jpg" One Piece), a matching misbehavior is promoted to **PROVEN\*** only if
the independent blind check, which sees just the signature and docs, reaches the same expectation.
The asterisk stays visible. The weakness, to revisit: the blind judge is the same model family and
also leans on the name, so agreement is real but not fully independent evidence.


### Result after resume (2026-11-15)
The usage-limited run was resumed and finished: **42/42 functions inspected, 0 failed, 9/9 findings
executed, 5 proven** (up from 3). The two new proofs (`main.py:82` back upload wipes `device_meta`;
`store.py:46` setting `device_meta` erases `additional_images`) are exactly the two that previously
died on `No module named 'app'` and in setup, so the D58 fixes worked on real code. The 4 still
inconclusive all ran: `logic.py:88` was verified before D60 existed (a fresh run would apply PROVEN\*),
and three were held back by blind-check disagreement. At least one (`main.py:71`) is a format
mismatch (`'x'` vs `['x']`), not a real dispute; to fix before QA.

## Documentation and architecture diagram (2026-11-15)
Added `docs/ARCHITECTURE.md`: system overview, scan pipeline, verification decision flow, run
lifecycle/failure handling, artifact layout, module map and security boundaries, as Mermaid diagrams
that render on GitHub and in VS Code. README refreshed to the current state (any-language
verification, resume, real-repo results, next steps).

Interview angle: *one diagram per question a reviewer asks: what talks to what, what happens to one
function, when is something "proven", and what happens when things fail.*

## Independent evaluation harness: `repomedic-eval` (2026-11-15)
The owner proposed the real test: take a public repo, scan an **old release**, and check whether
RepoMedic finds the bugs the maintainers **fixed later**, plus any others. The owner also required the
test to be **separate from the project** and the answer key to be written **after** the run.

So the harness is its own project (`repos/repomedic-eval`, command `rmeval`), and it never imports
RepoMedic: it runs the CLI and reads the output files, like any outside tester. It contains no
answers. Each case lives in its own workspace folder with its own git history, which proves the order:
1. `init`: clone, export the old release **without git history** (so the scan can't see commit
   messages or fixes), inventory it, write `rules.md` (what counts as a bug and as a match), commit.
2. `run`: one RepoMedic run per case. Paused runs are resumed, never restarted, and every attempt is logged.
3. `draft-key`: refused until results are saved. It lists every later commit and maps changed lines
   to functions using RepoMedic's own inventory, so "same function" means the same thing everywhere.
4. The key-builder writes `key.json` without opening the results, and `lock-key` commits it.
5. `score`: candidate pairs are mechanical (same function); "same wrong behavior" and the triage of
   other findings are recorded human/judge decisions. The scoreboard reports recall, Proven recall,
   misses with reasons, precision, and false alarms among Proven findings on their own.

Interview angle: *the answer key exists only after the run, its author never sees the results, and
git history proves both. That's the difference between a benchmark and a demo.*

## Making the evaluation hands-off: judges, replay, `auto` (2026-11-15)
The first harness needed a person for the answer key and for every "same bug? real bug?" call. The
owner asked to automate that (items 1–3 of the proposal):

1. **Independent judges** (in `repomedic-eval`, subscription `claude -p`, same lock-down as the
   scanner). The key judge sees one commit plus the rules, never results. The match judge sees the
   known bug, its fix and one finding's claim, but not whether it was Proven. The triage judge sees
   the claim and the function then and now. Every decision is saved with the model and a prompt hash.
   A random sample goes to a person, and the agreement rate is printed on the scoreboard.
2. **`rmeval auto`**: the whole pipeline in one command, skipping finished steps, waiting out usage
   limits and resuming.
3. **Replay** (the strongest evidence, D61): RepoMedic can now re-run a finding's saved experiment,
   unchanged, against another version of the code. If the bug input behaves correctly on the
   maintainers' fix commit, the finding *is* that bug, and no judge is needed. To build it, the
   sandbox-execution code was extracted from `verify_finding` into `run_experiment()`. All 163 tests
   pass with Docker, including 3 new replay tests (fixed / still buggy / unsound control / file gone).

Interview angle: *rank evidence by strength. Mechanical re-execution beats a model judge, and a model
judge is only trusted alongside a measured human agreement rate.*

## First real evaluation and a stricter judge (2026-11-15)
**Case:** `mandrewcito/signalrcore` (MIT). Scanned release 1.0.2; known bugs = fixes through 1.1.0
(released after the model's training cutoff). 223 functions, all inspected, in about 50 minutes.
**Result (first judge):** 8 of 10 known bugs found. All 8 were confirmed mechanically: RepoMedic's own
saved experiment behaves correctly on the maintainers' fix commit. The 2 misses: a missing attribute in
`__init__` that crashes a *different* method, and a callback that is never called (bugs of omission and
bugs spread across methods are a known weak spot of one-function-at-a-time inspection).

**What the run exposed in the eval itself:** the triage judge called 44 of 46 other findings real
("100% precision"), which isn't credible. It had no verdict for "real but trivial" or "design choice",
and it leaned towards agreeing. Fixes to the evaluator (not RepoMedic, so re-judging is fair):
a severity scale and two precisions (*any defect* and *worth fixing*), skeptic-first prompting, two
independent votes (Sonnet + Opus) that must agree, **decoys** (false claims built by swapping
expected/actual on findings whose behavior was observed) to *measure* judge leniency, no "still buggy"
replay hint, and `rejudge`, which archives the old decisions instead of overwriting them.
Also added: a **plain-prompt baseline** (same model, same files, "find the bugs") scored by the same
judges. It answers "what does RepoMedic add over just asking Claude?"

signalrcore now counts as a **practice** case: if RepoMedic is changed because of its misses, a fresh
held-back repo is needed for an honest score.

Interview angle: *an evaluation that reports 100% precision is a broken evaluation. Calibrate the
judge with planted errors before trusting its numbers.*

## 2026-11-15 — signalrcore re-judged with the strict judge, decoys and baseline

**What:** re-ran triage on the signalrcore 1.0.2 case with two-vote (Sonnet + Opus) strict triage, 8 decoys,
and a plain "find the bugs" baseline (same model). The v1 triage is archived in the case workspace.

**Result:** RepoMedic 8/10 known bugs (5 Proven, 8 replay-confirmed), 60 findings, 0 judged false alarms,
"worth fixing" precision 39%. Plain prompt: 7/10 known bugs, 83 findings, 6 false alarms, worth fixing 27%,
nothing proven by running code (RepoMedic: 34).

**Why it matters:** the judges accepted 4 of 8 decoys (planted false claims), so the "any defect" precision
(100%) is not trustworthy on its own. The decoys show the judge grades the *code* (it sees a real problem
nearby) rather than whether the *claim's stated behavior* is true. The comparison with the baseline is still
fair because both were judged the same way; absolute precision needs the human spot-check or a claim-focused judge.

## 2026-11-17 — Eval v2: an adversarial evaluation (in repomedic-eval)

**What:** the eval harness (separate repo, eshxxnn/repomedic-eval) was rebuilt around one stance: RepoMedic earns
credit only with evidence; anything vague, unsure, disputed or unverified counts against it. Design and reasons:
repomedic-eval/docs/V2_DESIGN.md. Highlights:
- rmeval's own function inventory, so RepoMedic can't define the scale it's scored on;
- differential replay (fails on the fix's parent, passes on the fix) instead of "passes on the fix";
- a proof audit of every Proven finding (repeats, function-body removal, no mocking); a false Proven counts twice;
- claim-first judging (sandbox observation only if audited), prosecutor defect judges, unanimity, duplicates once;
- planted calibration items; measured judge leniency is subtracted from judge-credited findings;
- a person reviews the key before it's locked and blind-reviews a sample of judge decisions;
- baselines: plain prompt, budget-matched prompt, and Claude Code itself with read-only tools;
- several declared runs per case, a ledger and bug-by-bug version comparison, dev/holdout suites, synthetic bugs,
  a memory probe for contamination.

**Why:** the first real eval (signalrcore) showed v1 was too lenient (judges accepted 4 of 8 planted false claims;
"unsure" shrank the denominator). A flattering eval would steer RepoMedic's development the wrong way.

**State:** 19 eval tests pass. signalrcore was upgraded to v2 (v1 material archived) and is being re-scored.

## 2026-11-17 — Roadmap step 1: Docker auto-start and a usage meter

**Context:** the owner set the direction for the next round of work: stay thorough (never skip functions),
cut tokens and run time some other way, and treat evals as diagnostics, not targets. Seven steps were agreed;
this is step 1.

### Docker auto-start (D62)
**What:** before a verified scan does anything else, RepoMedic checks the Docker engine (`docker info`). If it
doesn't answer, RepoMedic starts Docker Desktop itself, checks every 3 s for up to 150 s, and builds the
sandbox image if it's missing. If that fails, the scan stops before spending any tokens, with a message
that says what to do.

**Why this order matters:** before, a missing Docker only showed up *after* the expensive part: every
function had been inspected, then every finding came back "inconclusive". Checking first is a general
rule: **check cheap preconditions before spending expensive resources.**

**Design choices:**
- *Launch it, don't install or configure it.* RepoMedic only opens an app the user already installed.
  On Linux the Docker daemon is a system service, and starting it needs root. RepoMedic never asks for root,
  so on Linux it explains instead of starting anything.
- *Testable without side effects:* `ensure_docker` takes injectable hooks ("is it up?", "how to launch",
  "the clock"), so tests simulate a slow start or a timeout in milliseconds and never open a real app.
  This pattern is called dependency injection.

### Usage meter (D63)
**What:** every run now records, for each phase, how many calls were made, how long they took, and the tokens
in, served from cache, and out. The table prints at the end of a scan, from `repomedic usage <run>`, and
in the dashboard.

**How it works:** the model provider and the sandbox are many function calls away from the engine. Rather
than pass a "meter" object through every function in between, the engine sets it in a **context variable**,
a value any code in the same thread can read. The engine also sets a second context variable naming the
current phase ("inspection" or "verification"), so the provider knows which bucket a model call belongs to.
With no meter set (tests, replay), reporting does nothing.

**What it already showed:**
- signalrcore (estimate from old records): inspection was 223 calls, 18 min, about 1.02M input tokens. The other
  25 min weren't measured at the time; the new meter will split them up.
- Verification's per-finding records kept only the *last* model call's token counts (only cost was added up),
  so verification tokens were under-reported before. The meter counts every call.
- On a tiny real run, 43% of inspection input tokens were already cache hits. Claude Code caches the
  repeated start of each prompt. Step 4 will try to raise that number.

Interview angle: *measure before you optimise, and make the measurement part of the product. "It feels
slow" can't be acted on; "58% of wall time is unmeasured sandbox work" can.*

## 2026-11-17 — Roadmap step 2: a fact index and whole-class inspection

### The problem
RepoMedic asked the model about one function at a time. That has two costs:
1. **Blind spots.** Some bugs only exist *between* functions. In the signalrcore eval, both misses were like
   that: an attribute that `__init__` never sets (it crashes a different method), and a callback that is
   stored but never called. Looking at one method, neither is visible.
2. **Repetition.** Each call re-sent the same imports, class header and neighbouring functions. A class with
   8 methods sent its shared context 8 times.

### Part 1: the fact index (D64)
**What:** before inspecting anything, RepoMedic builds a small table for each class: every field, which
methods set it, which read it, which call it, whether it's declared at class level, and whether it's set
*during construction*. That means the constructor plus any method the constructor calls, followed
transitively (if `__init__` calls `_reset()`, fields set there count too).

From that table, three warnings fall out with plain set arithmetic:
- **used but only set later:** used in `send()`, set only in `connect()`, never during construction, so
  calling `send()` first may crash;
- **never set:** used, but assigned nowhere in the class or its known base classes;
- **stored but never used:** assigned, never read or called anywhere in the whole scanned repo. The repo-wide
  check uses an *inverted index*: a count of every identifier across all files, built once.

**Why a parser and not the model:** these are exact questions about the whole class. A parser answers them
in milliseconds without missing a method; a model reading one function can't answer them at all.

**Honest limits:** dynamic code (setattr, `__getattr__`, mixins, framework magic) can defeat any parser. So
the warnings are switched off when a class uses such magic or inherits from a class outside the repo, the
prompt calls them "leads to check, not proof", and nothing becomes a finding without the model tying it to
real behavior. Statically-typed languages (Java, Go, Rust, ...) aren't covered: their fields are usually
used without `this.`, and their compilers already catch most of these problems.

**Design detail:** `x += 1` is a *read-modify-write*: it reads the old value first. Counting it as a plain
"set" would hide exactly the "used before set" bug, so it's tracked separately.

### Part 2: whole-class inspection (D65)
**What:** functions that share a file and a class (or a file's free functions) are inspected together in one
call, up to 8 functions or 300 lines. Shared context is sent once.

**The rule that keeps it thorough:** every function still gets its own verdict. The output format asks for
one entry per target (T1, T2, ...), each with a summary of what was checked. If the model skips or garbles a
target, RepoMedic asks again for just those targets. If it still doesn't answer, that function is marked as an
error with the reason, never silently treated as fine. If a whole multi-function call fails, each function gets
its own call, so one problem function can't take its neighbours down with it.

**Why grouping by class:** that's exactly where the cross-method bugs live, and where shared context
overlaps most. Order is unchanged (still the folder walk), so batching changes *how many functions share a
call*, never *what* gets inspected.

**Prompt changes (scan-v4):** inspect every target as if it were the only one; look for bugs between targets
and bugs of omission; check each fact-based lead against the code before reporting it.

**Testing approach:** a test fake model that answers batch prompts directly, to prove the rules: a skipped
target is asked again, a target that's never answered becomes an error, a failed batch falls back to single
calls, and usage is counted once per call. The older tests (which reason about one function at a time) keep
working because the fake provider can split a batch prompt into one prompt per target.

Interview angle: *give the model facts a parser can compute exactly, and spend its attention on judgment.
And when you batch work for efficiency, make completeness checkable: one required answer per item, re-ask for
gaps, and never let a gap look like a clean result.*

### Measuring it: the A/B test that changed the default (D65a)
Before making batching the default, I ran the same 60 real functions both ways:

| | one call per function | batches of up to 8 |
|---|---|---|
| model calls | 60 | 25 |
| time | 5m22s | ~2m52s |
| input / output tokens | 307k / 23.6k | 157k / 16.1k |
| findings | **20** | **11** |

Batching halved the cost, but the model reported far fewer bugs. Several of the ones it dropped look real
(a logger that gains a handler on every call, an auth token written to the debug log, a `start()` that
hangs forever). A model given eight functions spreads its attention across them; given one, it digs.

So the default went back to one function per call. The fact index stays in every prompt (a single-function
prompt still gets the class's facts), so the cross-method leads aren't lost. Batching remains as an
explicit economy mode. Step 4 has to cut time without that trade-off: caching and parallel calls.

Interview angle: *I built the optimisation, measured it, and reverted the default when it cost recall.
Efficiency claims need the same A/B discipline as accuracy claims; "fewer tokens" alone tells you nothing.*

## 2026-11-18 — Roadmap step 3: structured verifiers for more languages

### Why the universal verifier was weaker
For Python, RepoMedic's own harness runs the experiment: the model only writes *setup* and a *call*, and
RepoMedic's code records what actually came back. For every other language the model wrote the whole test
program, including the line that reports the result. That is a weaker guarantee: the program could (by
mistake or not) print the "buggy" answer without really observing it. Several checks still applied (control
probe, blind oracle check, file hash), but the reporting itself was in the model's hands.

### What changed (D66)
Three new harnesses, one per interpreted language family, written by RepoMedic:
- **Node** (JavaScript and TypeScript, via Node's built-in type stripping),
- **Ruby**,
- **PHP**.

Each one loads the real target file, runs the model's setup and call in a *fresh scope per probe* (so the
control can't leak state into the bug probe), awaits promises, converts the result to JSON, and prints the
one nonce-tagged line. The model's experiment is now just data: setup, call, observe, expectations.

**Tamper defences, two layers:**
1. *Static:* a per-language denylist (spawning processes, `eval`, monkeypatching, touching stdout or the
   nonce). Cheap, but string-matching can be dodged.
2. *Runtime fingerprint:* before and after every probe, the harness records the identity of every function
   the target exposes **and of the core built-ins** (`Array.prototype.reduce`, Ruby's `Integer#>`, ...). Why
   built-ins? A sneaky experiment could make correct code look buggy by rigging the language itself, e.g.
   redefining `>` for integers. The test suite includes exactly that attack, disguised so the static check
   misses it, and the runtime check catches it.

Compiled languages (Go, Rust, Java, C#, C/C++) still use the universal verifier. Their harness has to
*generate and compile* a test file in the target's package, which is a different design and the next
language step. The verdict always says which harness ran, so evidence is never over-claimed.

### A real bug the real run exposed (D67)
The first real verified run across JS/TS/Ruby/PHP proved 3 of 4 bugs, but only as PROVEN*: the model said
the expected behavior was "inferred from the function's name". The fixtures *have* a doc comment saying
"50 or higher passes". The problem: in most languages documentation sits *above* the function, outside the
lines RepoMedic sends. So for every non-Python language the inspector never saw the docs, the strongest
evidence there is. Now the comment block above a function is sent with it. Same run after the fix: 4 of 4
Proven from the documentation, at high confidence.

Lesson: unit tests passed before and after; only a real end-to-end run on realistic input found this.

### Sandbox overhead (D68)
Measured: about 1.2 s of fixed overhead per experiment run (Docker check 0.35 s, image check 0.18 s, container
start 0.64 s). Two options:
- **Cache the readiness checks** (trust a success for 60 s, never cache a failure): saves ~0.5 s per run, costs nothing.
- **Reuse a warm container** across experiments: saves another ~0.4 s, but experiments would share a writable
  /tmp and running processes, so one experiment could influence the next. Rejected: isolation is part of what
  makes a "Proven" label trustworthy.

Interview angle: *make the harness own the evidence, not the model; defend against the model rigging the
language itself; and measure before choosing which overhead to remove.*

## 2026-11-18 — Roadmap step 4: a result cache, parallel calls (measured), and one idea rejected

### The cache (D69)
**What:** before asking the model, RepoMedic computes a fingerprint (SHA-256) of *everything* that
determines the answer: the model, the prompt version, the instructions, and the full prompt (the function,
its doc comment, the neighbours shown, the facts). If that exact fingerprint was answered before, the
saved answer is reused.

**Why it's safe:** the fingerprint covers all the input. Change one character of the function, or of a
callee that appears in its prompt, and the fingerprint changes. This is the Merkle-tree idea: a hash that
covers everything below it, so any change below shows at the top. In the test, editing `f0` re-asked
exactly two functions: `f0` itself and `caller`, whose prompt shows `f0`.

**Measured:** re-scanning the same 60 real functions took 12 seconds instead of about 6 minutes, with zero
model calls and the same 21 findings. This pays off whenever most code is unchanged: resumes, eval re-runs,
scanning a newer release of the same repo.

### Parallel calls: built, measured, switched off by default
**What:** while RepoMedic processes function N, worker threads are already asking about N+1 and N+2.
Recording, validation and verification still happen strictly in order, so a parallel run produces exactly
the same artifacts (a test checks that). Two details: worker threads don't inherit Python's context
variables, so each task runs in a copy of the caller's context (that's how the usage meter still sees the
calls), and the meter gained a lock because several threads now report into it.

**Measured:** 3 calls in flight took 6m12s against 5m22s sequential. Each call became about 3x slower, so
throughput didn't change. The subscription appears to process one account's calls roughly one at a time. So
`--parallel` is off by default and kept as an option for setups where it helps.

### Rejected: summaries instead of neighbour source (D70)
Replacing callers' and callees' source with short model-written summaries would cut tokens, but it puts less
evidence in front of the model (exactly what made batching lose findings), and the summaries would need
either extra calls or a bottom-up order that conflicts with the owner's folder-walk rule. Not built.

Interview angle: *I built parallelism, measured it, and turned it off because the bottleneck was upstream.
The win came from not doing work twice: a cache whose key covers every input, so it can't go stale.*

## 2026-11-18 — Roadmap step 5: learning the repo's own rules, and finding copies

### Majority rules (D71)
**The idea** (from research by Engler et al., "Bugs as Deviant Behavior"): a codebase teaches you its own
rules. If 9 of 10 places that call `find_user()` check the result for `None`, the 10th probably should too.
No single function looks wrong; the bug is the *difference from the majority*. A model reading one function
can't see the other nine. A whole-repo pass can, in milliseconds.

**Two rule families:**
- *Result checking* (Python, precise via the syntax tree): for every `v = f(...)`, is `v` tested before
  it's used? Count per function `f`.
- *Paired calls* (any language): complementary operations, e.g. `acquire`/`release`, `open`/`close`,
  `subscribe`/`unsubscribe`, `setInterval`/`clearInterval`. Count how many functions that do the first
  also do the second.

**The numbers that make it a rule:** at least 3 examples (*support*) and at least 75% agreement
(*confidence*). These are the two standard measures of association-rule mining. Below that, there's no
convention to deviate from. The lead keeps its evidence: "3 of 4 call sites check it first".

### Near-copies (D72)
**Why:** copy-pasted code carries copy-pasted bugs, and copies drift: a fix lands in one copy, not the other.

**How, step by step, for any language:**
1. *Normalise:* every identifier becomes `ID`, every literal `LIT`. A renamed copy now looks identical.
2. *Shingle:* take every run of 4 consecutive tokens. Similar code shares most of these runs.
3. *Similarity:* Jaccard = shared runs / all runs (1.0 = identical, 0 = nothing in common).
4. *MinHash:* compressing each function's runs into 64 numbers in a special way makes "share of equal
   numbers" an estimate of the Jaccard similarity, so functions are compared by 64 numbers instead of whole sets.
5. *LSH (locality-sensitive hashing):* group the 64 numbers into 16 bands of 4; only functions with an
   identical band become candidates. That avoids comparing every pair (n² gets slow on big repos) while
   still catching about 99% of pairs at 0.7 similarity.
6. *Confirm* with the exact Jaccard, threshold 0.7.

**Tuning from a test, not a guess:** the first threshold (0.8 with 5-token runs) missed the exact case this
is for: a copy whose `None` check was deleted scored 0.71. Measured: 4-token runs give that copy 0.75 and
unrelated code 0.07, so 0.7 separates them cleanly.

**How it's used:** the closest copy is shown next to the target with "copies drift: compare them", and every
finding lists the copies that may share the bug. On the real repo it paired, for example, the async
connection's `send()` with `invoke()` (86% similar), the shape of a bug found earlier.

**Integrity check:** on the same 60 real functions, 19 findings (20 and 21 in earlier runs), so the extra
context didn't cost recall. Only functions that gained context were re-asked; the cache served the rest.

Interview angle: *association-rule mining (support and confidence) and MinHash/LSH are decades-old,
well-understood techniques. Using them to give the model whole-repo evidence it can't otherwise see is
where they add value on top of "just ask the AI".*

## 2026-11-18 — Roadmap step 6: a score for "how likely is this real?"

### Why
The first evaluation showed most findings were real but many were minor: only 39% were "worth fixing". The
owner's rule is to keep unproven findings visible, so the answer isn't to hide anything: it's to put the most
likely real ones first.

### How: logistic regression, explained
Each finding gets features: was it proven by running code, disproven, inconclusive? Was the expected
behavior written down (docstring) or guessed from the name? How confident was the model? Did a whole-repo
fact or pattern point at this function? Does it have near-copies?

A logistic model turns them into a probability:
`p = 1 / (1 + e^-(bias + w1*x1 + w2*x2 + ...))`.
Each weight is in *log-odds*: +2.6 for "proven" means proof multiplies the odds of being real by e^2.6, about 13x.

### Prior first, calibration when there's data
There isn't enough labelled data yet: one judged repo, and it's the practice case. Fitting to it would just
memorise signalrcore. So:
- **Default: a prior.** Hand-set weights, each written down with its reasoning, and every score is labelled
  "uncalibrated prior". It's a principled ranking, not a measured probability.
- **`repomedic calibrate`:** give it findings judged real / not real (by a person or the eval harness, from
  dev repos) and it fits the weights by logistic regression. The fit is *regularised toward the prior*:
  20 labels nudge the weights, they don't throw away the reasoning. It reports the **Brier score** (mean
  squared error of the probabilities: 0 is perfect, 0.25 is a coin flip) on **held-out folds**, i.e. on
  findings the fit didn't see. Only then does "70%" mean "about 70% of findings like this were real".

### A determinism bug the demo exposed (D74)
Re-running the same 60 functions should have been all cache hits, but 6 were re-asked. Two near-copies with
the same similarity were listed in Python-set order, and set order changes between processes. Identical code
produced slightly different prompts, so different cache keys. Fixed by breaking ties by name, plus a test that
builds every prompt under three different hash seeds and requires identical text.

Interview angle: *a score is only a probability once it's calibrated on held-out data. Until then, label it a
prior and use it for ranking. And if your cache key is a prompt, the prompt builder has to be deterministic.*

## 2026-11-18 — Roadmap step 7: the risk map

### What the owner asked for
Colour by the new likely-real score; show proven vs unproven; show where the whole-repo leads point; make
blocks say something (bug text, counts) instead of being empty; make it visually compelling.

### What each visual channel now means
- **Size:** lines of code (unchanged squarified treemap).
- **Colour:** how likely the function's top open finding is a real bug, on *one* red ramp of 5 steps. A
  single hue that gets darker is the standard for "more of something" (a rainbow would imply categories).
  The 5 colours were checked with a palette validator, not by eye: lightness must rise steadily, neighbouring
  steps must be distinguishable, and the palest must still stand out from the background (it failed at first;
  I darkened it). Separate steps were validated for dark mode.
- **No finding = grey, not green.** Green would read as "safe", and an inspection that found nothing is not
  a safety claim (a principle the dashboard already followed in its wording).
- **Texture:** stripes mean "not yet proven"; solid with a ✔ PROVEN badge means RepoMedic ran the code. So
  proof is never shown by colour alone (colour-blind readers, printouts).
- **Text in the block:** name, the bug in one plain sentence, and badges (bug count, likely-real %, ◆ leads,
  ⧉ near-copy). A clean function with a lead shows the lead, so grey blocks can still say something useful.
- **Hotspots strip:** the five most likely real bugs in the current zoom level, clickable.

### Bugs found by looking at it
I rendered the dashboard in a real browser (Playwright driving the installed Edge) and checked screenshots in
light and dark mode. Tests had passed, but looking found three things:
1. The stripes didn't show anywhere. In CSS, setting `background` (the shorthand) also wipes
   `background-image`, which is where the stripes live. Setting only `background-color` fixed it.
2. Code chunks were labelled `<chunk L1-45>`; they now show the file name.
3. The percentage badges in hotspot chips wrapped onto two lines.

Interview angle: *every visual channel should mean exactly one thing, have a text twin, and the colours
should be validated, not eyeballed. Then look at the rendered result: tests check data, not pixels.*
