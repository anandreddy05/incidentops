"use client";

import { useState } from "react";
import {
  errorText,
  post,
  type Investigation,
  type Remediation,
  type Step,
} from "@/lib/api";
import { formatCount, formatDuration, formatNumber } from "@/lib/format";
import { useApi } from "@/lib/use-api";
import { Review } from "./review";
import { StepTimeline } from "./step-timeline";
import { Button, Card, ErrorNote, Fact, Muted, StatusBadge, TextBlock } from "./ui";

const RUNNING_POLL_MS = 2_000;
// Also while nothing runs: the backend starts a confident fix by itself.
const IDLE_POLL_MS = 5_000;

function Diff({ text }: { text: string }) {
  return (
    <div
      tabIndex={0}
      role="region"
      aria-label="Proposed change"
      className="max-h-[32rem] overflow-auto rounded-md border border-line bg-page p-3 font-mono text-xs leading-5"
    >
      <div className="w-max min-w-full">
        {text.split("\n").map((line, index) => {
          const header = /^(diff|index|---|\+\+\+|@@|new file)/.test(line);
          const color = header
            ? "text-muted"
            : line.startsWith("+")
              ? "bg-good/15"
              : line.startsWith("-")
                ? "bg-critical/15"
                : "";
          return (
            <code key={index} className={`block whitespace-pre ${color}`}>
              {line || " "}
            </code>
          );
        })}
      </div>
    </div>
  );
}

function Result({ remediation }: { remediation: Remediation }) {
  const { test_results: results, diff } = remediation;
  return (
    <>
      {results && (
        <ul className="space-y-1 text-sm">
          <li>
            {formatCount(results.tests, "test")} ran, {results.failures + results.errors}{" "}
            failed
          </li>
          {results.fails_without_fix !== null && (
            <li>
              {results.fails_without_fix
                ? "The regression test fails without the fix and passes with it."
                : "The regression test does not fail without the fix, so it proves nothing."}
            </li>
          )}
          {results.problem && <li>{results.problem}</li>}
        </ul>
      )}
      {diff && <Diff text={diff} />}
      {results && !results.passed && (
        <TextBlock label="Test output" text={results.output} />
      )}
    </>
  );
}

/** The coding agent's work on a code defect: its newest run. */
export function RemediationCard({ investigation }: { investigation: Investigation }) {
  const [polling, setPolling] = useState(IDLE_POLL_MS);
  const path = `/investigations/${investigation.id}/remediations`;
  const remediations = useApi<Remediation[]>(path, polling);
  const newest = remediations.data?.[0];
  const working = newest?.status === "running" || newest?.status === "revising";
  const running = working || newest?.status === "approved";
  const steps = useApi<Step[]>(
    newest ? `/remediations/${newest.id}/steps` : null,
    running ? RUNNING_POLL_MS : null,
  );
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string>();

  const wanted = running ? RUNNING_POLL_MS : IDLE_POLL_MS;
  if (wanted !== polling) setPolling(wanted);

  async function start() {
    setStarting(true);
    setStartError(undefined);
    try {
      await post<Remediation>(path);
    } catch (cause) {
      setStartError(errorText(cause));
    }
    remediations.reload();
    setStarting(false);
  }

  return (
    <>
      <Card title="Fix">
        <div className="space-y-4">
          {remediations.error && <ErrorNote>{remediations.error}</ErrorNote>}
          {newest && (
            <dl className="flex flex-wrap gap-x-10 gap-y-4">
              <Fact label="Status">
                <StatusBadge status={newest.status} />
              </Fact>
              <Fact label="Test runs">{newest.attempts}</Fact>
              {newest.review_rounds > 0 && (
                <Fact label="Revisions">{newest.review_rounds}</Fact>
              )}
              {newest.tokens_total !== null && (
                <Fact label="Tokens">{formatNumber(newest.tokens_total)}</Fact>
              )}
              {newest.latency_ms !== null && (
                <Fact label="Duration">{formatDuration(newest.latency_ms)}</Fact>
              )}
              <Fact label="Branch">
                <span className="font-mono text-sm break-all">{newest.branch}</span>
              </Fact>
              {newest.pr_url && (
                <Fact label="Pull request">
                  <a
                    href={newest.pr_url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-accent break-all hover:underline"
                  >
                    {newest.pr_url.replace("https://github.com/", "")}
                  </a>
                </Fact>
              )}
            </dl>
          )}
          {newest?.status === "running" && (
            <Muted>
              The coding agent is working in its own clone of the repository.
            </Muted>
          )}
          {newest?.status === "revising" && (
            <p>
              The coding agent is revising its change. Until it is done, you see the one
              that was rejected.
            </p>
          )}
          {newest?.status === "approved" && (
            <p>Approved. The branch is being pushed and the pull request opened.</p>
          )}
          {newest?.status === "rejected" && (
            <p>This fix was dropped. Nothing was published.</p>
          )}
          {newest?.status === "awaiting_review" && (
            <p>
              The fix is ready for your review. Nothing was committed or pushed; the
              change is only in <span className="break-all">{newest.workspace_path}</span>
              .
            </p>
          )}
          {newest?.status === "pr_opened" && (
            <p>
              The fix is published. Check the test run on the pull request; merging it is
              up to you.
            </p>
          )}
          {newest?.error && <ErrorNote>{newest.error}</ErrorNote>}
          {newest && <Result remediation={newest} />}
          {newest?.status === "awaiting_review" && (
            // A revised fix gets an empty form.
            <Review
              key={`${newest.id}-${newest.review_rounds}`}
              remediation={newest}
              onDecided={remediations.reload}
            />
          )}
          {remediations.data && (!newest || ["failed", "rejected"].includes(newest.status)) && (
            <>
              {!newest && (
                <Muted>
                  No fix was started. The coding agent starts by itself only if the
                  report passed the confidence gate and the agent is configured.
                </Muted>
              )}
              {startError && <ErrorNote>{startError}</ErrorNote>}
              <Button onClick={start} disabled={starting}>
                {newest ? "Try again" : "Let the coding agent write a fix"}
              </Button>
            </>
          )}
        </div>
      </Card>
      {newest && steps.data && (
        <StepTimeline
          title="Steps of the coding agent"
          steps={steps.data}
          running={working}
        />
      )}
    </>
  );
}
