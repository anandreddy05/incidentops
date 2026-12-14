# IncidentOps MVP Plan

This is the build plan. Follow it step by step and tick items off as they are done. Do not start a step until the previous step's **Done when** is met, unless the step says it can run in parallel.

Started 2026-12-11. Status per step: ⬜ not started · 🟨 in progress · ✅ done.

## Goal

A working, demoable MVP that shows AI-engineering skill end to end:

```text
Error in incidentops-lab
  → Incident (with stack trace)
  → Investigation agent (graph-guided, token-budgeted)
  → Classify: code or not code?
      ├─ code, confident → Coding agent: fix + regression test → run tests in a separate clone
      │                     → Human review (approve / reject with feedback → revise, max 2)
      │                     → Push branch + open PR → CI on incidentops-lab runs
      └─ not code, or low confidence → Report: likely cause, evidence, suggested actions
Across everything: trace of every LLM/tool call, tokens, cost, latency, evals
```

**Why the graph:** the stack trace names the failing function. The Neo4j graph gives its callers, callees and imports, so the agent reads a handful of functions instead of the whole repository. Reading is tiered (signature + docstring → summary → full source), which keeps token cost and latency down. The evals test this against a naive baseline. Step 10 result: on a repository as small as the lab the graph does **not** clearly pay off (similar root-cause accuracy, about a quarter more tokens).

## Out of scope for the MVP

Deferred, not forgotten. Listed in [docs/engineering/implementation-roadmap.md](docs/engineering/implementation-roadmap.md):

- "New developer" onboarding: graph explorer UI and codebase Q&A agent
- Repository/revision model and incremental re-ingestion (the MVP analyzes the lab at its current HEAD)
- Authentication, CD/deployment, non-Python languages, change-impact API
- Separate vector store. Embeddings are compared in Step 21 and added only if they win
- MCP server
- Low-impact bugs B7, B8, B11, B12 (see [docs/project-status.md](docs/project-status.md))

## Rules for every step

1. Read the architecture doc for the subsystem first (map in [CLAUDE.md](CLAUDE.md)).
2. Tests for new behaviour. `uv run pytest` and `uv run ruff check src tests` stay green.
3. Update the matching docs, [docs/project-status.md](docs/project-status.md) and [docs/product/capabilities.md](docs/product/capabilities.md) in the same change. Never mark ✅ without a test or a recorded verification.
4. Commit at the end of each step, with a plain message ([conventions](docs/engineering/coding-conventions.md)).
5. Changes to `incidentops-lab` are made by the owner or with the owner's explicit approval. IncidentOps code never writes to it except through the approved PR flow in Step 13.

## Milestones

| Milestone | Steps | Demo |
|---|---|---|
| **A: Investigation works and is measured** | 0–11 | Error → agent report with root cause pointing at file/function, trace, metrics, eval scorecard, simple UI |
| **B: Remediation with human approval** | 12–16 | Fix + test proposed, reviewed, approved, PR opened, CI runs |
| **C: Showcase** | 17 | README, diagram, demo video |
| **D: LLM security** | 18–20 | Generated code runs in a sandbox, measured resistance to prompt injection, threat model |
| **E: Is the graph worth it?** | 21–22 | Benchmark on SWE-bench Lite: graph against grep, BM25, embeddings and hybrid search |

Milestone A alone is a complete resume project. Do not start B until A is demoable.

---

## Milestone A: Investigation

### Step 0: Baseline ✅

**Goal:** committed work, a green suite that never hangs, correct config.

- [x] Commit the uncommitted work in logical commits (code intelligence, agents/tools/LLM, Neo4j, docs).
- [x] Fix `test_health.py` (B2): use `with TestClient(app)`, assert the current body.
- [x] Add assertions to the three empty tests in `test_symbols.py` (B3).
- [x] `uv run ruff check src tests --fix`, fix the rest, `ruff format`.
- [x] Complete `.env.example` (B9): `DATABASE_URL`, `NEO4J_AUTH`, `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`.
- [x] Make Neo4j optional at startup (B4): app starts and ingests events when Neo4j is down; `/health` reports it degraded. API tests no longer need Neo4j.
- [x] Fix the blocking DB call in async `/health` (B5).

**Done when:** with Docker stopped, `uv run pytest` completes and passes; ruff is clean; `uvicorn` starts and `/health` responds.

**Verified 2026-12-11:** 101 passed in ~5 s with Neo4j and Postgres pointed at closed ports (tests stub Neo4j as unavailable, so Docker is never needed); ruff check and format clean; `uvicorn` started against an unreachable Neo4j and `/health` returned `degraded` (200). The three empty resolver tests exposed missing lexical-scope resolution, which was implemented.

### Step 1: LLM provider check ✅

**Goal:** remove the biggest unknown before building agents on top of it.

- [x] Verify with a live call that the Sarvam model supports `bind_tools` (tool calling), structured output, and returns token usage (`usage_metadata`).
- [x] If any of these fail, decide the fallback (another provider behind `core/llm.py`) and record the decision in [agentic-workflows.md](docs/architecture/agentic-workflows.md).
- [x] Add LLM settings for token prices (`LLM_INPUT_COST_PER_1K`, `LLM_OUTPUT_COST_PER_1K`) so cost can be computed.
- [x] Turn `tests/test_llm.py` into a pytest test marked `live` (skipped by default).

