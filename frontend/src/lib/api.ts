// Types mirror backend/src/incidentops_api/schemas.

export const INCIDENT_STATUSES = [
  "open",
  "investigating",
  "resolved",
  "closed",
] as const;

export type Incident = {
  id: string;
  title: string;
  description: string | null;
  status: string;
  severity: string;
  source: string;
  event_count: number;
  created_at: string;
  updated_at: string;
};

export type StackFrame = { file: string; line: number; function: string };

export type TelemetryEvent = {
  id: string;
  event_type: string;
  service: string;
  environment: string;
  severity: string;
  message: string;
  occurred_at: string | null;
  received_at: string;
  // Free-form: sent by the monitored service.
  attributes: Record<string, unknown>;
};

export type InvestigationStatus =
  | "pending"
  | "running"
  | "completed"
  | "needs_review"
  | "failed";

export type Evidence = {
  kind: "code" | "event" | "metric";
  note: string;
  symbol_id: string | null;
  file: string | null;
  line: number | null;
  event_id: string | null;
  metric: string | null;
  verified: boolean;
  value: boolean | number | null;
};

export type Report = {
  function_to_change: {
    file: string;
    function: string | null;
    symbol_id: string | null;
    verified: boolean;
  } | null;
  evidence: Evidence[];
  suggested_actions: string[];
  stop_reason: "finished" | "token_budget" | "step_limit";
};

export type Investigation = {
  id: string;
  incident_id: string;
  status: InvestigationStatus;
  category: "code" | "infrastructure" | "configuration" | "unknown" | null;
  root_cause: string | null;
  confidence: number | null;
  report: Report | null;
  error: string | null;
  tokens_total: number | null;
  cost_total: number | null;
  latency_ms: number | null;
  summary: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
};

export type Step = {
  id: string;
  seq: number;
  kind: "llm" | "tool";
  name: string;
  input: string;
  output: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  latency_ms: number;
  error: string | null;
};

export type Snippet = {
  symbol_id: string;
  file: string;
  start_line: number;
  end_line: number;
  source: string;
  truncated: boolean;
};

export type MetricsSummary = {
  investigations: number;
  by_status: Record<string, number>;
  by_category: Record<string, number>;
  measured_runs: number;
  tokens_total: number;
  tokens_avg: number | null;
  priced_runs: number;
  cost_total: number | null;
  cost_avg: number | null;
  latency_ms_p50: number | null;
  latency_ms_p95: number | null;
};

/** Calls the backend; throws an Error whose message can be shown to the user. */
export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/v1${path}`, init);
  const body: unknown = await response.json().catch(() => null);
  if (response.ok) return body as T;

  // FastAPI errors have a `detail`; the proxy's own error does not.
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") throw new Error(detail);
  if (detail) throw new Error(`The request was rejected (${response.status}).`);
  throw new Error(
    `The IncidentOps API did not answer (${response.status}). Is the backend running?`,
  );
}

export function post<T>(path: string): Promise<T> {
  return request<T>(path, { method: "POST" });
}

export function errorText(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause);
}
