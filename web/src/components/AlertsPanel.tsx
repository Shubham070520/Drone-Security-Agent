// Alerts: active ones first, by severity. The rule's own message is always shown as the alert;
// what the agent added (severity change, rationale, recommendation) sits beside it, marked in
// the agent colour, so a reviewer can tell deterministic output from LLM output at a glance.

import { useState } from "react";
import type { Alert, Format, Severity } from "../api";
import { api } from "../api";

const RANK: Record<Severity, number> = { INFO: 0, LOW: 1, MEDIUM: 2, HIGH: 3, CRITICAL: 4 };
const STATUS_LABEL: Record<string, string> = {
  open: "Open",
  updated: "Open, updated",
  acknowledged: "Acknowledged",
  resolved: "Resolved",
};

interface Props {
  alerts: Alert[];
  selected: number | null;
  onSelect: (id: number) => void;
  onShowFrame: (frameId: number) => void;
  onShowTrace: (alertId: number) => Promise<string | null>; // resolves to a note when there is no trace
  onChanged: (alert: Alert) => void;
  zoneName: (id: string | null) => string;
  fmt: Format;
}

export function AlertsPanel({ alerts, selected, onSelect, onShowFrame, onShowTrace, onChanged, zoneName, fmt }: Props) {
  const active = alerts
    .filter((a) => a.status !== "resolved")
    .sort((a, b) => RANK[b.severity] - RANK[a.severity] || b.first_t.localeCompare(a.first_t));
  const resolved = alerts.filter((a) => a.status === "resolved").sort((a, b) => b.first_t.localeCompare(a.first_t));

  return (
    <section className="panel alerts" aria-labelledby="alerts-h">
      <header className="panel__head">
        <h2 id="alerts-h">Alerts</h2>
        <span className="muted">
          {active.length} active, {resolved.length} resolved
        </span>
      </header>
      {alerts.length === 0 ? (
        <p className="empty">No alerts yet. Rule hits appear here the moment they fire.</p>
      ) : (
        <ol className="alert-list">
          {[...active, ...resolved].map((a) => (
            <AlertRow
              key={a.alert_id}
              alert={a}
              open={selected === a.alert_id}
              onToggle={() => onSelect(a.alert_id)}
              onShowFrame={onShowFrame}
              onShowTrace={onShowTrace}
              onChanged={onChanged}
              zoneName={zoneName}
              fmt={fmt}
            />
          ))}
        </ol>
      )}
    </section>
  );
}

interface RowProps {
  alert: Alert;
  open: boolean;
  onToggle: () => void;
  onShowFrame: (frameId: number) => void;
  onShowTrace: (alertId: number) => Promise<string | null>;
  onChanged: (alert: Alert) => void;
  zoneName: (id: string | null) => string;
  fmt: Format;
}

function AlertRow({ alert: a, open, onToggle, onShowFrame, onShowTrace, onChanged, zoneName, fmt }: RowProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [traceNote, setTraceNote] = useState<string | null>(null);
  const agent = a.rule_id === "AGENT";

  async function showTrace() {
    setTraceNote(null);
    try {
      const note = await onShowTrace(a.alert_id);
      setTraceNote(note);
    } catch (e) {
      setTraceNote((e as Error).message);
    }
  }

  async function act(action: "acknowledge" | "resolve") {
    setBusy(true);
    setError(null);
    try {
      onChanged(await api.updateAlert(a.alert_id, action));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className={`alert sev-${a.severity}${a.status === "resolved" ? " is-resolved" : ""}${open ? " is-open" : ""}`}>
      <button type="button" className="alert__summary" onClick={onToggle} aria-expanded={open}>
        <span className="alert__sev">{a.severity.toLowerCase()}</span>
        <span className="alert__msg">{a.message}</span>
        <span className="alert__meta">
          {fmt.time(a.first_t)} at {zoneName(a.zone ?? null)}
          {a.drone_id ? `, drone ${a.drone_id}` : ""}. {STATUS_LABEL[a.status] ?? a.status}
          {a.updates > 0 ? `, ${a.updates} more ${a.updates === 1 ? "sighting" : "sightings"}` : ""}
        </span>
      </button>
      {open && (
        <div className="alert__body">
          <p className="alert__rule">
            {agent ? "Raised by the agent (no rule fired)." : `Rule ${a.rule_id}, ${a.hard ? "hard: the agent can't suppress or downgrade it" : "soft: the agent may downgrade it with a reason"}.`}
          </p>
          {a.rationale || a.recommendation ? (
            <div className="agent-note">
              <h3>Agent analysis</h3>
              {a.recommendation && (
                <p>
                  <strong>Do:</strong> {a.recommendation}
                </p>
              )}
              {a.rationale && (
                <p>
                  <strong>Why:</strong> {a.rationale}
                </p>
              )}
            </div>
          ) : (
            <p className="muted">No agent analysis yet: the rule's alert stands as written.</p>
          )}
          {a.status === "resolved" ? (
            <p className="alert__resolved">
              Resolved at {fmt.time(a.resolved_t)}
              {a.note ? `: ${a.note}` : "."}
            </p>
          ) : (
            a.note && <p className="alert__note">{a.note}</p>
          )}
          {a.evidence_frame_ids.length > 0 && (
            <p className="alert__evidence">
              Evidence:{" "}
              {a.evidence_frame_ids.map((f) => (
                <button key={f} type="button" className="link" onClick={() => onShowFrame(f)}>
                  frame {f}
                </button>
              ))}
            </p>
          )}
          <div className="alert__actions">
            <button type="button" onClick={showTrace}>
              Show agent trace
            </button>
            {a.status !== "resolved" && a.status !== "acknowledged" && (
              <button type="button" disabled={busy} onClick={() => act("acknowledge")}>
                Acknowledge
              </button>
            )}
            {a.status !== "resolved" && (
              <button type="button" disabled={busy} onClick={() => act("resolve")}>
                Resolve
              </button>
            )}
          </div>
          {traceNote && <p className="muted">{traceNote}</p>}
          {error && <p className="error">{error}</p>}
        </div>
      )}
    </li>
  );
}