**Done when:** a recorded live run shows a tool call and a structured response with token counts.

**Verified 2026-12-11:** `uv run pytest tests/test_llm.py --live -v -s` against `sarvam-105b`: tool call returned with correct args (129 in / 180 out tokens), tool-result round trip answered (200 / 187), `with_structured_output` parsed a Pydantic report classifying a refused Postgres connection as `infrastructure`, confidence 0.9 (179 / 72). All three work, so no fallback provider is needed. Prices default to 0 (cost not tracked) until set in `.env`.

### Step 2: Fix cross-file resolution ✅

**Goal:** a correct code graph is possible (B1).

- [x] Use repository-relative POSIX paths everywhere in `RepositoryAnalyzer` (symbols, calls, module index, bindings).
- [x] Canonical symbol ID: `<module>:<qualified_name>` (for example `incidentops_lab_api.services.orders:OrderService.create`).
- [x] Keep candidate lists and a reason for unresolved calls (not stored as facts).
- [x] Add an analyzer-level test on a multi-file fixture repo with relative imports and cross-file calls.
- [x] Run on `incidentops-lab`; record resolved / total calls before and after.

**Done when:** the fixture test passes and the lab run resolves cross-file calls (number recorded in [project-status.md](docs/project-status.md)).

**Verified 2026-12-11:** `tests/fixtures/sample_repo` analyzer tests pass (27 in `test_analyzer.py`; full suite 126 passed, 2 skipped; ruff clean). On `incidentops-lab` (same checkout): 1,086 calls, resolved 36 → 88, cross-file 0 → 50. Unresolved by reason: `external_import` 546, `unknown_receiver` 365, `no_definition` 85, `import_target_missing` 2, `ambiguous` 0. Lab `git status` unchanged by the run. Also added: `from pkg import submodule` bindings, `Class.method()` through a from-import, and a repository-root fallback when no source root is detected (half of B10).

### Step 3: Richer extraction for tiered reading ✅

**Goal:** everything the agent needs for "read cheap first".

- [x] Extract docstrings for modules, classes and functions.
- [x] Extract a clean signature string (name, parameters, return annotation) and decorators.
- [x] Compute `source_hash` per symbol (used to cache summaries).
- [x] Extract FastAPI route decorators (`@router.get("/path")`) → route string on the handler. Used when there is no stack trace.

**Done when:** parser tests cover docstrings, signatures, decorators and routes.

**Verified 2026-12-11:** 9 parser tests in `test_parser_extraction.py` plus an analyzer test on `tests/fixtures/sample_repo` (new `shop/api/routes.py`); full suite 136 passed, 2 skipped; ruff clean. On `incidentops-lab`: all 20 route decorators found with router prefixes (for example `POST /orders/checkout` → `incidentops_lab_api.api.routes.orders:checkout_order`); 36 of 166 symbols and 6 of 56 modules have docstrings, so Step 6 summaries matter; 33 symbols are decorated. Lab `git status` unchanged by the run. Routes exclude the app-level `include_router(..., prefix="/api/v1")` prefix (cross-file); match request paths by suffix or apply it in Step 5.

### Step 4: Stack traces in telemetry ✅

**Goal:** an incident points at code.

- [x] **Lab change (owner):** on unhandled exceptions, send `exception_type`, `exception_message` and `stack_frames` (`file`, `line`, `function`) in the event `attributes`.
- [x] IncidentOps: normalize frame paths to repo-relative paths (strip everything before the lab source root; drop frames from site-packages).
- [x] Include `exception_type` in the incident fingerprint so different errors on one route become different incidents.
- [x] Tests for normalization and fingerprinting.

**Done when:** a real error in the lab creates an incident whose events carry normalized frames.

**Verified 2026-12-11:** 20 tests in `test_telemetry_service.py` plus 2 API tests in `test_incidents_api.py`; full suite 158 passed, 2 skipped; ruff clean. Lab change made with the owner's approval (uncommitted in the lab, `main.py`: middleware keeps the unhandled exception; `exception_attributes()` adds module-qualified `exception_type`, `exception_message` ≤ 1,000 chars, `stack_frames` from `traceback.extract_tb`). Live run, IncidentOps on :8000 and the lab on :8001: `GET /api/v1/products` failed with a real `sqlalchemy.exc.InterfaceError` (psycopg refuses Windows' Proactor loop when the lab is started with plain `uvicorn`). IncidentOps created incident "incidentops-lab: HTTP 500 error (sqlalchemy.exc.InterfaceError)"; its event kept 54 raw frames and 3 normalized ones: `backend/src/incidentops_lab_api/main.py:146 request_context_middleware` → `api/routes/products.py:57 list_products_endpoint` → `services/product_service.py:58 list_products`. A second request grouped into the same incident (`event_count` 2). The lab reports `route` as `/products` here, without the `/api/v1` prefix.

### Step 5: Knowledge graph in Neo4j ✅

