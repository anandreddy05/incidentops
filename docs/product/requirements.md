# Requirements

Derived from the root [README.md](../../README.md) and the MVP scope decision of 2026-12-11. IDs are used by [capabilities.md](capabilities.md), [plan.md](../../plan.md) and the [roadmap](../engineering/implementation-roadmap.md). This page lists *what* is required; status lives in [capabilities.md](capabilities.md).

**Scope column:** **MVP** = built in [plan.md](../../plan.md) (step number given) · **Later** = deferred, see [roadmap](../engineering/implementation-roadmap.md#deferred-work-post-mvp-backlog).

## Functional requirements

### Codebase intelligence (CI)

| ID | Requirement | Scope |
|---|---|---|
| CI-1 | Register a repository and analyze it at a specific revision, read-only | MVP: one repository at HEAD, read-only (Step 5). Revision model: Later |
| CI-2 | Extract packages, modules, classes, functions/methods with source locations | MVP (exists; Python only) |
| CI-3 | Extract imports, function calls and module dependencies | MVP (exists) |
| CI-4 | Resolve symbols and calls across files; represent ambiguous or unresolved relationships explicitly rather than as facts | MVP (Step 2) |
| CI-5 | Persist results in the shared knowledge graph | MVP (Step 5) |
| CI-6 | Search symbols and retrieve source code with file/line references | MVP as agent tools (Step 5, 8). Public API: Later |
| CI-7 | Explore dependency and call graphs and execution paths | MVP as agent tool `get_neighbors`. UI explorer: Later |
| CI-8 | Change-impact analysis for proposed code changes | Later |
| CI-9 | Natural-language questions about architecture and behaviour, answered with source references | Later |
| CI-10 | Extract docstrings, signatures, decorators and FastAPI routes; content hash per symbol | MVP (Step 3) |
| CI-11 | Short per-symbol summaries for tiered reading, marked as AI-generated and cached by content hash | MVP (Step 6) |

### Incident investigation (INV)

| ID | Requirement | Scope |
|---|---|---|
| INV-1 | Ingest incidents and application telemetry, including exception type and stack frames | MVP (exists for 5xx; stack traces Step 4) |
| INV-2 | Correlate runtime events with application components in the graph | MVP (Steps 4, 8) |
| INV-3 | Retrieve relevant source code, dependencies and architectural context, reading cheap first (signature/docstring → summary → source) | MVP (Step 8) |
| INV-4 | Generate root-cause hypotheses, each linked to supporting evidence | MVP (Step 8) |
| INV-5 | Investigate using specialized tools and agents | MVP (Step 8) |
| INV-6 | Evaluate findings and refine hypotheses | MVP via evals (Step 10). Self-refinement loop: Later |
| INV-7 | Produce structured investigation reports with recommended remediation | MVP (Steps 8–9) |
| INV-8 | Classify each incident as `code`, `infrastructure`, `configuration` or `unknown`, using exception data and metrics | MVP (Steps 8–9) |
| INV-9 | Confidence gate: only confident code incidents continue to remediation; others go to `needs_review` | MVP (Step 9) |
| INV-10 | Per-investigation token budget; the agent finalizes when it is reached | MVP (Step 8) |

### Code remediation (REM)

| ID | Requirement | Scope |
|---|---|---|
| REM-1 | Generate code-change proposals from investigation findings | MVP (Step 12) |
| REM-2 | Identify affected files, functions and dependencies via the graph | MVP (Step 12) |
| REM-3 | Produce reviewable patches / Git diffs with reasoning and evidence | MVP (Step 12) |
| REM-4 | Run tests in an isolated clone (never the target checkout); report results | MVP (Step 12) |
| REM-5 | Support engineer-reviewed refinement and approval | MVP (Step 13) |
| REM-6 | Write a regression test for each fix | MVP (Step 12) |
| REM-7 | On rejection with feedback, revise the proposal (bounded number of rounds) | MVP (Step 13) |
| REM-8 | After recorded approval only: push a branch and open a pull request; never push to the default branch, merge or deploy | MVP (Step 13) |
| REM-9 | CI on the target repository runs on that pull request | MVP (Step 14, lab change) |

### Knowledge graph (KG)

| ID | Requirement | Scope |
|---|---|---|
| KG-1 | Represent repositories, revisions, files, modules, classes, functions | MVP without revisions (Step 5) |
| KG-2 | Model imports, calls, dependencies and application relationships | MVP (Step 5) |
| KG-3 | Preserve source locations, evidence, provenance and confidence | MVP (Step 5) |
| KG-4 | Distinguish deterministic facts from AI-inferred information | MVP (Steps 5–6) |
| KG-5 | Link incidents and runtime evidence to components | MVP by reference: evidence in Postgres stores graph symbol IDs (Step 8) |
| KG-6 | Support traversal and contextual retrieval | MVP (Step 5) |

### Workflow and human-in-the-loop (HITL)

| ID | Requirement | Scope |
|---|---|---|
| HITL-1 | Structured agent workflows with controlled tool execution | MVP (Steps 8, 12) |
| HITL-2 | Timeouts, retries, failure handling | MVP (Steps 8, 12) |
| HITL-3 | Persist and recover investigation state | MVP (Steps 8, 13) |
| HITL-4 | Human review/feedback at investigation, root-cause, remediation and validation stages | MVP at remediation review (Step 13). Earlier stages: Later |
| HITL-5 | Approval checkpoints that pause and resume workflows | MVP (Step 13) |
| HITL-6 | Execution history and audit trail | MVP via `agent_steps` and `approvals` (Steps 7, 13) |

### Evaluation and metrics (EVAL)

| ID | Requirement | Scope |
|---|---|---|
| EVAL-1 | Scenario set of planted code bugs and infrastructure failures with known answers | MVP (Step 10) |
| EVAL-2 | Scorecard: category accuracy, root-cause accuracy, tokens, cost, latency p50/p95 | MVP (Step 10) |
| EVAL-3 | Naive baseline (grep + whole files) compared with graph-guided retrieval | MVP (Step 10) |
| EVAL-4 | Fix success measured with hidden tests the agent never sees | MVP (Step 15) |
| EVAL-5 | Metrics summary API: per-run and aggregate tokens, cost, latency, outcomes | MVP (Step 11) |

### Dashboard (UI)

| ID | Requirement | Scope |
|---|---|---|
| UI-1 | Architecture, dependency and call graph visualization | Later (optional: visited-nodes view in Step 11) |
| UI-2 | Source-code exploration | Later (evidence snippets in MVP) |
| UI-3 | Incident management, investigation timelines, hypothesis/evidence inspection | MVP (Step 11) |
| UI-4 | Agent execution monitoring | MVP (Step 11) |
| UI-5 | Diff, validation result, approval and audit views | MVP (Step 16) |

## Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 | **Safety:** repository analysis never writes to the target repository; no automatic production changes; repository changes require explicit human authorization. The coding agent works only in a separate clone and pushes only an approved branch |
| NFR-2 | **Traceability:** every finding, hypothesis and graph relationship has provenance (source, location, deterministic vs inferred, confidence). Revision identity: Later |
| NFR-3 | **Controlled autonomy:** agents use only explicitly defined tools; permissions and limits are enforced by the backend, not by prompts |
| NFR-4 | **Reliability:** long-running work survives failures; failures are recorded, not silent; paused approvals survive restarts |
| NFR-5 | **Observability:** agent decisions, tool calls, tokens, cost, latency, retries and errors are inspectable |
| NFR-6 | **Provider independence:** LLM access goes through an abstraction; Sarvam is the initial provider |
| NFR-7 | **Testability:** each capability has automated tests and measurable outcomes |
| NFR-8 | **Availability of intake:** incident/telemetry ingestion is not blocked by non-essential subsystems such as Neo4j (fixed in plan Step 0) |
| NFR-9 | **Security:** no secrets in code, logs or docs; secrets via environment configuration |
| NFR-10 | **Cost and latency:** context is chosen through the graph with tiered reading; every agent run has a token budget; cost and latency are measured |
