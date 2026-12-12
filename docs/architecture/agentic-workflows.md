# Agentic Workflows

Covers the current state and the decided MVP design for investigation execution, the coding agent, LangGraph agents, tools, human approval, observability and the LLM provider abstraction.

## Investigation run (✅ plan Step 8)

`POST /api/v1/investigations/{id}/run` starts the LangGraph agent in the background; see [backend.md](backend.md#investigation-run) for the run's lifecycle and [below](#investigation-agent) for the agent. The earlier rule-based run was removed; its results stay readable in `summary` and `findings`.

## LLM provider abstraction (✅)

`core/llm.py` `get_llm()` (`lru_cache`d) returns a LangChain chat model at `temperature=0`:

| `LLM_PROVIDER` | Class | Key setting |
|---|---|---|
| `sarvam` (default) | `langchain_sarvam.ChatSarvam` | `SARVAM_API_KEY` |
| `openai` | `langchain_openai.ChatOpenAI` | `OPENAI_API_KEY` |

The model comes from `LLM_MODEL` (default `sarvam-105b`). An unknown provider or a missing key raises `ValueError`.

`compute_cost(usage_metadata)` returns the USD cost of one call from `LLM_INPUT_COST_PER_1K` and `LLM_OUTPUT_COST_PER_1K` (both default 0, meaning cost is not tracked). The step recorder and the summaries use it. `call_options(max_tokens, reasoning_effort)` builds the per-call options that summaries and the investigation agent bind (reasoning effort is sent to Sarvam only).

### Provider capability check (✅ 2026-12-11, Step 1)

**Decision: keep Sarvam (`sarvam-105b`) as the MVP provider; no fallback needed.** Verified with live calls in `backend/tests/test_llm.py` (marked `live`, run with `uv run pytest tests/test_llm.py --live -v -s`):

| Capability | Result |
|---|---|
| `bind_tools` tool calling | ✅ Correct tool name and args; a `ToolMessage` round trip produces a final answer with no further tool calls |
| Structured output (`with_structured_output`, default function-calling method) | ✅ Parsed into a Pydantic model with a `Literal` category and bounded confidence, no parsing error |
| `usage_metadata` | ✅ `input_tokens`, `output_tokens`, `total_tokens` on every response |
| Latency | About 0.3–0.9 s per call in the probe |

Observations that matter for later steps:

- Output tokens include the model's reasoning: a single tool call cost about 180 output tokens. Token budgets (Step 8) must count `output_tokens`, not visible text length.
- Text content can start with a newline; strip it before storing.
- The default output cap (2,048 tokens) includes reasoning, so a long reasoning trace leaves empty content with `finish_reason: length`. Step 6 summaries bind `max_tokens` and `reasoning_effort="low"` per call ([knowledge-graph.md](knowledge-graph.md#summaries-step-6)); the investigation agent does the same and asks again after an empty reply.
- Classification depends on the prompt: with a bare one-line prompt, an exploratory probe labelled a `ConnectionRefusedError` as `code`; with the incident details and explicit categories it chose `infrastructure`. The investigation prompt describes the categories; in the evals 26 of 27 were right.

If Sarvam later fails these checks, switch through `LLM_PROVIDER` (OpenAI is already wired) and re-run the live tests.

Keep all model access behind `get_llm()` (or its successor) so the provider can be replaced.

## MVP design (decided 2026-12-11; ✅ [investigation agent](#investigation-agent), [coding agent](#coding-agent) and [observability](#observability), 📋 the rest)

Built in [plan.md](../../plan.md) Steps 7–16. Record any change to these decisions here.

### End-to-end flow

```mermaid
flowchart TD
    E[Incident] --> I[Investigation agent]
    I --> R[Structured report]
    R --> G{category = code<br/>and confidence ≥ threshold?}
    G -->|no| N[status: needs_review<br/>report with suggested actions]
    G -->|yes, status: completed| C[Coding agent]
    C --> V[run_tests in clone]
    V -->|fail, ≤ 2 retries| C
    V --> H[interrupt: human review]
    H -->|reject + comment, rounds ≤ 2| C
    H -->|approve| P[push branch + open PR]
```

### Investigation agent

✅ Implemented in plan Steps 8 and 9. `agents/investigation_agent.py` `build_investigation_graph(tools)`:

```mermaid
flowchart LR
    START((start)) --> agent[agent<br/>LLM with tools]
    agent -->|tool calls| tools[tools<br/>parallel, errors returned]
    tools --> agent
    agent -->|empty reply| agent
    agent -->|no tool calls, or<br/>budget or step limit| write_report[write_report<br/>forced structured report]
    write_report --> END((end))
```

**Tools.** `tools/investigation_tools.py` holds thin `@tool` wrappers over `services/investigation_context.py` `InvestigationContext`, which is read-only and enforces scope and size. The context is bound to one incident, so no tool takes an incident ID and the agent cannot read another incident.

| Tool | Returns | Cap | Tier |
|---|---|---|---|
| `get_incident_events()` | Events with route, status, exception and normalized stack frames; identical events merged with a count | 10 distinct, from the newest 200 | — |
| `find_symbols_for_frames()` | Each stack frame with the overview of the symbol containing it, innermost first | 15 frames | 1 |
| `search_symbols(query)` | Matches from the Neo4j full-text index (name, docstring, summary) | 8 | 1 |
| `get_symbol_overview(symbol_id)` | Signature, docstring, summary, file, line range, route | texts 500 characters | 1–2 |
| `get_neighbors(symbol_id, direction, depth≤2)` | Callers/callees/imports as overviews only, never source | 15 | 1–2 |
| `read_symbol_source(symbol_id)` | Source of one symbol with line numbers | 12,000 characters, whole lines | 3 |
| `grep_repository(query)` | Fallback text search (`evidence_service`) | 10 lines | — |
| `query_metrics()` | Target `up`, requests, 5xx, error rate and p95 latency from the lab Prometheus, before and during the incident and now ([below](#not-code-branch)) | 3 snapshots | — |

An unknown symbol ID is an error, not an empty result. A list tool without results answers "No results": LangGraph passes an empty list through as message content, which Sarvam rejects. Without Neo4j the run continues: the graph tools return an error that points to `grep_repository`.

**Tiered reading.** The prompt and tool design push the agent to start from the stack frames, read overviews (tier 1–2) of the frames and their neighbors, and call `read_symbol_source` only for the few symbols it suspects. Neighbor tools never return source. It is meant to be the main lever on token cost and latency. The [evals](../engineering/testing.md#results) do not confirm that on the lab: a naive grep + whole-file baseline is about as accurate and uses fewer tokens, because the lab's files are very small.

**Limits.** Enforced in the graph, from its own state:

- `INVESTIGATION_TOKEN_BUDGET` (default 60,000): input plus output tokens summed over the LLM calls (estimated from text length if the provider reports no usage). When it is reached, requested tools are not run and the agent must report. The budget limits evidence gathering: the call that crosses it and the report call come on top. The two live runs of Step 8 used 21,000 and 30,000 tokens.
- 20 LLM calls, 8 tool calls per turn, 15 minutes per run.

**Output.** `schemas/investigation.py` `InvestigationReport`, submitted through a forced tool call. An invalid report is sent back with the validation errors, at most 3 attempts in all.

| Field | Meaning |
|---|---|
| `category` | `code` · `infrastructure` · `configuration` · `unknown` |
| `root_cause` | One or two sentences |
| `file_to_change`, `function_to_change` | For `code`: where the defect has to be fixed, which is often not where the exception was raised. Empty for other categories |
| `confidence` | 0–1, the model's own estimate; not calibrated: wrong root causes in the evals had 0.95 or more |
| `evidence[]` | `kind` (`code`/`event`/`metric`), `symbol_id`, `event_id` or `metric` (such as `during_incident.error_rate`), `file`, `line`, `note`. |
| `suggested_actions[]` | Short actionable steps |

**Function to change.** ✅ 2026-12-12. This is what the coding agent (Step 12) should start from, not the evidence. The backend looks the name up in that file in the graph (`GraphQueryService.find_symbol_named`; a plain name, `Class.method` or a whole symbol ID) and stores `report.function_to_change` as `{file, function, symbol_id, verified}`. It is `null` for other categories and in older reports. An unknown name is kept with `verified: false`, and a blank field never rejects a report. The two fields the LLM fills are flat and required, because Sarvam skips optional nested ones ([evals](../engineering/testing.md#history-the-function-to-change)). The confidence gate does not look at them.

**Evidence check.** The backend looks up every cited symbol (in the graph, at that file and line) and event (of this incident), and checks that a cited metric was returned to the agent in this run, and stores the result as `verified`. For metrics it also stores the `value` Prometheus reported. This catches invented and mistyped references. It does not confirm the `note`, which stays the LLM's claim. The stored report also has `stop_reason`: `finished`, `token_budget` or `step_limit`.

**Variants.** `investigation_service.AgentSetup` replaces the metrics source, the tools and the system prompt of a run. Only the evals use it: fixture metrics, and the naive baseline, which swaps `PROMPT_STEPS`, the part of the prompt that names the tools.

**Errors.** Tool errors go back to the agent as tool messages. LLM errors are retried twice with backoff, then the run fails.

<a id="not-code-branch"></a>**Not-code branch.** ✅ Step 9. The prompt makes the agent decide from the exception type and message first: errors from a dependency or about a setting point outside the code and lead to `query_metrics`; errors such as `AttributeError` lead to the source without metrics. `services/metrics_service.py` `PrometheusMetrics` reads the metrics with fixed PromQL for one scrape job (`PROMETHEUS_JOB`); the agent passes no arguments.

- Each snapshot covers 5 minutes: up to the incident's creation, up to 30 s after its newest event (the event is sent before its request is counted and scraped), and now. An investigation started late therefore still sees the incident.
- Counts do not use `increase()`: the first 5xx of a route creates a new series that starts at 1, which `increase()` reports as 0.
- `null` means no data; an unreachable Prometheus or an unknown job is an error that says it proves nothing about the service.
- Limits: p95 is capped by the lab's largest histogram bucket (10 s), and requests still hanging are not counted. All metrics are for the whole service, not per route.

**Confidence gate.** ✅ Step 9. `investigation_service.passes_remediation_gate`: only `category == code`, `confidence ≥ REMEDIATION_MIN_CONFIDENCE` (default 0.7) and `stop_reason == finished` may continue to the coding agent; the run then ends as `completed`. Every other report ends as `needs_review`, including infrastructure and configuration ones, where a human has to act; a human can still start remediation of a `code` report manually. `stop_reason` counts because in Step 8's check a run cut off by its budget blamed the wrong function with confidence 0.7. The [coding agent](#coding-agent) is started through this function, not by the status `completed`, because runs from before Step 9 are `completed` without having passed it.

### Coding agent

✅ Implemented in plan Step 12, up to the stored diff. `services/remediation_service.py` runs it as a background task: `running` → `awaiting_review` or `failed`. Nothing is committed or pushed; that follows approval in Step 13.

```mermaid
flowchart LR
    START((start)) --> agent[agent<br/>LLM with tools]
    agent -->|tool calls| tools[tools<br/>one after the other]
    tools -->|tests passed or<br/>3 runs used| END((end))
    tools --> agent
    agent -->|no tool calls,<br/>budget or step limit| validate[validate<br/>runs the tests]
    validate -->|not passed, limits left| agent
    validate --> END
```

**Start.** Automatically after an investigation whose report passes `passes_remediation_gate`, or by a human through `POST /investigations/{id}/remediations` for any `code` report. Other categories are refused: there is no code to fix. An investigation has at most one remediation that is not `failed`, enforced by a partial unique index. The agent is off unless `WORKSPACE_DIR` and `LAB_TEST_DATABASE_URL` are configured.

**Workspace.** `services/workspace.py` `Workspace`: `git clone --no-hardlinks` of the lab checkout's last commit into `WORKSPACE_DIR/<remediation-id>`, on a new branch `incidentops/fix-<short-id>`, then `uv sync --frozen` into the clone's own `.venv`. The clone's `origin` (the local checkout) is removed, so nothing can be pushed to it. The checkout is only read, also by git (`--no-optional-locks`). If the function to change is in a file with uncommitted changes, the run fails with that message, because the clone would hold other code than the investigated one. Workspaces are kept, Step 13 pushes from them; delete old ones by hand.

**Input.** The incident and its events, the report (root cause, function to change, evidence, suggested actions) and the list of existing test files.

**Tools** (`tools/remediation_tools.py`). There is no shell tool.

| Tool | Does |
|---|---|
| `get_symbol_overview(symbol_id)` | Overview from the graph, as of the last ingestion |
| `read_symbol_source(symbol_id)` | Current source from the workspace, found by name, because edits move the graph's line numbers |
| `read_file(path)` | A whole file, up to 40,000 characters |
| `write_file(path, content)` | Creates or replaces a whole Python file |
| `run_tests()` | Runs the whole suite; returns counts and the end of pytest's output |

**Guardrails, enforced in the service layer:**

- Paths are checked part by part (no `..`, hidden names, drive letters or streams) and resolved, so links and Windows letter case do not get around the rules.
- Only `.py` files can be written: no build, CI or settings files. An existing file must have been read completely before it is replaced, and content that does not parse is refused.
- At most `REMEDIATION_MAX_FILES` (default 5) files.
- Existing test files, including `conftest.py`, cannot be changed. New files in the tests must be named `test_*.py`.
- `run_tests` refuses to run before there are both a fix and a new test file. At most 3 runs; without a change since the last run its result is returned again.
- The tests passed only if pytest succeeds **and** every new test file has a test that ran and passed, read from pytest's JUnit report. A skipped or never collected regression test does not count.
- **The regression test must fail without the fix** (2026-12-12). After a passing suite the backend puts the changed code files back to `base_commit`, runs only the new test files, and restores the fix. Each new test file needs a test that passes with the fix and fails without it; otherwise the run counts as failed and the agent gets the reason. A file that cannot be imported without the fix does not count, because a test of any new helper would "fail" that way. Both runs are one attempt. This proves that the test depends on the fix, not that it repeats the incident; a human still has to read it.
- Git is asked which files changed. Anything not written through `write_file`, for example by a test, fails the run.
- `REMEDIATION_TEST_TIMEOUT_SECONDS` (300) per test run, after which the whole process tree is killed; `REMEDIATION_TOKEN_BUDGET` (250,000, checked like the investigation budget); 30 LLM calls; one hour in all.
- The test database must have `test` in its name, because the lab's suite deletes its data. Test runs of all remediations take turns on it.

**No sandbox.** `run_tests` executes code the model wrote, with the rights of the API process: it can reach the network and read or change files outside the workspace. The commands get a minimal environment without IncidentOps' keys and database URL, but a test could still read them from `.env`. Acceptable for a local demo on an own repository; run the tests in a container before using this on anything else.

**Result.** `remediations` stores the diff against `base_commit`, the last test results, the number of test runs and the usage. A failed run keeps the diff and results it got to. The backend runs the tests itself if the model stops without a passing run, so the status never rests on the model's word.

**Decisions from the live runs:**

- *Blank lines.* Sarvam drops blank lines when it repeats a file, which turned a one-line fix into a diff of the whole file. `keep_blank_lines` restores them around unchanged lines. The diffs after that contained only the fix.
- *Token budget.* Every call sends the files read so far again (10,000 to 20,000 tokens per call on the lab). One run used up 150,000 tokens before its third test run; the one that needed all three used 197,688. Hence 250,000.
- *Tools run one after the other*, unlike in the investigation agent: a test run must see the files written before it in the same reply.

### Human approval

- The remediation graph uses a **LangGraph Postgres checkpointer** and pauses with `interrupt` after validation. A paused run survives API restarts.
- `approve` or `reject` (with a comment) is recorded in the `approvals` table, then the graph resumes.
- **Reject with comment:** the comment goes to the coding agent, which revises; at most 2 review rounds.
- **Approve:** the push service first checks that an approval record exists for this remediation, then pushes the branch and opens a PR through the GitHub API (`GITHUB_TOKEN`, `LAB_REPO`). It never pushes to the default branch, never merges and never deploys. CI on the lab runs on the PR.

### Observability

✅ Implemented in plan Step 7. `services/step_recorder.py` `StepRecorder` is a LangChain callback handler that writes one `agent_steps` row per LLM call and per tool call: kind, name, truncated input/output, tokens in/out, cost (from `LLM_INPUT_COST_PER_1K`, `LLM_OUTPUT_COST_PER_1K`), latency and error ([data-model.md](data-model.md#current-schema)). Attach it to any graph run:

```python
recorder = StepRecorder(session_factory, RUN_INVESTIGATION, investigation_id)
await graph.ainvoke(state, config={"callbacks": [recorder]})
```

- **Used by:** ingestion summaries (`run_type` `summary`, run ID = ingestion ID). Also by the investigation agent and the coding agent (`run_type` `remediation`). `run_usage` sums a run's tokens and cost. `GET /api/v1/investigations/{id}/steps` and `GET /api/v1/remediations/{id}/steps` return the traces.
- **When:** each row is committed as its call ends, so a running trace can be polled. `seq` is the order in which calls started; a recorder on a resumed run continues the numbering. A call cut off by a process crash leaves only a gap.
- **Never breaks the run:** a step that cannot be stored is logged and dropped. The token budget therefore counts usage from the graph state, not from these rows.
- **Truncation:** input and output are cut to 4,000 characters in the middle, keeping the system prompt and the newest messages.
- **Errors:** raised errors are recorded even when the graph turns them into tool messages. A call to a tool that does not exist never runs, so it has no tool step; it is visible in the LLM step's output.

The evals (Step 10) read tokens and tool calls from these rows; aggregates will feed the metrics API (Step 11).

### Open items to verify early

- ~~Sarvam support for `bind_tools`, structured output and `usage_metadata`~~ ✅ verified 2026-12-11 (see above).
- ~~Whether the lab test suite runs reliably from a fresh clone~~ ✅ 2026-12-12 (Step 12): 48 tests pass after `uv sync --frozen` in 22 to 28 s on Windows.
