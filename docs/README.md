# IncidentOps Documentation

Start with the root [CLAUDE.md](../CLAUDE.md) for a short orientation. **The build plan is [plan.md](../plan.md)**: the MVP, step by step. The root [README.md](../README.md) is the source of truth for product vision; these documents explain how that vision maps to the actual code.

> **Status convention used throughout:**
> ✅ Implemented and verified · ⚠️ Partially implemented · 🔌 Present but not integrated · 📋 Planned, not implemented · 🐞 Known issue

## Map

| Document | Read when you need to… |
|---|---|
| [../plan.md](../plan.md) | Know what to build next, in order, and when a step counts as done |
| [project-status.md](project-status.md) | Know what works today, known bugs, test/lint results, Git working-tree state |
| **Product** | |
| [product/vision.md](product/vision.md) | Understand the problem, users and guiding principles |
| [product/requirements.md](product/requirements.md) | Check functional and non-functional requirements |
| [product/capabilities.md](product/capabilities.md) | See each README capability mapped to its implementation status |
| **Architecture** | |
| [architecture/overview.md](architecture/overview.md) | Get the big picture: intended vs current architecture |
| [architecture/backend.md](architecture/backend.md) | Work on FastAPI routes, services, config, request flow |
| [architecture/data-model.md](architecture/data-model.md) | Touch PostgreSQL models or migrations |
| [architecture/code-intelligence.md](architecture/code-intelligence.md) | Work on scanning, Tree-sitter parsing, module/symbol/call resolution |
| [architecture/knowledge-graph.md](architecture/knowledge-graph.md) | Work on Neo4j, graph schema, provenance |
| [architecture/agentic-workflows.md](architecture/agentic-workflows.md) | Work on investigations, LangGraph agents, tools, LLM providers |
| [architecture/frontend.md](architecture/frontend.md) | Work on the Next.js dashboard |
| **Engineering** | |
| [engineering/development-setup.md](engineering/development-setup.md) | Set up the environment, Docker services, migrations |
| [engineering/testing.md](engineering/testing.md) | Run or write tests and lint |
| [engineering/coding-conventions.md](engineering/coding-conventions.md) | Add APIs, models, migrations, tests or analysis features |
| [engineering/implementation-roadmap.md](engineering/implementation-roadmap.md) | See the MVP scope decision and the deferred (post-MVP) backlog |

## Maintenance rules

- Each fact lives in one document; others link to it. Implementation status lives in [project-status.md](project-status.md) and [product/capabilities.md](product/capabilities.md).
- Update the relevant document in the same change that alters architecture, APIs, schemas, workflows or commands.
- Never mark a capability ✅ without a test or a recorded manual verification.
- When a plan step is finished, tick it in [plan.md](../plan.md) in the same change.
- `Look.md` at the repository root is an early, untracked planning sketch that lists files which do not exist. It is superseded by [plan.md](../plan.md) and not authoritative.
