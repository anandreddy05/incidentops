# Knowledge Graph (Neo4j)

**Responsibility (README):** the single shared application knowledge graph used by both codebase intelligence and incident investigation, with graph traversal and contextual retrieval. Separate graphs for these capabilities are not allowed.

## Current state

| Item | Status |
|---|---|
| Service | ✅ `neo4j:5.26.35-community` in `docker-compose.yml`, ports 7474 (HTTP) and 7687 (Bolt), volumes for data and logs |
| Driver | ✅ `core/neo4j.py` `Neo4jConnection` (async `neo4j` driver), connected in app lifespan if available. Optional: check `is_connected` before use |
| Usage | ✅ `/health`, repository ingestion (`POST /api/v1/repositories/ingest`) and `GraphQueryService` (plan Step 5) |
| Schema, constraints, indexes | ✅ Created idempotently by `graph/writer.py` `ensure_schema` before every write |
| Writers / queries | ✅ `graph/builder.py` (analysis → rows, pure), `graph/writer.py` (replace subgraph), `graph/queries.py` (agent queries) |
| Search | ✅ Full-text index `symbol_text`; vector index deferred |
| Summaries | ✅ Step 6: `summary` on every Function/Class node and on non-empty File nodes, from a docstring or the LLM, cached in Postgres by `source_hash` (see [Summaries](#summaries-step-6)) |
| Contents | `incidentops-lab` ingested 2026-12-11 (see [Measured](#measured-on-incidentops-lab)) |

## Requirements the graph must satisfy

From [requirements.md](../product/requirements.md#knowledge-graph-kg):

- Entities: repositories, revisions, files, modules, classes, functions.
- Relationships: imports, calls, dependencies, application relationships (for example, HTTP route → handler).
- Every relationship carries **source location**, **evidence**, **provenance** and **confidence**.
- **Deterministic** (Tree-sitter-derived) facts are distinguishable from **AI-inferred** information.
- **Ambiguous** relationships are represented as candidates, never as confirmed facts.
- **Revision awareness:** facts belong to a specific repository revision (deferred; the MVP uses one snapshot at HEAD).
- Incidents and runtime evidence link to components.

## MVP schema (decided)

Decided 2026-12-11 for [plan.md](../../plan.md) Steps 5–6. ✅ Implemented in Steps 5 and 6. These answer the earlier open questions for the MVP; revision support is deferred ([roadmap](../engineering/implementation-roadmap.md#deferred-work-post-mvp-backlog)).

**Purpose in the MVP:** give the agents a cheap way to choose code. A stack frame maps to a Function node; its neighbors and their summaries tell the agent which few functions are worth reading in full.

### Nodes

| Label | Key (`id`) | Main properties |
|---|---|---|
| `Repository` | repository name: the checkout's directory name (for example `incidentops-lab`) | `name`, `path` (absolute local checkout), `ingested_at`, `commit_sha` (recorded, not used for identity) |
| `File` | `<repo>:<repo-relative POSIX path>` | `repository`, `path`, `module` (null outside source roots), `docstring` (module docstring), `source_hash` (SHA-256 of the file), `has_parse_errors`; summary properties as below, absent for empty modules |
| `Class` | `<repo>:<module>:<qualified_name>` | `repository`, `symbol_id` (canonical, without `<repo>:`), `name`, `qualified_name`, `search_name`, `module`, `file`, `start_line`, `end_line` (the `def`/`class` line to the end; decorators excluded), `signature`, `docstring`, `decorators`, `source_hash`, `shadowed`; `summary`, `summary_source` (`docstring`/`llm`), `summary_source_hash`, `summary_model` (LLM only) |
| `Function` | `<repo>:<module>:<qualified_name>` | as `Class`, plus `is_method`, `is_async`, `routes` (list of `"METHOD /path"` strings for FastAPI handlers, same-file router prefix only) |

Every node except `Repository` carries `repository`, which scopes deletes and queries. `search_name` is the qualified name split into lower-case words (`OrderService.create_order` → `order service create order`), because the full-text analyzer keeps `create_order` as one token.

The symbol ID without the `<repo>:` prefix (`<module>:<qualified_name>`) is the canonical symbol ID used in Postgres evidence.

### Relationships

| Type | From → To | Properties |
|---|---|---|
| `CONTAINS` | Repository → File | — |
| `DEFINES` | File → Class/Function; Class → Function (methods, nested classes); Function → Function/Class (nested definitions) | — |
| `IMPORTS` | File → File, one per pair | `line` (first import statement), `names` (imported names or modules), `source: "static"` |
| `CALLS` | Function → Function/Class, one per pair | `file`, `line` (first call site), `lines` (all call sites), `source: "static"`, `confidence: 1.0`. A call to a Class is an instantiation |

Imports of modules outside the repository and module-level calls (no calling function) are not edges.

### Decisions

1. **Identity:** repository-relative POSIX paths and module-qualified names (fixes B1, plan Step 2; ✅ implemented in the analyzer as `Symbol.id`). Files outside source roots use `<file path>:<qualified_name>`. **Redefinitions** in one scope (`SymbolIndex.duplicate_ids`, [code-intelligence.md](code-intelligence.md#symbol-identity)): the **last** definition gets the canonical ID, because that is the one Python binds; earlier ones get `<canonical>@L<start_line>` and `shadowed: true`, so stack frames landing in them still map to a node. Calls to a redefined name are ambiguous in the analyzer and get no `CALLS` edge. Decided in Step 5.
2. **Revisions:** one snapshot per repository (HEAD). Re-ingest deletes and rewrites the repository's subgraph in one write transaction, so it is idempotent and readers never see a half-written graph. Revision-aware graphs: Later. Because the subgraph is rewritten, node properties not derived from source (Step 6 summaries) must be restored from a cache keyed by `source_hash` on every ingest.
3. **Provenance:** properties on relationships (`source`, `line`, `confidence`). Every MVP edge is `source: "static"` (from Tree-sitter).
4. **Ambiguity:** unresolved or multi-candidate calls are **not** written as `CALLS` edges. The analyzer keeps their `unresolved_reason` and `candidates` as hints; the agent falls back to `grep_repository` for those.
5. **Runtime links:** incidents and events stay in Postgres. Investigation evidence stores canonical symbol IDs; incidents are not mirrored into Neo4j.
6. **Semantic layer:** summaries are node properties with `summary_source: "docstring" | "llm"` and the `source_hash` they were made from. A summary is regenerated only when `source_hash` changes. No embeddings in the MVP: a Neo4j **full-text index** over `name`, `docstring` and `summary` serves `search_symbols`. The Neo4j vector index is the next step only if evals show search misses.

### Constraints and indexes

- Uniqueness constraint on `id` for each label (`repository_id`, `file_id`, `class_id`, `function_id`).
- Full-text index `symbol_text` on `Class` and `Function` (`name`, `search_name`, `docstring`, `summary`).
- Range indexes on `Function.file` and `Class.file` for frame-to-symbol lookup (file + line within `start_line..end_line`), and on `repository` for `File`, `Class`, `Function` (scoped deletes and counts).

### Queries the agents need

✅ `graph/queries.py` `GraphQueryService(driver, repository)`. Takes and returns canonical symbol IDs (the `<repo>:` prefix is internal). Results are overview dicts (`kind`, `symbol_id`, location, `signature`, `docstring`, `summary`, `routes`, …), never source, except `get_source`. All queries run as read transactions.

| Service function | Use |
|---|---|
| `find_symbol_at(file, line)` | Stack frame → innermost Function/Class (smallest line span). `None` for module-level lines |
| `search_symbols(text, limit ≤ 100)` | Full-text search; text is Lucene-escaped and identifier words are added (`checkout_order` → `checkout_order checkout order`) |
| `get_overview(symbol_id)` | Tier 1–2 reading |
| `get_neighbors(symbol_id, direction, depth ≤ 2, limit ≤ 100)` | `callers`/`callees`: overviews with `distance` (shortest path) and `lines` (call sites of the last hop), nearest first. `imports`/`imported_by`: files of the symbol's file |
| `get_source(symbol_id)` | Tier 3: read the symbol's lines from the checkout at `Repository.path` (read-only; paths outside the repository are refused). Reads the current file, which may differ from the ingested revision |

## Summaries (Step 6)

✅ `services/summary_service.py` `Summarizer`, called by ingestion between `build_graph` and `write_graph`, so the graph is never written without them. Per Class, Function and File node, in order:

1. **Docstring**, if its first paragraph has at least 4 words: that paragraph on one line, `summary_source: "docstring"`. Source-derived, no LLM.
2. **Cache** hit in Postgres `code_summaries` for `(kind, source_hash)`: `summary_source: "llm"`, no call.
3. **LLM** (`get_llm()`): one or two sentences, at most 50 words, saying what the code does and its side effects. Functions and classes are prompted with their source (cut to `SUMMARY_MAX_SOURCE_CHARS`, default 4,000); modules with their docstring and the signatures and summaries of their top-level definitions (at most 40), so modules run after symbols and never send whole files. Output is cleaned (reasoning tags, markdown, quotes removed, at most 400 characters) and cached.

Every summarized node also gets `summary_source_hash` (the `source_hash` it was built from, so a stale summary is detectable) and, for LLM summaries, `summary_model`. LLM summaries are AI-inferred and marked as such; they are never used as facts by graph queries. Empty modules (no docstring, no definitions) get no summary and no call.

Calls run `SUMMARY_CONCURRENCY` at a time (default 4), with call options bound for summaries only: `max_tokens=SUMMARY_MAX_TOKENS` (default 8,192) and, on Sarvam, `reasoning_effort=SUMMARY_REASONING_EFFORT` (default `low`). Sarvam's reasoning tokens count against the output cap: with its default cap (2,048) 10 of 189 calls returned empty content (`finish_reason: length`), and with 4,096 and `low` reasoning 2 of 192 still did when reasoning ran away; `low` roughly halved LLM time. Such a call is recorded as `output token limit reached before the answer`. A failed call is retried once after 1 s; if it fails again the node has no summary, nothing is cached and the next ingestion retries it. Without an LLM (`SUMMARIES_ENABLED=false`, or no API key) only docstrings and the cache are used, and the reason is recorded. Each run's counts, tokens, cost and LLM time go in `repository_ingestions.stats.summaries` (`from_docstring`, `from_cache`, `generated`, `failed`, `without_summary`, `llm_calls`, `input_tokens`, `output_tokens`, `cost_usd`, `llm_seconds`, `model`, `error`). Each call is also recorded in `agent_steps` (`run_type` `summary`, `run_id` the ingestion ID).

## Measured on `incidentops-lab`

**Summaries (Step 6), 2026-12-11, `sarvam-105b`, commit `b67aced`:** of 223 nodes, 26 summaries come from docstrings, 189 from the LLM, and 8 empty `__init__.py`/module files get none. All 135 Function and 32 Class nodes have a summary whose `summary_source_hash` equals their `source_hash`. The first complete run made 192 calls (57k input, 220k output tokens, mostly reasoning; about 2 min wall time with 4 in parallel); 2 module calls hit the 4,096-token cap, so the cap became 8,192, and the next ingestion generated only those 2 (689 in / 2,460 out). The ingestion after that made **0 LLM calls** (189 from cache). Cost reads $0 because token prices are not set. The full-text index finds summary text (for example `stock` → `order_service:checkout`).

2026-12-11, commit `b67aced`, via `POST /api/v1/repositories/ingest` twice: both runs completed with identical counts, matching the builder's expected counts: 1 Repository, 56 File, 32 Class, 135 Function nodes; 56 `CONTAINS`, 167 `DEFINES`, 86 `IMPORTS`, 80 `CALLS`; 0 shadowed definitions; no duplicate IDs in the database. About 45 s per run, almost all in the scanner (B11). Callers of `incidentops_lab_api.services.product_service:list_products` → `api.routes.products:list_products_endpoint` at line 57, the same frames as the Step 4 live stack trace. Callers of `backend/tests/test_cart.py:create_customer_token` → the 8 test functions (9 call sites) that grep finds. Lab `git status` and diff unchanged.

## Mapping from current analyzer output

What already exists and could feed the graph once identity is fixed (see [code-intelligence.md](code-intelligence.md)):

| Analyzer output | Candidate graph element |
|---|---|
| `RepositoryFile` | File |
| `PythonModule` / `PythonPackage` | Module / Package |
| `Symbol` (`class`/`function`/`method`, parent) | Class / Function, containment |
| `ImportBinding` | Import / dependency relationship |
| `ResolvedCall` with `resolved_symbol` | Call relationship (deterministic) |
| `ResolvedCall` without a symbol | Unresolved call site (needs an ambiguity representation) |
| `PythonSourceRoot.confidence/reason` | Existing example of the confidence + reason pattern |
