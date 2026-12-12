"use client";

import { useState } from "react";
import type { Evidence, Investigation, Report, Snippet } from "@/lib/api";
import { useApi } from "@/lib/use-api";
import { CodeSnippet } from "./code-snippet";
import { Card, ErrorNote, Muted } from "./ui";

function Verified({ verified }: { verified: boolean }) {
  return (
    <span className="text-sm whitespace-nowrap text-muted">
      <span aria-hidden>{verified ? "✓" : "⚠"}</span>{" "}
      {verified ? "Reference verified" : "Reference not verified"}
    </span>
  );
}

function reference(item: Evidence): string {
  if (item.kind === "event") return `Event ${item.event_id ?? "(not named)"}`;
  if (item.kind === "metric") {
    const value =
      typeof item.value === "number"
        ? Number(item.value.toPrecision(4))
        : item.value;
    const name = item.metric ?? "(metric not named)";
    return value === null ? name : `${name} = ${value}`;
  }
  if (item.file && item.line) return `${item.file}:${item.line}`;
  return item.symbol_id ?? item.file ?? "(no location)";
}

function EvidenceItem({ item, snippet }: { item: Evidence; snippet?: Snippet }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="space-y-2 border-t border-line py-3 first:border-t-0 first:pt-0 last:pb-0">
      <p>{item.note}</p>
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <span className="font-mono text-xs break-all">{reference(item)}</span>
        <Verified verified={item.verified} />
        {snippet && (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className="cursor-pointer text-sm text-accent hover:underline"
          >
            {open ? "Hide code" : "Show code"}
          </button>
        )}
      </div>
      {open && snippet && (
        <CodeSnippet snippet={snippet} marked={item.line ? [item.line] : []} />
      )}
    </li>
  );
}

function FunctionToChange({
  target,
  evidence,
  snippet,
  missing,
}: {
  target: NonNullable<Report["function_to_change"]>;
  evidence: Evidence[];
  snippet?: Snippet;
  missing: boolean;
}) {
  const marked = evidence.flatMap((item) =>
    item.line && item.symbol_id && item.symbol_id === target.symbol_id
      ? [item.line]
      : [],
  );
  return (
    <Card
      title="Function to change"
      aside={<Verified verified={target.verified} />}
    >
      <p className="mb-3 font-mono text-sm break-all">
        {target.function && (
          <strong className="mr-2">{target.function}</strong>
        )}
        <span className="text-muted">{target.file}</span>
      </p>
      {snippet && (
        <>
          <CodeSnippet snippet={snippet} marked={marked} />
          <p className="mt-2 text-sm text-muted">
            The code as it is in the checkout now, not as it was during the
            investigation.
          </p>
        </>
      )}
      {missing && (
        <Muted>
          Its source cannot be shown: the function is not in the code graph, or
          its file cannot be read.
        </Muted>
      )}
    </Card>
  );
}

/** What the agent reported, with the code it refers to. */
export function ReportView({
  investigation,
  report,
}: {
  investigation: Investigation;
  report: Report;
}) {
  const snippets = useApi<Snippet[]>(
    `/investigations/${investigation.id}/snippets`,
  );
  const target = report.function_to_change;
  const snippetOf = (symbolId: string | null) =>
    snippets.data?.find((snippet) => snippet.symbol_id === symbolId);

  return (
    <>
      <Card title="Root cause">
        <p className="text-lg leading-relaxed">{investigation.root_cause}</p>
        {report.stop_reason !== "finished" && (
          <p className="mt-2 text-sm text-muted">
            The agent was cut off by its{" "}
            {report.stop_reason === "token_budget" ? "token budget" : "step limit"}
            , so this report rests on an unfinished search.
          </p>
        )}
      </Card>

      {snippets.error && (
        <ErrorNote>Source code cannot be shown. {snippets.error}</ErrorNote>
      )}

      {target && (
        <FunctionToChange
          target={target}
          evidence={report.evidence}
          snippet={snippetOf(target.symbol_id)}
          missing={!!snippets.data && !snippetOf(target.symbol_id)}
        />
      )}

      <Card title="Evidence">
        {report.evidence.length ? (
          <ul>
            {report.evidence.map((item, index) => (
              <EvidenceItem
                key={index}
                item={item}
                snippet={item.verified ? snippetOf(item.symbol_id) : undefined}
              />
            ))}
          </ul>
        ) : (
          <Muted>The agent cited no evidence.</Muted>
        )}
        <p className="mt-4 text-sm text-muted">
          “Reference verified” means that the cited code, event or metric
          exists. It does not mean that the conclusion is right.
        </p>
      </Card>

      <Card title="Suggested actions">
        {report.suggested_actions.length ? (
          <ol className="list-decimal space-y-1 pl-5">
            {report.suggested_actions.map((action, index) => (
              <li key={index}>{action}</li>
            ))}
          </ol>
        ) : (
          <Muted>None.</Muted>
        )}
      </Card>
    </>
  );
}
