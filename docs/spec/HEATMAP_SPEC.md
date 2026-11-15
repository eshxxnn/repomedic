# Heat Map & Local Dashboard — P0 Functional Spec

## Why it is in MVP
The coverage heat map is an **observability feature**. It proves which code has been inspected and reveals work left undone, and allows the reviewer to inspect every hypothesis and its evidence. It must not be a simulated or model-drawn heat map.

## Layout (minimal)

```text
+------------------------------------------------------------------+
| RepoMedic  [Local repo path _________]  [Verify?] [Start Scan]     |
| Run: abc123   34/62 attempted   30 inspected   4 failed          |
| Hypotheses: 8    Reproduced: 2    Inconclusive: 3                |
+----------------------------+-------------------------------------+
| FUNCTION COVERAGE MAP      | FUNCTION DETAIL                     |
| file_a.py                  | file: src/orders.py:25-49            |
| [U] [I] [I] [S] [R]       | function: submit_order              |
| file_b.py                  | inspection: completed               |
| [U] [X] [I] [I]           | finding: boundary check            |
| ...                        | test source / output / verdict      |
+----------------------------+-------------------------------------+
```

## Cell statuses and display meaning

Do not implement an arbitrary safety score or a "hot = safe" scale. A single cell is the **most informative view state** for a function, with underlying inspection and verification kept separately in artifacts:

- `U` **Unseen**: not yet attempted (grey)
- `P` **In progress**: currently being inspected (blue)
- `I` **Inspected**: completed AI inspection without a saved hypothesis (teal or neutral blue, **not** "safe")
- `S` **Suspected**: at least one unverified hypothesis (amber)
- `R` **Reproduced**: at least one hypothesis with specific executable evidence (red)
- `X` **Error / incomplete**: inspection failed, timed out, or malformed model output (purple)

Each cell must show a hover label with file, qualified name, line range, and status. The UI may use Plotly grid or Streamlit elements; prioritize reliability over visual effects. A dropdown/list of code units is acceptable for drilldown if Plotly click-selection is difficult. Visual status should update as the scan progresses or when loading saved artifacts.

## Required interactions

1. User enters authorized local path and clicks **Start Scan**. No scan on app load, on file refresh, or by Streamlit rerun.
2. UI displays selected scope / total eligible, attempted, completed, errors, and finding counts. Do not count `P` as complete.
3. Heat map is grouped by file and maps **one cell to exactly one function** (including methods). Show exclusions/syntax failures in summary, not as inspected units.
4. User selects a cell/function and sees: source path + lines, context/source excerpt (within safe display limit), inspection status, hypotheses, oracle basis, suggested reproduction, test result, and raw evidence link/text.
5. Completed runs can be reopened by run ID; demo survives app restart.
6. Mark fake-provider runs `TEST/FAKE PROVIDER` visibly; never count fake findings as AI discovery.

## Technical acceptance

- Function counts from UI must equal artifacts for a known fixture.
- Complete scan with 0 findings must still display 100% inspection coverage, **not** 100% correctness.
- A function with one reproduced finding must display `R` and still preserve other unresolved hypotheses.
- A function with failed model call must display `X`, not `I`.
- Refreshing page must not start a new scan.
- The UI is driven from artifact data, not hardcoded fixture results or synthetic chart values.

## Nice-to-have after the MVP

Hierarchical treemap, time slider, graph explorer, source-code annotations, incremental change colouring, comparison between run histories, complex user-configurable filters.
