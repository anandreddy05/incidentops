"use client";

import { useId, useState } from "react";
import { errorText, request, send, type Remediation } from "@/lib/api";
import { formatCount } from "@/lib/format";
import { Button, ErrorNote, Muted } from "./ui";

// MAX_REVIEW_ROUNDS in the backend, which enforces it.
const MAX_REVISIONS = 2;

const FIELD = "w-full rounded-md border border-line bg-page px-3 py-2 text-sm";

/**
 * A person's decision on the fix shown above it: publish it, have it revised or
 * drop it. The backend records every decision and sends nothing without one.
 */
export function Review({
  remediation,
  onDecided,
}: {
  remediation: Remediation;
  onDecided: () => void;
}) {
  const [comment, setComment] = useState("");
  const [actor, setActor] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const commentId = useId();
  const actorId = useId();
  const left = MAX_REVISIONS - remediation.review_rounds;
  const path = `/remediations/${remediation.id}`;

  async function decide(action: "approve" | "reject", withComment = false) {
    setBusy(true);
    setError(undefined);
    try {
      // The page may be behind, for example after the computer slept.
      const current = await request<Remediation>(path);
      if (current.diff !== remediation.diff) {
        throw new Error("The fix has changed. Look at the new version first.");
      }
      await send<Remediation>("POST", `${path}/${action}`, {
        actor: actor.trim() || null,
        ...(withComment && { comment: comment.trim() }),
      });
    } catch (cause) {
      setError(errorText(cause));
    }
    onDecided();
    setBusy(false);
  }

  return (
    <section aria-label="Your review" className="space-y-5 border-t border-line pt-4">
      <div className="max-w-xs">
        <label htmlFor={actorId} className="mb-1 block text-sm text-muted">
          Your name (optional, stored with the decision)
        </label>
        <input
          id={actorId}
          value={actor}
          maxLength={100}
          autoComplete="name"
          onChange={(event) => setActor(event.target.value)}
          className={FIELD}
        />
      </div>

      <div className="space-y-2">
        <Button onClick={() => decide("approve")} disabled={busy}>
          Approve and open a pull request
        </Button>
        <Muted>
          Pushes exactly this change to a branch of its own on GitHub. Merging stays up
          to you.
        </Muted>
      </div>

      {left > 0 ? (
        <div className="space-y-2">
          <label htmlFor={commentId} className="block text-sm text-muted">
            Or say what should be different
          </label>
          <textarea
            id={commentId}
            value={comment}
            rows={3}
            maxLength={4_000}
            onChange={(event) => setComment(event.target.value)}
            className={FIELD}
          />
          <Button
            onClick={() => decide("reject", true)}
            disabled={busy || !comment.trim()}
            secondary
          >
            Reject and have it revised
          </Button>
          <Muted>
            The coding agent revises its change and tests it again, which uses LLM
            tokens. {formatCount(left, "revision")} left.
          </Muted>
        </div>
      ) : (
        <Muted>
          The fix was revised {MAX_REVISIONS} times, so it can only be approved or
          dropped.
        </Muted>
      )}

      <div className="space-y-2">
        <Button onClick={() => decide("reject")} disabled={busy} secondary>
          Drop this fix
        </Button>
        <Muted>Nothing is published. You can let the agent start over.</Muted>
      </div>

      {error && <ErrorNote>{error}</ErrorNote>}
    </section>
  );
}
