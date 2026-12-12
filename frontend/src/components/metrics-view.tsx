"use client";

import type { MetricsSummary } from "@/lib/api";
import {
  formatCost,
  formatCount,
  formatDuration,
  formatNumber,
  formatPercent,
  humanize,
} from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { Card, ErrorNote, Muted } from "./ui";

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="rounded-lg border border-line bg-surface p-5">
      <p className="text-sm text-muted">{label}</p>
      <p className="mt-1 text-2xl font-semibold">{value}</p>
      <p className="mt-1 text-sm text-muted">{note}</p>
    </div>
  );
}

/** Counts as labeled bars; every value is printed, so nothing needs a hover. */
function Breakdown({ title, counts }: { title: string; counts: Record<string, number> }) {
  const rows = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const total = rows.reduce((sum, [, count]) => sum + count, 0);
  return (
    <Card title={title}>
      {rows.length ? (
        <table className="w-full text-sm">
          <tbody>
            {rows.map(([name, count]) => (
              <tr key={name}>
                <th scope="row" className="w-32 py-1.5 text-left font-normal">
                  {humanize(name)}
                </th>
                <td className="px-3">
                  <div
                    aria-hidden
                    className="h-3 rounded-r bg-bar"
                    style={{ width: `${(count / rows[0][1]) * 100}%` }}
                  />
                </td>
                <td className="w-20 text-right tabular-nums">
                  {count}{" "}
                  <span className="text-muted">({formatPercent(count / total)})</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <Muted>Nothing to count yet.</Muted>
      )}
    </Card>
  );
}

export function MetricsView() {
  const { data, error } = useApi<MetricsSummary>("/metrics/summary", 10_000);

  return (
    <>
      <h1 className="text-2xl font-semibold">Metrics</h1>
      {error && <ErrorNote>{error}</ErrorNote>}
      {!data && !error && <Muted>Loading…</Muted>}
      {data && (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Tile
              label="Investigations"
              value={formatNumber(data.investigations)}
              note={`${formatCount(data.measured_runs, "agent run")} measured`}
            />
            <Tile
              label="Tokens"
              value={formatNumber(data.tokens_total)}
              note={
                data.tokens_avg === null
                  ? "No runs yet"
                  : `${formatNumber(data.tokens_avg)} per run on average`
              }
            />
            <Tile
              label="LLM cost"
              value={formatCost(data.cost_total)}
              note={
                data.measured_runs === 0
                  ? "No runs yet"
                  : data.cost_avg === null
                    ? "No token prices configured"
                    : `${formatCost(data.cost_avg)} on average over ${formatCount(data.priced_runs, "priced run")}`
              }
            />
            <Tile
              label="Typical duration"
              value={
                data.latency_ms_p50 === null ? "–" : formatDuration(data.latency_ms_p50)
              }
              note={
                data.latency_ms_p95 === null
                  ? "No runs yet"
                  : `Median; 95% finish within ${formatDuration(data.latency_ms_p95)}`
              }
            />
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            <Breakdown title="Outcomes" counts={data.by_status} />
            <Breakdown title="Causes found" counts={data.by_category} />
          </div>
          <Muted>
            Tokens, cost and duration cover agent runs that ended, including failed
            ones. Summaries made during repository ingestion are not included.
          </Muted>
        </>
      )}
    </>
  );
}
