# Data Model (PostgreSQL)

**Responsibility (intended, per README):** incidents, telemetry, investigations, evidence, execution history, approvals, remediation records, audit data. **Current:** the first three, remediations and approvals, plus repository ingestion runs, the code-summary cache and the agent execution trace. Graph data belongs in Neo4j ([knowledge-graph.md](knowledge-graph.md)).

ORM: SQLAlchemy 2.0 declarative (`Mapped`/`mapped_column`) in `backend/src/incidentops_api/models.py`; base in `db/base.py`. Sync engine (`psycopg` 3) in `db/session.py`.

## Current schema

```mermaid
erDiagram
    incidents ||--o{ telemetry_events : "incident_id (SET NULL)"
    incidents ||--o{ investigations : "incident_id (CASCADE)"
    investigations ||--o{ remediations : "investigation_id (CASCADE)"
    remediations ||--o{ approvals : "remediation_id (CASCADE)"
    approvals {
        uuid id PK
        uuid remediation_id FK "indexed"
        string decision "10"
        text comment "nullable"
        string actor "100, nullable"
        string diff_sha256 "64"
        timestamptz created_at
    }
    remediations {
        uuid id PK
        uuid investigation_id FK "indexed; unique unless failed or rejected"
        string status "20, default running"
        string branch "100"
        text workspace_path
        string base_commit "64, nullable"
        text diff "nullable"
        json test_results "nullable"
        int attempts "default 0"
        int review_rounds "default 0"
        text pr_url "nullable"
        text error "nullable"
        int tokens_total "nullable"
        float cost_total "nullable"
        int latency_ms "nullable"
        timestamptz completed_at
        timestamptz created_at
        timestamptz updated_at
    }
    agent_steps {
        uuid id PK
        string run_type "20: investigation, remediation, summary"
        uuid run_id "no FK"
        int seq "unique with run_type, run_id"
        string kind "10: llm, tool"
        string name "200, model or tool"
        text input "truncated"
        text output "truncated, nullable"
        int input_tokens "nullable"
        int output_tokens "nullable"
        float cost_usd "nullable"
        int latency_ms
        text error "nullable"
        timestamptz created_at
    }
    code_summaries {
        uuid id PK
        string kind "20: function, class, module"
        string source_hash "64"
        text summary
        string model "100"
        int input_tokens
        int output_tokens
        float cost_usd
        int latency_ms
        timestamptz created_at
    }
    repository_ingestions {
        uuid id PK
        string repository "255, indexed"
        text repository_path
        string commit_sha "64, nullable"
        string status "20, default pending"
        json stats
        text error
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
    }
    incidents {
        uuid id PK
        string title "255"
        text description
        string status "50, default open"
        string severity "20, default medium"
        string source "100, default unknown"
        string fingerprint "64, indexed"
        int event_count "default 1"
        string handled_by "10, nullable: human, agents"
        timestamptz decided_at "nullable"
        timestamptz created_at
        timestamptz updated_at
    }
    telemetry_events {
        uuid id PK
        string event_type "100"
        string service "100"
        string environment "50"
        string severity "20"
        text message
        timestamptz occurred_at "nullable"
        json attributes
        uuid incident_id FK "nullable"
        timestamptz received_at
    }
    investigations {
        uuid id PK
        uuid incident_id FK "indexed"
        string status "20, default pending"
        string category "20, nullable"
        text root_cause
        float confidence "nullable"
        json report "nullable"
        text error "nullable"
        int tokens_total "nullable"
        float cost_total "nullable"
        int latency_ms "nullable"
        text summary "rule-based runs only"
        json findings "rule-based runs only"
        timestamptz started_at
        timestamptz completed_at
        timestamptz created_at
        timestamptz updated_at
    }
```

### Value conventions (not enforced by the database)

