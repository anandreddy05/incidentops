# Project Status

**As of 2026-12-11.** Only checks actually executed are reported. Capability-level status: [product/capabilities.md](product/capabilities.md). **Plan: [plan.md](../plan.md)** (MVP, step by step). Deferred work: [roadmap](engineering/implementation-roadmap.md).

## Current plan step

**Step 0: Baseline** (not started). Scope decided 2026-12-11: build the core incident flow as an MVP; onboarding features, revisions, auth and deployment are deferred.

## Summary

IncidentOps is an early-stage backend. Measured against the README vision it is roughly 10–15% done; against the MVP in [plan.md](../plan.md) nothing beyond the baseline has started. Incident and telemetry intake work end to end with `incidentops-lab`. A well-tested Tree-sitter parser exists but is not integrated. Neo4j is connected but empty. No API calls an LLM. There is no frontend.

## Working (verified)

| Functionality | Evidence |
|---|---|
| Incident CRUD (no delete), event ingestion with 5xx grouping | 7 API tests passed on 2026-12-10 (SQLite + live Neo4j). Live DB held 5 incidents and 8 events posted by the lab |
| Rule-based investigation create, list and run | 4 API tests passed on 2026-12-10. 2 completed investigations in the live DB |
| PostgreSQL schema and migrations | `alembic current` at head `8673899e0321`, and `alembic check` found no drift (2026-12-10) |
| Neo4j connectivity | Driver connected. A Cypher count query returned 0 nodes (2026-12-10) |
| Python parsing, structure detection, module/import/symbol unit behaviour | 86 service-free tests passed on 2026-12-11 |

## Partially complete

- **Repository analysis:** runs end to end, but cross-file resolution is broken (see bugs). In memory only.
- **Source-code evidence:** grep only. On real lab incidents it produced no matches.
- **Telemetry:** HTTP 5xx events only. No traces, metrics, logs or exception data.

## Present but not integrated

`agents/investigation_agent.py` (LangGraph), `agents/state.py`, `tools/source_code_tools.py`, `tools/telemetry_tools.py`, `core/llm.py` (Sarvam/OpenAI), `code_intelligence/analyzer.py`, and the Neo4j driver beyond `/health`.

## Missing

**In the MVP plan:** stack traces in telemetry, docstring/signature extraction, graph schema and persistence, summaries, agent tracing, LLM investigation with classification and confidence gate, Prometheus metrics, evals, coding agent, human approval with checkpointing, branch + PR, CI on the lab, frontend.

**Deferred:** repository and revision model, public code-intelligence APIs, onboarding UI and Q&A, change impact, authentication, deployment, non-Python parsing. Full details: [capabilities.md](product/capabilities.md).

## Known bugs and technical debt

| # | Issue | Location | Plan |
|---|---|---|---|
| B1 | 🐞 Absolute vs relative path mismatch breaks relative imports and all cross-file call resolution. On the lab repo: 36 of 1,086 calls resolved, all same-file | `code_intelligence/analyzer.py` | Step 2 |
| B2 | 🐞 `test_health.py` fails: lifespan not run, and it expects an outdated response body | `tests/test_health.py` | Step 0 |
| B3 | 🐞 Three resolver tests have no assertions | `tests/test_symbols.py` ≈ lines 742–775 | Step 0 |
| B4 | App startup and API tests require a live Neo4j. Tests hang when Docker is down | `main.py` lifespan | Step 0 |
| B5 | Blocking sync DB call inside async `/health` | `main.py` | Step 0 |
| B6 | Investigations run synchronously in the request. `running` is never committed and `failed` is never set | `services/investigation_service.py` | Step 8 |
| B7 | Race on fingerprint deduplication (no unique constraint). Raw `path` fallback can explode the incident count | `api.py` `ingest_event` | Deferred |
| B8 | No enums or check constraints for status and severity. `findings` is untyped JSON | `models.py` | Deferred |
| B9 | `.env.example` is missing `DATABASE_URL`, `NEO4J_AUTH`, `NEO4J_PASSWORD`, `NEO4J_URI`, `NEO4J_USERNAME` | `.env.example` | Step 0 |
| B10 | Duplicate module-naming logic. An empty source-root list yields an empty module index | `structure_detector.py`, `modules.py` | Step 2 |
| B11 | Scanner walks ignored directories before filtering (16 s on the lab repo). Uses the deprecated `gitwildmatch` pathspec | `code_intelligence/repository.py` | Deferred |
| B12 | Two independent source-search implementations with different ignore lists | `services/evidence_service.py` vs `code_intelligence/` | Deferred (grep kept as fallback tool) |
| B13 | No authentication on any endpoint | `api.py` | Deferred |
| B14 | README structure lists `api/` and `models/` packages, but these are single modules. `Look.md` lists non-existent files | docs | Step 17 |

## Test and lint status

| Check | Date | Result |
|---|---|---|
| `uv run pytest` (full, Docker up) | 2026-12-10 | 98 collected: **97 passed, 1 failed** (`test_health`) |
| `uv run pytest` (full, Docker down) | 2026-12-11 | Did not complete. Hung on API tests waiting for Neo4j and was stopped |
| Service-free test files (8 files) | 2026-12-11 | **86 passed** |
| `uv run ruff check src tests` | 2026-12-11 | **16 errors** (unused imports and variables, import order, UP017/UP043). 12 are auto-fixable |
| `uv run ruff format --check src tests` | 2026-12-11 | 12 files would be reformatted |
| `alembic check` | 2026-12-10 | No drift |
| Live LLM call | — | **Not executed** |
| `uvicorn` server start | — | **Not executed.** App import succeeds |

## Git working tree

Branch `main`, 6 commits (last: `643c2bb feat: add repository scanner for code intelligence`). A large share of the code is **not committed**:

- **Modified:** `.env.example`, `backend/pyproject.toml`, `backend/uv.lock`, `docker-compose.yml` (Neo4j service), `core/config.py`, `main.py` (lifespan and health), `code_intelligence/repository.py`, `services/evidence_service.py`.
- **Untracked:** `README.md`, `Look.md`, `.vscode/`, `agents/`, `tools/`, `core/llm.py`, `core/neo4j.py`, most of `code_intelligence/` (`analyzer`, `bindings`, `imports`, `modules`, `parser`, `structure`, `structure_detector`, `symbols`) and their tests.
- **Untracked (this documentation):** `CLAUDE.md`, `docs/`, `plan.md`.
- The committed `pyproject.toml` depended on `tree-sitter-language-pack`. The working copy uses `tree-sitter-python` and adds `neo4j`.

Risk: uncommitted work can be lost. Commit it in logical units ([plan.md](../plan.md) Step 0).

