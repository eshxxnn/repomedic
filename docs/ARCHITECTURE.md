# RepoMedic architecture

RepoMedic finds bugs in any repository and then tries to **prove** each one by running it in a
locked-down Docker sandbox. Everything runs locally. The only outside service is Claude Code
(`claude -p`) on the owner's claude.ai subscription, never a paid API key.

The diagrams below are Mermaid, which GitHub and VS Code render directly.

## 1. System overview

```mermaid
flowchart LR
    subgraph In["Input"]
        LP["Local repo path"]
        GH["GitHub URL"]
    end

    subgraph Host["Host machine (never runs target code)"]
        CLI["CLI (Typer)<br/>cli.py"]
        DASH["Dashboard (Streamlit)<br/>app/dashboard.py"]
        REM["remote.py<br/>shallow clone + cache"]
        IDX["Inventory<br/>index.py · extract*.py · languages.py"]
        CTX["Bounded context<br/>context.py"]
        ENG["Scan engine<br/>engine.py"]
        SCN["Scanner prompt + validation<br/>scanner.py"]
        VER["Verifier<br/>verify.py · verify_generic.py"]
        ENV["Environments<br/>environments.py · toolchains.py"]
        STORE[("runs/&lt;run_id&gt;/<br/>artifacts.py")]
    end

    subgraph Claude["Claude Code (subscription)"]
        PROV["provider.py<br/>claude -p, locked-down flags,<br/>API keys stripped"]
    end

    subgraph Docker["Docker sandbox"]
        BOX["Throwaway container<br/>--network none · read-only<br/>no capabilities · non-root<br/>memory/CPU/pid limits · timeout"]
    end

    GH --> REM --> IDX
    LP --> IDX
    DASH -- "Start Scan / Resume<br/>(separate process)" --> CLI
    CLI --> ENG
    ENG --> IDX
    ENG --> CTX --> SCN
    SCN <--> PROV
    ENG --> VER
    VER <--> PROV
    VER --> ENV --> BOX
    ENG --> STORE
    VER --> STORE
    DASH -. "reads only (polls)" .-> STORE
```

**Why this shape:**
- **The dashboard never scans in-process.** It launches the CLI as a subprocess and only *reads*
  run files. A page refresh can't kill a scan, and the CLI and the UI show the same data.
- **The run folder is the single source of truth.** Every count is derived from records on disk and
  never estimated. Writes are atomic, so a reader never sees a half-written file.
- **The model and the sandbox never meet.** Claude writes experiments as data. RepoMedic checks them,
  runs them in Docker and decides the verdict deterministically. The model never sees results.

## 2. Scan pipeline (one run)

```mermaid
flowchart TD
    A["Index repository<br/>walk root files, then folders depth-first, A-Z"] --> B["Classify every file<br/>code / excluded with a reason<br/>(vendored, generated, minified, lockfile, secret...)"]
    B --> C["Extract units<br/>Python: ast · 20 languages: tree-sitter<br/>everything else: ≤80-line chunks"]
    C --> D["Snapshot.json<br/>coverage denominator + content hash"]
    D --> E{"Next unit"}
    E --> F["Build bounded context<br/>target + imports + constants +<br/>callees + ≤3 callers"]
    F --> G["Claude inspects (scan-v3 schema)"]
    G --> H["Validate each hypothesis against source<br/>line in range · snippet verbatim · no duplicates"]
    H -- "rejected (kept with reason)" --> I["inspections.jsonl"]
    H -- "accepted" --> J["Finding: impact + example + suggested fix<br/>status = Not yet proven"]
    J --> I
    I --> K{"--verify?"}
    K -- yes --> V["Verify finding (section 3)"]
    K -- no --> E
    V --> E
    E -- "all done" --> Z["run.json = completed"]
```

## 3. Verification: how a finding becomes Proven

