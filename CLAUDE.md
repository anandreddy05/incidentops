# CLAUDE.md

**IncidentOps** is an AI-powered incident investigation and codebase intelligence platform. It connects runtime incidents to the code responsible, using deterministic code analysis, a shared knowledge graph and agentic AI, with humans approving every change. Vision: [README.md](README.md).

**Current goal: a working MVP, built step by step from [plan.md](plan.md).** Flow: error in `incidentops-lab` → incident with stack trace → graph-guided investigation agent → if code and confident: coding agent writes fix + regression test → human approves → branch pushed and PR opened → CI. Otherwise: report with likely cause and suggested actions. Every LLM and tool call is traced with tokens, cost and latency, and evals measure quality. Work on the current plan step; anything not in the plan is out of scope unless the user asks.

**Reality check:** this is an early-stage backend. Incident and event intake work. Repository ingestion (`POST /api/v1/repositories/ingest`) runs the Tree-sitter analysis, adds docstring or LLM summaries (cached in Postgres), and writes the code graph to Neo4j. No agent starts until a human hands the incident to the agents (`POST /api/v1/incidents/{id}/decision`, one approval for both agents, checked in the services). `POST /api/v1/investigations/{id}/run` then starts the LangGraph investigation agent in the background; it reads incident events, the lab's Prometheus metrics and the code graph through read-only tools and stores a structured report. Only confident code reports pass the confidence gate (`completed`); the rest end as `needs_review`. `uv run python -m evals.run` measures the agent on 9 recorded failures against a naive baseline; it does not clearly beat that baseline. With `--fix` the coding agent fixes the 6 code bugs too and hidden tests check the result (15 of 18 right, with large variation between runs). The Next.js dashboard in `frontend/` shows incidents, investigations with their trace, and metrics. If `WORKSPACE_DIR` and `LAB_TEST_DATABASE_URL` are set, a confident code report starts the coding agent, which writes a fix and a regression test in a separate clone, runs the lab's tests, checks that the regression test fails without the fix and stores a diff (`awaiting_review`). The agent then pauses (LangGraph Postgres checkpointer) until a human decides through `POST /api/v1/remediations/{id}/approve` or `/reject`: a rejection with a comment is revised, at most twice; an approval pushes a branch and opens a PR if `LAB_REPO` and `GITHUB_TOKEN` are set. One pull request was opened on the real GitHub this way, and the lab's GitHub Actions workflow runs the lab's tests on it; the dashboard has the review (approve, reject with a comment, drop) and links to the pull request. Read [docs/project-status.md](docs/project-status.md) before assuming anything works.

## Architectural principles (binding)

- **PostgreSQL** is the operational store: incidents, telemetry, investigations, evidence, execution history, approvals, audit.
- **Neo4j** is the single **shared** knowledge graph for both code intelligence and incident investigation. Never build separate graphs.
- **Tree-sitter** provides deterministic structural analysis. **LangGraph** orchestrates agents. **Sarvam AI** is the initial LLM, always accessed through the provider abstraction (`core/llm.py`).
- Keep deterministic source-derived facts distinguishable from AI-inferred information. Preserve provenance, revision identity, source location, confidence and evidence. Ambiguous relationships are never stored as facts.
- Agents act only through explicitly defined tools, with permissions **enforced in backend code**, not prompts.
- Repository analysis must **never modify** the target repository (`incidentops-lab`) or its local checkout.
- The coding agent works only in a separate clone under `WORKSPACE_DIR`. It may push a branch and open a PR **only after a recorded human approval**, checked in backend code. Never push to the default branch, never merge, never deploy. CI runs on the PR; merging is a human decision.
- Agent context is chosen through the graph, reading cheap first: signature + docstring → summary → full source of only the functions needed. Every agent run has a token budget.
- Agent workflows must be observable (every LLM and tool call recorded with tokens, cost, latency), handle failures and be recoverable.
- Do not introduce technologies the README doesn't establish (for example, no Kafka).

## Stack

Python 3.13, uv, FastAPI, SQLAlchemy 2 (sync, psycopg 3), Pydantic v2, Alembic, PostgreSQL 16, Neo4j 5 (async driver), tree-sitter + tree-sitter-python, LangGraph/LangChain, langchain-sarvam, langgraph-checkpoint-postgres, httpx (Prometheus and GitHub APIs), pytest, Ruff, Docker Compose. Next.js, TypeScript and Tailwind (frontend).

## Where things are

