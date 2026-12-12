# Development Setup

Commands were checked against the repository on 2026-12-10/11. Where a command was not executed, this page says so.

## Prerequisites

| Tool | Version observed |
|---|---|
| Python | 3.13 (`backend/.python-version`; `requires-python >=3.13`) |
| uv | 0.11.1 |
| Node.js and npm (dashboard) | 26.12.1, 11.17.0 |
| Docker Desktop with Compose | required for PostgreSQL and Neo4j |

Development so far has been on Windows; paths in `.env.example` use Windows form (`D:/...`).

## Environment

Copy `.env.example` to `.env` at the **repository root** (both Compose and `core/config.py` read it from there). Never commit `.env`.

| Variable | Used by | Notes |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Compose `postgres` service | |
| `DATABASE_URL` | backend, Alembic | Format: `postgresql+psycopg://<user>:<password>@localhost:5435/<db>` (Compose maps 5435 → 5432). Default in code points to port 5435 with a placeholder password |
| `NEO4J_AUTH` | Compose `neo4j` service | Format `neo4j/<password>` |
| `NEO4J_PASSWORD` | backend; Compose healthcheck | Must match `NEO4J_AUTH`. If unset, the app starts without the graph and `/health` reports `degraded` |
| `NEO4J_URI`, `NEO4J_USERNAME` | backend | Optional; defaults `bolt://localhost:7687`, `neo4j` |
| `EVIDENCE_REPO_PATH` | `evidence_service` | Absolute path to the target repository, for example a local `incidentops-lab` checkout |
| `LLM_PROVIDER`, `LLM_MODEL`, `SARVAM_API_KEY`, `OPENAI_API_KEY` | `core/llm.py` | Used by ingestion for code summaries (without a key, only docstrings are used) and by the investigation agent (without a key, starting one returns 503) |
| `SUMMARIES_ENABLED`, `SUMMARY_CONCURRENCY`, `SUMMARY_MAX_SOURCE_CHARS` | `ingestion_service`, `summary_service` | Optional; defaults `true`, 4, 4000 |
| `INVESTIGATION_TOKEN_BUDGET`, `INVESTIGATION_MAX_OUTPUT_TOKENS`, `INVESTIGATION_REASONING_EFFORT` | investigation agent | Optional; defaults 60000, 8192, `low` |
| `PROMETHEUS_URL`, `PROMETHEUS_JOB`, `REMEDIATION_MIN_CONFIDENCE` | investigation agent, confidence gate | Optional; defaults `http://localhost:9090`, `incidentops-lab-api`, 0.7. Prometheus scrapes the lab API on port 8001 |
| *Planned:* Workspace and GitHub settings | MVP steps 1–13 | Listed in [backend.md](../architecture/backend.md#new-settings); add each to `.env.example` in the step that introduces it |

## Commands

From the repository root:

```bash
docker compose up -d postgres neo4j      # services: postgres, neo4j
```

From `backend/`:

```bash
uv sync --dev                            # install dependencies incl. dev group
uv run alembic upgrade head              # apply migrations
uv run uvicorn incidentops_api.main:app --reload
```

From `frontend/`, with the backend running:

```bash
npm install
npm run dev                              # dashboard on http://localhost:3100
```

| Command | Verification |
|---|---|
| `docker compose config --services` | Run; lists `neo4j`, `postgres` |
| `uv run alembic current` / `history` / `check` | Run with DB up (2026-12-10): at head `8673899e0321`, no drift |
| `uvicorn …` | Run 2026-12-11: starts with Neo4j up (`/health` → `healthy`) and with Neo4j unreachable (`/health` → `degraded`, 200, ~3 s) |
| `uv sync --dev` | Not executed (environment already synced) |

Once running: API `http://127.0.0.1:8000`, Swagger `/docs`, health `/health`.

Dashboard commands and design: [frontend.md](../architecture/frontend.md). `INCIDENTOPS_API_URL` (environment of the dashboard, not the root `.env`) changes the backend it talks to.

## Docker services

| Service | Image | Host ports | Volumes |
|---|---|---|---|
| `postgres` | `postgres:16-alpine` | 5435 → 5432 | `incidentops_postgres_data` |
| `neo4j` | `neo4j:5.26.35-community` | 7474, 7687 | `incidentops_neo4j_data`, `incidentops_neo4j_logs` |

Both have healthchecks. Do not delete volumes or reset databases without explicit approval.

## Target repository (`incidentops-lab`)

A separate repository (observed at `D:/incidentops-lab`) and the initial analysis target. It runs its own Compose stack (its own PostgreSQL, Prometheus, Jaeger, Grafana). Its backend posts HTTP 5xx events to `{incidentops_url}/api/v1/events`, with `incidentops_url` defaulting to `http://127.0.0.1:8000`. So IncidentOps must be running on port 8000 to receive them; on failure the lab only logs a warning.

Lab services used by the MVP: its Postgres on host port **5434** (needed by the lab's own tests, which the coding agent runs), Prometheus on **9090** (the `query_metrics` tool), Jaeger 16686 and Grafana 3000 (not used yet). GitHub remote: `incidentops-lab` on GitHub (used for PRs in plan Step 13).

For unhandled exceptions the lab also sends `exception_type`, `exception_message` and `stack_frames` (`file`, `line`, `function`, absolute paths) — added in Step 4 with the owner's approval. Set `EVIDENCE_REPO_PATH` to the lab checkout so IncidentOps can map frames to repository-relative paths. Start the lab so that psycopg gets a selector event loop on Windows; with plain `uvicorn` every database request fails with `Psycopg cannot use the 'ProactorEventLoop'`. Planned lab change, made by its owner ([plan.md](../../plan.md)): a GitHub Actions workflow that runs the test suite on pull requests (Step 14).

**IncidentOps analysis must never modify this repository or its local checkout.** The coding agent works in a separate clone under `WORKSPACE_DIR` and can push a branch only after human approval.

## Pitfalls

- Neo4j is optional at startup; without it, graph features are unavailable and `/health` reports `degraded`. Tests never need it (see [testing.md](testing.md)).
- The Compose `neo4j` service needs both `NEO4J_AUTH` and `NEO4J_PASSWORD`; keep them consistent.
- PostgreSQL is on host port **5435**, not 5432.
- Settings are cached (`lru_cache`). Restart the process after editing `.env`.
- The repository scanner walks `node_modules`/`.venv` before filtering. Point analysis at a repository root and expect slowness if large dependency folders are present.
