"use client";

import Link from "next/link";
import { useState } from "react";
import {
  errorText,
  post,
  type Incident,
  type Investigation,
  type Step,
} from "@/lib/api";
import {
  formatCost,
  formatDuration,
  formatNumber,
  formatPercent,
} from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { RemediationCard } from "./remediation";
import { ReportView } from "./report";
import { StepTimeline } from "./step-timeline";
import { Button, Card, ErrorNote, Fact, Muted, StatusBadge } from "./ui";

const POLL_MS = 2_000;

/** What the agent's classification means for the next step. */
function nextStep({ status, category }: Investigation): string {
  if (status === "running") {
    return "The agent is working. Its steps appear below as they finish.";
  }
  if (category === "code") {
    return status === "completed"
      ? "A code defect, and the agent is sure enough: the coding agent goes on by itself if it is configured."
      : "A code defect, but the agent is not sure enough to go on by itself. Check the report, then decide whether the coding agent should write a fix.";
  }
  if (category === "infrastructure" || category === "configuration") {
    return "An operational incident, not a code defect, so there is nothing for the coding agent to fix. Follow the suggested actions.";
  }
  return "The agent could not tell whether this is a code defect or an operational incident. A person has to look at it.";
}

const CATEGORY_LABELS = {
  code: "Code defect",
  infrastructure: "Operational incident: infrastructure",
  configuration: "Operational incident: configuration",
  unknown: "Unclear",
};

export function InvestigationView({ id }: { id: string }) {
  // Polling follows the status, which is only known after the first answer.
  const [polling, setPolling] = useState(true);
  const pollMs = polling ? POLL_MS : null;
  const investigation = useApi<Investigation>(`/investigations/${id}`, pollMs);
  const steps = useApi<Step[]>(`/investigations/${id}/steps`, pollMs);
  const data = investigation.data;
  const incident = useApi<Incident>(data ? `/incidents/${data.incident_id}` : null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string>();

  const active = !data || data.status === "running";
  if (active !== polling) setPolling(active);

  if (!data) {
    return investigation.error ? (
      <ErrorNote>{investigation.error}</ErrorNote>
    ) : (
      <Muted>Loading…</Muted>
    );
  }

  async function start() {
    setStarting(true);
    setStartError(undefined);
    try {
      await post<Investigation>(`/investigations/${id}/run`);
    } catch (cause) {
      setStartError(errorText(cause));
    }
    investigation.reload();
    setStarting(false);
  }

  const running = data.status === "running";
  // The totals are stored when the run ends; until then the steps add up.
  const tokens =
    data.tokens_total ??
    (running
      ? (steps.data ?? []).reduce(
          (sum, step) => sum + (step.input_tokens ?? 0) + (step.output_tokens ?? 0),
          0,
        )
      : null);

  return (
    <>
      <div className="space-y-1">
        <Link
          href={`/incidents/${data.incident_id}`}
          className="text-sm text-accent hover:underline"
        >
          ← {incident.data?.title ?? "Incident"}
        </Link>
        <h1 className="text-2xl font-semibold">Investigation</h1>
      </div>

      {investigation.error && <ErrorNote>{investigation.error}</ErrorNote>}

      <Card>
        <dl className="flex flex-wrap gap-x-10 gap-y-4">
          <Fact label="Status">
            <StatusBadge status={data.status} />
          </Fact>
          {data.category && <Fact label="Classified as">{CATEGORY_LABELS[data.category]}</Fact>}
          {data.confidence !== null && (
            <Fact label="Model’s own confidence">{formatPercent(data.confidence)}</Fact>
          )}
          {tokens !== null && <Fact label="Tokens">{formatNumber(tokens)}</Fact>}
          {data.latency_ms !== null && (
            <>
              <Fact label="Cost">{formatCost(data.cost_total)}</Fact>
              <Fact label="Duration">{formatDuration(data.latency_ms)}</Fact>
            </>
          )}
        </dl>
        {data.report || running ? (
          <p className="mt-4 text-sm text-muted">
            {nextStep(data)}
            {data.confidence !== null &&
              " The confidence is not calibrated: wrong reports in the evals also scored 95% or more."}
          </p>
        ) : null}
      </Card>

      {data.status === "pending" && (
        <Card title="Not started">
          <div className="space-y-3">
            {startError && <ErrorNote>{startError}</ErrorNote>}
            <Button onClick={start} disabled={starting}>
              Start investigation
            </Button>
          </div>
        </Card>
      )}

      {data.error && (
        <ErrorNote>
          {data.error === "interrupted"
            ? "The run was interrupted by a restart of the API. Start a new one from the incident."
            : data.error}
        </ErrorNote>
      )}

      {data.report && <ReportView investigation={data} report={data.report} />}

      {data.report && data.category === "code" && (
        <RemediationCard investigation={data} />
      )}

      {!data.report && data.summary && (
        <Card title="Summary" aside="Rule-based run, from before the agent">
          <p>{data.summary}</p>
        </Card>
      )}

      {steps.error && <ErrorNote>{steps.error}</ErrorNote>}
      {steps.data && data.status !== "pending" && (
        <StepTimeline
          title="Steps of the investigation agent"
          steps={steps.data}
          running={running}
        />
      )}
    </>
  );
}
