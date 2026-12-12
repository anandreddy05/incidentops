# Agentic Workflows

Covers the current state and the decided MVP design for investigation execution, the coding agent, LangGraph agents, tools, human approval, observability and the LLM provider abstraction.

## Current investigation path (✅ rule-based)

The only investigation that runs is `services/investigation_service.py` `run_investigation`, called by `POST /api/v1/investigations/{id}/run`. It is deterministic and makes no LLM calls; see [backend.md](backend.md#investigation-run). It never produces a root cause. In real data inspected on 2026-12-10, neither stored investigation contained source-code evidence.

## LangGraph agent (🔌 present but not integrated)

`agents/investigation_agent.py` `build_investigation_graph()` compiles a ReAct-style loop:

```mermaid
flowchart LR
    START((start)) --> agent[agent<br/>LLM with bound tools<br/>+ SYSTEM_PROMPT]
    agent -->|tool calls| tools[ToolNode]
    tools --> agent
    agent -->|no tool calls| END((end))
```

- **System prompt:** SRE investigator; separate facts from hypotheses; never invent evidence; never modify code, databases or production; never execute remediation.
- **Tools:** only `tools/source_code_tools.py` `search_repository(query)` → `evidence_service.search_source_code` (grep, max 10 results).
- **State:** `agents/state.py` `InvestigationState` — `messages` (with `add_messages`), `investigation_id`, `incident_id`, `incident_context`, `evidence`, `final_report`. Only `messages` is used.
- **Not wired:** no API or service calls `build_investigation_graph()`. `tools/telemetry_tools.py` `get_incident_context(db, incident_id)` is a plain function, not a tool, and unused.
- **No checkpointer, no interrupts, no timeouts/retries, no persistence of runs.** LLM and tool calls are recorded when the graph is invoked with a `StepRecorder` ([Observability](#observability)).
- **Runs end to end** with a fake LLM (`test_step_recorder.py`) and, once on 2026-12-12, live with Sarvam. The quality of its answers is not evaluated.

## LLM provider abstraction (🔌)

`core/llm.py` `get_llm()` (`lru_cache`d) returns a LangChain chat model at `temperature=0`:

| `LLM_PROVIDER` | Class | Key setting |
|---|---|---|
| `sarvam` (default) | `langchain_sarvam.ChatSarvam` | `SARVAM_API_KEY` |
| `openai` | `langchain_openai.ChatOpenAI` | `OPENAI_API_KEY` |

The model comes from `LLM_MODEL` (default `sarvam-105b`). An unknown provider or a missing key raises `ValueError`.

`compute_cost(usage_metadata)` returns the USD cost of one call from `LLM_INPUT_COST_PER_1K` and `LLM_OUTPUT_COST_PER_1K` (both default 0, meaning cost is not tracked). The step recorder and the summaries use it.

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
- The default output cap (2,048 tokens) includes reasoning, so a long reasoning trace leaves empty content with `finish_reason: length`. Step 6 summaries bind `max_tokens` and `reasoning_effort="low"` per call ([knowledge-graph.md](knowledge-graph.md#summaries-step-6)); the agents (Step 8) need the same care.
- Classification depends on the prompt: with a bare one-line prompt, an exploratory probe labelled a `ConnectionRefusedError` as `code`; with the incident details and explicit categories it chose `infrastructure`. The investigation prompt (Steps 8–9) must describe the categories, and evals (Step 10) measure this.

If Sarvam later fails these checks, switch through `LLM_PROVIDER` (OpenAI is already wired) and re-run the live tests.

Keep all model access behind `get_llm()` (or its successor) so the provider can be replaced.

## MVP design (decided 2026-12-11, 📋 not implemented except [observability](#observability))

Built in [plan.md](../../plan.md) Steps 7–16. Record any change to these decisions here.

### End-to-end flow

```mermaid
flowchart TD
    E[Incident] --> I[Investigation agent]
    I --> R[Structured report]
    R --> G{category = code<br/>and confidence ≥ threshold?}
    G -->|no| N[status: completed or needs_review<br/>report with suggested actions]
    G -->|yes| C[Coding agent]
    C --> V[run_tests in clone]
    V -->|fail, attempts ≤ 2| C
    V --> H[interrupt: human review]
    H -->|reject + comment, rounds ≤ 2| C
    H -->|approve| P[push branch + open PR]
```

### Investigation agent (MVP design)

A LangGraph tool-calling loop (the existing `build_investigation_graph` evolves into it) with a forced finalize step.

**Tools.** All are thin `@tool` wrappers over services. They are read-only and size-capped in the service, not by the prompt.

| Tool | Returns | Tier |
|---|---|---|
| `get_incident_events(incident_id)` | Events with exception type, message, normalized stack frames | — |
| `find_symbols_for_frames(incident_id)` | Graph symbols containing each frame's file and line | 1 |
| `search_symbols(query)` | Matches from the Neo4j full-text index (name, docstring, summary) | 1 |
| `get_symbol_overview(symbol_id)` | Signature, docstring, summary, file, line range, route | 1–2 |
| `get_neighbors(symbol_id, direction, depth≤2)` | Callers/callees/imports as overviews only, never source | 1–2 |
| `read_symbol_source(symbol_id)` | Full source of one symbol, capped in characters | 3 |
| `grep_repository(query)` | Fallback text search (existing `evidence_service`) | — |
| `query_metrics(service)` | Error rate, p95 latency, target `up` from the lab Prometheus | — |

**Tiered reading.** The prompt and tool design push the agent to start from the stack frames, read overviews (tier 1–2) of the frames and their neighbors, and call `read_symbol_source` only for the few symbols it suspects. Neighbor tools never return source. This is the main lever on token cost and latency; evals compare it with a naive grep + whole-file baseline.

**Token budget.** `INVESTIGATION_TOKEN_BUDGET` (setting). After each LLM call the graph sums `usage_metadata`. When the budget is reached, the graph routes to a finalize node that asks for the report with the evidence gathered so far.

**Output.** A Pydantic model, produced by structured output (or a `submit_report` tool if the provider lacks structured output):

| Field | Meaning |
|---|---|
| `category` | `code` · `infrastructure` · `configuration` · `unknown` |
| `root_cause` | One or two sentences |
| `confidence` | 0–1 |
| `evidence[]` | `kind` (`code`/`event`/`metric`), `symbol_id` or `event_id`, `file`, `line`, `note` |
| `suggested_actions[]` | Short actionable steps |

**Not-code branch.** Exception types such as `ConnectionRefusedError`, `OperationalError` or timeouts, plus Prometheus signals (target down, latency spike), point to `infrastructure` or `configuration`. Such reports end the flow with suggested actions.

**Confidence gate.** Only `category == code` and `confidence ≥ REMEDIATION_MIN_CONFIDENCE` (default 0.7) continue to the coding agent. A code-category report below the threshold gets status `needs_review`; a human can still start remediation manually.

**Execution.** Runs as a background task, not inside the HTTP request. Status `pending → running → completed | needs_review | failed`, with `error` recorded. At startup, investigations left in `running` are marked `failed` with `interrupted`. Tool errors are returned to the agent as tool messages; LLM errors are retried twice with backoff, then the run fails.

### Coding agent (MVP design)

**Workspace.** `git clone` of the lab into `WORKSPACE_DIR/<remediation-id>`, on a new branch `incidentops/fix-<short-id>`. The developer's local lab checkout is never touched.

**Tools.** `get_symbol_overview`, `read_symbol_source`, `read_file`, `write_file`, `run_tests`. There is no shell tool.

**Guardrails, enforced in the service layer:**

- Every path is resolved and must stay inside the workspace.
- At most `REMEDIATION_MAX_FILES` (default 5) files changed.
- Existing test files cannot be edited or deleted; new test files are allowed. Every fix must add a regression test.
- `run_tests` runs one fixed command (the lab's pytest) with a timeout. The lab tests need the lab's test Postgres (host port 5434).
- Step limit and token budget, as in the investigation agent.

**Loop.** Write fix + regression test → `run_tests` → on failure, retry with the output, at most 2 attempts → produce `git diff` and the test summary → pause for review.

### Human approval

- The remediation graph uses a **LangGraph Postgres checkpointer** and pauses with `interrupt` after validation. A paused run survives API restarts.
- `approve` or `reject` (with a comment) is recorded in the `approvals` table, then the graph resumes.
- **Reject with comment:** the comment goes to the coding agent, which revises; at most 2 review rounds.
- **Approve:** the push service first checks that an approval record exists for this remediation, then pushes the branch and opens a PR through the GitHub API (`GITHUB_TOKEN`, `LAB_REPO`). It never pushes to the default branch, never merges and never deploys. CI on the lab runs on the PR.

### Observability

✅ Implemented in plan Step 7. `services/step_recorder.py` `StepRecorder` is a LangChain callback handler that writes one `agent_steps` row per LLM call and per tool call: kind, name, truncated input/output, tokens in/out, cost (from `LLM_INPUT_COST_PER_1K`, `LLM_OUTPUT_COST_PER_1K`), latency and error ([data-model.md](data-model.md#current-schema)). Attach it to any graph run:

```python
recorder = StepRecorder(session_factory, RUN_INVESTIGATION, investigation_id)
graph.invoke(state, config={"callbacks": [recorder]})
```

- **Used by:** ingestion summaries (`run_type` `summary`, run ID = ingestion ID). The investigation agent attaches it in Step 8 and remediation in Step 12. `GET /api/v1/investigations/{id}/steps` returns an investigation's trace.
- **When:** each row is committed as its call ends, so a running trace can be polled. `seq` is the order in which calls started; a recorder on a resumed run continues the numbering. A call cut off by a process crash leaves only a gap.
- **Never breaks the run:** a step that cannot be stored is logged and dropped. The token budget (Step 8) must therefore count usage from the graph state, not from these rows.
- **Truncation:** input and output are cut to 4,000 characters in the middle, keeping the system prompt and the newest messages.
- **Errors:** raised errors are recorded even when the graph turns them into tool messages. A call to a tool that does not exist never runs, so it has no tool step; it is visible in the LLM step's output.

Aggregates will feed the metrics API (Step 11) and the evals (Step 10).

### Open items to verify early

- ~~Sarvam support for `bind_tools`, structured output and `usage_metadata`~~ ✅ verified 2026-12-11 (see above).
- Whether the lab test suite runs reliably from a fresh clone against the lab test database (Step 12).