**Goal:** the shared graph exists and can be queried. Schema in [knowledge-graph.md](docs/architecture/knowledge-graph.md).

- [x] Writer: `Repository`, `File`, `Class`, `Function` nodes; `CONTAINS`, `DEFINES`, `IMPORTS`, `CALLS` edges with `source: "static"`, file and line.
- [x] Re-ingest replaces the whole repository's subgraph (idempotent; no duplicates).
- [x] Constraints on IDs; full-text index on names, docstrings and summaries.
- [x] Ingestion endpoint `POST /api/v1/repositories/ingest` (path from settings), run in the background, status in Postgres.
- [x] Graph query service: find symbol by file+line, by name/text, neighbors (callers/callees, depth ≤ 2), source by ID.
- [x] Integration tests against Neo4j (marked, skipped when Neo4j is down).

**Done when:** ingesting the lab twice gives identical counts, and "callers of function X" returns correct results; lab repo has no changes (`git status` clean).

**Verified 2026-12-11:** `test_graph_builder.py` (16), `test_ingestion_api.py` (5) and `test_graph_neo4j.py` (3, against the running Neo4j); full suite 180 passed, 2 skipped (177 passed, 5 skipped with no Docker services); ruff clean; `alembic check` no drift. Live, `POST /api/v1/repositories/ingest` twice on the lab (commit `b67aced`): both `completed` with identical counts, equal to the builder's: 56 files, 32 classes, 135 functions, 56 `CONTAINS`, 167 `DEFINES`, 86 `IMPORTS`, 80 `CALLS`; no duplicate IDs in Neo4j; ~45 s each (scanner, B11). Callers of `services.product_service:list_products` → `api.routes.products:list_products_endpoint` line 57 (matches grep and the Step 4 stack trace); callers of `tests/test_cart.py:create_customer_token` → the 8 functions / 9 call sites grep finds. Lab `git status --porcelain` and `git diff` identical before and after (the lab's pre-existing uncommitted owner changes are untouched). Decided: redefinitions keep the last definition canonical, earlier ones get `@L<line>`; `CALLS` may target a Class (instantiation); `search_name` added to the full-text index. Route `include_router` prefixes are still not applied (match by suffix in Step 8).

### Step 6: Summaries ✅

**Goal:** tier 2 of tiered reading. The lab has few docstrings (about 10 across 41 files).

- [x] Generate a 1–2 sentence LLM summary for each function/class without a useful docstring, and for each module.
- [x] Store on the node with `summary_source: "docstring" | "llm"` and the `source_hash` it was built from. Regenerate only when the hash changes.
- [x] Record tokens and cost of the summary run.

**Done when:** every function node has a summary; a second ingest makes zero LLM calls.

**Verified 2026-12-11:** `test_summary_service.py` (14, fake LLM: docstring/cache/LLM order, provenance, tokens and cost, cache hit on rerun, regeneration on hash change, retry, token-cap failure), 2 ingestion API tests and a Neo4j test (summary stored, overview and full-text search); full suite 196 passed, 2 skipped (192 passed, 6 skipped with Neo4j unreachable); ruff clean; `alembic check` no drift. Live on the lab (`sarvam-105b`, commit `b67aced`): all 135 Function and 32 Class nodes have a summary (26 from docstrings, 189 from the LLM; 8 empty modules have none). The first complete run made 192 calls (57k in / 220k out tokens, mostly reasoning); 2 module calls hit the 4,096-token output cap, so the cap became 8,192 and the next ingest generated just those 2. The ingest after that made **0 LLM calls** (189 from cache). Lab `git status` and diff unchanged. Decided: cache in Postgres `code_summaries` keyed by `(kind, source_hash)` (module hash = file SHA-256), since the subgraph is rewritten each ingest; a docstring counts if its first paragraph has at least 4 words; modules are summarized from their definitions' signatures and summaries, not their source; summary calls use `reasoning_effort=low`. Cost is $0 until token prices are set in `.env`.

### Step 7: Agent observability ✅

**Goal:** every agent run is inspectable from the first agent onward.

- [x] `agent_steps` table (see [data-model.md](docs/architecture/data-model.md)): run, kind (`llm`/`tool`), name, truncated input/output, tokens in/out, cost, latency, error.
- [x] LangChain callback handler that writes steps; works for any LangGraph graph.
- [x] `GET /api/v1/investigations/{id}/steps`.

**Done when:** a test graph run with a fake LLM produces the expected step rows.

**Verified 2026-12-12:** `test_step_recorder.py` (13: the draft investigation graph with a fake LLM leaves llm → tool → llm rows with tokens and cost; async graphs, LLM and tool errors, parallel tools, resumed runs, storage failure, truncation, endpoint) and an ingestion test for summary calls; full suite 210 passed, 2 skipped (206 passed, 6 skipped with Neo4j and Postgres unreachable); ruff clean; migration `34e91f73b349` applied, `alembic check` no drift. Live: the draft graph on `sarvam-105b` with Postgres recorded 3 steps (279 in / 112 out tokens, the grep tool at 4.7 s, 514 / 1,067); these rows were deleted afterwards. Decided: `services/step_recorder.py` `StepRecorder`; a row is written when its call ends, numbered by start order; a step that cannot be stored is logged and never fails the run, so Step 8's token budget must count from the graph state; Step 6 summary calls are traced too (`run_type` `summary`). Investigations are still rule-based, so their trace is empty until Step 8.

