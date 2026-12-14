# Implementation Roadmap

**The active plan is [plan.md](../../plan.md)** at the repository root: the MVP, step by step, with acceptance criteria. Work from it.

This page records the scope decision behind that plan and the work deliberately **deferred** until after the MVP. Decided 2026-12-11.

## Scope decision

The goal is a working MVP that demonstrates the core product end to end, without unnecessary complexity:

> error → incident with stack trace → graph-guided investigation → code fix + regression test (if code-related and confident) → human approval → PR → CI. Otherwise: report with likely cause and suggested actions. Traced, budgeted and evaluated throughout.

The README's broader vision stays the long-term direction. Everything below is postponed, not rejected.

## How the old phases map to the plan

| Old phase | Where it went |
|---|---|
| 1 Stabilization | plan Step 0 |
| 2 Identity | plan Step 2, without the repository/revision model (deferred) |
| 3 Graph | plan Steps 5–6, single revision (HEAD) only |
| 4 Incremental ingestion | **Deferred.** Summaries are cached by `source_hash`, so re-ingest is cheap enough |
| 5 Code-intelligence APIs | Graph query **services** used as agent tools (Step 5). Public APIs deferred |
| 6 Telemetry ↔ code | plan Steps 3–4 (stack traces, route extraction) |
| 7 Agentic investigation | plan Steps 7–10 |
| 8 HITL + recovery | plan Step 13 |
| 9 Patch + validation | plan Steps 12, 14, 15 |
| 10 Frontend | plan Steps 11 and 16, without the graph explorer |
| 11 Reliability, security, deployment | Partly: failure handling and guardrails are in the plan. Auth, CD and deployment deferred |

## Deferred work (post-MVP backlog)

| Item | Why deferred | Requirement IDs |
|---|---|---|
| New-developer onboarding: graph explorer UI, codebase Q&A agent, architecture views | Core incident flow first. The same graph and tools can serve it later | CI-6, CI-7, CI-9, UI-1, UI-2 |
| Repository registration and revision model (commit SHA identity) | MVP analyzes one repository at HEAD | CI-1 |
| Incremental ingestion by Git diff | Lab repo is small; summary cache makes full re-ingest cheap | — |
| Change-impact analysis API | Not needed for the demo flow | CI-8 |
| Separate vector store | Neo4j full-text index first. Embeddings are compared in [plan.md](../../plan.md) Step 21; a Neo4j vector index is added only if they win | — |
| MCP server | Not part of the core flow | — |
| Authentication and authorization | Local demo | NFR-9 (partly) |
| CD and deployment | Human merges the PR; deployment is outside scope | — |
| Non-Python languages | Lab is Python | CI-2 |
| API tests against PostgreSQL instead of SQLite | Useful, not blocking | NFR-7 |
| Bugs B7 (dedup race), B8 (enums), B11 (scanner speed), B12 (duplicate search) | Low impact for the demo | — |
| General audit log beyond `agent_steps` and `approvals` | Those two tables cover the demo | HITL-6 (partly) |

Pick from this list only after [plan.md](../../plan.md) Milestone C is done, or when the user asks.
