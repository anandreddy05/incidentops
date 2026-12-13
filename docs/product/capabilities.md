# Capabilities vs Implementation

Maps README capabilities ([requirements](requirements.md) IDs) to the code as of **2026-12-12**. Legend: ✅ implemented and verified · ⚠️ partial · 🔌 present but not integrated · 📋 planned, not implemented · 🐞 known issue. Bugs and verification details: [project-status.md](../project-status.md). Which requirements are in the MVP: [requirements.md](requirements.md) (Scope column); build order: [plan.md](../../plan.md).

## Codebase intelligence

| Req | Capability | Status | Where / notes |
|---|---|---|---|
| CI-1 | Repository registration, revision-aware analysis | 📋 | No repository/revision model. A single repo path comes from `EVIDENCE_REPO_PATH` |
| CI-1 | Read-only file discovery | ✅ | `code_intelligence/repository.py` `RepositoryScanner` (tests pass). Slow on large trees |
| CI-2 | Python classes/functions/methods with locations | ✅ | `code_intelligence/parser.py` `PythonParser` (Tree-sitter, Python only) |
| CI-2 | Packages, source roots, module names | ✅ | `structure_detector.py`, `modules.py` (two overlapping implementations) |
| CI-2 | Non-Python languages | 📋 | Scanner accepts many extensions; only Python is parsed |
| CI-3 | Imports and call sites extracted | ✅ | `parser.py` |
| CI-4 | Import resolution | ✅ | `imports.py` `ImportResolver`: absolute, relative, aliased and `from pkg import submodule`. Re-exports via `__init__` not followed |
| CI-4 | Cross-file call resolution | ✅ | `RepositoryAnalyzer` + `symbols.py`; canonical symbol ID `<module>:<qualified_name>`. Lab: 88 of 1,086 calls resolved, 50 cross-file. No type inference for `obj.method()` |
| CI-4 | Explicit ambiguity / confidence | ⚠️ | Unresolved calls keep `unresolved_reason` and `candidates` (hints, not facts). No confidence scores |
| CI-5 | Persist to knowledge graph | ✅ | `graph/` + `POST /api/v1/repositories/ingest` (plan Step 5): files, classes, functions, `CONTAINS`/`DEFINES`/`IMPORTS`/`CALLS`; re-ingest replaces the subgraph. Lab: 56 files, 167 symbols, 80 call and 86 import edges, identical on two runs |
| CI-6 | Symbol search / source retrieval | ⚠️ | `graph/queries.py` `GraphQueryService`: symbol at file+line, full-text search, overview, source by ID. Python service for agents; no HTTP routes |
| CI-6 | Text search over source | ⚠️ | `services/evidence_service.py` substring grep over `.py` files |
| CI-7 | Dependency / call graph exploration, execution paths | ⚠️ | `get_neighbors`: callers/callees up to depth 2, file imports. Execution paths not modelled |
| CI-8 | Change-impact analysis | 📋 | |
| CI-9 | Natural-language Q&A | 📋 | Post-MVP |
| CI-10 | Docstrings, signatures, decorators, routes, content hash | ✅ | `parser.py` (plan Step 3), on `CodeEntity` and `Symbol`. Routes only for same-file routers; `include_router` prefixes not applied |
| CI-11 | Cached per-symbol summaries (AI-generated, marked) | ✅ | Plan Step 6, `services/summary_service.py`: docstring or LLM summary on every Function/Class and non-empty File node, `summary_source` marks which; cached in Postgres `code_summaries` by `source_hash` |

## Incident investigation

