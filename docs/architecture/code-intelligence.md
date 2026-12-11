# Code Intelligence

Package: `backend/src/incidentops_api/code_intelligence/`. Deterministic, read-only analysis built on Tree-sitter (`tree-sitter`, `tree-sitter-python`). **Status: 🔌 present but not integrated** — runs in memory, is called only by tests, and nothing is persisted or exposed via API.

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

`RepositoryAnalyzer.analyze(repository_path, source_root=None)` orchestrates the steps and returns `RepositoryAnalysis` (files, parse results, project structure, `ModuleIndex`, `SymbolIndex`). A manual `source_root` must lie inside the repository and overrides detection.

## Components

| Module | Output | Notes |
|---|---|---|
| `repository.py` `RepositoryScanner` | `RepositoryFile(path, absolute_path, extension, size_bytes)` sorted by path | Skips symlinks, default ignored dirs, root `.gitignore` matches, unknown extensions, files > 1 MB. Walks the whole tree with `rglob` before filtering, so it is slow when `node_modules`/`.venv` exist (16 s for the lab repo) |
| `parser.py` `PythonParser` | `ParseResult(entities, imports, calls, has_errors)` | Entities: `class`, `function`, `method` with `parent`, lines, source text, raw parameter strings, `is_async`. Calls: `caller` (enclosing function path, or `None` at module/class level), `callee` text, line/column. Imports: `ImportEntity` (`module`, names with aliases, `is_relative`) |
| `structure.py` | Dataclasses `PythonSourceRoot(path, confidence, reason)`, `PythonPackage`, `PythonModuleFile`, `PythonProjectStructure` | |
| `structure_detector.py` | Source roots (directories containing top-level `__init__.py` packages, confidence 0.85), packages, modules, warnings | Namespace packages are not detected |
| `modules.py` `ModuleIndexer` | `ModuleIndex` (name → module, file → module, duplicates) | `find_by_name` returns `None` for ambiguous (duplicate) names |
| `bindings.py` / `imports.py` `ImportResolver` | `ImportBinding(local_name, imported_name, module_name, target_file, is_module_import)` per file | Resolves relative imports; skips wildcard and unresolvable imports |
| `symbols.py` `SymbolResolver` | `SymbolIndex` with `Symbol`s and `ResolvedCall`s | See below |

## Call resolution rules (`SymbolResolver._resolve_call`)

Applied in order; a call stays unresolved unless exactly one candidate matches:

1. `self.x()` → method `x` on the caller's class, same file.
2. `A.B.x()` → method on a class in the same file (also relative to the caller's enclosing class).
3. `mod.x()` → symbol `x` in the file of a unique module-import binding whose local name prefixes the callee.
4. `x()` → symbol bound by a unique `from … import x [as …]`.
5. `x()` with no binding → function in the same file, by Python lexical scoping (`_resolve_lexical_function`): the caller's own scope, then each enclosing function outward, then module level. Class bodies are skipped (methods do not see class-level names). The nearest scope that defines `x` wins, so shadowing resolves to the inner function; two definitions in that scope are ambiguous.

Design property worth preserving: **ambiguity yields "unresolved", never a guess.** Missing: the candidates and reason are not recorded.

## Known issues and limits

| Issue | Detail |
|---|---|
| 🐞 Path identity mismatch | `RepositoryAnalyzer` parses `file.absolute_path`, so symbols/calls carry absolute paths while `ModuleIndex` and `ImportBinding.target_file` use repo-relative paths. Relative imports and all cross-file calls fail to resolve end-to-end. Measured on `incidentops-lab` (2026-12-10): 1,086 calls, 36 resolved, all same-file. Unit tests miss it because they pass relative paths directly |
| No canonical symbol ID | `Symbol.qualified_name` is file-local (`Class.method`), not module-qualified |
| Duplicate module naming | `PythonProjectStructure.modules` and `ModuleIndex` compute module names independently; downstream uses only `ModuleIndex` |
| Empty source roots → empty index | If no packages are detected, `source_roots=[]` is passed and `ModuleIndexer` indexes nothing |
| Not extracted | Decorators (so FastAPI route → handler links are lost; decorator calls are attributed to the enclosing scope), base classes, docstrings, return types, module-level variables, type inference for `obj.method()` |
| Not resolved | `from pkg import submodule; submodule.f()`, re-exports via `__init__`, inheritance/`super()` |
| Language support | Python only |
| Separate grep search | `services/evidence_service.py` scans the repo independently with its own ignore list |

## Planned for the MVP

From [plan.md](../../plan.md). 📋 Not implemented.

| Step | Change |
|---|---|
| 2 | Repository-relative POSIX paths everywhere in `RepositoryAnalyzer` (fixes the path identity bug). Canonical symbol ID `<module>:<qualified_name>`. Unresolved calls keep their candidate list and a reason. Analyzer-level multi-file test |
| 3 | Extract docstrings (module, class, function), a clean signature string, decorators, FastAPI route strings on handlers, and a `source_hash` per symbol |
| 5 | Results written to Neo4j ([knowledge-graph.md](knowledge-graph.md#mvp-schema-decided)) |
| 6 | LLM summaries for symbols without a useful docstring, cached by `source_hash` and marked `summary_source: "llm"` |

These feed **tiered reading**: agents see signature + docstring first, then the summary, and fetch full source only for the few symbols they need ([agentic-workflows.md](agentic-workflows.md#investigation-agent-mvp-design)).

Still out of scope for the MVP: base classes, inheritance and `super()` resolution, type inference for `obj.method()`, re-exports, non-Python languages, faster scanning (B11).

## Read-only guarantee

All components only read files (`read_text`/`read_bytes`/`stat`). Keep it that way: analysis must never write to, check out or run code in the target repository. (The coding agent is separate: it works only in its own clone; see [agentic-workflows.md](agentic-workflows.md#coding-agent-mvp-design).)

## Extending

See [coding-conventions.md](../engineering/coding-conventions.md#adding-a-code-analysis-capability). Persisting results is covered by [knowledge-graph.md](knowledge-graph.md).
