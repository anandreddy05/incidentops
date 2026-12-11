# Code Intelligence

Package: `backend/src/incidentops_api/code_intelligence/`. Deterministic, read-only analysis built on Tree-sitter (`tree-sitter`, `tree-sitter-python`). **Status: ✅ integrated** — repository ingestion (plan Step 5) runs `RepositoryAnalyzer` on the target repository and persists the result to Neo4j through `graph/builder.py` ([knowledge-graph.md](knowledge-graph.md)). There are no code-intelligence HTTP routes besides ingestion.

## Pipeline

```mermaid
flowchart LR
    S[RepositoryScanner<br/>repository.py] --> P[PythonParser<br/>parser.py]
    S --> D[PythonProjectStructureDetector<br/>structure_detector.py]
    D -->|source roots| M[ModuleIndexer<br/>modules.py]
    P --> R[SymbolResolver<br/>symbols.py]
    M --> I[ImportResolver<br/>imports.py]
    I --> R
    R --> OUT[RepositoryAnalysis<br/>analyzer.py]
```

`RepositoryAnalyzer.analyze(repository_path, source_root=None)` orchestrates the steps and returns `RepositoryAnalysis` (files, parse results, project structure, `ModuleIndex`, `SymbolIndex`). A manual `source_root` must lie inside the repository and overrides detection. If no source root is detected (a flat repository without packages), modules are indexed relative to the repository root, so symbols still get module-qualified IDs.

**Path identity:** every path in the analysis (parse results, symbols, calls, module index, import bindings) is the **repository-relative POSIX path** from the scanner, for example `backend/src/app/main.py`. The analyzer reads bytes from the absolute path but parses them under the relative path (`PythonParser.parse_source`).

## Components