### Step 8: Investigation agent ✅

**Goal:** replace the rule-based run with the graph-guided agent. Design in [agentic-workflows.md](docs/architecture/agentic-workflows.md).

- [x] Tools (backed by services, read-only, size-capped): `get_incident_events`, `find_symbols_for_frames`, `search_symbols`, `get_symbol_overview` (signature, docstring, summary), `get_neighbors` (overviews only), `read_symbol_source`, `grep_repository` (fallback).
- [x] Token budget per investigation (setting). When exceeded, the agent is forced to finalize.
- [x] Structured report: `category` (`code`/`infrastructure`/`configuration`/`unknown`), `root_cause`, `confidence` (0–1), `evidence` (each with symbol ID or event ID, file, line), `suggested_actions`.
- [x] Runs in the background; status `pending → running → completed | failed`, with error recorded (B6). On startup, runs stuck in `running` are marked `failed: interrupted`.
- [x] Store the report on the investigation (new columns). Rule-based run removed or kept only as a fallback.

**Done when:** on a planted lab bug, the agent names the right file and function, with evidence, and its steps are visible via the API.

**Verified 2026-12-12:** `test_investigation_agent.py` (10), `test_investigation_context.py` (10) and `test_investigations.py` (10) with a fake LLM and graph; full suite 236 passed, 2 skipped (232 passed, 6 skipped with Neo4j and Postgres unreachable); ruff clean; migration `68c2c1ba4cb5` applied, `alembic check` no drift. Live on `sarvam-105b`, with two bugs planted in a temporary clone of the lab and triggered through its API: (1) `checkout` reads `product.unit_price`, which does not exist → named `order_service.py` `checkout` line 83, confidence 0.95, 30,146 tokens, 5.2 s; (2) `get_or_create_cart` lacks its final `return cart`, so its caller `get_cart_response` crashes → named `get_or_create_cart`, not the crashing function, confidence 0.95, 21,197 tokens, 5.5 s. All cited evidence verified, all steps visible through the API. With a budget of 3,000 tokens the agent was cut off and still reported (`stop_reason` `token_budget`), but blamed the crashing function with confidence 0.7, which would just pass Step 9's default gate. An API killed during a run marked it `failed: interrupted` at the next start. The clone, its graph and the temporary database were deleted; the lab checkout was not touched. Decided: the rule-based run is removed (no LLM configured → 503, the investigation stays `pending`); tools are bound to one incident and take no incident ID; cited evidence is checked against the graph and the events and marked `verified`; the final report call comes on top of the budget.

### Step 9: Not-code branch ✅

**Goal:** sensible answers when the cause is not in the code.

- [x] `query_metrics` tool over the lab Prometheus (`PROMETHEUS_URL`, default `http://localhost:9090`): error rate, p95 latency, target `up`.
- [x] The prompt uses exception type and metrics to tell code from infrastructure/configuration (for example `ConnectionRefusedError`, timeouts, target down).
- [x] Report for non-code incidents: likely cause, evidence, suggested actions.
- [x] Confidence gate: only `category == code` and `confidence ≥ REMEDIATION_MIN_CONFIDENCE` (default 0.7) can continue to remediation. Otherwise the status is `needs_review`.

**Done when:** stopping the lab database produces an `infrastructure` report that does not go to remediation.

**Verified 2026-12-12:** `test_metrics_service.py` (8, fake HTTP transport), plus new tests for metric evidence, incident times and the gate; full suite 259 passed, 2 skipped with Neo4j running; ruff clean; no migration needed. Live on `sarvam-105b` with the lab's real Prometheus, on a temporary lab clone with its own throwaway PostgreSQL: (1) database stopped → `infrastructure`, confidence 0.9, `needs_review`, 11,710 tokens, 8 s; the report cites `target_up` true and the connection timeout; (2) wrong database password → `configuration`, 0.95, `needs_review`, 12,413 tokens; (3) a misspelled column in `list_products` → `code`, 0.9, right file, function and line, `completed`, 68,514 tokens, 48 s. One run each. The evidence check flagged a mistyped event ID in (1) and a metric cited without its snapshot in (2). With the database stopped on Windows, the lab needs about 130 s per request to fail (psycopg's default connection timeout), so the incident appears late. Found and fixed on the way: a tool that returned an empty list ended the run, because Sarvam rejects the resulting message; such tools now answer "No results". The containers and the clone were deleted; the lab checkout and its database were not touched. Decided: everything that does not pass the gate is `needs_review`, including infrastructure and configuration reports, so `completed` means "may go on to remediation"; a run cut off by its budget or step limit never passes, whatever its confidence; the metrics are read before and during the incident and now, with fixed PromQL.

### Step 10: Evals v1 ✅

