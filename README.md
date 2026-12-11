# IncidentOps

**AI-powered incident investigation and codebase intelligence platform.**

IncidentOps helps engineering teams understand complex software systems, investigate production incidents, identify potential root causes, and make evidence-backed remediation decisions.

It combines repository-level code intelligence, operational telemetry, knowledge graphs, and agentic AI to connect what happens at runtime with the code responsible for application behavior.

## Current Focus: MVP

The first release focuses on the core incident flow. It is built step by step from [plan.md](plan.md):

```text
Error → Incident (with stack trace) → Graph-guided investigation agent
  ├─ code-related and confident → Coding agent writes fix + regression test → tests run in a separate clone
  │                                → Human approves or rejects with feedback → Branch + pull request → CI
  └─ otherwise → Report with likely cause, evidence and suggested actions
Throughout: every LLM and tool call traced with tokens, cost and latency; evals measure accuracy against a naive baseline
```

The knowledge graph lets agents choose a small set of relevant functions (signature and docstring first, then summary, then full source) instead of reading the whole codebase, which reduces token cost and latency. The broader capabilities below remain the long-term vision; what works today is tracked in [docs/project-status.md](docs/project-status.md).

## The Problem

Modern software systems are distributed across multiple services, modules, and dependencies. When an incident occurs, engineers often need to investigate logs, traces, source code, service dependencies, and historical context across different tools.

Understanding an unfamiliar codebase adds another challenge. Identifying affected components, tracing execution paths, and understanding dependencies can be time-consuming.

Even after identifying a potential root cause, translating investigation findings into a safe, validated code change requires additional effort and engineering review.

IncidentOps aims to bring these capabilities together in a unified engineering platform.

## Core Capabilities

### 1. Codebase Intelligence

Build a structured understanding of application repositories.

- Analyze repository structure, packages, modules, classes, and functions.
- Extract imports, function calls, and dependencies.
- Build an interactive knowledge graph of code relationships.
- Explore execution paths and component dependencies.
- Search symbols and retrieve relevant source code.
- Perform dependency analysis and change-impact assessment.
- Identify potentially affected components when code changes are proposed.
- Ask natural-language questions about application architecture and behavior.

### 2. Agentic Incident Investigation

Investigate incidents using operational evidence and application code knowledge.

- Ingest incidents and application telemetry.
- Correlate runtime events with relevant application components.
- Retrieve source code, dependencies, and architectural context.
- Generate evidence-backed root-cause hypotheses.
- Use specialized tools and AI agents to investigate.
- Evaluate findings and refine investigation hypotheses.
- Generate structured investigation reports.
- Recommend remediation actions based on investigation evidence.

### 3. AI-Assisted Code Remediation

Bridge the gap between identifying a root cause and implementing a potential fix.

- Generate code-change proposals based on investigation findings.
- Identify affected files, functions, and dependencies.
- Generate reviewable code patches and Git diffs.
- Explain the reasoning and evidence behind proposed changes.
- Assess potential change impact using the code knowledge graph.
- Run tests, linting, and validation checks in an isolated environment.
- Report validation results and unresolved issues.
- Support engineer-reviewed patch refinement and approval.

Code changes are proposed for review rather than silently applied to production repositories. Repository modifications, merging, and deployment require explicit authorization.

### 4. Shared Knowledge Graph

Maintain a shared knowledge graph connecting application structure and code relationships.

- Represent repositories, revisions, files, modules, classes, and functions.
- Model imports, calls, dependencies, and application relationships.
- Preserve source locations and supporting evidence.
- Track provenance and confidence for relationships.
- Distinguish deterministic source-derived facts from AI-inferred information.
- Connect incidents and runtime evidence to relevant application components.
- Support graph traversal and contextual retrieval.

### 5. Reliable Agent Execution and Human-in-the-Loop

Make AI-powered workflows observable, recoverable, and accountable while keeping engineers in control.

- Structured agent workflows and controlled tool execution.
- Timeouts, retries, and failure handling.
- Investigation state persistence and recovery.
- Evaluation and feedback loops.
- Human review of root-cause hypotheses and investigation findings.
- Approval, rejection, and modification of proposed remediation.
- Human feedback and clarification during investigations.
- Approval checkpoints with workflow pause and resume.
- Execution history and audit trails.

### 6. Interactive Engineering Dashboard

Provide engineers with a unified interface to explore applications, investigate incidents, and review proposed changes.

- Repository architecture visualization.
- Interactive dependency and call graphs.
- Source-code exploration.
- Incident management and investigation timelines.
- Root-cause hypotheses and evidence inspection.
- Agent execution monitoring.
- Code-change proposals and diff visualization.
- Test and validation results.
- Human review and approval controls.
- Remediation history and audit records.

## Architecture

IncidentOps uses a hybrid architecture combining relational storage, graph-based knowledge representation, deterministic code analysis, and agentic AI.

| Component | Responsibility |
|---|---|
| FastAPI | Backend services and APIs |
| PostgreSQL | Incidents, telemetry, investigations, evidence, execution history, approvals, remediation records, and audit data |
| Neo4j | Shared application knowledge graph and graph-based retrieval |
| Tree-sitter | Source-code parsing and structural analysis |
| LangGraph | Agent orchestration, investigation workflows, human approval checkpoints, and recovery |
| Sarvam AI | Initial LLM provider for reasoning and semantic understanding |
| Next.js | Web application and dashboard |
| React Flow | Interactive graph visualization |
| Git Integration | Repository inspection, patch generation, and change review |
| Isolated Validation Runner | Execute tests and checks against proposed changes |

