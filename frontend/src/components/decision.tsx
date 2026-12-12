import type { Incident } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { Button, Card } from "./ui";

/**
 * Who works on an open incident. Nothing starts until a person hands it to the
 * agents; the backend refuses to run them before that.
 */
export function DecisionCard({
  incident,
  busy,
  running,
  onAgents,
  onHuman,
  onResolved,
}: {
  incident: Incident;
  busy: boolean;
  running: boolean;
  onAgents: () => void;
  onHuman: () => void;
  onResolved: () => void;
}) {
  const { handled_by: handler, decided_at: decidedAt } = incident;
  const decided = decidedAt && `Decided ${formatTime(decidedAt)}`;

  if (handler === "human") {
    return (
      <Card title="A person is fixing this" aside={decided}>
        <p className="mb-4">
          The agents do not start. Mark the incident as resolved when it is fixed, or
          hand it over.
        </p>
        <div className="flex flex-wrap gap-3">
          <Button onClick={onResolved} disabled={busy}>
            Mark as resolved
          </Button>
          <Button onClick={onAgents} disabled={busy || running} secondary>
            Let the agents handle it
          </Button>
        </div>
      </Card>
    );
  }

  if (handler === "agents") {
    return (
      <Card title="The agents may work on this" aside={decided}>
        <p className="mb-4">
          {running
            ? "The investigation is running. If you take over now, it finishes its report, but no fix is started."
            : "Open the newest investigation below for the result, or start another one."}
        </p>
        <div className="flex flex-wrap gap-3">
          {!running && (
            <Button onClick={onAgents} disabled={busy}>
              Investigate again
            </Button>
          )}
          <Button onClick={onHuman} disabled={busy} secondary>
            I’ll take over
          </Button>
        </div>
      </Card>
    );
  }

  return (
    <Card title="Do you know this error?">
      <p className="mb-4">
        If you do, fix it yourself. If not, let the agents handle it: they find out
        whether it is a code defect or an operational incident. For a code defect they
        are sure about, they go on to write a fix and a regression test for your
        review. For anything else you get a report with suggested actions. This uses
        LLM tokens.
      </p>
      <div className="flex flex-wrap gap-3">
        <Button onClick={onAgents} disabled={busy || running}>
          Let the agents handle it
        </Button>
        <Button onClick={onHuman} disabled={busy} secondary>
          I know it, I’ll fix it
        </Button>
      </div>
    </Card>
  );
}