| Module | Output | Notes |
|---|---|---|
| `repository.py` `RepositoryScanner` | `RepositoryFile(path, absolute_path, extension, size_bytes)` sorted by path | Skips symlinks, default ignored dirs, root `.gitignore` matches, unknown extensions, files > 1 MB. Walks the whole tree with `rglob` before filtering, so it is slow when `node_modules`/`.venv` exist (16 s for the lab repo) |
| `parser.py` `PythonParser` | `ParseResult(entities, imports, calls, has_errors, module_docstring)` | Entities: `class`, `function`, `method` with `parent`, lines, source text, raw parameter strings, `is_async`, plus the [tiered-reading fields](#tiered-reading-fields) (docstring, signature, decorators, routes, `source_hash`). Calls: `caller` (enclosing function path, or `None` at module/class level), `callee` text, line/column. Imports: `ImportEntity` (`module`, names with aliases, `is_relative`) |
| `structure.py` | Dataclasses `PythonSourceRoot(path, confidence, reason)`, `PythonPackage`, `PythonModuleFile`, `PythonProjectStructure` | |
| `structure_detector.py` | Source roots (directories containing top-level `__init__.py` packages, confidence 0.85), packages, modules, warnings | Namespace packages are not detected |
| `modules.py` `ModuleIndexer` | `ModuleIndex` (name → module, file → module, duplicates) | `find_by_name` returns `None` for ambiguous (duplicate) names |
| `bindings.py` / `imports.py` `ImportResolver` | `ImportBinding(local_name, imported_name, module_name, target_file, is_module_import, line)` per file (`line`: the import statement, not part of equality; used for `IMPORTS` edges) | Resolves relative imports. `from pkg import submodule` becomes a module binding to the submodule's file. Skips wildcard and unresolvable (external) imports |
| `symbols.py` `SymbolResolver` | `SymbolIndex` with `Symbol`s and `ResolvedCall`s | See below |

## Symbol identity

`Symbol.id` is the **canonical symbol ID** `<module>:<qualified_name>`, for example `incidentops_lab_api.services.order_service:OrderService.create`. `qualified_name` is file-local (`Class.method`, `outer.inner`); `module` comes from the `ModuleIndex`. Files outside every source root (tests, scripts, migrations) have no module name, so their symbols use the path instead: `tests/test_orders.py:test_create`. The graph prefixes `<repo>:` ([knowledge-graph.md](knowledge-graph.md#nodes)).

`SymbolIndex.find_by_id(id)` returns the symbol, or `None` when the ID is absent or ambiguous. A name defined twice in the same scope (conditional definitions, redefinitions) gives a duplicate ID; these are listed in `SymbolIndex.duplicate_ids`. The graph gives the last definition the canonical ID and earlier ones `<id>@L<start_line>` ([knowledge-graph.md](knowledge-graph.md#decisions)).

## Tiered-reading fields

Extracted by `PythonParser` (plan Step 3) on every `CodeEntity` and copied onto `Symbol` (as tuples; excluded from `Symbol` equality). All are deterministic and source-derived.

| Field | Content |
|---|---|
| `docstring` | First statement of the body if it is a plain string literal, evaluated with `ast.literal_eval` and cleaned with `inspect.cleandoc`. f-strings, bytes and later strings are not docstrings; an empty docstring is `None`. Module docstrings: `ParseResult.module_docstring` |
| `signature` | One line: `async def create(self, payload: OrderCreate, *, retries: int = 3) -> Order` or `class Order(Base, metaclass=Meta)`. Multi-line parameter lists are collapsed, comments and trailing commas dropped |
| `return_annotation` | Return annotation text, or `None` |
| `decorators` | Decorator texts without `@`, in source order, collapsed to one line: `router.post("/checkout", status_code=201)` |
| `routes` | `RouteInfo(method, path, router)` with `.route` → `"POST /orders/checkout"`. See below |
| `source_hash` | SHA-256 of the definition's text **including its decorators**. Independent of position in the file; changes when the body, signature or a decorator changes. Step 6 caches summaries by it. A class hash covers its methods |

**Routes.** Recorded only when certain (ambiguous relationships are never facts):

- The decorator is `@<recv>.get|post|put|patch|delete|head|options|trace|websocket(path)` or `@<recv>.api_route(path, methods=[...])` (default `GET`) on a module-level function.
- `<recv>` is assigned at module level in the **same file** from `APIRouter(...)` or `FastAPI(...)`. Routers imported from another file are not followed.
- The path (first positional argument or `path=`) and the router's `prefix=` are literals. A dynamic path or prefix records no route.
- `path` is the router prefix plus the decorator path: `APIRouter(prefix="/orders")` + `@router.get("")` → `GET /orders`. **Prefixes added at `app.include_router(router, prefix="/api/v1")` are not applied** (cross-file); callers match request paths by suffix until the graph writer resolves them.

The decorator text is always kept in `decorators`, even when no route is recorded.

## Resolved calls

Each call site becomes a `ResolvedCall` with `caller` (file-local qualified name), `caller_symbol` (the enclosing `Symbol`, or `None` at module/class level), `callee` text, file, line and column, plus:

- `resolved_symbol`: set only when exactly one definition matches. Only these are facts (future `CALLS` edges).
- `unresolved_reason` and `candidates` for everything else. **These are hints for agents, never stored as facts.**

| `unresolved_reason` | Meaning | `candidates` |
|---|---|---|
| `ambiguous` | More than one definition matches | The matching definitions |
| `external_import` | Name bound by an import outside the repository (stdlib, packages) | none |
| `import_target_missing` | Imported from a repository module that does not define it as a function or class (module-level variable, re-export) | Same-named repository symbols |
| `unknown_receiver` | `obj.method()` on an object of unknown type (needs type inference) | Repository methods with that name |
| `no_definition` | No definition in scope: builtin, inherited method, star import, dynamic name | Same-named repository symbols |

Candidates for the last three are name matches across the repository: methods for attribute calls, functions and classes for bare names.

## Call resolution rules (`SymbolResolver._find_candidates`)

Applied in order; a call is resolved only if exactly one candidate matches. Lookups match the full qualified name in the target file, not just the last name segment.

1. `self.x()` → method `x` on the caller's class, same file. `self.a.x()` → `unknown_receiver`.
2. `A.B.x()` → method on a class in the same file (also relative to the caller's enclosing class). Falls through to rule 3 if no unique class matches.
3. Dotted calls through an import:
   - `mod.x()` / `mod.Cls.x()` → `x` / `Cls.x` in the file of a module binding. `import a.b.c` is matched only by `a.b.c.x()` (the name `a` is the package); aliased and `from pkg import mod` bindings by `alias.x()`. The longest matching module prefix wins.
   - `Cls.x()` where `Cls` comes from `from mod import Cls` → `Cls.x` in that module.
4. `x()` → symbol bound by a unique `from … import x [as …]` (top-level definitions only).
5. `x()` with no binding → function or class in the same file, by Python lexical scoping (`_lexical_definition`): the caller's own scope, then each enclosing function outward, then module level. Class bodies are skipped (methods do not see class-level names). The nearest scope that defines `x` wins, so shadowing resolves to the inner function; two definitions in that scope are ambiguous.

Design property worth preserving: **ambiguity yields "unresolved", never a guess**, now with the reason and candidates recorded.

## Measured on `incidentops-lab`

Same checkout, 56 Python files, 41 modules, 1,086 call sites:

| | Resolved | Cross-file | Unresolved by reason |
|---|---|---|---|
| Before Step 2 (2026-12-10) | 36 | 0 | (not recorded) |
| After Step 2 (2026-12-11) | 88 | 50 | `external_import` 546, `unknown_receiver` 365, `no_definition` 85, `import_target_missing` 2, `ambiguous` 0 |

Most unresolved calls are library calls (`db.execute`, `client.get`, `router.post`) and builtins (`str`, `len`, `ValueError`), which correctly have no repository target. Calls through instances of repository classes (`service.create()`) need type inference and stay `unknown_receiver` with candidates.

## Known issues and limits

| Issue | Detail |
|---|---|
| ✅ Path identity mismatch (B1) | Fixed 2026-12-11 (Step 2): repository-relative POSIX paths everywhere. Covered by the analyzer test on `tests/fixtures/sample_repo` |
| Duplicate module naming | `PythonProjectStructure.modules` and `ModuleIndex` compute module names independently; downstream uses only `ModuleIndex`, which is the source of truth |
| Duplicate symbol IDs | Redefinitions in one scope share an ID (`SymbolIndex.duplicate_ids`) |
| Not extracted | Base classes as separate facts (only in the class signature), module-level variables, type inference for `obj.method()`. Decorator calls are still attributed to the enclosing scope as call sites |
| Route prefixes | `include_router(..., prefix=...)` prefixes and routers imported from other files are not resolved (see [routes](#tiered-reading-fields)) |
| Not resolved | Re-exports via `__init__`, inheritance/`super()`, calls on instances (`obj.method()`), chained calls (`select(X).where(...)`) |
| Language support | Python only |
| Separate grep search | `services/evidence_service.py` scans the repo independently with its own ignore list |

## Planned for the MVP

From [plan.md](../../plan.md). 📋 Not implemented. (Step 2, identity and resolution, and Step 3, tiered-reading fields, ✅ done 2026-12-11; described above.)

| Step | Change |
|---|---|
| 5 | Results written to Neo4j ([knowledge-graph.md](knowledge-graph.md#mvp-schema-decided)) |
| 6 | LLM summaries for symbols without a useful docstring, cached by `source_hash` and marked `summary_source: "llm"` |

These feed **tiered reading**: agents see signature + docstring first, then the summary, and fetch full source only for the few symbols they need ([agentic-workflows.md](agentic-workflows.md#investigation-agent-mvp-design)).

Still out of scope for the MVP: base classes, inheritance and `super()` resolution, type inference for `obj.method()`, re-exports, non-Python languages, faster scanning (B11).

## Read-only guarantee

All components only read files (`read_text`/`read_bytes`/`stat`). Keep it that way: analysis must never write to, check out or run code in the target repository. (The coding agent is separate: it works only in its own clone; see [agentic-workflows.md](agentic-workflows.md#coding-agent-mvp-design).)

## Extending

See [coding-conventions.md](../engineering/coding-conventions.md#adding-a-code-analysis-capability). Persisting results is covered by [knowledge-graph.md](knowledge-graph.md).
