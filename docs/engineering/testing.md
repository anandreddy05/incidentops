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
| `test_investigation_agent.py` | 11 | no | agent graph with a scripted model: loop, token budget, step limit, tool errors, invalid reports, LLM retries |
| `test_investigation_context.py` | 15 | no | what the tools can read: incident scope, size caps, metrics at the time of the incident, evidence checks |
| `test_evals.py` | 26 | 2 `neo4j` tests | eval harness: scenarios, patched clone, scoring, naive tools, checks of fixes, a full run with a fake LLM |
| `test_dashboard_api.py` | 7 | no | `GET /investigations/{id}/snippets` (only verified symbols, missing code, no Neo4j) and `GET /metrics/summary` |
| `test_workspace.py` | 30 | no (git) | The coding agent's clone: paths, test files, file limit, blank lines, diff, real pytest runs, timeout, environment |
| `test_decisions.py` | 5 | no | Human decision on an incident: no agent starts without it, taking over, finished incidents |
| `test_remediations.py` | 31 | no (git) | Remediation API and coding agent with a scripted model: retries, limits, guardrail errors, confidence gate, configuration, startup cleanup, request session closed before the agent runs |
| `test_reviews.py` | 22 | 1 `postgres` test | Review of a fix: revision, rounds, limits, approval record, push to a local remote, simulated GitHub API, failures and retries, resuming from the real checkpointer |
| `test_health.py` | 4 | no | `/health` healthy / degraded / unhealthy, startup without Neo4j |
| `test_step_recorder.py` | 13 | no | `StepRecorder` on runs of a minimal agent graph with a fake chat model: rows, errors, parallel tools, resumed runs; `GET /investigations/{id}/steps` |
| `test_llm.py` | 5 | 2 `live` tests call the LLM provider | Live: tool call round trip, structured output, `usage_metadata`. Offline: `compute_cost`, unknown provider |

## How API tests work

API tests build an in-memory **SQLite** engine (`StaticPool`), run `Base.metadata.create_all`, override `get_db` via `app.dependency_overrides` and use `with TestClient(app)`, which runs the app lifespan.

- `tests/conftest.py` has an autouse fixture that makes `neo4j_connection.try_connect` return `False`, so every test runs as if Neo4j were down, whether or not Docker is up. Tests that need the real graph are marked `@pytest.mark.neo4j` and keep the real connection.
- `tests/conftest.py` also stubs `fail_interrupted_investigations`: the lifespan calls it with the real `SessionLocal`, which dependency overrides do not replace.
- `tests/agent_fakes.py` has the scripted chat model and the fake graph for agent tests.
- Tests that run the agent use an SQLite **file** (`tmp_path`), not `StaticPool`: tools and the step recorder use sessions in several threads, and on one shared connection closing a session rolls back another's uncommitted insert.
- `tests/remediation_fakes.py` makes a small git repository laid out like the lab. Its tests run with IncidentOps' own interpreter instead of `uv sync`. `test_remediations.py` replaces the test run by a fast fake, except in tests marked `real_test_run`.
- `tests/conftest.py` clears `WORKSPACE_DIR`, `LAB_TEST_DATABASE_URL`, `LAB_REPO` and `GITHUB_TOKEN`, so no test starts the coding agent or publishes something by accident. It also has the fixtures shared by `test_remediations.py` and `test_reviews.py`; they use LangGraph's in-memory checkpointer.
- The test marked `@pytest.mark.postgres` creates a database of its own on the configured server and drops it. It is skipped if PostgreSQL is down.
- `test_health.py` monkeypatches `main.check_postgres` / `main.check_neo4j`. Import the module with `importlib.import_module("incidentops_api.main")`: the package also exports a stub function named `main` that shadows `from incidentops_api import main`.
- PostgreSQL-specific behaviour and Alembic migrations are not exercised by tests.

## Known test gaps

