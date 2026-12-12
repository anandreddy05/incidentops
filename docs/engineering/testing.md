# Testing and Linting

Run everything from `backend/`. Tooling: pytest 9.2.0, Ruff 0.17.6, httpx (for FastAPI `TestClient`). Current results: [project-status.md](../project-status.md#test-and-lint-status).

## Commands

```bash
uv run pytest -v                       # full suite; needs no Docker services
uv run pytest tests/test_symbols.py    # one file
uv run pytest tests/test_llm.py --live -v -s   # also run live LLM tests (costs money)
uv run ruff check src tests            # lint
uv run ruff format --check src tests   # formatting check
```

`pyproject.toml` has a `[tool.pytest.ini_options]` section that registers markers (`neo4j`, `live`). `tests/conftest.py` adds a `--live` option; without it, tests marked `live` are skipped. There is no Ruff configuration; Ruff runs with its own defaults, which in the installed version include import sorting (`I`), pyupgrade (`UP`) and blind-except (`BLE`) rules.

## Test suite layout

| File | Tests | Needs services? | Covers |
|---|---|---|---|
| `test_code_parser.py` | 17 | no | `PythonParser` entities, calls, imports |
| `test_symbols.py` | 27 | no | `SymbolResolver` call resolution |
| `test_imports.py` | 13 | no | `ImportResolver`, relative imports |
| `test_modules.py` | 8 | no | `ModuleIndexer` |
| `test_structure_detector.py` | 6 | no | source roots, packages |
| `test_repository_scanner.py` | 6 | no | `RepositoryScanner` |
| `test_analyzer.py` | 27 | no | `RepositoryAnalyzer`: source roots, and end-to-end call resolution on `tests/fixtures/sample_repo` (relative paths, canonical IDs, cross-file calls, unresolved reasons/candidates) |
| `test_evidence_service.py` | 4 | no | grep search (monkeypatched settings) |
| `test_incidents_api.py` | 7 | no | incidents and events API |
| `test_metrics_service.py` | 8 | no | Prometheus client with a fake HTTP transport: values, missing data, failures |
| `test_investigations.py` | 21 | no | investigation API: background run, stored report and trace, failures, timeout, startup cleanup, confidence gate (fake LLM, graph and metrics) |
| `test_investigation_agent.py` | 10 | no | agent graph with a scripted model: loop, token budget, step limit, tool errors, invalid reports, LLM retries |
| `test_investigation_context.py` | 14 | no | what the tools can read: incident scope, size caps, metrics at the time of the incident, evidence checks |
| `test_health.py` | 4 | no | `/health` healthy / degraded / unhealthy, startup without Neo4j |
| `test_step_recorder.py` | 13 | no | `StepRecorder` on runs of a minimal agent graph with a fake chat model: rows, errors, parallel tools, resumed runs; `GET /investigations/{id}/steps` |
| `test_llm.py` | 5 | 2 `live` tests call the LLM provider | Live: tool call round trip, structured output, `usage_metadata`. Offline: `compute_cost`, unknown provider |

## How API tests work

API tests build an in-memory **SQLite** engine (`StaticPool`), run `Base.metadata.create_all`, override `get_db` via `app.dependency_overrides` and use `with TestClient(app)`, which runs the app lifespan.

- `tests/conftest.py` has an autouse fixture that makes `neo4j_connection.try_connect` return `False`, so every test runs as if Neo4j were down, whether or not Docker is up. Tests that need the real graph are marked `@pytest.mark.neo4j` and keep the real connection.
- `tests/conftest.py` also stubs `fail_interrupted_investigations`: the lifespan calls it with the real `SessionLocal`, which dependency overrides do not replace.
- `tests/agent_fakes.py` has the scripted chat model and the fake graph for agent tests.
- Tests that run the agent use an SQLite **file** (`tmp_path`), not `StaticPool`: tools and the step recorder use sessions in several threads, and on one shared connection closing a session rolls back another's uncommitted insert.
- `test_health.py` monkeypatches `main.check_postgres` / `main.check_neo4j`. Import the module with `importlib.import_module("incidentops_api.main")`: the package also exports a stub function named `main` that shadows `from incidentops_api import main`.
- PostgreSQL-specific behaviour and Alembic migrations are not exercised by tests.

## Known test gaps

- The investigation agent is tested with a fake model. The quality of its answers was checked by hand on three planted bugs and two non-code failures ([plan.md](../../plan.md) Steps 8 and 9); evals come in Step 10.

Conventions: the suite never needs Docker (done in Step 0). Live LLM tests are marked `live` and skipped unless `--live` is given (Step 1). Planned: Neo4j integration tests are marked `neo4j` and skipped when Neo4j is unreachable (Step 5); agent tests use a fake chat model.

## Writing tests

- Code-intelligence tests: build small fixture repos under `tmp_path` with helper functions (see `create_file` in `test_analyzer.py`); parse sources via `PythonParser().parse_source(bytes, file_path)`. Always add an end-to-end case through `RepositoryAnalyzer` too: unit tests that pass relative paths directly hid the path identity bug (B1).
- `tests/fixtures/sample_repo/` is a static multi-file repository (absolute, relative, aliased and submodule imports; cross-file and unresolvable calls) for analyzer tests and later graph-ingestion tests. pytest does not collect `tests/fixtures` (`norecursedirs`).
- Service tests: monkeypatch the module-level `get_settings` (see `test_evidence_service.py`).
- API tests: reuse the `client` fixture pattern. Script the LLM with `FakeChatModel` from `agent_fakes.py` (see `test_investigations.py`).
- Assert behaviour, not just absence of errors. Every resolver test must assert the resolved or unresolved outcome.

## Evals

📋 Planned in [plan.md](../../plan.md) Steps 10 and 15. Evals measure agent quality, cost and latency; they are separate from pytest because they call the live LLM and cost money.

### Layout

```text
backend/evals/
├── run.py                     # uv run python -m evals.run [--baseline naive] [--scenario NAME]
├── scenarios/<name>/
│   ├── bug.patch              # applied to a temporary clone of incidentops-lab (code scenarios)
│   ├── events.json            # telemetry posted to IncidentOps, with stack frames
│   ├── metrics.json           # fixture data for the faked Prometheus tool
│   ├── expected.json          # category, file, function
│   └── hidden_test.py         # Step 15: never shown to the agent; checks the fix
└── results/<timestamp>.json   # one file per run
```

About 6 code-bug scenarios and 3 infrastructure scenarios (for example database down, dependency timeout). The local lab checkout is never patched: the runner clones it to a temporary directory, applies the patch, ingests that clone into the graph and runs the pipeline.

### Scorecard

| Metric | Step |
|---|---|
| Category accuracy (code vs infrastructure vs configuration) | 10 |
| Root-cause accuracy: correct file, correct function | 10 |
| Tokens, cost, latency p50/p95 per investigation | 10 |
| Same metrics for the **naive baseline** (only grep + whole-file reads) | 10 |
| Fix success: hidden test passes; existing suite still passes | 15 |
| Attempts and review rounds per fix; tokens, cost, latency per remediation | 15 |

Headline numbers go into [project-status.md](../project-status.md) and, at the end, the README.
