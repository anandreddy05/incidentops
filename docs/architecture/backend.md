# Backend

Python 3.13 package `incidentops_api` under `backend/src/` (src layout, built with `uv_build`). Status legend: see [docs/README.md](../README.md).

## Package layout

```text
backend/src/incidentops_api/
├── main.py            # FastAPI app, lifespan (Neo4j connect/close), /health
├── api.py             # APIRouter prefix /api/v1: incidents, events, investigations, remediations, metrics, repository ingestion
├── models.py          # SQLAlchemy ORM models (see data-model.md)
├── schemas/           # Pydantic v2 request/response models: incident, event, investigation, remediation, metrics, repository
├── services/
│   ├── investigation_service.py  # background agent run: claim, run, store report
│   ├── investigation_context.py  # what the agent may read; caps, evidence check
│   ├── remediation_service.py    # background coding agent run: gate, create, run, store diff
│   ├── remediation_context.py    # what the coding agent can do; number of test runs
│   ├── review_service.py         # human approval or rejection of a fix
│   ├── publish_service.py        # approved fix → branch and pull request on GitHub
│   ├── workspace.py              # its clone: file rules, test runs, diff
│   ├── metrics_service.py        # Prometheus metrics of the target service
│   ├── telemetry_service.py      # stack-frame normalization, incident fingerprint
│   ├── usage_service.py          # outcomes, tokens, cost and latency of all investigations
│   ├── ingestion_service.py      # background repository → graph ingestion
│   ├── step_recorder.py          # StepRecorder: LLM/tool calls → agent_steps
│   └── evidence_service.py       # search_source_code(): substring grep
├── db/                # Base, engine/SessionLocal, DatabaseSession and get_session_factory dependencies. A request's session is closed before its background tasks run
├── core/
│   ├── config.py      # Settings (pydantic-settings), get_settings()
│   ├── logging.py     # JSON log formatter
│   ├── neo4j.py       # Neo4jConnection singleton (async driver)
│   └── llm.py         # get_llm(): Sarvam / OpenAI chat models
├── code_intelligence/ # Tree-sitter analysis (see code-intelligence.md); used by ingestion
├── graph/             # Neo4j knowledge graph: builder, writer, queries (see knowledge-graph.md)
├── agents/            # LangGraph investigation and coding agents (see agentic-workflows.md)
└── tools/             # LangChain tools for agents
```

`__init__.py` defines a placeholder `main()` that prints a greeting (exposed as the `incidentops-api` script); it is not the server entry point.

## API surface (✅ implemented)

