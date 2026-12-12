import type { Step } from "@/lib/api";
import { formatCost, formatCount, formatDuration, formatNumber } from "@/lib/format";
import { Card, Muted, TextBlock } from "./ui";

function StepItem({ step }: { step: Step }) {
  const isTool = step.kind === "tool";
  return (
    <li className="border-t border-line first:border-t-0">
      <details>
        <summary className="flex cursor-pointer flex-wrap items-baseline gap-x-3 gap-y-1 py-2.5 text-sm hover:bg-page">
          <span className="w-6 text-right text-muted tabular-nums">{step.seq}</span>
          <span className="w-10 text-muted">{isTool ? "Tool" : "LLM"}</span>
          <span className="min-w-0 flex-1 truncate">
            <span className="font-medium">{step.name}</span>
            {isTool && step.input !== "{}" && (
              <span className="ml-2 font-mono text-xs text-muted">
                {step.input}
              </span>
            )}
          </span>
          {step.error && <span className="font-medium">⚠ Error</span>}
          {step.input_tokens !== null && (
            <span className="text-muted tabular-nums">
              {formatNumber(step.input_tokens)} in /{" "}
              {formatNumber(step.output_tokens ?? 0)} out
            </span>
          )}
          {!!step.cost_usd && (
            <span className="text-muted tabular-nums">
              {formatCost(step.cost_usd)}
            </span>
          )}
          <span className="w-16 text-right tabular-nums">
            {formatDuration(step.latency_ms)}
          </span>
        </summary>
        <div className="space-y-3 pb-4 pl-9">
          {step.error && <TextBlock label="Error" text={step.error} />}
          <TextBlock label="Input" text={step.input} />
          {step.output !== null && (
            <TextBlock label="Output" text={step.output || "(empty)"} />
          )}
        </div>
      </details>
    </li>
  );
}

export function StepTimeline({
  steps,
  running,
  title,
}: {
  steps: Step[];
  running: boolean;
  title: string;
}) {
  const tools = steps.filter((step) => step.kind === "tool").length;
  return (
    <Card
      title={title}
      aside={`${formatCount(steps.length - tools, "LLM call")}, ${formatCount(tools, "tool call")}`}
    >
      {steps.length ? (
        <ol>
          {steps.map((step) => (
            <StepItem key={step.id} step={step} />
          ))}
        </ol>
      ) : (
        <Muted>
          {running ? "Waiting for the first step…" : "No steps were recorded."}
        </Muted>
      )}
      {running && steps.length > 0 && (
        <p className="mt-2 text-sm text-muted">Working…</p>
      )}
    </Card>
  );
}
