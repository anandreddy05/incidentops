# Product Vision

Source of truth: root [README.md](../../README.md). This page condenses it for engineering use; it does not describe implementation status (see [capabilities.md](capabilities.md)).

## Problem

When an incident occurs, engineers investigate logs, traces, source code, service dependencies and history across separate tools, often in an unfamiliar codebase. Even after finding a likely cause, turning findings into a safe, validated code change takes additional effort and review.

## Product

IncidentOps is an AI-powered incident investigation and codebase intelligence platform. It connects runtime behaviour with the code responsible for it, using deterministic code analysis, operational telemetry, a shared knowledge graph and agentic AI — while keeping engineers in control.

## MVP focus (decided 2026-12-11)

The first deliverable is the core incident flow, not the full vision. Step-by-step plan: [plan.md](../../plan.md). Deferred items: [implementation-roadmap.md](../engineering/implementation-roadmap.md).

```text
Error → Incident (with stack trace) → Graph-guided investigation
  ├─ code-related and confident → Coding agent: fix + regression test → validation in a separate clone
  │                                → Human approval → branch + PR → CI
  └─ otherwise → Report: likely cause, evidence, suggested actions
Throughout: traced LLM/tool calls, token budget, cost, latency, evals
```

The knowledge graph is part of the MVP because the investigation and coding agents use it to choose a small set of relevant code (tiered reading: signature and docstring, then summary, then full source). This keeps token cost and latency down. The "new developer understands the codebase" use case (graph explorer, Q&A) reuses the same graph later.

## Target users and primary use cases

| User | Primary use cases |
|---|---|
| Application developers *(post-MVP)* | Understand an unfamiliar repository; explore modules, symbols, call and dependency graphs; ask natural-language questions; assess change impact |
| On-call / SRE engineers | Ingest incidents and telemetry; locate affected code; review evidence-backed root-cause hypotheses; follow investigation timelines |
| Reviewers / approvers | Review hypotheses, proposed patches, validation results; approve or reject repository changes, merges and deployments |

## Capability areas

1. **Codebase intelligence** — structure, symbols, imports, calls, dependencies, execution paths, impact analysis, NL questions.
2. **Agentic incident investigation** — telemetry ingestion, runtime-to-code correlation, hypotheses, evaluation, reports, remediation recommendations.
3. **AI-assisted code remediation** — reviewable patches/diffs, impact assessment, isolated validation, engineer-reviewed refinement.
4. **Shared knowledge graph** — one graph of repositories, revisions, files, modules, classes, functions and relationships, with provenance and confidence, linked to incidents.
5. **Reliable agent execution and human-in-the-loop** — controlled tools, retries/timeouts, persisted and recoverable state, approval checkpoints with pause/resume, audit trails.
6. **Interactive engineering dashboard** — Next.js + React Flow UI for all of the above.

## Guiding principles

From the README's Engineering Principles; these are binding constraints, restated in [CLAUDE.md](../../CLAUDE.md):

- **Evidence-first** — findings must cite traceable evidence.
- **Deterministic before semantic** — source-derived facts first; AI interpretation is layered on and kept distinguishable.
- **Shared knowledge** — one knowledge graph for code intelligence and investigation; no separate graphs.
- **Revision awareness** — facts and source references are tied to repository revisions.
- **Controlled agent autonomy** — agents act only through explicitly defined tools with backend-enforced permissions.
- **Human oversight** — explicit authorization for repository changes, merges and deployments.
- **Safe code modification** — isolated, reviewable, validated changes. Repository analysis never modifies the target repository.
- **Observable execution** — agent decisions, tool calls, failures, retries and recovery are inspectable.
- **Incremental development** — every capability has measurable outcomes and automated tests.

## Target repository

The initial analysis/investigation target is the separate `incidentops-lab` repository (a FastAPI + Next.js e-commerce application with Prometheus, Jaeger and Grafana). IncidentOps itself is the product repository. See [development-setup.md](../engineering/development-setup.md#target-repository-incidentops-lab).