| Req | Capability | Status | Where / notes |
|---|---|---|---|
| INV-1 | Incident create/list/get/update | ✅ | `api.py`, tests in `test_incidents_api.py` |
| INV-1 | Telemetry event ingestion with 5xx → incident grouping | ✅ | `POST /api/v1/events`; `incidentops-lab` posts 5xx events here |
| INV-1 | Exception type, message and stack frames on error events | ✅ | Lab sends them for unhandled exceptions; `services/telemetry_service.py` normalizes frames to repo-relative paths and adds the exception type to the fingerprint (plan Step 4) |
| INV-1 | Metrics | ✅ | `services/metrics_service.py`: up, requests, 5xx, error rate and p95 latency from the lab Prometheus, read by the agent during a run and not stored otherwise (plan Step 9) |
| INV-1 | Traces, logs | 📋 | Lab runs Jaeger/Grafana; IncidentOps reads neither |
| INV-2 | Runtime-to-code correlation | ✅ | Stack frame → graph symbol → callers/callees (`find_symbols_for_frames`, `get_neighbors`; plan Step 8). Events without frames depend on symbol search |
| INV-3 | Code context retrieval | ✅ | `services/investigation_context.py`: overviews first, source per symbol, grep as fallback (plan Step 8) |
| INV-4 | Root-cause hypotheses | ⚠️ | One root cause per report, with confidence and evidence whose references the backend checks. Alternative hypotheses are not stored. Code reports name the function to change (`function_to_change`). Evals: right in 16 of 18 runs on code bugs (2026-12-12, [results](../engineering/testing.md#results)) |
| INV-5 | LangGraph agent with tools | ✅ | `agents/investigation_agent.py`, 8 read-only tools, run in the background by `services/investigation_service.py` (plan Step 8). Replaced the rule-based run |
| INV-6 | Evaluate / refine hypotheses | 📋 | |
| INV-7 | Structured reports / remediation recommendations | ✅ | `InvestigationReport`: category, root cause, function to change, confidence, evidence, suggested actions |
| INV-8 | Code / infrastructure / configuration classification | ⚠️ | In the report, from exception type and metrics (plan Step 9). Evals: right in 26 of 27 runs (2026-12-12, [results](../engineering/testing.md#results)) |
| INV-9 | Confidence gate before remediation | ✅ | `investigation_service.passes_remediation_gate`: other reports end as `needs_review` (plan Step 9) |
| INV-10 | Token budget per investigation | ✅ | `INVESTIGATION_TOKEN_BUDGET`, enforced in the agent graph |

## Code remediation

| Req | Capability | Status |
|---|---|---|
| REM-1…2 | Patch proposals from a report, code found through the graph | ✅ `agents/coding_agent.py`, `services/remediation_service.py` (plan Step 12): starts after a confident code report or on request, if a human approved the agents for the incident |
| REM-3 | Reviewable diffs | ✅ `remediations.diff`, `GET /api/v1/remediations/{id}`; reasoning and evidence are in the investigation's report |
| REM-4 | Validation in an isolated clone | ⚠️ `services/workspace.py`: separate clone, the lab's whole suite. The tests run without an operating-system sandbox |
| REM-5, REM-7 | Review, approval, revise on feedback | ✅ `services/review_service.py`, `POST /remediations/{id}/approve` and `/reject` (plan Step 13); at most 2 revisions. Also in the dashboard (plan Step 16) |
| REM-6 | Regression test per fix | ✅ Required; must pass with the fix and fail without it, checked by the backend (plan Step 12) |
| REM-8…9 | Branch + PR after approval; CI on the lab | ✅ `services/publish_service.py` (plan Step 13): `test_reviews.py`, and one real pull request on 2026-12-13. CI: workflow in the lab (plan Step 14), passed on that pull request. The dashboard links to the pull request but does not show the CI result |

## Knowledge graph

| Req | Capability | Status | Where / notes |
|---|---|---|---|
| KG-* | Neo4j service and driver | ✅ | `docker-compose.yml`, `core/neo4j.py`; optional at startup (app runs degraded without it) |
| KG-1…3 | Schema, constraints, writes, provenance on edges | ✅ | Plan Step 5; [knowledge-graph.md](../architecture/knowledge-graph.md). Static facts only (`source: "static"`); unresolved calls are not edges |
| KG-4…6 | Incident links, AI-inferred facts, revisions | ⚠️ | AI-inferred summaries on nodes, marked `summary_source: "llm"` with model and source hash (Step 6). Incidents stay in Postgres and reference symbol IDs in report evidence; revisions deferred |

## Agent execution and HITL

| Req | Capability | Status | Where / notes |
|---|---|---|---|
| HITL-1 | Controlled tool execution | ✅ | Investigation tools are read-only, bound to one incident and size-capped in `InvestigationContext`. The coding agent's file and test rules are in `Workspace` and `RemediationContext` |
| HITL-2 | Timeouts / retries / failure handling | ✅ | Investigations: LLM retries, run timeout, `failed` with error, interrupted runs marked at startup (plan Step 8). Ingestions lack the startup cleanup |
| HITL-3 | State persistence and recovery | ⚠️ | A fix that awaits review survives a restart (`core/checkpoints.py`, plan Step 13). Runs cut off while an agent works are marked failed, not resumed |
| HITL-4…6 | Human review, approval checkpoints, audit | ⚠️ | A human must approve the agents per incident (`decision_service.py`, only the last decision is stored) and every diff before it is pushed (`review_service.py`, every decision is kept in `approvals`). No login, so the name in it is not checked. Execution history exists in `agent_steps` (NFR-5) |
| NFR-5 | LLM and tool calls inspectable (tokens, cost, latency, errors) | ✅ | Plan Step 7, `services/step_recorder.py` → `agent_steps`, `GET /api/v1/investigations/{id}/steps`. Used by ingestion summaries, investigations and remediations |
| NFR-6 | LLM provider abstraction | ✅ | `core/llm.py` `get_llm()` (Sarvam, OpenAI) and `compute_cost()`. Used by summaries and investigations. Sarvam tool calling, structured output and token usage verified live on 2026-12-11 (`tests/test_llm.py --live`) |

## Evaluation and metrics

| Req | Capability | Status |
|---|---|---|
| EVAL-1…3 | Scenario set, scorecard, naive baseline | ✅ `backend/evals/` (plan Step 10): 9 scenarios; the graph-guided agent does not clearly beat the baseline ([results](../engineering/testing.md#results)) |
| EVAL-4 | Fix success via hidden tests | ✅ `evals.run --fix` (plan Step 15): 15 of 18 on 2026-12-13, with large variation between runs ([results](../engineering/testing.md#fixes)) |
| EVAL-5 | Metrics summary API | ✅ `GET /api/v1/metrics/summary` (plan Step 11), `tests/test_dashboard_api.py` |

## Dashboard

| Req | Capability | Status |
|---|---|---|
| UI-1 | Architecture and call graph visualization | 📋 post-MVP |
| UI-2 | Source-code exploration | ⚠️ Only the code a report refers to (plan Step 11); exploration post-MVP |
| UI-3 | Incidents, investigation timelines, evidence | ✅ `frontend/` (plan Step 11), verified in a browser |
| UI-4 | Agent execution monitoring | ✅ Live step timeline and metrics page (plan Step 11), verified in a browser |
| UI-5 | Diff, validation, approval and audit views | ⚠️ Diff, test results, steps and review on the investigation page (plan Step 16), verified in a browser. Past decisions are stored but not shown |
