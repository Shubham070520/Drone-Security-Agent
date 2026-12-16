// What the drone is sending right now: telemetry per drone, the latest frame, and the log.

import type { Format } from "../api";
import type { FeedFrame, LogLine, Telemetry } from "../useRunStream";

interface Props {
  telemetry: Telemetry[];
  latest: FeedFrame | null;
  log: LogLine[];
  zoneName: (id: string | null) => string;
  onShowFrame: (frameId: number) => void;
  fmt: Format;
}

const LOW_BATTERY = 20;

export function FeedPanel({ telemetry, latest, log, zoneName, onShowFrame, fmt }: Props) {
  return (
    <section className="panel feed" aria-labelledby="feed-h">
      <header className="panel__head">
        <h2 id="feed-h">Live feed</h2>
      </header>

      {telemetry.length > 0 && (
        <dl className="telemetry">
          {telemetry.map((t) => (
            <div key={t.drone_id} className="telemetry__drone">
              <dt>{t.drone_id}</dt>
              <dd className={t.battery_pct !== null && t.battery_pct < LOW_BATTERY ? "warn" : undefined}>
                Battery {t.battery_pct === null ? "invalid" : `${Math.round(t.battery_pct)}%`}
              </dd>
              <dd>Altitude {t.alt_m === null ? "invalid" : `${Math.round(t.alt_m)} m`}</dd>
              <dd className={t.gps_fix === "3D" ? undefined : "warn"}>GPS {t.gps_fix ?? "unknown"}</dd>
              <dd>Over {zoneName(t.zone)}</dd>
            </div>
          ))}
        </dl>
      )}

      {latest ? (
        <figure className="frame-now">
          <figcaption>
            Frame {latest.frame_id}, {fmt.time(latest.t)}, {zoneName(latest.zone)}
            {latest.telemetry_missing ? " (no telemetry)" : ""}
          </figcaption>
          {latest.image_url && (
            <img className="frame-img" src={latest.image_url} alt="" width={640} height={360} />
          )}
          <blockquote>
            {latest.image_url && <span className="frame-img__by">Vision model caption: </span>}
            {latest.description || "(empty description)"}
          </blockquote>
          {latest.detections.length > 0 && (
            <p className="frame-now__objects">
              Seen: {latest.detections.map((d) => `${d.label ?? d.type}${d.entity_id ? ` (${d.entity_id})` : ""}`).join(", ")}
            </p>
          )}
        </figure>
      ) : (
        <p className="empty">Waiting for the first frame.</p>
      )}

      <h3 className="feed__log-h">Event log</h3>
      {log.length === 0 ? (
        <p className="empty">Log lines appear as objects are seen and alerts change.</p>
      ) : (
        <ol className="log">
          {log.map((l) => (
            <li key={l.seq} className={`log__line log--${l.kind}`}>
              <time>{fmt.time(l.t)}</time>
              <span>{l.text}</span>
              {l.frame_id !== null && (
                <button type="button" className="link" onClick={() => onShowFrame(l.frame_id!)} aria-label={`Show frame ${l.frame_id}`}>
                  #{l.frame_id}
                </button>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
