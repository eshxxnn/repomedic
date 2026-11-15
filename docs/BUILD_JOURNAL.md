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