| Path | Contents |
|---|---|
| `backend/src/incidentops_api/main.py`, `api.py` | App, lifespan, `/health`, `/api/v1` routes |
| `…/models.py`, `schemas/`, `db/`, `backend/migrations/` | Postgres models, Pydantic schemas, session, Alembic |
| `…/services/` | Investigation and remediation runs and what their agents may do (`investigation_context.py`, `remediation_context.py`, `workspace.py`), review and publishing of fixes (`review_service.py`, `publish_service.py`), grep evidence search, telemetry normalization, repository ingestion, code summaries |
| `…/code_intelligence/` | Scanner, parser, structure/module/import/symbol resolution |
| `…/graph/` | Neo4j graph builder, writer and query service |
| `…/core/` | Settings, logging, Neo4j connection, LLM factory, agent checkpoints |
| `…/agents/`, `…/tools/` | LangGraph investigation agent, coding agent and their tools |
| `backend/tests/` | pytest suite |
| `backend/evals/` | Eval scenarios, runner, naive baseline, results |
| `frontend/` | Next.js dashboard (port 3100) |
| `docker-compose.yml`, `.env.example` | Postgres (host port 5435), Neo4j (7474/7687). `.env` lives at the repo root |

## Commands

```bash
docker compose up -d postgres neo4j          # repo root
cd backend
uv sync --dev
uv run alembic upgrade head
uv run uvicorn incidentops_api.main:app --reload
uv run pytest -v                             # needs no Docker services
uv run ruff check src tests evals
uv run python -m evals.run                   # live LLM, costs money; needs Neo4j
uv run python -m evals.run --fix             # also fixes the code bugs; needs LAB_TEST_DATABASE_URL
cd ../frontend
npm install
npm run dev                                  # http://localhost:3100, needs the backend
npm run lint && npm run typecheck && npm run build
```

## Gotchas

- Neo4j is optional: the app starts without it (`/health` → `degraded`), and tests stub it as unavailable (`tests/conftest.py`). Graph code must check `neo4j_connection.is_connected`.
- API tests use SQLite, not Postgres.
- LangGraph creates its own `checkpoint*` tables; Alembic ignores them. Fixes are published from the stored diff in a fresh clone, never from the agent's workspace.
- The agents read the code from the graph as of the last ingestion. Nothing warns if it is out of date: ingest again after every change to the lab.
- Use `DatabaseSession` in handlers, not `Depends(get_db)`, which keeps the session open until the background tasks end.
- The coding agent fixes the lab's last **commit**: a bug that is only in the working tree is refused. The lab's test suite deletes all data of `LAB_TEST_DATABASE_URL`.
- Code-intelligence paths are repository-relative POSIX everywhere; symbol IDs are `<module>:<qualified_name>`. Test resolution end to end through `RepositoryAnalyzer` (`tests/fixtures/sample_repo`), not only with hand-built relative paths. See [code-intelligence.md](docs/architecture/code-intelligence.md).
- Changes to `incidentops-lab` (stack traces in events, CI workflow, planted bugs) are made by its owner or with explicit approval. Its tests need the lab's own test Postgres (port 5434).
- `Look.md` is an old sketch, superseded by `plan.md`.
- Never reset databases, delete volumes or write to the target repo without explicit approval.

## Documentation

Index: [docs/README.md](docs/README.md). **Before changing a major subsystem, read its document:**

- API, services, config → [docs/architecture/backend.md](docs/architecture/backend.md)
- Postgres models or migrations → [docs/architecture/data-model.md](docs/architecture/data-model.md)
- Parsing and resolution → [docs/architecture/code-intelligence.md](docs/architecture/code-intelligence.md)
- Neo4j and graph schema → [docs/architecture/knowledge-graph.md](docs/architecture/knowledge-graph.md)
- Agents, tools, LLM → [docs/architecture/agentic-workflows.md](docs/architecture/agentic-workflows.md)
- Dashboard → [docs/architecture/frontend.md](docs/architecture/frontend.md)
- How-tos and conventions → [docs/engineering/coding-conventions.md](docs/engineering/coding-conventions.md), [testing.md](docs/engineering/testing.md), [development-setup.md](docs/engineering/development-setup.md)
- Planning → **[plan.md](plan.md)** (the MVP, step by step). Deferred work → [docs/engineering/implementation-roadmap.md](docs/engineering/implementation-roadmap.md)

**Following the plan:** work one step at a time. When a step is done, tick its boxes and mark it ✅ in `plan.md`, and commit.

**Keep docs current:** in the same change that alters architecture, APIs, schemas, workflows, commands or implementation status, update the matching doc plus [project-status.md](docs/project-status.md) and [capabilities.md](docs/product/capabilities.md). Record design decisions in the architecture docs; don't leave them implicit in code. Never mark something ✅ without a test or recorded verification.