### High-Level Architecture

```text
                  Engineering Dashboard
                    Next.js + React Flow
                           |
                           v
                     FastAPI Backend
                           |
             +-------------+-------------+
             |                           |
             v                           v
      Code Intelligence           Incident Investigation
             |                           |
       Tree-sitter                  LangGraph Agents
       Repository Analysis          Tool Execution
       Symbol Resolution            Evidence Evaluation
       Impact Analysis              Hypothesis Generation
             |                           |
             +-------------+-------------+
                           |
                  Shared Knowledge Layer
                           |
              +------------+------------+
              |                         |
              v                         v
            Neo4j                  PostgreSQL
       Code Knowledge Graph     Operational Data
       Dependencies             Incidents
       Source Relationships     Telemetry
       Graph Retrieval          Investigations
                                Evidence & Audit
                                Approvals
                                Remediation Records

                           |
                           v
                    Code Remediation
                           |
                  Patch Generation
                           |
                  Isolated Validation
                           |
                    Human Review
                           |
                 Authorized Git Workflow
```

## Human-in-the-Loop Workflow

Human oversight is a core part of IncidentOps, not just a final approval step.

Engineers can participate at multiple stages:

1. **Investigation review:** Provide additional context or redirect an investigation.
2. **Root-cause review:** Accept, reject, or request further evidence for hypotheses.
3. **Remediation review:** Inspect proposed changes, review diffs, and request modifications.
4. **Validation review:** Examine failed tests and validation results.
5. **Final authorization:** Approve or reject repository changes and any subsequent merge or deployment action.

Agent workflows can pause at approval checkpoints, persist their state, and resume after receiving human input.

## Engineering Principles

IncidentOps is designed around the following principles:

- **Evidence-first investigation:** Findings and hypotheses should be supported by traceable evidence.
- **Deterministic before semantic:** Source-derived facts are established through code analysis before AI-generated interpretation is introduced.
- **Shared knowledge:** Codebase intelligence and incident investigation use the same application knowledge graph.
- **Revision awareness:** Code relationships and source references should be associated with repository revisions.
- **Controlled agent autonomy:** AI agents operate through explicitly defined tools and backend-enforced permissions.
- **Human oversight:** Critical investigation decisions and production remediation require appropriate human review and explicit authorization.
- **Safe code modification:** Proposed changes are isolated, reviewable, and validated before they can enter an authorized repository workflow.
- **Observable execution:** Agent decisions, tool calls, failures, retries, and recovery should be inspectable.
- **Incremental development:** Every major capability should have measurable outcomes and automated tests.

## Technology Stack

**Backend:** Python, FastAPI, SQLAlchemy, Pydantic

**Databases:** PostgreSQL, Neo4j

**Code Intelligence:** Tree-sitter, Python AST analysis

**AI & Agents:** LangGraph, LangChain, Sarvam AI

**Frontend:** Next.js, React, React Flow

**Code Remediation:** Git integration, patch generation, isolated validation

**Infrastructure:** Docker, Docker Compose, Alembic, pytest, Ruff

## Project Structure

```text
incidentops/
├── backend/
│   ├── src/
│   │   └── incidentops_api/
│   │       ├── agents/
│   │       ├── api/
│   │       ├── code_intelligence/
│   │       ├── core/
│   │       ├── db/
│   │       ├── models/
│   │       ├── schemas/
│   │       └── services/
│   ├── tests/
│   └── pyproject.toml
├── docs/
├── docker-compose.yml
├── .env.example
└── README.md
```

## Development Setup

### Prerequisites

- Python 3.13+
- uv
- Docker Desktop
- Git

### 1. Clone the repository

```bash
git clone https://github.com/anandreddy05/incidentops.git
cd incidentops
```

### 2. Configure environment variables

Create a `.env` file using `.env.example` as a reference.

Configure the PostgreSQL and Neo4j connection settings along with the required LLM provider credentials.

### 3. Start the databases

```bash
docker compose up -d postgres neo4j
```

### 4. Install backend dependencies

```bash
cd backend
uv sync --dev
```

### 5. Run database migrations

```bash
uv run alembic upgrade head
```

### 6. Start the API

```bash
uv run uvicorn incidentops_api.main:app --reload
```

The API is available at:

- API: http://127.0.0.1:8000
- Swagger documentation: http://127.0.0.1:8000/docs
- Health endpoint: http://127.0.0.1:8000/health

## Testing

Run the backend test suite:

```bash
uv run pytest -v
```

Run lint checks:

```bash
uv run ruff check src tests
```

## Project Vision

IncidentOps aims to provide a unified platform where engineers can understand their codebases, investigate production incidents, trace runtime failures to application code, and move from root-cause analysis to validated remediation proposals with the assistance of reliable AI agents.

The long-term goal is to make software engineering and incident resolution more contextual, explainable, and efficient while keeping engineers in control of critical decisions and production changes.

---

**IncidentOps — Understand the system. Investigate the incident. Resolve with confidence.**