All under `/api/v1` except health. Defined in `api.py` and `main.py`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/incidents` | Create incident |
| GET | `/incidents` | List; filters `status_filter`, `severity`, `service` (filters `Incident.source`), `limit` ≤ 100, `offset` |
| GET | `/incidents/{incident_id}` | Get one |
| PATCH | `/incidents/{incident_id}` | Update `status` only (`open`/`investigating`/`resolved`/`closed`) |
| POST | `/incidents/{incident_id}/decision` | Human decision, body `{"handled_by": "human" \| "agents"}`. `agents` approves the investigation agent and the coding agent after it; starts nothing itself. 404 if unknown, 409 if resolved or closed |
| POST | `/events` | Ingest telemetry event; may create/attach an incident |
| GET | `/incidents/{incident_id}/events` | Events linked to an incident |
| POST | `/incidents/{incident_id}/investigations` | Create a `pending` investigation |
| GET | `/incidents/{incident_id}/investigations` | List investigations |
| GET | `/investigations/{investigation_id}` | Status, report (category, root cause, function to change, confidence, evidence, suggested actions), error, tokens, cost, latency. 404 if unknown |
| POST | `/investigations/{investigation_id}/run` | 202: start the investigation agent in the background, and after it the coding agent if the report passes the confidence gate and remediation is configured. 404 if unknown, 409 if not `pending` or if no human approved the agents for the incident, 503 if no LLM is configured (the investigation stays `pending`) |
| GET | `/investigations/{investigation_id}/steps` | Trace: LLM and tool calls in start order, with tokens, cost, latency and error. 404 if unknown |
| GET | `/investigations/{investigation_id}/snippets` | Source of the report's function to change and verified code evidence, read from the checkout as it is now. Takes no path or symbol parameter. Symbols that are gone are left out. 404 if unknown, 503 if code has to be read and Neo4j is unavailable |
| POST | `/investigations/{investigation_id}/remediations` | 202: start the coding agent on a `code` report, also one below the confidence gate. 404 if unknown, 409 without a `code` report or human approval of the agents, or if a remediation is running or awaits review, 503 if the LLM, `WORKSPACE_DIR` or `LAB_TEST_DATABASE_URL` is not configured |
| GET | `/investigations/{investigation_id}/remediations` | List remediations, newest first. 404 if unknown |
| GET | `/remediations/{remediation_id}` | Status, branch, base commit, diff, test results, attempts, error, tokens, cost, latency. 404 if unknown |
| GET | `/remediations/{remediation_id}/steps` | Coding agent trace. 404 if unknown |
| POST | `/remediations/{remediation_id}/approve` | 202: record the approval (optional `actor`), push the branch and open a pull request in the background. 404 if unknown, 409 if it does not await review, 503 if `LAB_REPO` or `GITHUB_TOKEN` is not configured |
| POST | `/remediations/{remediation_id}/reject` | 202: record the rejection (optional `comment`, `actor`). With a comment the agent revises the fix, at most twice; without one the fix is dropped. 404 if unknown, 409 if it does not await review or the agents are no longer approved, 503 if a comment is given and the coding agent is not configured |
| GET | `/metrics/summary` | Investigations by status and category; tokens, cost and latency (p50, p95) of the agent runs that ended. Cost is `null` when no run was priced |
| POST | `/repositories/ingest` | 202: analyze the target repository (`EVIDENCE_REPO_PATH`, never a request parameter) and replace its Neo4j subgraph in the background. 503 if the path is not configured or Neo4j is unavailable |
| GET | `/repositories/ingestions/{ingestion_id}` | Ingestion status (`pending`/`running`/`completed`/`failed`), `commit_sha`, `stats` (counts read back from Neo4j, the builder's `expected` counts, and `summaries`: counts, LLM calls, tokens, cost), `error` |
| GET | `/health` | `healthy` (200), `degraded` when Neo4j is unavailable (200), `unhealthy` when PostgreSQL is down (503). Body: `status` plus per-dependency `dependencies` |

There is no authentication or authorization on any endpoint.

## Request flows

### Event ingestion

```mermaid
sequenceDiagram
    participant Lab as incidentops-lab
    participant API as POST /api/v1/events
    participant DB as PostgreSQL
    Lab->>API: event (service, environment, attributes.status_code, route/path, exception_type, stack_frames)
    API->>API: add normalized_stack_frames (if stack_frames)
    API->>DB: insert telemetry_event
    alt status_code is int and 500–599
        API->>API: fingerprint = sha256(service|environment|route or path or "unknown"[|exception_type])
        API->>DB: find newest open/investigating incident with fingerprint
        alt none
            API->>DB: insert incident (title "<service>: HTTP <code> error[ (<exception_type>)]", severity high)
        else found
            API->>DB: event_count += 1, description overwritten
        end
        API->>DB: link event.incident_id
    end
    API->>DB: commit
