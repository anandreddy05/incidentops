# Project Status

**As of 2026-12-13.** Only checks actually executed are reported. Capability-level status: [product/capabilities.md](product/capabilities.md). **Plan: [plan.md](../plan.md)** (MVP, step by step). Deferred work: [roadmap](engineering/implementation-roadmap.md).

## Current plan step

**Step 17: README and demo** (not started). Milestones A and B are done. Step 0 (baseline), Step 1 (LLM provider check; Sarvam stays the provider), Step 2 (cross-file resolution), Step 3 (docstrings, signatures, decorators, routes, source hashes), Step 4 (stack traces in telemetry), Step 5 (knowledge graph in Neo4j) and Step 6 (summaries) ✅ 2026-12-11; Step 7 (agent observability), Step 8 (investigation agent), Step 9 (not-code branch), Step 10 (evals v1), Step 11 (frontend v1) and Step 12 (coding agent) ✅ 2026-12-12; Step 13 (human approval and push), Step 14 (CI on the lab), Step 15 (evals v2) and Step 16 (frontend v2) ✅ 2026-12-13. Scope decided 2026-12-11: build the core incident flow as an MVP; onboarding features, revisions, auth and deployment are deferred.

## Summary

IncidentOps is an early-stage backend. Measured against the README vision it is roughly 10–15% done; against the MVP in [plan.md](../plan.md) Steps 0–16 are done. Incident and telemetry intake work end to end with `incidentops-lab`, and unhandled lab errors arrive with the exception type and stack frames mapped to repository-relative paths. A Tree-sitter analyzer resolves cross-file calls with canonical symbol IDs, and `POST /api/v1/repositories/ingest` writes the result to Neo4j as the shared knowledge graph (files, classes, functions, imports, calls); a query service finds the symbol for a stack frame, its callers and callees, and its source. Ingestion also gives every function and class node a one- or two-sentence summary (from its docstring, or from Sarvam, cached in Postgres by source hash so re-ingestion costs no LLM calls). An LLM agent investigates incidents in the background: from the stack frames it follows the graph to the suspected functions, reads only their source, and stores a structured report with category, root cause, confidence, checked evidence and suggested actions, within a token budget. For failures outside the code it reads the service's metrics from the lab Prometheus. Only confident code reports may go on to remediation; the rest are marked `needs_review`. Every LLM and tool call of a traced run is recorded in Postgres (`agent_steps`) with tokens, cost, latency and errors. Evals measure the agent on 9 recorded failures against a naive baseline. Sarvam was verified live for tool calling, structured output and token usage. A Next.js dashboard shows incidents, stack traces, investigations with their code and agent steps, and metrics. If it is configured, a coding agent follows every confident code report: in a separate clone it writes a fix and a regression test, runs the lab's tests (at most 3 times) and stores the diff for review. The agent then waits, also across restarts. A human approves the fix, which pushes a branch and opens a pull request on GitHub, or rejects it with a comment, which the agent works in. Both are possible in the dashboard.

## Eval results

