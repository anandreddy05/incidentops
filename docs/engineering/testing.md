# Testing and Linting

Run everything from `backend/`. Tooling: pytest 9.2.0, Ruff 0.17.6, httpx (for FastAPI `TestClient`). Current results: [project-status.md](../project-status.md#test-and-lint-status).

## Commands

```bash
uv run pytest -v                       # full suite; needs no Docker services
uv run pytest tests/test_symbols.py    # one file
uv run pytest tests/test_llm.py --live -v -s   # also run live LLM tests (costs money)
uv run ruff check src tests evals      # lint
uv run ruff format --check src tests evals   # formatting check
uv run python -m evals.run             # evals; live LLM, costs money (see below)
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
| `test_evals.py` | 22 | 2 `neo4j` tests | eval harness: scenarios, patched clone, scoring, naive tools, a full run with a fake LLM |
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

- The investigation agent is tested with a fake model. The quality of its answers is measured by the [evals](#evals), not by pytest.

Conventions: the suite never needs Docker (done in Step 0). Live LLM tests are marked `live` and skipped unless `--live` is given (Step 1). Planned: Neo4j integration tests are marked `neo4j` and skipped when Neo4j is unreachable (Step 5); agent tests use a fake chat model.

## Writing tests

- Code-intelligence tests: build small fixture repos under `tmp_path` with helper functions (see `create_file` in `test_analyzer.py`); parse sources via `PythonParser().parse_source(bytes, file_path)`. Always add an end-to-end case through `RepositoryAnalyzer` too: unit tests that pass relative paths directly hid the path identity bug (B1).
- `tests/fixtures/sample_repo/` is a static multi-file repository (absolute, relative, aliased and submodule imports; cross-file and unresolvable calls) for analyzer tests and later graph-ingestion tests. pytest does not collect `tests/fixtures` (`norecursedirs`).
- Service tests: monkeypatch the module-level `get_settings` (see `test_evidence_service.py`).
- API tests: reuse the `client` fixture pattern. Script the LLM with `FakeChatModel` from `agent_fakes.py` (see `test_investigations.py`).
- Assert behaviour, not just absence of errors. Every resolver test must assert the resolved or unresolved outcome.

## Evals

✅ Investigation evals ([plan.md](../../plan.md) Step 10); 📋 remediation evals (Step 15). Evals measure agent quality, cost and latency; they are separate from pytest because they call the live LLM and cost money. They need Neo4j, an LLM key and `EVIDENCE_REPO_PATH` pointing at the lab checkout, but not Postgres or Prometheus.

```bash
uv run python -m evals.run                      # the real agent, one run per scenario
uv run python -m evals.run --baseline naive     # the baseline
uv run python -m evals.run --scenario database-down --repeat 3
```

### Layout

```text
backend/evals/
├── run.py                     # command line, one scenario after the other, results file
├── scenarios.py               # loading, faked Prometheus, patched clone of the lab
├── naive.py                   # tools and prompt of the baseline
├── scoring.py                 # right or wrong, scorecard
├── .cache/evals.db            # not in git: summary cache, incidents and traces of past runs
├── scenarios/<name>/
│   ├── bug.patch              # applied to a temporary clone of incidentops-lab (code scenarios)
│   ├── events.json            # telemetry posted to IncidentOps, with stack frames
│   ├── metrics.json           # fixture data for the faked Prometheus tool
│   ├── expected.json          # category, file, function
│   └── hidden_test.py         # Step 15: never shown to the agent; checks the fix
└── results/<timestamp>-<agent>.json   # scorecard, and every run with its report
```

| Scenario | Category | What is wrong |
|---|---|---|
| `checkout-wrong-attribute` | code | `checkout` reads `product.unit_price`, which does not exist |
| `checkout-oversell` | code | `checkout` lacks the stock check; a database constraint fails (an `IntegrityError`, which looks like a database problem) |
| `login-unknown-email` | code | `authenticate_user` uses `scalar_one()` for a user that may not exist |
| `cart-missing-return` | code | `get_or_create_cart` returns `None` for a new cart; `add_item_to_cart`, which receives it, crashes |
| `product-list-swapped-return` | code | `list_products` returns its tuple in the wrong order; the endpoint crashes |
| `order-item-subtotal` | code | the `OrderItem.subtotal` property is wrong; Pydantic hides the `AttributeError`, so no stack frame points there |
| `database-down` | infrastructure | PostgreSQL is stopped |
| `database-too-many-connections` | infrastructure | PostgreSQL refuses connections: too many clients |
| `database-wrong-password` | configuration | wrong password in `DATABASE_URL` |

In the last three code bugs the crash is not where the defect is.

**How a run works.** For each scenario the runner clones the lab at a fixed commit (`LAB_COMMIT` in `scenarios.py`) to a temporary directory, applies the patch, ingests the clone into Neo4j under its own repository ID, passes the events to the handler of `POST /events`, and calls the production `run_investigation`. It deletes clone and subgraph afterwards. The lab checkout is only read. The clone's path does not contain the scenario name, so the agent cannot see it.

**Fixtures.** `events.json` was recorded on 2026-12-12 by sending requests to patched clones of the lab with a throwaway PostgreSQL that was really stopped, full or given the wrong password; only the paths in the frames were rewritten (to `/srv/incidentops-lab` and `/usr/lib`). `metrics.json` is handwritten. If the lab's code changes, patches and line numbers still match `LAB_COMMIT`; move it only together with newly recorded events.

**Naive baseline.** The same agent graph, report, budget, incident events and metrics, but the only access to code is `grep_repository` and `read_file` (whole files). Its prompt differs in the "How to investigate" part only, because that part names the tools.

**Scoring.** The blamed function is the first `code` evidence of the report, which the report schema defines as the function that has to change. A code bug reported under another category is wrong in file and function too. Failed runs count as wrong. This is strict: a report that explains the bug correctly but cites the crash site first is wrong.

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

### Results

2026-12-12, `sarvam-105b`, 9 scenarios × 3 runs per agent, files [`20261212T073014Z-graph.json`](../../backend/evals/results/20261212T073014Z-graph.json) and [`20261212T073434Z-naive.json`](../../backend/evals/results/20261212T073434Z-naive.json):

| | Graph-guided | Naive |
|---|---|---|
| Category accuracy | 26/27 (96%) | 27/27 (100%) |
| Root cause: correct file | 15/18 (83%) | 15/18 (83%) |
| Root cause: correct function | 13/18 (72%) | 13/18 (72%) |
| Tokens per investigation, mean | 23,716 | 17,526 |
| Tokens, p50 / p95 | 17,102 / 42,616 | 14,695 / 33,679 |
| Tokens, mean: code bugs / other | 25,865 / 19,415 | 22,009 / 8,561 |
| Latency, p50 / p95 | 6.4 s / 17.8 s | 6.4 s / 15.1 s |
| Failed runs | 0/27 | 0/27 |

**The graph does not pay off on the lab.** Accuracy is equal and the graph-guided agent uses 35% more tokens, not counting the summaries made at ingestion. Likely reasons, from the traces; none was tested separately:

- The lab is tiny. A service file has 1 to 5 KB, so a whole file costs little more than one function, and the stack trace already names the files. A larger repository is needed to test the claim that the graph saves tokens.
- The graph tools cost tokens before they help: the first call has about 1,630 input tokens instead of 1,130 (more tool descriptions), they are sent again with every call, and the agent makes more calls (154 instead of 126).
- It also maps stack frames to symbols when the code is not the suspect, which is wasted on infrastructure failures. One run on `database-too-many-connections` went on searching the code until the token budget (72,879 tokens) and blamed the pool size. That is the only wrong category.

**What the misses have in common.** In all 10 wrong answers (5 per agent) the report names the faulty function, but not in its first code evidence, where the crash site or a related class or model comes first. All 10 have a confidence of 0.95 or more and pass the [confidence gate](../architecture/agentic-workflows.md#investigation-agent): the model's confidence says nothing about whether the cited function is right.

**Limits.** 18 code runs per agent are few: differences of one or two answers mean nothing. The scenarios were written together with the harness, for one small application.

**Cost** is $0 in the files because no token prices are configured. Sarvam's pages list different prices for this model; at [₹10 input and ₹25 output per million tokens](https://docs.sarvam.ai/api/pricing) the 27 runs cost about ₹7.4 (graph, 570,593 in / 69,729 out) and ₹5.8 (naive, 404,011 in / 69,204 out).