```

### Stack-frame normalization

Decided in plan Step 4 (`services/telemetry_service.py`). Frames arrive with the raising process's paths. Each frame `{file, line, function}` is mapped to the repository-relative POSIX path that code intelligence and the graph use:

1. Drop library frames: paths starting with `<` (`<frozen runpy>`) or containing a `site-packages`, `dist-packages`, `.venv` or `venv` segment.
2. If the path is under `EVIDENCE_REPO_PATH` (backslashes converted, case-insensitive), strip that prefix.
3. Otherwise take the longest suffix of the path that is a file in the checkout (a process running from another location with the same layout, such as a container's `/app`). A different layout below the root is not guessed. `..` is rejected. The checkout is only read (`is_file`).
4. Anything else (standard library, unknown files, no `EVIDENCE_REPO_PATH`) is dropped; malformed frames are skipped.

Order is kept: outermost first, so the last normalized frame is the innermost repository frame. The result is stored as `attributes.normalized_stack_frames` next to the untouched raw `stack_frames`. The incident description omits the raw frames.

**Fingerprint:** `exception_type` is appended to the key only when present, so different errors on one route become different incidents, while events without exception data keep their previous key (existing open incidents keep grouping).

### Human decision

`services/decision_service.py`, added 2026-12-12. An incident from telemetry starts nothing: it waits with `handled_by` `NULL` until a human chooses. `human` means that a person fixes it (a known error). `agents` is the approval for **both** agents: the investigation classifies the incident, and a confident code report goes on to the coding agent without another question. The services call `require_approval` before an agent starts (`claim_investigation`, `create_remediation`), so the API enforces it and not only the dashboard. It also refuses resolved and closed incidents.

- A human can take an incident back at any time. A running agent finishes, but the coding agent does not start after it.
- The last decision is stored (`handled_by`, `decided_at`), without a history and without a name, because there is no login (B13).
- This is not the approval of a diff. Pushing a branch needs its own recorded approval ([below](#review-of-a-fix)).

### Investigation run

Plan Steps 8 and 9 (`services/investigation_service.py`). The endpoint claims the investigation with one conditional update (`pending` → `running`, so a second request gets 409) and schedules `run_investigation` as a FastAPI background task, which: builds an `InvestigationContext` for the incident (with a `GraphQueryService`, or without one if Neo4j is down) → runs the agent with a `StepRecorder` ([agentic-workflows.md](agentic-workflows.md#investigation-agent)) → checks the cited evidence → stores the report and `completed` if it passes the [confidence gate](agentic-workflows.md#investigation-agent), otherwise `needs_review`. Any exception, or a run longer than 15 minutes, sets `failed` with the error text; the task never raises. `tokens_total` and `cost_total` are summed from the run's `agent_steps`, also for failed runs.

At startup, `fail_interrupted_investigations` marks investigations left `running` as `failed` with `interrupted`. This assumes one API process per database: a second one started against the same database would fail the first one's runs. If PostgreSQL is down at startup, the check is skipped and logged.

### Remediation run

Plan Step 12 (`services/remediation_service.py`). `run_remediation` runs as a background task, started by the endpoint or by `remediate_if_confident`, which follows every investigation run. It clones the target repository and installs its dependencies, runs the coding agent with a `StepRecorder` and stores the diff and test results ([agentic-workflows.md](agentic-workflows.md#coding-agent)). Like an investigation it never raises, and `fail_interrupted_remediations` marks runs cut off by a restart as `failed` with `interrupted`. Fixes that await review are paused, not interrupted, and stay as they are.

### Review of a fix

Plan Step 13. `approve_fix` and `reject_fix` (`services/review_service.py`) lock the row, check that it is `awaiting_review`, and commit the `approvals` row together with the new status. The background task is then `publish_fix`, or `run_remediation` with the reviewer's comment, which resumes the agent from its checkpoint. A publication cut off by a restart puts the fix back to `awaiting_review`. Rules and reasons: [agentic-workflows.md](agentic-workflows.md#human-approval).

### Repository ingestion

Plan Step 5 (`services/ingestion_service.py`). The endpoint creates a `repository_ingestions` row (`pending`) and schedules `run_ingestion` as a FastAPI background task, which: marks the row `running` → runs `git rev-parse HEAD` and `RepositoryAnalyzer.analyze` in the threadpool (read-only; about 45 s on `incidentops-lab`, mostly the scanner, B11) → `build_graph` → `summarize_graph` (docstring, cached or new LLM summary per node; [knowledge-graph.md](knowledge-graph.md#summaries-step-6)) → `writer.write_graph` (replaces the subgraph in one Neo4j transaction) → stores the counts and `completed`. Any exception sets `failed` with the error text; the task never raises. Database writes use a fresh session from `get_session_factory` (the request session is closed by then). The repository ID is the checkout's directory name (`incidentops-lab`). There is no guard against two concurrent runs: each run's write transaction replaces the whole subgraph and the ID constraints reject interleaved duplicates, so the graph stays consistent and the losing run is recorded as `failed`.

## Configuration

`core/config.py` `Settings` reads the **repository-root** `.env` (path computed from the file location, so it works from any CWD). Fields: `app_name`, `environment`, `log_level`, `database_url`, `neo4j_uri`, `neo4j_username`, `neo4j_password` (SecretStr), `evidence_repo_path`, `llm_provider` (`sarvam`|`openai`), `llm_model`, `sarvam_api_key`, `openai_api_key`, `llm_input_cost_per_1k`, `llm_output_cost_per_1k` (USD, default 0), and the `summary_*`, `investigation_*`, `prometheus_*` and `remediation_*` settings [below](#new-settings). Extra variables are ignored. `get_settings()` is `lru_cache`d — tests override behaviour by monkeypatching module-level `get_settings` references.

Settings are read at import time in `main.py` and `db/session.py` (engine is created on import).

## Lifespan and health

**Neo4j is optional at startup** (decided in plan Step 0). `main.lifespan` calls `neo4j_connection.try_connect()`, which logs a warning and returns `False` if `NEO4J_PASSWORD` is unset or Neo4j is unreachable; the app still starts and incident/event intake works. Driver timeouts are short (connect 3 s, acquisition 5 s) so a missing Neo4j never stalls startup. Code that needs the graph must check `neo4j_connection.is_connected` (or call `try_connect`) rather than assume a driver.

`/health` runs the PostgreSQL `SELECT 1` in the threadpool (`check_postgres`, off the event loop) and `check_neo4j`, which reconnects if needed (so Neo4j can start after the API) and is capped at 3 s overall. PostgreSQL is required: if it fails the status is `unhealthy` with 503. Neo4j down gives `degraded` with 200.

## Planned MVP additions

Decided 2026-12-11 for [plan.md](../../plan.md). All endpoints and settings up to Step 13 are implemented.

### New settings

| Variable | Step | Purpose |
|---|---|---|
| `LLM_INPUT_COST_PER_1K`, `LLM_OUTPUT_COST_PER_1K` | 1 ✅ | Cost calculation (`core/llm.py` `compute_cost`) |
| `SUMMARIES_ENABLED` (default `true`), `SUMMARY_CONCURRENCY` (4), `SUMMARY_MAX_SOURCE_CHARS` (4,000) | 6 ✅ | LLM summaries during ingestion ([knowledge-graph.md](knowledge-graph.md#summaries-step-6)) |
| `INVESTIGATION_TOKEN_BUDGET` (default 60,000), `INVESTIGATION_MAX_OUTPUT_TOKENS` (8,192 per call, including reasoning), `INVESTIGATION_REASONING_EFFORT` (`low`, Sarvam only) | 8 ✅ | Limits of the investigation agent |
| `PROMETHEUS_URL` (default `http://localhost:9090`, empty = off), `PROMETHEUS_JOB` (`incidentops-lab-api`, the scrape job in the lab's `prometheus.yml`) | 9 ✅ | Metrics for the investigation agent |
| `REMEDIATION_MIN_CONFIDENCE` (default 0.7) | 9 ✅ | Confidence gate |
| `WORKSPACE_DIR`, `LAB_TEST_DATABASE_URL` | 12 ✅ | Where remediation clones live (outside both repositories), and the database of the lab's tests. No default; the coding agent is off until both are set |
| `REMEDIATION_MAX_FILES` (default 5), `REMEDIATION_TOKEN_BUDGET` (250,000), `REMEDIATION_MAX_OUTPUT_TOKENS` (16,384), `REMEDIATION_REASONING_EFFORT` (`low`), `REMEDIATION_TEST_TIMEOUT_SECONDS` (300) | 12 ✅ | Coding agent limits |
| `GITHUB_TOKEN`, `LAB_REPO` | 13 ✅ | Push fixes and open PRs on GitHub (`owner/name`). No default; fixes cannot be approved until both are set |

`EVIDENCE_REPO_PATH` stays the path of the target repository for analysis.

### Background execution

Investigations, ingestion and remediations run as in-process background tasks (no queue system). Ingestion does this since Step 5, investigations since Step 8. Remediations do since Step 12. On startup, investigations and remediations left in `running` are marked `failed` with `interrupted`; ingestions are not yet, so one interrupted by a restart stays `running`. Paused remediations are resumed from the LangGraph checkpoint. Neo4j becomes optional at startup (plan Step 0): intake works without it, and `/health` reports it as degraded.

## Known backend issues

Tracked in [project-status.md](../project-status.md#known-bugs-and-technical-debt). Most relevant here: interrupted ingestions stay `running`; no auth.