```mermaid
flowchart TD
    S["Finding + context"] --> P{"Docker ready?"}
    P -- no --> INC0["Inconclusive<br/>blocker: sandbox_unavailable"]
    P -- yes --> G["Claude writes an experiment<br/>(control probe + bug probe, expectations stated up front)"]
    G --> L["RepoMedic checks it before running<br/>anti-tamper lint · schema · target really used"]
    L -- "rejected" --> R{"repairs left? (2)"}
    R -- yes --> G
    R -- no --> INC1["Inconclusive<br/>blocker: rejected_before_run"]
    L -- ok --> W["Throwaway workspace copy +<br/>cached deps image per toolchain"]
    W --> X["Run in sandbox<br/>Python: structured runner + module fingerprint<br/>other languages: universal runner, nonce-tagged JSON"]
    X -- "died in setup" --> SR{"setup retry left? (1)"}
    SR -- yes --> G
    SR -- no --> INC2["Inconclusive<br/>blocker recorded"]
    X --> D["decide() — deterministic"]
    D --> C1{"Control probe behaved<br/>as the correct code should?"}
    C1 -- no --> INC3["Inconclusive"]
    C1 -- yes --> C2{"Bug probe matched the<br/>predicted wrong behavior?"}
    C2 -- "matched expected (correct) behavior" --> DIS["Disproven"]
    C2 -- "neither" --> INC4["Inconclusive"]
    C2 -- yes --> C3{"Blind oracle check<br/>(sees signature + docs only,<br/>never the code or the claim)"}
    C3 -- agrees --> C4{"Oracle strength"}
    C3 -- disagrees --> INC5["Inconclusive"]
    C4 -- "docs / spec / tests" --> PR["PROVEN"]
    C4 -- "function name only" --> PRS["PROVEN* (provisional, D60)"]
```

Every verdict file records whether code **actually executed** and, if not, which **blocker**
stopped it. "We didn't run it" can never pass for "it isn't a bug".

**Guards against forced false positives:**
| Guard | Stops |
|---|---|
| Control probe | a harness that "fails" everything |
| Two-sided prediction, written before running | redefining "wrong" after seeing output |
| Blind oracle check | the scanner inventing what "correct" means |
| Anti-tamper lint + runtime fingerprint | an experiment that patches the target code |
| Model never sees results; one shot (repairs only before running) | retrying until something looks like a bug |

## 4. Run lifecycle and failure handling

```mermaid
stateDiagram-v2
    [*] --> running: scan
    running --> completed: every unit inspected
    running --> aborted: usage limit (429) / system-wide failure / interrupted
    aborted --> running: scan --resume (refused if code changed)
    completed --> [*]

    state running {
        [*] --> inspect
        inspect --> retry: unit error
        retry --> inspect: retry ok
        retry --> markX: fails again (X, reason kept)
        markX --> healthcheck: repeated failures
        healthcheck --> inspect: Claude healthy, carry on
    }
```

- **A unit's problem stays the unit's problem** (D59). One retry, then X, then move on.
- **Only system-wide trouble stops a run:** the usage limit, a failed health check, or the same error
  on 5 different units. Every stop can be resumed, and work already done is never redone.
- Units cut off by a pause show as **U "not checked yet"**, not as failures.

## 5. Run artifacts

```
runs/<run_id>/
  run.json             manifest: source, status, derived counts, resumes
  snapshot.json        inventory: every unit + every excluded file with its reason
  inspections.jsonl    append-only log of each inspection (latest per unit wins)
  findings.json        findings with status, impact, example, fix
  contexts/ctx-*.txt   exact text sent to Claude (content-addressed)
  verifications/<finding_id>/
      experiment_attempts.json, sandbox output, verdict.json (executed, blocker, qualifier)
runs/_repos/owner__repo@sha12/   cached shallow clones of GitHub URLs
```

## 6. Module map

| Layer | Modules |
|---|---|
| Entry points | `cli.py` (doctor, index, scan, dashboard), `launch.py`, `app/dashboard.py` |
| Inventory | `index.py`, `languages.py`, `extract.py` (tree-sitter), `extract_python.py` (ast), `remote.py` |
| Inspection | `context.py`, `scanner.py`, `provider.py`, `engine.py` |
| Verification | `verify.py`, `verify_generic.py`, `sandbox.py`, `sandbox_runner.py` (runs inside the container), `environments.py`, `toolchains.py` |
| Storage and views | `artifacts.py`, `models.py`, `view.py`, `app/treemap.py`, `app/heatmap.py` |

## 7. Security boundaries

- **Target code never runs on the host.** It runs only in Docker with no network, a read-only root,
  all capabilities dropped, a non-root user and resource limits.
- **Dependency installs** use the network only while building a cached image, built from manifest
  files alone; npm runs with `--ignore-scripts`. Experiments themselves run offline.
- **Claude Code** runs with tools disabled and API-key environment variables stripped, never with `--bare`.
  Preflight refuses to scan unless auth is the claude.ai subscription.
- **Secrets:** files that look like credentials are excluded from the inventory and never sent.
- **Dashboard:** bound to localhost, telemetry off.