- The frontend has no tests, only lint, type checking and the build ([frontend.md](../architecture/frontend.md#checks)).
- `uv sync` in a workspace and the lab's real suite are only covered by the live check of Step 12.
- The investigation agent is tested with a fake model. The quality of its answers is measured by the [evals](#evals), not by pytest.

Conventions: the suite never needs Docker (done in Step 0). Live LLM tests are marked `live` and skipped unless `--live` is given (Step 1). Planned: Neo4j integration tests are marked `neo4j` and skipped when Neo4j is unreachable (Step 5); agent tests use a fake chat model.

## Writing tests

- Code-intelligence tests: build small fixture repos under `tmp_path` with helper functions (see `create_file` in `test_analyzer.py`); parse sources via `PythonParser().parse_source(bytes, file_path)`. Always add an end-to-end case through `RepositoryAnalyzer` too: unit tests that pass relative paths directly hid the path identity bug (B1).
- `tests/fixtures/sample_repo/` is a static multi-file repository (absolute, relative, aliased and submodule imports; cross-file and unresolvable calls) for analyzer tests and later graph-ingestion tests. pytest does not collect `tests/fixtures` (`norecursedirs`).
- Service tests: monkeypatch the module-level `get_settings` (see `test_evidence_service.py`).
- API tests: reuse the `client` fixture pattern. Script the LLM with `FakeChatModel` from `agent_fakes.py` (see `test_investigations.py`).
- Assert behaviour, not just absence of errors. Every resolver test must assert the resolved or unresolved outcome.

## Evals

✅ Investigation evals ([plan.md](../../plan.md) Step 10); ✅ remediation evals (Step 15). Evals measure agent quality, cost and latency; they are separate from pytest because they call the live LLM and cost money. They need Neo4j, an LLM key and `EVIDENCE_REPO_PATH` pointing at the lab checkout, but not Postgres or Prometheus.

```bash
uv run python -m evals.run                      # the real agent, one run per scenario
uv run python -m evals.run --baseline naive     # the baseline
uv run python -m evals.run --scenario database-down --repeat 3
uv run python -m evals.run --fix --repeat 3     # code bugs only: the coding agent fixes them too
uv run python -m evals.fixes                    # no LLM: are the hidden tests valid?
```

### Layout

```text
backend/evals/
├── run.py                     # command line, one scenario after the other, results file
├── scenarios.py               # loading, faked Prometheus, patched clone of the lab
├── naive.py                   # tools and prompt of the baseline
├── scoring.py                 # right or wrong, scorecard
├── fixes.py                   # runs the hidden and the existing tests on a fix
├── .cache/evals.db            # not in git: summary cache, incidents and traces of past runs
├── scenarios/<name>/
│   ├── bug.patch              # applied to a temporary clone of incidentops-lab (code scenarios)
│   ├── events.json            # telemetry posted to IncidentOps, with stack frames
│   ├── metrics.json           # fixture data for the faked Prometheus tool
│   ├── expected.json          # category, file, function
│   └── hidden_test.py         # code scenarios: never shown to the agent; checks the fix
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

**Fixes (`--fix`).** After every report that passes the confidence gate, the production `run_remediation` runs on the same clone, where the bug is committed. Its diff is then applied to a fresh clone, and the lab's existing tests and the hidden test run there. The hidden test is copied in only for that, and the agent's own tests are not run. Nothing is reviewed or pushed. It needs `uv` and `LAB_TEST_DATABASE_URL`; **the lab's tests delete all data in that database**. A throwaway container will do; use the address it listens on (`127.0.0.1`, not `localhost`), or every connection may first wait for IPv6. 18 runs take about 20 minutes. The results file is written after every scenario.

**Hidden tests** repeat the failing request over HTTP and check cases next to it, such as a second customer, the last item in stock or a second page. They judge behaviour, so a fix in another place than `expected.json` names can pass.

**Fixtures.** `events.json` was recorded on 2026-12-12 by sending requests to patched clones of the lab with a throwaway PostgreSQL that was really stopped, full or given the wrong password; only the paths in the frames were rewritten (to `/srv/incidentops-lab` and `/usr/lib`). `metrics.json` is handwritten. If the lab's code changes, patches and line numbers still match `LAB_COMMIT`; move it only together with newly recorded events.

**Naive baseline.** The same agent graph, report, budget, incident events and metrics, but the only access to code is `grep_repository` and `read_file` (whole files). Its prompt differs in the "How to investigate" part only, because that part names the tools.

**Scoring.** The blamed function is the report's `function_to_change`. A code bug reported under another category is wrong in file and function too. Failed runs count as wrong. Up to commit `ae93c33` the report had no such field, and the first `code` evidence was scored instead.

### Scorecard

| Metric | Step |
|---|---|
| Category accuracy (code vs infrastructure vs configuration) | 10 |
| Root-cause accuracy: correct file, correct function | 10 |
| Tokens, cost, latency p50/p95 per investigation | 10 |
| Same metrics for the **naive baseline** (only grep + whole-file reads) | 10 |
| Fix success: hidden test passes; existing suite still passes | 15 |
| Test runs per fix; tokens, cost, latency per remediation. No review rounds: nobody reviews in an eval | 15 |

Headline numbers go into [project-status.md](../project-status.md) and, at the end, the README.

### Results

2026-12-12, `sarvam-105b`, 9 scenarios × 3 runs per agent, commit `440b81b`, files [`20261212T090946Z-graph.json`](../../backend/evals/results/20261212T090946Z-graph.json) and [`20261212T091351Z-naive.json`](../../backend/evals/results/20261212T091351Z-naive.json):

| | Graph-guided | Naive |
|---|---|---|
| Category accuracy | 26/27 (96%) | 27/27 (100%) |
| Root cause: correct file | 16/18 (89%) | 15/18 (83%) |
| Root cause: correct function | 16/18 (89%) | 14/18 (78%) |
| Tokens per investigation, mean | 26,049 | 20,592 |
| Tokens, p50 / p95 | 23,854 / 47,323 | 20,336 / 43,233 |
| Tokens, mean: code bugs / other | 27,756 / 22,634 | 25,930 / 9,917 |
| Latency, p50 / p95 | 6.3 s / 14.2 s | 6.0 s / 19.2 s |
| Failed runs | 0/27 | 0/27 |

**The graph does not clearly pay off on the lab.** Two more right answers out of 18 is within the noise, and the graph-guided agent uses 26% more tokens, not counting the summaries made at ingestion. Likely reasons, from the traces; none was tested separately:

- The lab is tiny. A service file has 1 to 5 KB, so a whole file costs little more than one function, and the stack trace already names the files. A larger repository is needed to test the claim that the graph saves tokens.
- The graph tools cost tokens before they help: their descriptions are sent with every call (about 1,630 input tokens in the first call instead of 1,130), and the agent makes more calls (161 instead of 143).
- It also looks at code when the code is not the suspect. Most of the difference comes from the infrastructure and configuration scenarios; one run on `database-wrong-password` used 96,732 tokens.

**What the misses have in common.** Four of the six are `product-list-swapped-return`, where the agents want to change the endpoint that unpacks the tuple instead of the service that returns it in the wrong order. That would also stop the error, but it contradicts the service's return type. All six have a confidence of 0.95 or more and pass the [confidence gate](../architecture/agentic-workflows.md#investigation-agent): the model's confidence says nothing about whether the function is right.

**Limits.** 18 code runs per agent are few: differences of one or two answers mean nothing. The scenarios were written together with the harness, for one small application, and the wording of `function_to_change` was corrected once after seeing results on them (below).

**Cost** is $0 in the files because no token prices are configured. Sarvam's pages list different prices for this model; at [₹10 input and ₹25 output per million tokens](https://docs.sarvam.ai/api/pricing) the 27 runs cost about ₹8.2 (graph, 627,256 in / 76,060 out) and ₹6.7 (naive, 480,099 in / 75,893 out).

#### History: the function to change

All on 2026-12-12, 27 runs per agent each. "Function" is the number of right functions out of 18.

| Commit | Report | Function: graph / naive | Failed: graph / naive |
|---|---|---|---|
| `ae93c33` | no field; first code evidence counts | 13 / 13 | 0 / 0 |
| `bcf8406` | optional nested object, required by a validator | 6 / 8 | 11 / 9 |
| `fdb4c8e` | two flat required strings | 6 / 14 | 0 / 0 |
| `440b81b` | also accepts symbol IDs; "function, method or property" | 16 / 14 | 0 / 0 |

- **Before the field,** all 10 wrong reports named the faulty function in the text or in a later evidence item, but had the crash site or a related class first.
- **Optional nested object:** Sarvam left it out and kept leaving it out when told it was missing, so runs with a good diagnosis failed. Fields the model must fill have to be flat and in the schema's `required` list.
- **Symbol IDs:** the graph-guided agent often gave `<module>:<name>`, which the backend did not recognize; 7 of its 12 misses were this bug. In 4 runs, 2 per agent, the field was blank for the property `OrderItem.subtotal`.
- In the final runs the first code evidence would have been right in 12 of 18 for both agents, so the field is the better pointer. Every function named there exists in the graph (`verified`).

### Fixes

2026-12-13, `sarvam-105b`, 6 code bugs × 3 runs, commit `6b49757`, file [`20261213T131500Z-fix.json`](../../backend/evals/results/20261213T131500Z-fix.json). Shares are out of all 18 runs:

| | |
|---|---|
| Coding agent started (report passed the gate) | 18/18 |
| Ready for review (own tests passed, regression test proven) | 15/18 (83%) |
| **Fix success: hidden test passes** | **15/18 (83%)** |
| Existing tests pass | 15/18 (83%) |
| Given up, although the code passes both | 3 |
| Test runs per fix, mean | 1.7 |
| Tokens per fix, mean; p50 / p95 | 93,209; 85,174 / 254,977 |
| Latency per fix, p50 / p95 | 36.2 s / 65.1 s |
| Root cause of these runs: function | 17/18 |

- **Every fix that reached the review was right**, and so was the code of the three that did not (`checkout-oversell` twice, `order-item-subtotal` once): the agent could not get its own regression test to pass in three runs.
- **In two of those three the agent could not see why.** It gets the end of pytest's output, and the lab's captured logs push the failed assertion out of it. Leaving captured output out is the first thing to try; it has not been tried.
- **The results vary a lot.** Four finished runs of the same agent within the hour before (one `login-unknown-email` as a trial, three `cart-missing-return` in a run that was cut off) all ended without a reviewable fix, although the code was right each time (the login fix was only read, not run against its hidden test). They are not in the table. With them it is 15 of 22. The cause is unknown; code and prompts were the same.
- One `product-list-swapped-return` fix changed the endpoint instead of the service. It passes, but contradicts the service's return type: a human would have to notice that.
- **Cost** at the prices above: about ₹18.7 for the 18 fixes (1,551,823 in / 125,947 out), without the investigations.
- The limits of the investigation evals apply: few runs, planted one-line bugs, one small application.
