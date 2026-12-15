// The run on one line of event time: a tick per frame, a pin per alert (coloured by severity,
// lavender ring once the agent has worked on it), and the latest event as the playhead.

import type { Alert, Format } from "../api";
import { parseTime } from "../api";

interface Props {
  frameTimes: { t: string; frame_id: number }[];
  alerts: Alert[];
  agentTouched: Record<number, boolean>;
  selectedAlert: number | null;
  onSelectAlert: (id: number) => void;
  live: boolean;
  fmt: Format;
}

export function PatrolStrip({ frameTimes, alerts, agentTouched, selectedAlert, onSelectAlert, live, fmt }: Props) {
  if (frameTimes.length === 0) {
    return (
      <section className="strip strip--empty" aria-label="Patrol timeline">
        <p>The timeline fills in as the drone's frames arrive.</p>
      </section>
    );
  }
  const times = frameTimes.map((f) => parseTime(f.t).getTime());
  const start = Math.min(...times);
  const end = Math.max(...times, ...alerts.map((a) => parseTime(a.first_t).getTime()));
  const span = Math.max(end - start, 1);
  const at = (ms: number) => `${(((ms - start) / span) * 100).toFixed(3)}%`;
  const first = frameTimes[0].t;
  const last = frameTimes[frameTimes.length - 1].t;

  return (
    <section className="strip" aria-label="Patrol timeline">
      <div className="strip__track">
        {frameTimes.map((f, i) => (
          <span key={f.frame_id} className="strip__tick" style={{ left: at(times[i]) }} />
        ))}
        {alerts.map((a) => {
          const ms = parseTime(a.first_t).getTime();
          return (
            <button
              key={a.alert_id}
              type="button"
              className={`strip__pin sev-${a.severity}${agentTouched[a.alert_id] || a.rationale ? " strip__pin--agent" : ""}${
                selectedAlert === a.alert_id ? " is-selected" : ""
              }${a.status === "resolved" ? " is-resolved" : ""}`}
              style={{ left: at(ms) }}
              onClick={() => onSelectAlert(a.alert_id)}
              title={`${fmt.time(a.first_t)} ${a.severity}: ${a.message}`}
              aria-label={`${a.severity} alert at ${fmt.time(a.first_t)}: ${a.message}`}
            />
          );
        })}
        <span className={`strip__head${live ? " is-live" : ""}`} style={{ left: at(times[times.length - 1]) }} />
      </div>
      <div className="strip__scale">
        <span>
          {fmt.day(first)} {fmt.time(first)}
        </span>
        <span>
          {live ? "now " : ""}
          {fmt.time(last)}
        </span>
      </div>
    </section>
  );
}
