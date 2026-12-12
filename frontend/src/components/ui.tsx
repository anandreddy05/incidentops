import type { ReactNode } from "react";
import { humanize } from "@/lib/format";

type Tone = "good" | "warning" | "critical" | "active" | "neutral";

const TONES: Record<string, Tone> = {
  // Incidents
  open: "critical",
  investigating: "active",
  resolved: "good",
  closed: "neutral",
  // Investigations
  pending: "neutral",
  running: "active",
  completed: "good",
  needs_review: "warning",
  failed: "critical",
  // Remediations
  awaiting_review: "warning",
  revising: "active",
  approved: "active",
  pr_opened: "good",
  rejected: "neutral",
};

const DOTS: Record<Tone, string> = {
  good: "bg-good",
  warning: "bg-warning",
  critical: "bg-critical",
  active: "bg-bar animate-pulse motion-reduce:animate-none",
  neutral: "bg-muted",
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-line px-2.5 py-0.5 text-sm whitespace-nowrap">
      <span
        aria-hidden
        className={`size-2 rounded-full ${DOTS[TONES[status] ?? "neutral"]}`}
      />
      {humanize(status)}
    </span>
  );
}

export function Card({
  title,
  children,
  aside,
}: {
  title?: string;
  children: ReactNode;
  aside?: ReactNode;
}) {
  return (
    <section className="rounded-lg border border-line bg-surface p-5">
      {title && (
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-semibold">{title}</h2>
          {aside && <div className="text-sm text-muted">{aside}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="mt-0.5">{children}</dd>
    </div>
  );
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return (
    <p
      role="alert"
      className="rounded-lg border border-critical bg-surface px-4 py-3 text-sm"
    >
      <strong>Error: </strong>
      {children}
    </p>
  );
}

export function Muted({ children }: { children: ReactNode }) {
  return <p className="text-sm text-muted">{children}</p>;
}

export function Button({
  children,
  onClick,
  disabled,
  secondary,
}: {
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  secondary?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`cursor-pointer rounded-md border border-ink px-4 py-1.5 text-sm font-medium hover:opacity-85 disabled:cursor-default disabled:opacity-40 ${secondary ? "bg-surface text-ink" : "bg-ink text-surface"}`}
    >
      {children}
    </button>
  );
}

/** Scrollable, wrapped plain text, for trace input and output. */
export function TextBlock({ label, text }: { label: string; text: string }) {
  return (
    <div>
      <p className="mb-1 text-xs text-muted">{label}</p>
      <pre className="max-h-72 overflow-auto rounded-md border border-line bg-page p-3 font-mono text-xs break-words whitespace-pre-wrap">
        {text}
      </pre>
    </div>
  );
}
