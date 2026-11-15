# RepoMedic — Chronological User Requests and Design Decisions

This is a **faithful chronological digest** of the visible conversation, retaining the owner's wording for key requests. It is not a byte-for-byte export of all assistant messages. Refer to `CONVERSATION_CONTEXT.md` for a more complete explanation and v4 `build/` documents for formal implementation contracts.

| Step | User instruction or relevant statement | Effect on design |
|---|---|---|
| 1 — Motivation | "my friend is a forward deploy engineer ... he would get me a referral ... [job] at the end of the month ... [I] would like to add a project ... demonstrate understanding of AI systems"; mentioned a ChatGPT Wrapped tool, golf app, Pokémon card tool; wanted productive, work-oriented AI project; bug identification in repos; mostly vibe coded. | Build a credible FDE-relevant AI system; objective is unknown-bug discovery, not another consumer app. |
| 2 — Friend's details | User shared message screenshots and said Claude reportedly found 13–27 of 100 injected bugs in a ~60k-line codebase, and argued code needs systematic rather than relevance-only exploration. Quoted: "Try that very deterministic procedure that makes use of AI agents." | Explore function inventory, systematic coverage, bounded context, ledger, sandbox verification, and heat map. Treat reported benchmark as unverified. |
| 3 — Choice of project | "I want to build the coverage-guided discovery and verification system. Help me design the technical architecture, requirements, and implementation plan." | Reject a purely report-guided debugging agent as the core product. Build repository-wide autonomous discovery + test-based verification. |
| 4 — Initial handoff | "make a build plan and design. provide any files i may need to pass this off to an agent to help me build and explain how i should vibe code this with the goal of finishing an MVP by the weekend. the test plan/design should be seperate from my other request." | Create agent-ready build documents, agent prompts, separate independent QA package, quick deadline. |
| 5 — First diagram | "build an architecture diagram of what we plan to build" | A large stylized diagram was created. |
| 6 — Diagram correction | "make it simple, not extra graphics" | Prefer minimal clear architecture visuals, not decorative graphics. |
| 7 — Stack correction | "no need to use nice gui, sql lite or fast api or for that matter any technogloy simply because i have used it in the past. the purpose of this project is to expand my profile and show that i am fit for the forward deploy role ... [I] dont have any active subscriptions for services and would like this to be a simple free host. i dont want to spend money outside of my ai subscriptions." | Choose stack based on project fit, not existing expertise. No mandatory paid services; consider subscription-backed CLI and free approaches. |
| 8 — Hosting correction | "i dont even care about a publicaly hosted project, i think for now id even prefer just something that runs locally and i can view the dashboard when i kick things off. that makes more sense to me anyways." | Entire MVP local-only; dashboard launches locally, no cloud hosting. |
| 9 — Scheduler/functionality correction | "i dont recall seeking a deterministic scheduler tool. it should run when i say it. for this mvp i dont need it to schedule anything. the mvp should showcase the core software functionality and have the core logic implemented which is the ability to rightly identify bugs. most other features really are just a nice to have add on which i do not think should be prioritized in an mvp. my goal is functionality first" | Remove timer/scheduler service, queues, database/service infrastructure, nonessential features. Retain only an on-demand sequential scan loop. Real bug finding and verification are P0. |
| 10 — Heat map restored | "when i said i wanted to focus on functionality there are a few things that should still stay in like the heat map etc." | Heat map, scan visibility, and evidence drilldown restored to hard P0. Current v4 supersedes v3 that removed heat map. |
| 11 — Transfer request | "i want to pass this convo onto another agent now. in addition to the agent build package etc i want to give it full contect about this convo" | Produce comprehensive contextual transfer plus latest v4 build and independently separated QA package. |

## Friend's screens: essential source-derived details

The friend described the heat map as a **progression**, not binary tested/not tested. When code changes, dependent code can become “cold” again. He also wrote that testing could range from simply running a function through checking its dependencies and vulnerabilities. The shared conceptual chart included repository indexing, coverage ledger, a planner, scan agents, verifier, and map. Those are *ideas to critically evaluate*, not automatically binding MVP requirements. Screenshots are in `screenshots/`.

## Important previous assistant recommendations subsequently revised

1. Initially proposed known-bug investigation and autofix; user selected **unknown-bug discovery** instead.
2. Initially proposed multi-agent, LangGraph, FastAPI/NiceGUI, SQL ledger, rich dashboard; user rejected unnecessary overhead and stack choices based on prior experience.
3. Briefly proposed cloud-hosted React results dashboard and later a fully local React/API; user preferred simplest fully local runtime.
4. Briefly removed the heat map in the name of functionality; user explicitly required restoring it.
5. Current v4 is local Python AI scan + Docker verification + lightweight Streamlit/Plotly heat map + JSON artifacts, with separate independent QA.

## Active requirement priority order

1. **Rightly identify bugs** using real AI reasoning and relevant code context.
2. **Reproduce or appropriately classify** suspected bugs using evidence.
3. **Systematically account for functions** scanned or not scanned.
4. **Interactive heat map and drilldown** based on real run state.
5. **Run locally on user command only**, at no incremental service cost.
6. **Make it explainable in an FDE interview**, with independent testing and architecture decisions.

## Explicitly deferred/rejected

Recurring/scheduled scans, time-triggered scheduler, multi-agent parallelism, cloud/public hosting, mandatory FastAPI or NiceGUI, large SQL data platform, React + backend as a requirement, auto-fix PRs, support for all languages, expensive provider API, polished charts over functional scanning, bogus 100%-safe heat-map semantics.
