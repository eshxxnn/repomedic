# Minimal Local Architecture (v4)

```mermaid
flowchart TD
    UI["Local Streamlit UI: Start Scan / Heat Map / Findings"] --> CORE["Python Scan Engine"]
    CLI["CLI: repomedic scan"] --> CORE
    CORE --> INDEX["Python AST inventory + one-hop links"]
    INDEX --> LOOP["Sequential function traversal"]
    LOOP --> CTX["Bounded context builder"]
    CTX --> AI["Codex CLI: structured bug hypotheses"]
    AI --> VERIFY["Test generator + verifier"]
    VERIFY --> DOCKER["Restricted Docker + pytest"]
    LOOP --> FILES["Per-run JSON / JSONL artifacts"]
    AI --> FILES
    DOCKER --> FILES
    FILES --> UI
```

## Core design decisions

- A scan starts **only on explicit user action**; the function traversal is a loop rather than an independently deployed scheduler.
- Use one Python process for scanning and UI in the first implementation; expose a `scan_repository(config, progress_callback)` core API used by both CLI and Streamlit.
- Avoid separately writing API servers, queues, services, databases, and time-triggered infrastructure.
- The dashboard reads run-state from disk. Streamlit rerenders **must not** launch a new scan. Use explicit forms/button and `st.session_state` to track the current run. `st.progress` and `st.status` can render progress callbacks; long scans may block controls, acceptable for MVP.
- Keep a clear evidence boundary: scanner hypotheses are **untrusted**, generated tests are **untrusted**, only validated references and independently supported test outcomes can be promoted.
- The map conveys **where the system has looked and what it found**, not the likelihood of code being bug-free.

## Modules

```text
repomedic/
  pyproject.toml
  src/repomedic/
    cli.py
    engine.py        # scan_repository; on-demand sequential scan and callback
    index.py         # AST code units, exclusions, source hashes
    context.py       # bounded target and related-code context
    provider.py      # Codex CLI adapter and fake test provider
    models.py        # typed statuses and hypotheses
    verify.py        # proposed reproduction tests and verdicts
    sandbox.py       # Docker execution only
    artifacts.py     # atomic JSON writes, JSONL events
  app/
    dashboard.py     # Streamlit UI
    heatmap.py       # Plotly-based function-status map
  tests/
  docker/
  runs/              # ignored by Git
```

## Core loop pseudocode

```python
snapshot = index_repository(repo_path, scope_cap)
run = create_run(snapshot, provider_config)
for unit in snapshot.selected_units:
    emit(run, unit, "in_progress")
    try:
        context = build_bounded_context(snapshot, unit)
        hypotheses = validate(provider.inspect(context))
        save_inspection(run, unit, hypotheses)
        for finding in hypotheses:
            if verify_enabled:
                save_verification(run, finding, docker_verify(finding))
    except Exception as exc:
        save_inspection_error(run, unit, exc)
    finally:
        emit_progress_from_saved_artifacts(run)
finalize_run(run)
```

Do not infer from this pseudocode that verification runs automatically without explicit user approval; `verify_enabled` is set only from an affirmative CLI flag or checked UI control.

## Security and realism

- Model context should be sanitized and supplied through a scratch directory; no full-repo shell agent.
- Codex is online inference, not an offline model: selected code may leave the machine. Only scan authorized, non-sensitive repositories.
- Docker with network-off, read-only mounts and limited privileges/resources is a practical MVP control, not a security guarantee against all hostile repositories.
- Test setup problems and absent dependencies yield inconclusive/failed verdicts, not genuine bug findings.
