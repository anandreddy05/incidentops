# Testing and Linting

Run everything from `backend/`. Tooling: pytest 9.2.0, Ruff 0.17.6, httpx (for FastAPI `TestClient`). Current results: [project-status.md](../project-status.md#test-and-lint-status).

## Commands

```bash
uv run pytest -v                       # full suite (needs Neo4j running, see below)
uv run pytest tests/test_symbols.py    # one file
uv run ruff check src tests            # lint
uv run ruff format --check src tests   # formatting check
```

There is no Ruff or pytest configuration in `pyproject.toml` and no `ruff.toml`. Ruff runs with its own defaults, which in the installed version include import sorting (`I`) and pyupgrade (`UP`) rules.

## Test suite layout (98 tests)

| File | Tests | Needs services? | Covers |
|---|---|---|---|
| `test_code_parser.py` | 17 | no | `PythonParser` entities, calls, imports |
| `test_symbols.py` | 27 | no | `SymbolResolver` call resolution |
| `test_imports.py` | 13 | no | `ImportResolver`, relative imports |
| `test_modules.py` | 8 | no | `ModuleIndexer` |
| `test_structure_detector.py` | 6 | no | source roots, packages |
| `test_repository_scanner.py` | 6 | no | `RepositoryScanner` |
| `test_analyzer.py` | 5 | no | `RepositoryAnalyzer` (does **not** assert call resolution) |
| `test_evidence_service.py` | 4 | no | grep search (monkeypatched settings) |
| `test_incidents_api.py` | 7 | **Neo4j** | incidents and events API |
| `test_investigations.py` | 4 | **Neo4j** | investigation API (source search stubbed) |
| `test_health.py` | 1 | — | 🐞 outdated, fails |

`test_llm.py` contains no tests. It is a manual script that calls the live LLM provider.

## How API tests work

API tests build an in-memory **SQLite** engine (`StaticPool`), run `Base.metadata.create_all`, override `get_db` via `app.dependency_overrides` and use `with TestClient(app)`. Entering the context runs the app lifespan, which **connects to the real Neo4j** from `.env`. Consequences:

- Without Docker or Neo4j, these tests hang or error. To run only service-free tests, select the files in the table above.
- PostgreSQL-specific behaviour and Alembic migrations are not exercised by tests.
- `test_health.py` uses `TestClient(app)` without a context manager, so the lifespan never runs, the Neo4j driver is uninitialized, and it gets 503. It also asserts the old body `{"status": "ok"}`.

## Known test gaps

- Three tests in `test_symbols.py` (`test_resolves_function_from_enclosing_scope`, `test_does_not_resolve_function_from_unrelated_nested_scope`, `test_resolves_nearest_function_when_name_is_shadowed`) define source strings but contain no assertions. They pass vacuously. Ruff flags them as F841.
- No end-to-end analyzer test on a multi-file repository with cross-file calls. This is how the path identity bug went unnoticed.
- No tests for Neo4j, the LLM factory, the LangGraph agent or the tools.

Planned conventions (plan Steps 0, 1, 5): service-free tests never need Docker; Neo4j integration tests are marked and skipped when Neo4j is unreachable; live LLM tests are marked `live` and skipped by default; agent tests use a fake chat model.

## Writing tests

- Code-intelligence tests: build fixture repos under `tmp_path` with small helper functions (see `create_file` in `test_analyzer.py`); parse sources via `PythonParser().parse_source(bytes, file_path)`.
- Service tests: monkeypatch the module-level `get_settings` (see `test_evidence_service.py`).
- API tests: reuse the `client` fixture pattern. Stub external lookups such as `search_source_code` with `monkeypatch` (see `test_investigations.py`).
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
