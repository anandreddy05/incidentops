"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import {
  errorText,
  INCIDENT_STATUSES,
  isFinished,
  post,
  send,
  type Handler,
  type Incident,
  type Investigation,
  type TelemetryEvent,
} from "@/lib/api";
import { formatHandler, formatPercent, formatTime, humanize } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { DecisionCard } from "./decision";
import { StackTrace } from "./stack-trace";
import { Card, ErrorNote, Fact, Muted, StatusBadge } from "./ui";

const POLL_MS = 5_000;
const EVENTS_SHOWN = 20;

// Shown in places of their own.
const HIDDEN_ATTRIBUTES = new Set([
  "stack_frames",
  "normalized_stack_frames",
  "exception_type",
  "exception_message",
]);

function EventItem({ event, newest }: { event: TelemetryEvent; newest: boolean }) {
  const { exception_type: type, exception_message: message } = event.attributes;
  const attributes = Object.entries(event.attributes).filter(
    ([name, value]) => !HIDDEN_ATTRIBUTES.has(name) && value !== null,
  );
  return (
    <li className="border-t border-line first:border-t-0">
      <details open={newest}>
        <summary className="cursor-pointer py-3">
          <span className="font-medium">
            {typeof type === "string" ? type : event.message}
          </span>
          <span className="ml-3 text-sm text-muted">
            {formatTime(event.occurred_at ?? event.received_at)}
          </span>
        </summary>
        <div className="space-y-4 pb-5">
          {typeof message === "string" && (
            <p className="max-h-40 overflow-auto font-mono text-sm break-words whitespace-pre-wrap">
              {message}
            </p>
          )}
          <dl className="flex flex-wrap gap-x-8 gap-y-3 text-sm">
            <Fact label="Message">{event.message}</Fact>
            <Fact label="Service">{event.service}</Fact>
            <Fact label="Environment">{event.environment}</Fact>
            {attributes.map(([name, value]) => (
              <Fact key={name} label={humanize(name)}>
                <span className="break-all">
                  {typeof value === "object" ? JSON.stringify(value) : String(value)}
                </span>
              </Fact>
            ))}
          </dl>
          <StackTrace attributes={event.attributes} />
        </div>
      </details>
    </li>
  );
}

function InvestigationLink({ investigation }: { investigation: Investigation }) {
  const { category, confidence, root_cause: rootCause } = investigation;
  return (
    <li className="border-t border-line first:border-t-0">
      <Link
        href={`/investigations/${investigation.id}`}
        className="block space-y-1 py-3 hover:bg-page"
      >
        <span className="flex flex-wrap items-center gap-3 text-sm">
          <StatusBadge status={investigation.status} />
          {category && <span>{humanize(category)}</span>}
          {confidence !== null && (
            <span className="text-muted">
              model’s confidence {formatPercent(confidence)}
            </span>
          )}
          <span className="text-muted">{formatTime(investigation.created_at)}</span>
        </span>
        <span className="block">
          {rootCause ?? investigation.error ?? investigation.summary}
        </span>
      </Link>
    </li>
  );
}

export function IncidentView({ id }: { id: string }) {
  const router = useRouter();
  const incident = useApi<Incident>(`/incidents/${id}`, POLL_MS);
  const events = useApi<TelemetryEvent[]>(
    `/incidents/${id}/events?limit=${EVENTS_SHOWN}`,
    POLL_MS,
  );
  const investigations = useApi<Investigation[]>(
    `/incidents/${id}/investigations`,
    POLL_MS,
  );
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string>();

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setActionError(undefined);
    try {
      await action();
    } catch (cause) {
      setActionError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  async function decide(handler: Handler) {
    await send<Incident>("POST", `/incidents/${id}/decision`, {
      handled_by: handler,
    });
    incident.reload();
  }

  const investigate = () =>
    act(async () => {
      await decide("agents");
      // One that could not be started earlier (no LLM configured) is reused.
      const waiting = investigations.data?.find(({ status }) => status === "pending");
      const { id: investigationId } =
        waiting ?? (await post<Investigation>(`/incidents/${id}/investigations`));
      try {
        await post<Investigation>(`/investigations/${investigationId}/run`);
      } catch (cause) {
        investigations.reload();
        throw cause;
      }
      router.push(`/investigations/${investigationId}`);
    });

  const changeStatus = (status: string) =>
    act(async () => {
      await send<Incident>("PATCH", `/incidents/${id}`, { status });
      incident.reload();
    });

  const data = incident.data;
  if (!data) {
    return incident.error ? (
      <ErrorNote>{incident.error}</ErrorNote>
    ) : (
      <Muted>Loading…</Muted>
    );
  }

  const running = !!investigations.data?.some(({ status }) => status === "running");
  // Incidents made by hand have a description of their own; the others repeat
  // their newest event there.
  const description = events.data?.length === 0 ? data.description : null;

  return (
    <>
      <h1 className="text-2xl font-semibold break-words">{data.title}</h1>

      {incident.error && <ErrorNote>{incident.error}</ErrorNote>}
      {actionError && <ErrorNote>{actionError}</ErrorNote>}

      <Card>
        <dl className="flex flex-wrap gap-x-10 gap-y-4">
          <Fact label="Status">
            <select
              aria-label="Status"
              value={data.status}
              disabled={busy}
              onChange={(event) => changeStatus(event.target.value)}
              className="rounded-md border border-line bg-surface px-2 py-0.5"
            >
              {INCIDENT_STATUSES.map((value) => (
                <option key={value} value={value}>
                  {humanize(value)}
                </option>
              ))}
            </select>
          </Fact>
          <Fact label="Handled by">{formatHandler(data.handled_by)}</Fact>
          <Fact label="Severity">{humanize(data.severity)}</Fact>
          <Fact label="Source">{data.source}</Fact>
          <Fact label="Events">{data.event_count}</Fact>
          <Fact label="Created">{formatTime(data.created_at)}</Fact>
        </dl>
        {description && <p className="mt-4 whitespace-pre-wrap">{description}</p>}
      </Card>

      {!isFinished(data) && (
        <DecisionCard
          incident={data}
          busy={busy || !investigations.data}
          running={running}
          onAgents={investigate}
          onHuman={() => act(() => decide("human"))}
          onResolved={() => changeStatus("resolved")}
        />
      )}

      <Card title="Investigations">
        {investigations.error && <ErrorNote>{investigations.error}</ErrorNote>}
        {investigations.data?.length === 0 && (
          <Muted>None yet. Agents only start when you say so.</Muted>
        )}
        <ul>
          {investigations.data?.map((investigation) => (
            <InvestigationLink key={investigation.id} investigation={investigation} />
          ))}
        </ul>
      </Card>

      <Card
        title="Events"
        aside={
          events.data?.length === EVENTS_SHOWN && `Newest ${EVENTS_SHOWN} shown`
        }
      >
        {events.error && <ErrorNote>{events.error}</ErrorNote>}
        {events.data?.length === 0 && <Muted>No events were received.</Muted>}
        <ul>
          {events.data?.map((event, index) => (
            <EventItem key={event.id} event={event} newest={index === 0} />
          ))}
        </ul>
      </Card>
    </>
  );
}