| Field | Values used in code |
|---|---|
| `incidents.status` | `open`, `investigating`, `resolved`, `closed` (only PATCH validates these) |
| `incidents.handled_by` | `NULL` (nobody decided), `human`, `agents` (approval for both agents, [backend.md](backend.md#human-decision)). `decided_at` is the time of the last decision |
| `incidents.severity` | Free string; ingestion uses `high` |
| `investigations.status` | `pending`, `running`, `completed` (passed the confidence gate, since Step 9), `needs_review` (a report that did not), `failed` (response schema `Literal`) |
| `investigations.category` | `code`, `infrastructure`, `configuration`, `unknown` |
| `investigations.report` | `function_to_change` (`file`, `function`, `symbol_id`, `verified`; only for category `code`, missing before 2026-12-12), `evidence[]` (`kind` `code`/`event`/`metric`, `note`, `symbol_id`, `file`, `line`, `event_id`, `metric`, `verified`, `value`), `suggested_actions[]`, `stop_reason` (`finished`, `token_budget`, `step_limit`) |
| `investigations.error` | `<exception type>: <message>`, or `interrupted` after a restart |
| `remediations.status` | `running`, `awaiting_review` (a diff whose tests passed), `revising` (rejected with a comment), `approved` (being published), `pr_opened`, `rejected`, `failed` |
| `remediations.test_results` | Last test run: `passed`, `problem`, `timed_out`, `exit_code`, `tests`, `failures`, `errors`, `skipped`, `regression_tests[]`, `fails_without_fix` (`null`: not checked), `output` (its end), `duration_ms` |
| `remediations.error` | Which limit was reached, `<exception type>: <message>`, or `interrupted` after a restart. With `awaiting_review`: why the approved fix was not published |
| `remediations.attempts`, `tokens_total`, `cost_total`, `latency_ms` | Sums over all review rounds; `diff` and `test_results` are those of the last one |
| `approvals.decision` | `approve`, `reject`. Rows are never changed. `diff_sha256` is the hash of the reviewed `remediations.diff`; `actor` is what the caller said |
| `investigations.findings[]` | Only on rows from before the agent (Step 8). Objects with `type` (`missing_telemetry`, `event_summary`, `http_5xx`, `source_code_evidence`), `description`, `evidence_event_ids`, optional `evidence` |
| `repository_ingestions.status` | `pending`, `running`, `completed`, `failed` |
| `repository_ingestions.stats` | Counts read back from Neo4j (`repositories`, `files`, `classes`, `functions`, `contains`, `defines`, `imports`, `calls`), `shadowed_definitions`, and `expected` (the builder's counts) |
| `telemetry_events.attributes` | Free JSON; ingestion reads `status_code`, `route`, `path`, `exception_type`, `stack_frames`. The lab also sends `method`, `request_id`, `duration_ms`, `exception_message`. Ingestion adds `normalized_stack_frames` (see [backend.md](backend.md#stack-frame-normalization)); raw `stack_frames` are kept for provenance |

`code_summaries` (plan Step 6) caches LLM summaries of functions, classes and modules, keyed by `(kind, source_hash)`: the symbol's `source_hash` or, for modules, the SHA-256 of the file. Re-ingestion rewrites the Neo4j subgraph, so summaries are restored from here and an unchanged symbol never costs a second LLM call. Not tied to a repository (identical code shares a summary). Only LLM summaries are stored, with the model, tokens, cost and latency of the call that made them; docstring summaries are derived on every ingestion. Per-run totals are in `repository_ingestions.stats.summaries`.

`agent_steps` (plan Step 7) is the trace of every LLM and tool call, written by `StepRecorder` ([agentic-workflows.md](agentic-workflows.md#observability)). `run_id` is an `investigations.id` (`run_type` `investigation`), a `remediations.id` (`remediation`) or a `repository_ingestions.id` (`summary`); it has no foreign key because the target depends on `run_type`, so steps outlive a deleted run. `seq` is the order in which calls started and can have gaps. Token and cost columns are `NULL` for tool calls and when the provider reported no usage, which is different from 0. `created_at` is when the call ended.

## Migrations

Alembic, `backend/migrations/`, linear history:

| Revision | Change |
|---|---|
| `bdb42551a933` | create `incidents` |
| `46038c7eca8d` | create `telemetry_events` |
| `24987b33953b` | add `incidents.fingerprint` (+ index) and `telemetry_events.incident_id` FK |
| `49e8272eedd1` | add `incidents.event_count` |
| `8673899e0321` | create `investigations` |
| `95c56675de70` | create `repository_ingestions` (plan Step 5) |
| `c2ca56f3650b` | create `code_summaries`, unique (`kind`, `source_hash`) (plan Step 6) |
| `34e91f73b349` | create `agent_steps`, unique (`run_type`, `run_id`, `seq`) (plan Step 7) |
| `68c2c1ba4cb5` | `investigations`: add `category`, `confidence`, `report`, `error`, `tokens_total`, `cost_total`, `latency_ms`, `updated_at` (plan Step 8) |
| `545df3a42b90` | create `remediations`, with a unique index on `investigation_id` where `status <> 'failed'` (plan Step 12) |
| `3c320f11fdb2` | add `incidents.handled_by` and `decided_at`; existing incidents stay undecided |
| `bb6aef3d851a` (head) | create `approvals`, add `remediations.review_rounds`, and let the unique index ignore `rejected` too (plan Step 13). The downgrade turns `rejected` into `failed` |

The tables `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` and `checkpoint_migrations` hold the state of paused agents. LangGraph's checkpointer creates and migrates them itself on first use; `migrations/env.py` hides them from autogenerate.

On 2026-12-10, the local database was at head and `alembic check` reported no drift. `migrations/env.py` takes the URL from `Settings.database_url` and uses `Base.metadata` for autogenerate. How to add migrations: [coding-conventions.md](../engineering/coding-conventions.md#adding-a-model-and-migration).

Evidence stays inside `investigations.report` for the MVP and references graph nodes by canonical symbol ID ([knowledge-graph.md](knowledge-graph.md#mvp-schema-decided)). A separate evidence table is deferred.

## Gaps against requirements

| Gap | Impact |
|---|---|
| No enums/check constraints on status/severity | Invalid values can be stored via create endpoints |
| `report` is `JSON` (not `JSONB`), no evidence/hypothesis tables | Cannot query, link or audit evidence (INV-4, NFR-2) |
| No unique constraint for open-incident fingerprint | Concurrent 5xx events can create duplicate incidents |
| Fingerprint falls back to raw `path` | Paths containing IDs would create one incident per ID |
| Only 5xx events with integer `status_code` link to incidents | Other events are stored unattached |
| `investigations` does not record what triggered a run | Incomplete audit trail (HITL-6) |
| No table for approvals | Planned above |
| No tables for repositories/revisions or a general audit log | Deferred; see [roadmap](../engineering/implementation-roadmap.md#deferred-work-post-mvp-backlog) |
| API tests use SQLite, not PostgreSQL | JSON behaviour and migrations are not tested |