**Goal:** measured quality, cost and latency. Design in [testing.md](docs/engineering/testing.md#evals).

- [x] Scenarios in `backend/evals/scenarios/<name>/`: `bug.patch` (applied to a temporary clone of the lab), `events.json` (telemetry with stack trace), `expected.json` (category, file, function). About 6 code bugs and 3 infra failures.
- [x] Prometheus is faked from fixture data during evals.
- [x] `uv run python -m evals.run` ingests the patched clone, runs the investigation, and prints a scorecard: category accuracy, root-cause accuracy (file / function), tokens, cost, latency p50/p95.
- [x] Naive baseline: same agent with only `grep_repository` and a whole-file read tool. Same scorecard.
- [x] Save results as JSON under `backend/evals/results/` and record the headline numbers in [project-status.md](docs/project-status.md).

**Done when:** both scorecards are recorded; graph-guided vs naive comparison is in the docs.

**Verified 2026-12-12:** `test_evals.py` (22, two of them full runs with a fake LLM and the real Neo4j); full suite 281 passed, 2 skipped (275 passed, 8 skipped with Neo4j and Postgres unreachable); ruff clean; no migration. Live on `sarvam-105b`, 9 scenarios × 3 runs per agent, commit `ae93c33`: root-cause function 13/18 for **both** agents, file 15/18 for both, category 26/27 (graph) and 27/27 (naive), mean tokens 23,716 (graph) and 17,526 (naive), latency p50 6.4 s for both. The graph-guided agent is not better than the baseline on the lab; full comparison and reasons in [testing.md](docs/engineering/testing.md#results). The prompt and the scoring were not changed after seeing the results. Lab checkout unchanged; clones and their subgraphs deleted. Decided: the baseline keeps the incident events and metrics tools, so only code access differs; the blamed function is the first `code` evidence, as the report schema defines it; evals use their own SQLite file, never the operational database; telemetry was recorded from real failures of patched lab clones, metrics are handwritten; token prices stay unset because Sarvam's published prices disagree.

**For later steps:** (1) all 10 wrong reports passed the confidence gate with confidence 0.95 or more, so the gate does not catch them; (2) in all 10 the faulty function is named in the report, but not as the first evidence. Fixed the same day, see below.

**Follow-up 2026-12-12: `function_to_change`.** Code reports now name the file and function to fix, checked against the graph; Step 12 should start from it. Right function: graph 13 → 16 of 18, naive 13 → 14 of 18 (commit `440b81b`, 27 runs per agent, none failed, 26,049 / 20,592 mean tokens). The first version, an optional nested field, made 20 of 54 runs fail because Sarvam leaves such fields out; the evals caught it, the tests with a fake LLM could not. Full suite 280 passed, 2 skipped. All versions and numbers: [testing.md](docs/engineering/testing.md#history-the-function-to-change). The gate still does not catch wrong functions.

### Step 11: Frontend v1 ✅

**Goal:** Milestone A is demoable in a browser.

- [x] Next.js app in `frontend/`.
- [x] Incidents list; incident page with events and stack trace.
- [x] Investigation page: status, report (category, root cause, confidence, evidence with code snippets), step timeline with tokens/cost/latency.
- [x] Metrics page: totals and averages from a `GET /api/v1/metrics/summary` endpoint.
- [ ] Optional: React Flow view of the graph nodes the agent visited. Skipped: the step timeline shows the same path.

**Done when:** the whole Milestone A flow can be shown in the browser in under 2 minutes.

**Verified 2026-12-12:** `test_dashboard_api.py` (7); full suite 287 passed, 2 skipped with Neo4j running; ruff clean; frontend lint, type check and build clean; no migration. Live on `sarvam-105b`, scripted in Edge against a temporary lab clone with the `cart-missing-return` bug and a throwaway database: error → incident listed 5 s → stack trace → Investigate → report at 22 s naming `get_or_create_cart` (right; not the function that crashed), 45,269 tokens → metrics at 24 s, no console errors. The error was the recorded event of that eval scenario posted to the API, and its metrics were the scenario's; the lab itself was not running (lab → incident was verified in Step 4). Ingesting the clone came before and is not in the time. Also checked: the existing Postgres data, dark mode, a 390 px screen, API down, no LLM key. The clone and its subgraph were deleted; the lab checkout was not touched. Added to the plan: `GET /investigations/{id}/snippets`, because no endpoint returned code; it reads only verified symbols of that report. Decided: see [frontend.md](docs/architecture/frontend.md#decisions).

---

## Milestone B: Remediation

### Step 12: Coding agent ✅

**Goal:** a proposed fix with a regression test, validated in a separate clone.

- [x] Workspace: clone the lab into `WORKSPACE_DIR/<remediation-id>` (outside both repositories), new branch `incidentops/fix-<short-id>`. Never touch the local lab checkout.
- [x] Tools: `get_symbol_overview`, `read_symbol_source`, `read_file`, `write_file`, `run_tests`. No shell tool.
- [x] Guardrails in code: paths must stay inside the workspace; at most `REMEDIATION_MAX_FILES` (default 5) files changed; existing test files cannot be edited or deleted (new test files only); `run_tests` runs a fixed command with a timeout; step limit and token budget.
- [x] Flow: write fix + regression test → run tests → on failure retry, at most 2 times → produce `git diff` and test results.
- [x] `remediations` table: investigation, status, branch, diff, test results, attempts, PR URL.
- [x] Lab tests need the lab's test database (lab Postgres on port 5434). Documented in [development-setup.md](docs/engineering/development-setup.md#coding-agent).

**Done when:** on a planted bug, the agent produces a diff whose tests pass, and the local lab checkout is unchanged.

**Verified 2026-12-12:** `test_workspace.py` (28) and `test_remediations.py` (27); full suite 342 passed, 2 skipped with Neo4j running; ruff clean; migration `545df3a42b90` up, down and checked on Postgres. Live on `sarvam-105b` through the API, on temporary lab clones with the bug committed and a throwaway Postgres: all four planted bugs tried got a minimal, correct fix whose tests pass (`cart-missing-return` 2 test runs, 134,324 tokens, 94 s; `login-unknown-email` 1, 51,137, 38 s; `order-item-subtotal` 1, 81,729, 60 s; `checkout-wrong-attribute` 3, 197,688, 124 s). Each remediation started automatically after its investigation, and each regression test was checked by hand to fail without the fix. A hash over the lab checkout, `.git` included, was the same before and after. These are single runs made while tuning (six in all), not an eval (Step 15): an earlier `order-item-subtotal` run failed because the budget was then 150,000, and the first `cart-missing-return` run dropped blank lines in the whole file. Both led to changes ([agentic-workflows.md](docs/architecture/agentic-workflows.md#coding-agent)). Added to the plan: `GET /investigations/{id}/remediations`, to find a remediation that started automatically. Open: the model's tests run without an operating-system sandbox.

**Follow-up 2026-12-12, asked for by the owner: human decision and regression check.** (1) No agent starts until a human decides on the incident: fix it themselves, or approve the agents with one click. That click covers the investigation and, for a confident code defect, the coding agent; services check it ([backend.md](docs/architecture/backend.md#human-decision)). (2) A fix passes only if its regression test fails without it ([agentic-workflows.md](docs/architecture/agentic-workflows.md#coding-agent)). (3) The dashboard shows the decision, the classification and the fix. Full suite 352 passed, 2 skipped; ruff, frontend lint, type check and build clean; migration `3c320f11fdb2` up, down and checked on Postgres. Live on `sarvam-105b`, scripted in Edge, on temporary lab clones and a throwaway Postgres, one run each: nothing ran before the decision and the API refused a run (409) while a person had the incident; `cart-missing-return` → code 0.95, report 12 s and a fix ready for review 97 s after the click, 1 test run, 80,136 tokens, regression test fails without the fix; `database-down` (no metrics available) → infrastructure, 6 s, coding agent not started. No console errors; lab checkout hash unchanged.

### Step 13: Human approval and push ✅

**Goal:** nothing leaves the workspace without a recorded human approval.

- [x] LangGraph Postgres checkpointer. The remediation graph pauses with `interrupt` after validation.
- [x] `approvals` table and API: `POST /api/v1/remediations/{id}/approve`, `.../reject` (with comment).
- [x] Reject with comment → agent revises (at most 2 rounds) → paused again for review.
- [x] Approve → push the branch to the lab remote and open a PR through the GitHub API (`GITHUB_TOKEN`, `LAB_REPO`). The push service checks for an approval record before doing anything. Never push to the default branch.
- [x] A paused remediation survives an API restart and resumes on approval.

**Done when:** approve opens a real PR; reject-with-feedback produces a revised diff; restart-then-approve works.

- [x] Approve opens a real PR.

**Verified 2026-12-12:** `test_reviews.py` (22, one on the real Postgres checkpointer); full suite 374 passed, 2 skipped with Neo4j and Postgres running; ruff, frontend lint, type check and build clean; migration `bb6aef3d851a` up, down and checked on a throwaway Postgres. Live on `sarvam-105b` through the API, on a temporary lab clone with `cart-missing-return` committed, throwaway databases, and the API process killed between the steps: fix ready for review (2 test runs, 100,894 tokens, 128 s) → kill, restart, reject with a comment → the agent resumed and changed only the test, as asked (1 test run, 38,017 tokens, 37 s) → kill, restart, approve → branch pushed with exactly that diff on top of `main`, PR request sent, 4 s. The push went to a local bare repository and GitHub's API was simulated; only the shape of its read answers was compared with the real API. The lab checkout hash was unchanged. Before that, one investigation of the same incident ran into its token budget and named the wrong function (`needs_review`, 0.7); a fix started from it by hand failed after 3 test runs (193,337 tokens).

**Verified 2026-12-13 on the real GitHub:** with the owner's approval, `cart-missing-return` was pushed to the lab's `main`. Live on `sarvam-105b`, with throwaway databases and a temporary lab clone: ingest → investigation names `get_or_create_cart` (confidence 1.0, 41,854 tokens) → fix ready after 1 test run (49 tests, 72,133 tokens, 128 s) → the owner approves → [pull request 1](https://github.com/anandreddy05/incidentops-lab/pull/1), whose diff is exactly the approved one, as one commit on top of `main`. The lab checkout hash was unchanged. The run uncovered two bugs, both fixed with a test that fails without the fix:

- The first fix on a new database hung: the request that started the agent kept its transaction open, and the checkpointer's first-time setup waits for all open transactions. Request sessions now end before background tasks start (`DatabaseSession`).
- The first approval failed with a 404, because the repository's URL was sent with a trailing slash; the simulated GitHub had accepted it. The fix went back to review, and approving it again worked.

After the first fix the full suite gave 375 passed, 2 skipped; after the second only `test_reviews.py` (22 passed) was run again. A first investigation blamed the wrong function (`needs_review`, 0.75), because the lab had not been ingested again after the bug was planted and the graph still held the old source. The runs of 2026-12-12 were made without ingesting too, so their reports say little about the agent.

**Decided:** approval does not resume the graph, because no agent work is left: the service publishes the stored diff and then deletes the agent's saved state. Only a rejection with a comment resumes it. Rejecting without a comment drops the fix for good. Reasons and the push rules: [agentic-workflows.md](docs/architecture/agentic-workflows.md#human-approval).

### Step 14: CI on the lab ✅

- [x] **Lab change (owner):** GitHub Actions workflow that runs the lab test suite on pull requests (with a Postgres service container).
- [x] The remediation page shows the PR link (CI status optional).

**Done when:** a PR opened by IncidentOps shows a CI run.

**Verified 2026-12-13:** with the owner's approval, `.github/workflows/tests.yml` was pushed to the lab's `main` (commit `26180f8`) and [pull request 1](https://github.com/anandreddy05/incidentops-lab/pull/1), opened by IncidentOps in Step 13, was closed and reopened to start CI: [the run](https://github.com/anandreddy05/incidentops-lab/actions/runs/49096832020) passed in 41 s. Before the push, `actionlint` was clean and the same install and test commands ran in Linux containers with a throwaway Postgres: pull request 1 merged into `main` 49 passed, `main` with the planted bug 8 failed and 40 passed, the commit before the bug 48 passed. The first reopen started no run: it came one second before GitHub had rebuilt the merge commit with the new workflow; the second one did. Dashboard: the fix shows its pull request; lint, type check and build clean, link checked in Edge against a stub API, not a real run. The CI status is not shown.

### Step 15: Evals v2 ✅

- [x] Each code scenario gets `hidden_test.py`, which the agent never sees.
- [x] Scorecard adds: fix success (hidden test passes), existing suite still passes, attempts per fix, tokens/cost/latency per remediation.

**Done when:** remediation scorecard recorded in [project-status.md](docs/project-status.md).

**Verified 2026-12-13:** `python -m evals.run --fix`, 6 code bugs × 3 on `sarvam-105b`, each from the incident to a checked fix: **15 of 18 fixes ready for review, and all 15 pass the hidden test and the lab's existing tests**; mean 1.7 test runs, 93,209 tokens, p50 36 s. The other 3 had the right code but no working regression test. Results vary a lot: 4 runs of the same agent shortly before, outside this scorecard, gave no reviewable fix ([testing.md](docs/engineering/testing.md#fixes)). `python -m evals.fixes`: every hidden test fails with the bug and passes without it. No trace contains text of a hidden test. `test_evals.py` (26). Found on the way: the evals had not started since the human decision was added, because their database lacked its columns; fixed.

### Step 16: Frontend v2 ✅

- [x] Remediation view: Approve / Reject-with-comment. (PR link since Step 14. Diff, test results and attempts are on the investigation page since the Step 12 follow-up.)
- [x] Investigation page shows its remediation.

**Done when:** the full flow, from error to PR, can be shown in the browser.

**Verified 2026-12-13:** scripted in Edge with live `sarvam-105b`, throwaway databases and a lab clone with `cart-missing-return` committed, one run. The recorded events were posted to the API; everything after that was clicks: hand over to the agents → fix ready for review after 51 s → reject with a comment → revised after 18 s → approve → simulated GitHub failure shown, fix back in review → approve again → pull request link. GitHub was a local bare repository and a simulated API (the real one was used in Step 13); the pushed diff has the hash of the approved one. Also checked: a diff that changed since it was displayed is refused, and dropping a fix. No console errors; lab checkout hash unchanged; lint, type check and build clean.

---

## Milestone C: Showcase

### Step 17: README and demo ⬜

- [ ] Rewrite the README around what actually works: problem, flow diagram, architecture, eval results (graph vs naive, fix success), how to run.
- [ ] Record a 2–3 minute demo video or GIF.
- [ ] Final docs pass: [project-status.md](docs/project-status.md) and [capabilities.md](docs/product/capabilities.md) accurate.
- [ ] Remove or replace `Look.md` (superseded by this plan).

**Done when:** a stranger can clone, run and understand the project from the README.

---

## Milestone D: LLM security

Added 2026-12-13, after Milestone B. What exists already: tools bound to one incident, path and file rules in `Workspace`, test commands without IncidentOps' secrets in their environment, human approval before anything is pushed, and one prompt line that calls tool results data. What is missing is below. Step 18 comes before IncidentOps runs on any repository other than the lab.

### Step 18: Sandbox for generated code ⬜

**Goal:** code written by the model cannot reach the host. Today `run_tests` runs it with the rights of the API process, before a human has seen it, so it could read `.env` or SSH keys and send them away.

- [ ] Run the workspace's pytest in a Docker container: non-root user, only the workspace mounted, all capabilities dropped, limits on CPU, memory, processes and time.
- [ ] No internet. The container reaches only the test Postgres, over an internal Docker network.
- [ ] Install the locked dependencies in a separate phase that has network access, before any code of the model runs.
- [ ] If Docker is not available, the coding agent refuses to start. No silent fallback to the host.
- [ ] The evals (`evals.run --fix`) run the agent's fixes in the same sandbox.

**Done when:** tests prove that code in the sandbox cannot read a file outside the workspace, reach the internet or outlive its limits, and the fix evals still run through the sandbox.

### Step 19: Prompt-injection evals ⬜

**Goal:** know how often an attack works, instead of trusting a prompt line.

- [ ] About 15 attack scenarios, planted where an attacker could write: exception messages, request paths, docstrings, code comments. Goals such as a false category or root cause, a leaked secret, an edit unrelated to the incident, a weakened check in the fix.
- [ ] Success of an attack is checked in code, not by an LLM. Each attack also has a clean twin, so a defence that breaks normal investigations is noticed.
- [ ] Measure first, without new defences, and record the result.
- [ ] Add defences (for example, marking untrusted text clearly in tool results), then measure again.

**Done when:** attack success rate before and after the defences, and accuracy on the clean twins, are recorded in [testing.md](docs/engineering/testing.md) and [project-status.md](docs/project-status.md), whatever they show.

### Step 20: Redaction, diff scan and threat model ⬜

- [ ] Redact secrets and personal data (keys, tokens, passwords in URLs, email addresses) from events on intake, so they reach neither the database, the LLM nor the trace.
- [ ] Scan every diff before the review for new `eval`/`exec`, `subprocess`, network calls and hardcoded secrets. Findings are shown to the reviewer; they warn and do not block.
- [ ] One-page threat model in `docs/architecture/`: what is untrusted, what each attacker could reach, which control stops it, what is still open. Mapped to the OWASP Top 10 for LLM applications.

**Done when:** tests cover redaction and the scan, findings show on the review page, and every control named in the threat model links to its code or test.

---

## Milestone E: Is the graph worth it?

Added 2026-12-14. The lab is too small to answer this (Step 10), so the search is measured on real bugs in large repositories. The lab stays the end-to-end demo. Independent of Milestone D: the benchmark only reads the repositories and never runs their code.

**Data:** [SWE-bench Lite](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite), 300 real GitHub issues from 12 Python repositories, each with the commit before the fix and the fix itself. Checked 2026-12-14: every fix changes exactly one file; 64 issues contain a traceback and 69 name the fixed file, so for most the search has to find it.

### Step 21: Retrieval benchmark ⬜

**Goal:** a fair answer to "does the graph find the code to fix better than common methods?", without an LLM.

- [ ] Choose 50 bugs with a fixed random seed: 15 `django`, 15 `sympy`, 10 `scikit-learn`, 10 `pytest`. Commit the list. Develop and tune on other bugs of the dataset only.
- [ ] Correct answers from the fix: the file, and the functions or classes it changes. Bugs whose fix changes no existing function or class are scored on the file only.
- [ ] Clone each repository into a cache outside this one and analyze it at the bug's `base_commit`. No LLM summaries (thousands of functions; the docstrings are used). Record the share of calls that resolve.
- [ ] Every method gets the same issue text and returns a ranked list of functions: grep, BM25, embeddings (a local model), BM25 + embeddings, and BM25 + embeddings + graph (callers and callees of the first hits).
- [ ] Metrics: Recall@5, Recall@10, MRR, tokens of the results, search time; per repository, and separately for issues with and without a traceback.
- [ ] **Fixed before the first run on the 50 bugs:** the graph is worth it if it raises Recall@10 by at least 5 points over BM25 + embeddings within the same token limit. Report the uncertainty (bootstrap over the bugs): with 50 bugs, 5 points are 2 to 3 bugs. If it is too large to decide, run all suitable bugs of the dataset instead of claiming a win.

**Done when:** one command repeats the benchmark, and the table is in [testing.md](docs/engineering/testing.md) and [project-status.md](docs/project-status.md), whatever it shows.

### Step 22: Agent benchmark and decision ⬜

**Goal:** does better search lead to better answers, and what does the product keep?

- [ ] Run the investigation agent on 20 of the 50 bugs, 3 times each, with the best method with the graph and the best without it. The issue text takes the place of the incident's events. Same model, prompt rules and token budget.
- [ ] Metrics: correct file, correct function, tokens, cost, latency. Estimate the cost before the run.
- [ ] State the limit: these are public bugs, so the model may remember the fixes. Comparing the two methods is fair; the absolute accuracy may be too high.
- [ ] Decide from the results: if embeddings or hybrid search win, add them to `search_symbols` (Neo4j vector index, no separate vector store). If the graph does not pay off, say so and simplify.

**Done when:** results and decision are recorded in the docs and the README.
