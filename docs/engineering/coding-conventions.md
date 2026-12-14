# Coding Conventions

Conventions observed in the existing code. Follow them unless a documented decision changes them.

## General

- Python 3.13 with modern typing (`X | None`, `list[str]`, `collections.abc` types). The src layout is `backend/src/incidentops_api`, and imports are absolute (`from incidentops_api.… import …`).
- Format and lint with Ruff (see [testing.md](testing.md)). Lint is not currently clean, so don't add new violations.
- Secrets use `pydantic.SecretStr` in `Settings`. Never log them or write them into docs.
- Logging: `logging.getLogger(__name__)`. Output is JSON via `core/logging.py`.
- Commit messages are plain, imperative sentences that start with a capital letter, such as "Add the coding agent". No `feat:` or `docs(graph):` prefixes and no plan step numbers; older commits still have them. Explain the reason in the body if the subject is not enough.

## Layering

| Layer | Location | Rule |
|---|---|---|
| HTTP | `api.py` (router prefix `/api/v1`), `main.py` | Thin. Validate input, call a service, map exceptions to HTTP errors |
| Schemas | `schemas/*.py` | Pydantic v2. `XCreate` / `XUpdate` / `XResponse`. Responses use `ConfigDict(from_attributes=True)`. Use `Literal` for constrained values |
| Services | `services/*.py` | Business logic. Take a `Session`. Raise `LookupError` for not-found (→ 404) and `ValueError` for invalid state (→ 409) |
| Persistence | `models.py`, `db/` | SQLAlchemy 2.0 `Mapped[...]` / `mapped_column`, UUID primary keys (`default=uuid.uuid4`), timezone-aware timestamps with `server_default=func.now()` |
| Code analysis | `code_intelligence/` | Pure, deterministic, read-only. Results are `@dataclass` (frozen for value objects). No DB or network access |
| Agents / tools | `agents/`, `tools/` | Tools are thin `@tool` wrappers around services. Prompts must not be the only safety control |
| Config | `core/config.py` | Add fields to `Settings` and document them in [development-setup.md](development-setup.md#environment) and `.env.example` |

Handlers take their session as `db: DatabaseSession` (`db/dependencies.py`). It is closed when the handler returns. A plain `Depends(get_db)` would stay open until the background tasks end, that is, for a whole agent run. Handlers are sync `def` because the engine is sync.

## Adding an API endpoint

1. Add request and response schemas in `schemas/`.
2. Put the logic in a service function. Keep it out of the route handler unless it is trivial CRUD.
3. Add the route to `api.py` with an explicit `response_model` and `status_code`.
4. Add API tests using the SQLite `client` fixture pattern, and stub external calls.
5. Update the API table in [backend.md](../architecture/backend.md#api-surface--implemented) and the status in [capabilities.md](../product/capabilities.md).

## Adding a model and migration

1. Change `models.py`. `migrations/env.py` imports models explicitly, so import any new model module there too.
2. From `backend/`: `uv run alembic revision --autogenerate -m "<description>"`. Review the generated file by hand, especially server defaults and data migrations.
3. `uv run alembic upgrade head`, then `uv run alembic check` to confirm there is no drift.
4. Update [data-model.md](../architecture/data-model.md).

Never edit an applied migration. Never reset the database or drop volumes without explicit approval.

## Adding a code-analysis capability

1. Extend extraction in `parser.py` or add a focused module (for example, a route extractor). Return dataclasses, and use repository-relative POSIX paths for file identity. The analyzer currently violates this; see [code-intelligence.md](../architecture/code-intelligence.md#known-issues-and-limits).
2. Resolution must stay conservative. If there is more than one candidate, leave the result unresolved and record the candidates rather than guessing.
3. Mark the provenance of anything derived (deterministic vs inferred, confidence, reason). `PythonSourceRoot` is the current pattern.
4. Never write to, execute, or check out the target repository.
5. Add unit tests on small source strings and an analyzer-level test on a multi-file fixture repository.
6. Update [code-intelligence.md](../architecture/code-intelligence.md).

## Adding an agent tool

1. Implement the capability as a service first, and test it there.
2. Wrap it with `@tool` in `tools/`. The docstring is the model-facing description.
3. Enforce permissions and limits (read-only, result size, scope, workspace boundary) in the service, not in the prompt.
4. Prefer returning overviews (signature, docstring, summary) over source. Tools that return full source must cap the size. This keeps token cost down.
5. The tool must work with the `agent_steps` callback (no side channels), so every call is traced.
6. Document the tool in [agentic-workflows.md](../architecture/agentic-workflows.md).
