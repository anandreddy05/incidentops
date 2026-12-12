# Architecture Overview

The intended architecture is defined in the root [README.md](../../README.md#architecture). This page contrasts it with what exists. Subsystem details: [backend](backend.md), [data model](data-model.md), [code intelligence](code-intelligence.md), [knowledge graph](knowledge-graph.md), [agentic workflows](agentic-workflows.md), [frontend](frontend.md).

## MVP target architecture

What [plan.md](../../plan.md) builds. The README's full architecture remains the long-term direction.

```mermaid
flowchart TD
    LAB[incidentops-lab<br/>5xx events + stack traces] -->|POST /api/v1/events| API[FastAPI backend]
    UI[Next.js dashboard] --> API
    API --> PG[(PostgreSQL<br/>incidents, events, investigations,<br/>agent_steps, remediations, approvals,<br/>LangGraph checkpoints)]
    ING[Ingestion<br/>Tree-sitter analyzer + summaries] --> KG[(Neo4j<br/>code graph: files, classes,<br/>functions, IMPORTS, CALLS)]
    API --> INV[Investigation agent<br/>LangGraph, token budget]
    INV -->|graph tools, tiered reading| KG
    INV -->|query_metrics| PROM[Lab Prometheus]
    INV --> GATE{code and<br/>confident?}
    GATE -->|no| REP[Report: likely cause,<br/>evidence, suggested actions]
    GATE -->|yes| COD[Coding agent<br/>fix + regression test]
    COD -->|edits, run_tests| WS[Separate clone<br/>WORKSPACE_DIR]
    COD --> HR{Human review<br/>interrupt}
    HR -->|reject + feedback| COD
    HR -->|approve| PR[Push branch + open PR<br/>GitHub API]
    PR --> CI[CI on incidentops-lab]
    INV -. get_llm .-> LLM[Sarvam AI]
    COD -. get_llm .-> LLM
    INV & COD -->|callback: tokens, cost, latency| PG
```

### Key MVP design decisions

| Decision | Choice | Detail |
|---|---|---|
| How the agent picks code | Stack frames → graph nodes → neighbors (depth ≤ 2), tiered reading | [agentic-workflows.md](agentic-workflows.md#investigation-agent) |
| Graph scope | One repository at HEAD, full re-ingest, summaries cached by hash | [knowledge-graph.md](knowledge-graph.md#mvp-schema-decided) |
| Incident ↔ graph link | Evidence in Postgres stores graph symbol IDs; incidents are not mirrored into Neo4j | [knowledge-graph.md](knowledge-graph.md#mvp-schema-decided) |
| Where code is changed | Only a separate clone under `WORKSPACE_DIR`; push only after a recorded approval | [agentic-workflows.md](agentic-workflows.md#coding-agent-mvp-design) |
| Pause/resume | LangGraph Postgres checkpointer with `interrupt` | [agentic-workflows.md](agentic-workflows.md#human-approval) |
| Background work | In-process background tasks; stale `running` runs marked failed at startup | [backend.md](backend.md#planned-mvp-additions) |
| Observability | Every LLM/tool call written to `agent_steps` by a callback handler (✅ Step 7) | [agentic-workflows.md](agentic-workflows.md#observability) |

## Long-term architecture (README)

```mermaid
flowchart TD
    UI[Dashboard<br/>Next.js + React Flow] --> API[FastAPI backend]
    API --> CI[Code intelligence<br/>Tree-sitter, symbol resolution, impact analysis]
    API --> INV[Incident investigation<br/>LangGraph agents, tools, hypotheses]
    API --> REM[Code remediation<br/>patch generation, isolated validation]
    CI --> KG[(Neo4j<br/>shared knowledge graph)]
    INV --> KG
    REM --> KG
    INV --> PG[(PostgreSQL<br/>incidents, telemetry, investigations,<br/>evidence, approvals, audit)]
    REM --> PG
    INV -. LLM abstraction .-> LLM[Sarvam AI]
    REM --> HR{Human review<br/>and authorization}
    HR --> GIT[Authorized Git workflow]
```

## Current architecture (2026-12-12)

```mermaid
flowchart TD
    UI[Dashboard<br/>Next.js, polling] --> API
    LAB[incidentops-lab<br/>posts HTTP 5xx events] -->|POST /api/v1/events| API[FastAPI app<br/>main.py + api.py]
    API -->|background| ING[ingestion_service<br/>Tree-sitter analysis + summaries]
    API -->|background| SVC[investigation_service]
    SVC --> AGENT[investigation agent<br/>LangGraph, token budget]
    AGENT --> CTX[investigation_context<br/>read-only, size-capped tools]
    CTX --> NEO[(Neo4j<br/>code graph)]
    CTX --> GREP[evidence_service<br/>grep fallback]
    CTX --> PG
    ING --> NEO
    AGENT --> LLM[core.llm<br/>Sarvam / OpenAI]
    ING --> LLM
    API --> PG[(PostgreSQL<br/>incidents, telemetry_events, investigations,<br/>repository_ingestions, code_summaries, agent_steps)]
```

## Component responsibilities

| Component | Intended responsibility | Current state |
|---|---|---|
| FastAPI | All backend APIs | Incidents, events, investigations, remediations, metrics, ingestion, `/health` |
| PostgreSQL | Operational data, evidence, execution history, approvals, remediation, audit | Reports with evidence stored as JSON; `approvals` for fixes; LangGraph checkpoints of paused agents |
| Neo4j | Shared code/runtime knowledge graph, retrieval | Code graph written by ingestion, read by the investigation agent |
| Tree-sitter | Deterministic structural analysis | Python parser + resolvers, persisted to Neo4j by ingestion |
| LangGraph | Workflows, checkpoints, recovery | Investigation agent and coding agent; no checkpointer |
| Sarvam AI | Initial LLM | Used for code summaries, investigations and fixes |
| Next.js / React Flow | Dashboard | Incidents, investigations, traces and metrics ([frontend.md](frontend.md)); no React Flow |
| Git integration, isolated validation runner | Patch generation and validation | Fix and regression test in a separate clone, validated with the lab's tests, stored as a diff. No commit, push or PR |

## Key cross-cutting relationships

- **Code intelligence ↔ investigation.** The intended link is the shared graph: telemetry (route, exception, stack frame) → graph node (handler, function) → callers/callees/dependencies → evidence. Since plan Step 8 the investigation agent follows it: stack frame → symbol → neighbors → source. `grep_repository` is only a fallback.
- **PostgreSQL ↔ Neo4j.** Evidence in Postgres references graph nodes by canonical symbol ID (`<module>:<qualified_name>`); see [knowledge-graph.md](knowledge-graph.md#mvp-schema-decided).
- **Deterministic vs inferred.** Graph edges are static facts (`source: "static"`), AI summaries carry `summary_source`, and a report's evidence is `verified` by the backend while its notes stay the LLM's claims.

## Architectural inconsistencies to be aware of

1. README project structure lists `api/` and `models/` packages; the code uses single modules `api.py` and `models.py`, and has an unlisted `tools/` package.
2. README lists "Python AST analysis"; the code uses Tree-sitter only.
3. The app refuses to start if Neo4j is unreachable, coupling incident intake to the graph store (fixed in plan Step 0).
4. Sync SQLAlchemy is used alongside the async Neo4j driver; `/health` is `async` but runs a blocking DB call.
5. Two independent "search the code" paths (grep vs analyzer) with different ignore lists.
