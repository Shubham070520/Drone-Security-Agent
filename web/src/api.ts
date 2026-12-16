// Typed client for the backend API (all under /api). The browser never talks to OpenRouter.

export type Severity = "INFO" | "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type AlertStatus = "open" | "updated" | "acknowledged" | "resolved";
export type Mode = "precomputed" | "live" | "rules";

export interface Scenario {
  id: string;
  title: string;
  description: string;
  events: number;
  precomputed: boolean;
}

export interface Zone {
  id: string;
  name: string;
}

export interface Status {
  live_available: boolean;
  llm_budget_usd: number;
  llm_spent_today_usd: number;
  budget_reached: boolean;
  active_runs: number;
  property: { name: string; timezone: string; zones: Zone[] };
}

export interface RunInfo {
  run_id: number;
  scenario_id: string;
  title: string;
  mode: Mode;
  speed: number | null;
  status: string;
  frames: number;
  alerts: number;
  open_alerts: number;
  decisions: number;
  llm_cost_usd: number;
  first_event_t: string | null;
  last_event_t: string | null;
  note?: string;
  live: { active: boolean; paused?: boolean; speed?: number | null; current_time?: string | null };
}

export interface Alert {
  alert_id: number;
  rule_id: string;
  severity: Severity;
  status: AlertStatus;
  hard: boolean;
  entity_id: string | null;
  zone: string | null;
  drone_id: string | null;
  first_t: string;
  last_t: string;
  message: string;
  rationale: string | null;
  recommendation: string | null;
  evidence_frame_ids: number[];
  resolved_t: string | null;
  note: string | null;
  updates: number;
}

export interface Detection {
  type: string;
  label?: string;
  colour?: string | null;
  action?: string | null;
  count?: number;
  confidence: number;
  entity_id: string | null;
}

export interface Frame {
  frame_id: number;
  t: string;
  zone: string;
  description: string;
  image_url?: string | null; // keyframe of a video scenario
  source?: "sim" | "video";
  telemetry_missing: boolean;
  late?: boolean;
  detections: Detection[];
}

export interface ToolCall {
  call_id: string;
  tool: string;
  arguments: unknown;
  ok: boolean;
  cached: boolean;
  result: string;
}

export interface DecisionOutput {
  action: string;
  severity: Severity;
  message: string;
  rationale: string;
  recommendation: string;
  evidence_frame_ids: number[];
}

export interface LlmCall {
  id: number;
  model: string | null;
  provider: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  cost_usd: number | null;
  latency_ms: number | null;
  finish_reason: string | null;
  status: string;
  error: string | null;
}

export interface UsageRow {
  model: string;
  provider: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
  latency_ms: number;
}

export interface DecisionTrace {
  id: number;
  run_id: number;
  alert_id: number | null;
  t: string;
  trigger: string;
  trigger_key: string | null;
  workload: string;
  model: string | null;
  status: string;
  outcome: string | null;
  note: string | null;
  error: string | null;
  rule_id: string | null;
  entity_id: string | null;
  zone: string | null;
  parent_id: number | null;
  escalation_reason: string | null;
  prompt_version: string | null;
  source: string;
  question: string | null;
  tool_trace: ToolCall[] | null;
  output: (DecisionOutput & { answer?: string; frame_ids?: number[] }) | null;
  usage: UsageRow[] | null;
  llm_calls?: LlmCall[];
  escalations?: number[];
}

export interface Entity {
  entity_id: string;
  type: string;
  label: string;
  first_seen: string;
  last_seen: string;
  last_zone: string;
  visits_today: number;
  allow_listed: boolean;
}

export interface EntityHistory {
  entity_id: string;
  label: string;
  type: string;
  attributes: Record<string, unknown>;
  allow_listed: boolean;
  allow_list_label: string | null;
  first_seen: string;
  last_seen: string;
  last_zone: string;
  visits_today: number;
  zones_seen: Record<string, number[]>;
  open_dwell: { zone: string; seconds: number; since: string }[];
  alerts: { alert_id: number; rule: string; message: string; status: string }[];
}

export interface Summary {
  kind: "window" | "video";
  start_t: string;
  end_t: string;
  text: string;
  status: string;
  flagged: string | null;
  partial: number;
}

export interface Citation {
  frame_id: number;
  time: string;
  zone: string;
  description: string;
}

export interface Answer {
  answer: string;
  status: string;
  model?: string | null;
  decision_id?: number | null;
  citations: Citation[];
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new ApiError(resp.status, detail);
  }
  return resp.json() as Promise<T>;
}

const qs = (params: Record<string, string | number | null | undefined>) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
};

export const api = {
  status: () => call<Status>("/status"),
  scenarios: () => call<Scenario[]>("/scenarios"),
  runs: () => call<RunInfo[]>("/runs?limit=30"),
  run: (id: number) => call<RunInfo>(`/runs/${id}`),
  startRun: (scenario_id: string, mode: Mode, speed: number | null) =>
    call<RunInfo>("/runs", { method: "POST", body: JSON.stringify({ scenario_id, mode, speed }) }),
  control: (id: number, action: "pause" | "resume" | "stop" | "speed", speed?: number | null) =>
    call<RunInfo>(`/runs/${id}/control`, { method: "POST", body: JSON.stringify({ action, speed }) }),
  alerts: (runId: number) => call<{ items: Alert[] }>(`/alerts${qs({ run_id: runId, limit: 500 })}`),
  alert: (id: number) => call<Alert & { decisions: DecisionTrace[] }>(`/alerts/${id}`),
  updateAlert: (id: number, action: "acknowledge" | "resolve", note?: string) =>
    call<Alert>(`/alerts/${id}`, { method: "PATCH", body: JSON.stringify({ action, note }) }),
  decision: (id: number) => call<DecisionTrace>(`/decisions/${id}`),
  runDecisions: (runId: number) => call<DecisionTrace[]>(`/runs/${runId}/decisions`),
  frames: (params: Record<string, string | number | null | undefined>) =>
    call<{ items: Frame[]; next_offset: number | null; count: number }>(`/frames${qs(params)}`),
  entities: (runId: number) => call<{ items: Entity[] }>(`/entities${qs({ run_id: runId })}`),
  entity: (runId: number, id: string) => call<EntityHistory>(`/entities/${encodeURIComponent(id)}${qs({ run_id: runId })}`),
  summary: (runId: number) => call<{ video: Summary | null; windows: Summary[] }>(`/summary${qs({ run_id: runId })}`),
  ask: (runId: number, question: string) =>
    call<Answer>("/ask", { method: "POST", body: JSON.stringify({ run_id: runId, question }) }),
};

// Stored times look like 2026-12-15T18:20:00.000000Z; keep 3 fraction digits for Date.
export function parseTime(t: string): Date {
  return new Date(t.replace(/(\.\d{3})\d+/, "$1"));
}

export function makeFormat(timeZone: string) {
  const time = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  const short = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hour12: false });
  const day = new Intl.DateTimeFormat("en-GB", { timeZone, day: "numeric", month: "short" });
  return {
    time: (t: string | null | undefined) => (t ? time.format(parseTime(t)) : "–"),
    short: (t: string | null | undefined) => (t ? short.format(parseTime(t)) : "–"),
    day: (t: string | null | undefined) => (t ? day.format(parseTime(t)) : ""),
  };
}

export type Format = ReturnType<typeof makeFormat>;