2026-12-12, `sarvam-105b`, 9 scenarios × 3 runs per agent. Details, reasons, limits and history: [testing.md](engineering/testing.md#results).

| | Graph-guided | Naive (grep + whole files) |
|---|---|---|
| Category accuracy | 26/27 | 27/27 |
| Root cause: file / function | 16/18 / 16/18 | 15/18 / 14/18 |
| Mean tokens | 26,049 | 20,592 |
| Latency p50 / p95 | 6.3 s / 14.2 s | 6.0 s / 19.2 s |

**The graph-guided agent does not clearly beat the baseline on the lab**, a very small repository: two more right answers of 18, which is within the noise, for 26% more tokens. All 6 wrong answers passed the confidence gate. The report field `function_to_change`, added after the first evals, raised the right functions from 13 to 16 (graph) and 13 to 14 (naive).

**Fixes** (Step 15), 2026-12-13, 6 code bugs × 3 runs, checked with hidden tests. Details: [testing.md](engineering/testing.md#fixes).

| | |
|---|---|
| Fix success (hidden test passes) | 15/18 |
| Existing tests pass | 15/18 |
| Test runs per fix, mean | 1.7 |
| Tokens per fix, mean | 93,209 |
| Latency per fix, p50 / p95 | 36.2 s / 65.1 s |

The other 3 had the right code but no working regression test. Results vary a lot: four runs of the same agent shortly before gave no reviewable fix; they are not in the table.

## Working (verified)

| Functionality | Evidence |
|---|---|
| Incident CRUD (no delete), event ingestion with 5xx grouping | 7 API tests passed on 2026-12-10 (SQLite + live Neo4j). Live DB held 5 incidents and 8 events posted by the lab |
| Investigation agent (Step 8): background run with token budget, 7 read-only graph-backed tools, structured report with checked evidence, failure and restart handling, `GET /api/v1/investigations/{id}` | 30 tests with a fake LLM (2026-12-12). Live on Sarvam: right file and function on both bugs planted in a lab clone, 21,000 and 30,000 tokens, about 5 s each; budget cutoff and recovery from a killed API checked ([plan.md](../plan.md) Step 8) |
| Not-code branch (Step 9): `query_metrics` over the lab Prometheus, metric evidence with stored values, confidence gate (`completed` or `needs_review`) | 23 new tests (2026-12-12). Live on Sarvam with a temporary lab, one run each: stopped database → `infrastructure`, wrong password → `configuration`, both `needs_review`; planted bug → `code`, `completed` ([plan.md](../plan.md) Step 9) |
| Evals (Step 10): 9 scenarios with recorded telemetry, `python -m evals.run`, naive baseline, scorecard, results in `backend/evals/results/` | `test_evals.py` (18, two against the live Neo4j) and, at the current report format, 54 live investigations, none failed (2026-12-12, [plan.md](../plan.md) Step 10) |
| Human decision per incident before any agent starts; regression test must fail without the fix; decision and fix in the dashboard | `test_decisions.py` (5), new cases in `test_remediations.py` and `test_workspace.py`. Live in Edge on Sarvam, 2026-12-12, one run each: `cart-missing-return` → code, fix with passing tests 97 s after the click; `database-down` → infrastructure, no coding agent ([plan.md](../plan.md) Step 12) |
| Dashboard (Step 11): incidents, investigations with live step timeline and code snippets, metrics; `GET /investigations/{id}/snippets`, `GET /metrics/summary` | `test_dashboard_api.py` (7). Verified in Edge on 2026-12-12 with a live Sarvam run on a planted bug: from error to metrics page in 24 s ([plan.md](../plan.md) Step 11) |
| Coding agent (Step 12): workspace clone, 5 tools, guardrails in code, at most 3 test runs, diff and test results, `remediations` API | `test_workspace.py` (28) and `test_remediations.py` (27). Live on Sarvam on 2026-12-12: a correct minimal fix with passing tests for each of 4 planted bugs, 51,137 to 197,688 tokens, 38 to 124 s; one earlier run failed on a smaller budget; lab checkout unchanged by hash ([plan.md](../plan.md) Step 12). Single runs, not an eval |
| Review of a fix (Step 13): `approvals`, approve and reject API, revision by the resumed agent, pause that survives a restart | `test_reviews.py` (22). Live on Sarvam on 2026-12-12, one run, with the API killed between the steps: fix → reject with comment → revised as asked (37 s, 38,017 tokens) → approve. On 2026-12-13 one fix was approved and published on the real GitHub ([pull request](https://github.com/anandreddy05/incidentops-lab/pull/1), [plan.md](../plan.md) Step 13) |
| Remediation evals (Step 15): `evals.run --fix`, hidden test per code bug, `evals.fixes` to validate them | `test_evals.py` (26); 18 live runs; every hidden test fails with the bug and passes without it (2026-12-13) |
| Review in the dashboard (Step 16): approve, reject with a comment, drop | Scripted in Edge on 2026-12-13 with live Sarvam, one run from posted events to the pull request link, with a simulated GitHub ([plan.md](../plan.md) Step 16) |
| CI on the lab (Step 14): GitHub Actions runs the lab's backend tests on every pull request; the dashboard links to the pull request | [Passing run](https://github.com/anandreddy05/incidentops-lab/actions/runs/49096832020) on the pull request opened by IncidentOps, 2026-12-13. The same commands fail on `main` with the planted bug (8 failed, in a local container). Link checked in Edge against a stub API ([plan.md](../plan.md) Step 14) |
| PostgreSQL schema and migrations | `alembic current` at head `8673899e0321`, and `alembic check` found no drift (2026-12-10) |
| Neo4j connectivity | Driver connected. Optional at startup: `uvicorn` with Neo4j unreachable started and `/health` returned `degraded` (2026-12-11) |
| Knowledge graph in Neo4j: ingestion endpoint (background, status in `repository_ingestions`), idempotent re-ingest, constraints, full-text index, `GraphQueryService` (symbol at file+line, search, overview, callers/callees depth ≤ 2, imports, source) | `test_graph_builder.py`, `test_ingestion_api.py`, and `test_graph_neo4j.py` against the live Neo4j (2026-12-11). Live: the lab ingested twice via the API with identical counts (56 files, 167 symbols, 80 `CALLS`, 86 `IMPORTS`); callers checked against grep; lab `git status` unchanged ([plan.md](../plan.md) Step 5) |
| Code summaries (Step 6): docstring or LLM summary on every Function/Class node and non-empty File node, `summary_source`/`summary_source_hash`/`summary_model` provenance, Postgres cache `code_summaries` by `(kind, source_hash)`, tokens and cost in `stats.summaries` | `test_summary_service.py` (14, fake LLM), ingestion API tests, `test_graph_neo4j.py` (summary stored and full-text searchable), 2026-12-11. Live on the lab: 135/135 functions and 32/32 classes summarized (26 docstring, 189 LLM); repeat ingestion made 0 LLM calls; lab `git status` unchanged ([plan.md](../plan.md) Step 6) |
| Agent observability (Step 7): `StepRecorder` callback handler writes one `agent_steps` row per LLM and tool call; `GET /api/v1/investigations/{id}/steps`; summary calls traced | `test_step_recorder.py` (13, fake LLM on the draft graph) and an ingestion API test, 2026-12-12. Live on 2026-12-12: the draft graph on Sarvam with Postgres recorded its 3 steps ([plan.md](../plan.md) Step 7) |
| Sarvam LLM: tool calling (incl. tool-result round trip), structured output, `usage_metadata` | 2 live tests passed on 2026-12-11 (`uv run pytest tests/test_llm.py --live`). Decision recorded in [agentic-workflows.md](architecture/agentic-workflows.md#provider-capability-check--2026-12-11-step-1) |
| Python parsing, structure detection, module/import/symbol unit behaviour (incl. lexical-scope call resolution) | Full suite passed on 2026-12-11 without Docker services |
| End-to-end repository analysis with cross-file call resolution, canonical symbol IDs `<module>:<qualified_name>`, unresolved reasons and candidates | Analyzer tests on the multi-file fixture `tests/fixtures/sample_repo` (2026-12-11). On `incidentops-lab`: 88 of 1,086 calls resolved, 50 cross-file (before: 36, 0 cross-file); details in [code-intelligence.md](architecture/code-intelligence.md#measured-on-incidentops-lab) |
| Stack traces in telemetry: lab sends `exception_type`, `exception_message`, `stack_frames`; IncidentOps adds `normalized_stack_frames` (repo-relative, library frames dropped) and fingerprints by exception type | `test_telemetry_service.py` and API tests (2026-12-11). Live: a real lab `sqlalchemy.exc.InterfaceError` became an incident whose events carry 3 normalized frames out of 54 ([plan.md](../plan.md) Step 4) |
| Docstrings, one-line signatures, decorators, FastAPI routes (with same-file router prefix) and `source_hash` per symbol | `test_parser_extraction.py` and an analyzer test (2026-12-11). On `incidentops-lab`: all 20 routes found; 36 of 166 symbols have docstrings |

## Partially complete

- **Repository analysis:** runs end to end with cross-file resolution and is persisted to Neo4j by ingestion. Extracts docstrings, signatures, decorators, routes and source hashes; adds summaries. New summaries are saved only when the run's summary phase ends, so an interrupted run regenerates them. An ingestion interrupted by a restart stays `running` (no startup cleanup yet). Route paths lack `include_router` prefixes (`/api/v1`). Calls on instances (`obj.method()`) are not resolved (no type inference).
- **Investigation quality:** see [Eval results](#eval-results). The confidence is not calibrated: every wrong root cause in the evals had 0.95 or more and passed the gate. The function to fix is in `function_to_change`; the first code evidence is often the crash site instead. The model sometimes mistypes the event ID or metric it cites (marked `verified: false`). A simple code bug took 68,514 tokens in one run, slightly over the budget of 60,000 because the report call comes on top.
- **Coding agent:** the model's tests run without an operating-system sandbox. The backend checks that the regression test fails without the fix, not that it repeats the incident. Workspaces are never deleted. It often fails on its own regression test although the fix is right ([evals](engineering/testing.md#fixes)). A revision that fails loses the fix before it.
- **Publishing fixes (Step 13):** works on the real GitHub (one pull request so far); automated tests use a local git remote and a simulated GitHub API.
- **Outdated graph:** the agents read the code from the graph as of the last ingestion, and nothing warns if the repository changed since. On 2026-12-13 this made an investigation blame the wrong function.
- **Incident grouping:** different database failures on one route share the exception type `sqlalchemy.exc.OperationalError`, so a stopped database and a wrong password join the same open incident.
- **Telemetry:** HTTP 5xx events, with exception type, message and stack frames for unhandled exceptions. 5xx responses returned without an exception (for example `HTTPException(500)`) carry no frames. No traces or logs; metrics are read from Prometheus during an investigation only.

## Present but not integrated

Nothing at the moment.

## Missing

**In the MVP plan:** README, demo video and the final docs pass (Step 17); LLM security (Milestone D, added 2026-12-13): sandbox for generated code (Step 18), prompt-injection evals (Step 19), redaction, diff scan and threat model (Step 20); benchmark of the graph against common search methods on SWE-bench Lite (Milestone E, added 2026-12-14, Steps 21 and 22).

**Deferred:** repository and revision model, public code-intelligence APIs, onboarding UI and Q&A, change impact, authentication, deployment, non-Python parsing. Full details: [capabilities.md](product/capabilities.md).

## Known bugs and technical debt

| # | Issue | Location | Plan |
|---|---|---|---|
| B1 | ✅ Fixed 2026-12-11: repository-relative POSIX paths everywhere. Lab: 36 → 88 of 1,086 calls resolved, 0 → 50 cross-file | `code_intelligence/analyzer.py` | Step 2 |
| B2 | ✅ Fixed 2026-12-11: uses `with TestClient(app)`, covers healthy/degraded/unhealthy | `tests/test_health.py` | Step 0 |
| B3 | ✅ Fixed 2026-12-11: assertions added; lexical-scope resolution implemented so they pass | `tests/test_symbols.py`, `symbols.py` | Step 0 |
| B4 | ✅ Fixed 2026-12-11: Neo4j optional at startup, short driver timeouts, tests stub it | `main.py`, `core/neo4j.py`, `tests/conftest.py` | Step 0 |
| B5 | ✅ Fixed 2026-12-11: PostgreSQL check runs in the threadpool | `main.py` | Step 0 |
| B6 | ✅ Fixed 2026-12-12: background run, committed status, recorded errors, interrupted runs marked at startup | `services/investigation_service.py` | Step 8 |
| B7 | Race on fingerprint deduplication (no unique constraint). Raw `path` fallback can explode the incident count | `api.py` `ingest_event` | Deferred |
| B8 | No enums or check constraints for status and severity. `findings` is untyped JSON | `models.py` | Deferred |
| B9 | ✅ Fixed 2026-12-11: all variables present | `.env.example` | Step 0 |
| B10 | Duplicate module-naming logic (`ModuleIndex` is the source of truth; `PythonProjectStructure.modules` is unused downstream). ✅ Empty source roots fixed 2026-12-11: the analyzer falls back to the repository root | `structure_detector.py`, `modules.py` | Deferred (duplication) |
| B11 | Scanner walks ignored directories before filtering (16 s on the lab repo). Uses the deprecated `gitwildmatch` pathspec | `code_intelligence/repository.py` | Deferred |
| B12 | Two independent source-search implementations with different ignore lists | `services/evidence_service.py` vs `code_intelligence/` | Deferred (grep kept as fallback tool) |
| B13 | No authentication on any endpoint | `api.py` | Deferred |
| B14 | README structure lists `api/` and `models/` packages, but these are single modules. `Look.md` lists non-existent files | docs | Step 17 |

## Test and lint status

| Check | Date | Result |
|---|---|---|
| `uv run pytest` (full, Neo4j and Postgres unreachable; before Step 12) | 2026-12-12 | **280 passed, 9 skipped** (2 `live`, 7 `neo4j`) in ~30 s |
| `uv run pytest` (full, Neo4j running) | 2026-12-13 | **383 passed, 2 skipped** |
| `uv run ruff check src tests evals` | 2026-12-13 | **Clean** |
| `uv run ruff format --check src tests evals` | 2026-12-13 | **Clean** |
| Frontend: `npm run lint`, `typecheck`, `build` | 2026-12-13 | **Clean** |
| `alembic check` | 2026-12-12 | No drift, at head `3c320f11fdb2` |
| Live LLM call (`pytest tests/test_llm.py --live`) | 2026-12-11 | **2 passed** against `sarvam-105b` |
| `uvicorn` server start | 2026-12-11 | Started with Neo4j up (`/health` → `healthy`) and unreachable (`/health` → `degraded`, 200) |

## Git working tree

Branch `main`. All work committed on 2026-12-11: Step 0 in logical commits (dependencies, code intelligence, Neo4j and health, LLM/agent drafts, docs, baseline fixes), then Steps 1 to 6; Steps 7 to 12 on 2026-12-12. The Step 4 lab change in `incidentops-lab/backend/src/incidentops_lab_api/main.py` is left uncommitted in the lab for its owner. `.vscode/` is deliberately left untracked.
