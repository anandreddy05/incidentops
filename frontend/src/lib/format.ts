const numbers = new Intl.NumberFormat("en");
const times = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeStyle: "short",
});

export function formatNumber(value: number): string {
  return numbers.format(Math.round(value));
}

export function formatTime(value: string): string {
  return times.format(new Date(value));
}

/** Numbers stay on one line with their unit (\u00a0). */
export function formatDuration(ms: number): string {
  if (ms < 1_000) return `${Math.round(ms)}\u00a0ms`;
  if (ms < 60_000) return `${(ms / 1_000).toFixed(1)}\u00a0s`;
  const seconds = Math.round(ms / 1_000);
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

/** The backend records a cost of 0 when no token prices are configured. */
export function formatCost(usd: number | null): string {
  if (!usd) return "Not tracked";
  return `$${usd.toFixed(usd < 1 ? 4 : 2)}`;
}

/** 1 "run" → "1 run", 2 "run" → "2 runs" */
export function formatCount(count: number, noun: string): string {
  return `${formatNumber(count)} ${noun}${count === 1 ? "" : "s"}`;
}

export function formatPercent(share: number): string {
  return `${Math.round(share * 100)}%`;
}

/** Who works on an incident, as decided by a human. */
export function formatHandler(handler: "human" | "agents" | null): string {
  if (handler === null) return "Nobody yet";
  return handler === "human" ? "A person" : "The agents";
}

/** "needs_review" → "Needs review" */
export function humanize(value: string): string {
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
