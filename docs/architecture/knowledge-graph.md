# Knowledge Graph (Neo4j)

**Responsibility (README):** the single shared application knowledge graph used by both codebase intelligence and incident investigation, with graph traversal and contextual retrieval. Separate graphs for these capabilities are not allowed.

## Current state

| Item | Status |
|---|---|
| Service | ✅ `neo4j:5.26.35-community` in `docker-compose.yml`, ports 7474 (HTTP) and 7687 (Bolt), volumes for data and logs |
| Driver | ✅ `core/neo4j.py` `Neo4jConnection` (async `neo4j` driver), connected in app lifespan if available. Optional: check `is_connected` before use |
| Usage | 🔌 Only `/health` runs `RETURN 1` |
| Schema, constraints, indexes | 📋 None. Inspection on 2026-12-10 found 0 nodes and only Neo4j's default lookup indexes |
| Writers / queries | 📋 None. MVP schema decided below |
| Search | 📋 Full-text index planned (MVP); vector index deferred |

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

Decided 2026-12-11 for [plan.md](../../plan.md) Steps 5–6. 📋 Not implemented yet. These answer the earlier open questions for the MVP; revision support is deferred ([roadmap](../engineering/implementation-roadmap.md#deferred-work-post-mvp-backlog)).

**Purpose in the MVP:** give the agents a cheap way to choose code. A stack frame maps to a Function node; its neighbors and their summaries tell the agent which few functions are worth reading in full.

### Nodes

| Label | Key (`id`) | Main properties |
|---|---|---|
| `Repository` | repository name (for example `incidentops-lab`) | `path`, `ingested_at`, `commit_sha` (recorded, not used for identity) |
| `File` | `<repo>:<repo-relative POSIX path>` | `path`, `module` |
| `Class` | `<repo>:<module>:<qualified_name>` | `name`, `file`, `start_line`, `end_line`, `signature`, `docstring`, `summary`, `summary_source`, `source_hash` |
| `Function` | `<repo>:<module>:<qualified_name>` | as `Class`, plus `is_method`, `is_async`, `decorators`, `routes` (list of `"METHOD /path"` strings for FastAPI handlers) |

The symbol ID without the `<repo>:` prefix (`<module>:<qualified_name>`) is the canonical symbol ID used in Postgres evidence.

### Relationships

| Type | From → To | Properties |
|---|---|---|
| `CONTAINS` | Repository → File | — |
| `DEFINES` | File → Class/Function, Class → Function | — |
| `IMPORTS` | File → File | `line`, `source: "static"` |
| `CALLS` | Function → Function | `line`, `source: "static"`, `confidence: 1.0` |

### Decisions

1. **Identity:** repository-relative POSIX paths and module-qualified names (fixes B1, plan Step 2; ✅ implemented in the analyzer as `Symbol.id`). Files outside source roots use `<file path>:<qualified_name>`. Redefinitions in one scope produce duplicate IDs (`SymbolIndex.duplicate_ids`); the Step 5 writer must handle them before the uniqueness constraint ([code-intelligence.md](code-intelligence.md#symbol-identity)).
2. **Revisions:** one snapshot per repository (HEAD). Re-ingest deletes and rewrites the repository's subgraph in one transaction, so it is idempotent. Revision-aware graphs: Later.
3. **Provenance:** properties on relationships (`source`, `line`, `confidence`). Every MVP edge is `source: "static"` (from Tree-sitter).
4. **Ambiguity:** unresolved or multi-candidate calls are **not** written as `CALLS` edges. The analyzer keeps their `unresolved_reason` and `candidates` as hints; the agent falls back to `grep_repository` for those.
5. **Runtime links:** incidents and events stay in Postgres. Investigation evidence stores canonical symbol IDs; incidents are not mirrored into Neo4j.
6. **Semantic layer:** summaries are node properties with `summary_source: "docstring" | "llm"` and the `source_hash` they were made from. A summary is regenerated only when `source_hash` changes. No embeddings in the MVP: a Neo4j **full-text index** over `name`, `docstring` and `summary` serves `search_symbols`. The Neo4j vector index is the next step only if evals show search misses.

### Constraints and indexes

- Uniqueness constraint on `id` for each label.
- Full-text index `symbol_text` on `Class` and `Function` (`name`, `docstring`, `summary`).
- Index on `Function.file` for frame-to-symbol lookup (file + line within `start_line..end_line`).

### Queries the agents need

| Service function | Use |
|---|---|
| `find_symbol_at(file, line)` | Stack frame → innermost Function/Class |
| `search_symbols(text, limit)` | Full-text search |
| `get_overview(symbol_id)` | Tier 1–2 reading |
| `get_neighbors(symbol_id, direction, depth ≤ 2, limit)` | Callers/callees/imports as overviews |
| `get_source(symbol_id)` | Tier 3: read lines from the repository (read-only) |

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
