// Entity history: everything the tracker remembers about each person or vehicle in the run.

import { useEffect, useState } from "react";
import type { Entity, EntityHistory, Format } from "../api";
import { api } from "../api";

interface Props {
  runId: number;
  refreshKey: number;
  zoneName: (id: string | null) => string;
  onShowFrame: (frameId: number) => void;
  fmt: Format;
}

export function EntitiesPanel({ runId, refreshKey, zoneName, onShowFrame, fmt }: Props) {
  const [items, setItems] = useState<Entity[]>([]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [detail, setDetail] = useState<EntityHistory | null>(null);

  useEffect(() => {
    api.entities(runId).then((r) => setItems(r.items)).catch(() => setItems([]));
  }, [runId, refreshKey]);

  useEffect(() => {
    if (chosen === null) return setDetail(null);
    api.entity(runId, chosen).then(setDetail).catch(() => setDetail(null));
  }, [chosen, runId, refreshKey]);

  return (
    <div className="entities">
      <nav aria-label="Entities">
        {items.length === 0 ? (
          <p className="empty">No people or vehicles tracked yet.</p>
        ) : (
          <ol>
            {items.map((e) => (
              <li key={e.entity_id}>
                <button type="button" className={chosen === e.entity_id ? "is-selected" : undefined} onClick={() => setChosen(e.entity_id)}>
                  <span>
                    {e.label} <span className="muted">({e.entity_id})</span>
                  </span>
                  <span className="muted">
                    {e.visits_today} {e.visits_today === 1 ? "visit" : "visits"}, last at {zoneName(e.last_zone)} {fmt.short(e.last_seen)}
                    {e.allow_listed ? ", allow-listed" : ""}
                  </span>
                </button>
              </li>
            ))}
          </ol>
        )}
      </nav>
      <div className="entities__detail">
        {detail ? (
          <article>
            <h3>{detail.label}</h3>
            <p className="muted">
              {detail.entity_id}, {detail.type}
              {detail.allow_listed ? `, allow-listed as "${detail.allow_list_label}"` : ", not on the allow-list"}
            </p>
            <dl className="facts">
              <dt>First seen</dt>
              <dd>
                {fmt.day(detail.first_seen)} {fmt.time(detail.first_seen)}
              </dd>
              <dt>Last seen</dt>
              <dd>
                {fmt.time(detail.last_seen)} at {zoneName(detail.last_zone)}
              </dd>
              <dt>Visits today</dt>
              <dd>{detail.visits_today}</dd>
              {Object.entries(detail.attributes)
                .filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && v.length === 0) && v !== 1)
                .map(([k, v]) => (
                  <div key={k} className="facts__row">
                    <dt>{k.replace("_", " ")}</dt>
                    <dd>{Array.isArray(v) ? v.join(", ") : String(v)}</dd>
                  </div>
                ))}
            </dl>
            <h4>Zones and frames</h4>
            <ul className="zones-seen">
              {Object.entries(detail.zones_seen).map(([zone, frames]) => (
                <li key={zone}>
                  {zoneName(zone)}:{" "}
                  {frames.map((f) => (
                    <button key={f} type="button" className="link" onClick={() => onShowFrame(f)}>
                      {f}
                    </button>
                  ))}
                </li>
              ))}
            </ul>
            {detail.open_dwell.length > 0 && (
              <p>
                Dwelling now:{" "}
                {detail.open_dwell.map((d) => `${zoneName(d.zone)} for ${d.seconds} s`).join(", ")}
              </p>
            )}
            <h4>Alerts</h4>
            {detail.alerts.length === 0 ? (
              <p className="muted">None.</p>
            ) : (
              <ul>
                {detail.alerts.map((a) => (
                  <li key={a.alert_id}>
                    {a.message} <span className="muted">({a.status})</span>
                  </li>
                ))}
              </ul>
            )}
          </article>
        ) : (
          <p className="empty">Choose an entity to see its visits, zones, frames and alerts.</p>
        )}
      </div>
    </div>
  );
}
