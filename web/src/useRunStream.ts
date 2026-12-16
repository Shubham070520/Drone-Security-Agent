// One run's live state, built from its SSE stream. The server replays stored events first, so
// opening a finished run and watching a live one go through the same path. EventSource
// reconnects by itself and resumes from the last event id it saw.

import { useCallback, useEffect, useReducer } from "react";
import type { Alert, Detection, Severity } from "./api";
import { api } from "./api";

export interface FeedFrame {
  frame_id: number;
  t: string;
  zone: string;
  description: string;
  image_url?: string | null; // keyframe of a video scenario
  telemetry_missing: boolean;
  detections: (Detection & { entity_id: string | null })[];
}

export interface Telemetry {
  drone_id: string;
  t: string;
  battery_pct: number | null;
  alt_m: number | null;
  gps_fix: string | null;
  zone: string;
  invalid_fields: string[];
}

export interface LogLine {
  seq: number;
  t: string;
  kind: string;
  text: string;
  frame_id: number | null;
}

export interface DecisionEvent {
  decision_id: number | null;
  trigger?: string;
  alert_id?: number | null;
  status: string;
  outcome?: string;
  model?: string | null;
  escalated?: boolean;
  decision?: { severity: Severity; action: string; recommendation: string } | null;
  note?: string;
}

export interface RunState {
  runId: number | null;
  status: string;
  mode?: string;
  note?: string | null;
  paused: boolean;
  frames: FeedFrame[];
  frameTimes: { t: string; frame_id: number }[];
  telemetry: Record<string, Telemetry>;
  log: LogLine[];
  alerts: Record<number, Alert>;
  agentTouched: Record<number, boolean>;
  decisions: DecisionEvent[];
  videoSummary: string | null;
  ended: boolean;
  connected: boolean;
}

const empty = (runId: number | null): RunState => ({
  runId,
  status: "connecting",
  paused: false,
  frames: [],
  frameTimes: [],
  telemetry: {},
  log: [],
  alerts: {},
  agentTouched: {},
  decisions: [],
  videoSummary: null,
  ended: false,
  connected: false,
});

type Action =
  | { type: "reset"; runId: number | null }
  | { type: "connected"; value: boolean }
  | { type: "alerts"; runId: number; items: Alert[] }
  | { type: "event"; topic: string; seq: number; data: any };

const FEED_KEEP = 200;
const LOG_KEEP = 500;

function reducer(state: RunState, action: Action): RunState {
  switch (action.type) {
    case "reset":
      return empty(action.runId);
    case "connected":
      return { ...state, connected: action.value };
    case "alerts": {
      // Alerts as the server has them now: an operator's acknowledge or resolve on a finished run
      // is saved, but no stream is open any more to carry it.
      if (action.runId !== state.runId) return state;
      const alerts = { ...state.alerts };
      for (const a of action.items) alerts[a.alert_id] = a;
      return { ...state, alerts };
    }
    case "event":
      return onEvent(state, action.topic, action.seq, action.data);
  }
}

function onEvent(s: RunState, topic: string, seq: number, d: any): RunState {
  switch (topic) {
    case "run":
      return {
        ...s,
        status: d.status ?? s.status,
        mode: d.mode ?? s.mode,
        note: d.note ?? s.note,
        paused: d.paused ?? (d.status === "running" ? false : s.paused),
      };
    case "frame":
      return {
        ...s,
        frames: [d as FeedFrame, ...s.frames].slice(0, FEED_KEEP),
        frameTimes: [...s.frameTimes, { t: d.t, frame_id: d.frame_id }],
      };
    case "telemetry":
      return { ...s, telemetry: { ...s.telemetry, [d.drone_id]: d as Telemetry } };
    case "log":
      return { ...s, log: [{ seq, ...d } as LogLine, ...s.log].slice(0, LOG_KEEP) };
    case "alert": {
      const { change, ...alert } = d;
      const touched = change === "decision" || (alert.rule_id === "AGENT" && change === "opened");
      return {
        ...s,
        alerts: { ...s.alerts, [alert.alert_id]: alert as Alert },
        agentTouched: touched ? { ...s.agentTouched, [alert.alert_id]: true } : s.agentTouched,
      };
    }
    case "decision":
      return { ...s, decisions: [...s.decisions, d as DecisionEvent] };
    case "summary":
      return d.kind === "video" && d.status === "ok" ? { ...s, videoSummary: d.text } : s;
    case "end":
      return { ...s, status: d.status, ended: true, paused: false };
    default:
      return s;
  }
}

const TOPICS = ["run", "frame", "telemetry", "log", "alert", "decision", "summary", "extraction", "end"];

export interface RunStream extends RunState {
  setAlerts: (items: Alert[]) => void;
}

export function useRunStream(runId: number | null): RunStream {
  const [state, dispatch] = useReducer(reducer, runId, empty);

  useEffect(() => {
    dispatch({ type: "reset", runId });
    if (runId === null) return;
    const source = new EventSource(`/api/runs/${runId}/stream`);
    source.onopen = () => dispatch({ type: "connected", value: true });
    source.onerror = () => dispatch({ type: "connected", value: false });
    for (const topic of TOPICS) {
      source.addEventListener(topic, (e) => {
        const ev = e as MessageEvent;
        dispatch({ type: "event", topic, seq: Number(ev.lastEventId) || 0, data: JSON.parse(ev.data) });
        if (topic === "end") {
          source.close();
          // The replayed events stop at the run's end; changes made after it live only in the table.
          api
            .alerts(runId)
            .then((r) => dispatch({ type: "alerts", runId, items: r.items }))
            .catch(() => undefined);
        }
      });
    }
    return () => source.close();
  }, [runId]);

  const setAlerts = useCallback(
    (items: Alert[]) => {
      if (runId !== null) dispatch({ type: "alerts", runId, items });
    },
    [runId],
  );
  return { ...state, setAlerts };
}
