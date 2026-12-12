"use client";

import Link from "next/link";
import { useState } from "react";
import { INCIDENT_STATUSES, needsDecision, type Incident } from "@/lib/api";
import { formatHandler, formatTime, humanize } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { ErrorNote, Muted, StatusBadge } from "./ui";

const PAGE_SIZE = 20;
const POLL_MS = 5_000;

export function IncidentList() {
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);

  const query = new URLSearchParams({
    limit: String(PAGE_SIZE),
    offset: String(offset),
    ...(status && { status_filter: status }),
  });
  const { data: incidents, error } = useApi<Incident[]>(
    `/incidents?${query}`,
    POLL_MS,
  );

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Incidents</h1>
        <label className="text-sm text-muted">
          Status{" "}
          <select
            value={status}
            onChange={(event) => {
              setStatus(event.target.value);
              setOffset(0);
            }}
            className="ml-1 rounded-md border border-line bg-surface px-2 py-1 text-ink"
          >
            <option value="">All</option>
            {INCIDENT_STATUSES.map((value) => (
              <option key={value} value={value}>
                {humanize(value)}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <ErrorNote>{error}</ErrorNote>}
      {!incidents && !error && <Muted>Loading…</Muted>}
      {incidents?.length === 0 && (
        <Muted>
          {status || offset
            ? "No incidents match."
            : "No incidents yet. They appear here when a monitored service reports a server error."}
        </Muted>
      )}

      {!!incidents?.length && (
        <div className="overflow-x-auto rounded-lg border border-line bg-surface">
          <table className="w-full text-left text-sm">
            <thead className="text-muted">
              <tr>
                {["Incident", "Severity", "Status", "Handled by", "Events", "Created"].map(
                  (heading) => (
                    <th key={heading} className="px-4 py-2.5 font-normal">
                      {heading}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {incidents.map((incident) => (
                <tr key={incident.id} className="border-t border-line hover:bg-page">
                  <td className="px-4 py-3">
                    <Link
                      href={`/incidents/${incident.id}`}
                      className="font-medium hover:underline"
                    >
                      {incident.title}
                    </Link>
                  </td>
                  <td className="px-4 py-3">{humanize(incident.severity)}</td>
                  <td className="px-4 py-3">
                    <StatusBadge status={incident.status} />
                  </td>
                  <td className="px-4 py-3 whitespace-nowrap">
                    {needsDecision(incident) ? (
                      <strong className="font-medium">Needs your decision</strong>
                    ) : incident.handled_by ? (
                      formatHandler(incident.handled_by)
                    ) : (
                      "–"
                    )}
                  </td>
                  <td className="px-4 py-3 tabular-nums">{incident.event_count}</td>
                  <td className="px-4 py-3 whitespace-nowrap">
                    {formatTime(incident.created_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {(offset > 0 || incidents?.length === PAGE_SIZE) && (
        <div className="flex gap-4 text-sm">
          <button
            type="button"
            disabled={offset === 0}
            onClick={() => setOffset(offset - PAGE_SIZE)}
            className="cursor-pointer text-accent disabled:cursor-default disabled:opacity-40"
          >
            Newer
          </button>
          <button
            type="button"
            disabled={incidents?.length !== PAGE_SIZE}
            onClick={() => setOffset(offset + PAGE_SIZE)}
            className="cursor-pointer text-accent disabled:cursor-default disabled:opacity-40"
          >
            Older
          </button>
        </div>
      )}
    </>
  );
}
