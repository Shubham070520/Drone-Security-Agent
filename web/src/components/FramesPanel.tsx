// Frame explorer: the frame index by time, object, zone, entity and words, with paging.
// A frame chosen elsewhere (an alert's evidence, a citation, a log line) is shown on its own.

import { type FormEvent, useEffect, useState } from "react";
import type { Format, Frame, Zone } from "../api";
import { api } from "../api";

interface Props {
  runId: number;
  zones: Zone[];
  focusFrame: number | null;
  onClearFocus: () => void;
  refreshKey: number;
  fmt: Format;
}

interface Filters {
  start: string;
  end: string;
  object: string;
  zone: string;
  entity_id: string;
  q: string;
}

const NONE: Filters = { start: "", end: "", object: "", zone: "", entity_id: "", q: "" };
const PAGE = 50;

export function FramesPanel({ runId, zones, focusFrame, onClearFocus, refreshKey, fmt }: Props) {
  const [draft, setDraft] = useState<Filters>(NONE);
  const [filters, setFilters] = useState<Filters>(NONE);
  const [items, setItems] = useState<Frame[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [focused, setFocused] = useState<Frame | null>(null);

  async function load(offset: number) {
    setError(null);
    try {
      const page = await api.frames({ run_id: runId, ...filters, limit: PAGE, offset });
      setItems((prev) => (offset === 0 ? page.items : [...prev, ...page.items]));
      setNext(page.next_offset);
    } catch (e) {
      setError((e as Error).message);
      setItems([]);
      setNext(null);
    }
  }

  useEffect(() => {
    void load(0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, filters, refreshKey]);

  useEffect(() => {
    if (focusFrame === null) {
      setFocused(null);
      return;
    }
    // The index has no "by id" filter, so page through this run's frames (at most a few hundred).
    (async () => {
      for (let offset = 0; offset < 5000; offset += 500) {
        const page = await api.frames({ run_id: runId, limit: 500, offset });
        const hit = page.items.find((f) => f.frame_id === focusFrame);
        if (hit || page.next_offset === null) {
          setFocused(hit ?? null);
          return;
        }
      }
    })().catch(() => setFocused(null));
  }, [focusFrame, runId]);

  function submit(e: FormEvent) {
    e.preventDefault();
    setFilters(draft);
  }

  const set = (k: keyof Filters) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value });

  return (
    <div className="frames">
      {focused && (
        <article className="frame-focus" aria-live="polite">
          <header>
            <h3>
              Frame {focused.frame_id}, {fmt.day(focused.t)} {fmt.time(focused.t)}, {zones.find((z) => z.id === focused.zone)?.name ?? focused.zone}
            </h3>
            <button type="button" onClick={onClearFocus}>
              Close
            </button>
          </header>
          {focused.image_url && (
            <img className="frame-img" src={focused.image_url} alt="" width={640} height={360} />
          )}
          <blockquote>
            {focused.image_url && <span className="frame-img__by">Vision model caption: </span>}
            {focused.description}
          </blockquote>
          <Objects frame={focused} />
        </article>
      )}

      <form className="filters" onSubmit={submit} aria-label="Search frames">
        <label>
          From
          <input type="datetime-local" step="1" value={draft.start} onChange={set("start")} />
        </label>
        <label>
          To
          <input type="datetime-local" step="1" value={draft.end} onChange={set("end")} />
        </label>
        <label>
          Object
          <input placeholder="truck, person, F150" value={draft.object} onChange={set("object")} />
        </label>
        <label>
          Zone
          <select value={draft.zone} onChange={set("zone")}>
            <option value="">Any zone</option>
            {zones.map((z) => (
              <option key={z.id} value={z.id}>
                {z.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Entity
          <input placeholder="P1, V2" value={draft.entity_id} onChange={set("entity_id")} />
        </label>
        <label className="filters__words">
          Words in the description
          <input placeholder="hoodie" value={draft.q} onChange={set("q")} />
        </label>
        <div className="filters__actions">
          <button type="submit">Search</button>
          <button
            type="button"
            onClick={() => {
              setDraft(NONE);
              setFilters(NONE);
            }}
          >
            Clear
          </button>
        </div>
      </form>

      {error && <p className="error">{error}</p>}
      {!error && items.length === 0 ? (
        <p className="empty">No frames match. Try fewer filters.</p>
      ) : (
        <table className="frame-table">
          <thead>
            <tr>
              <th scope="col">Frame</th>
              <th scope="col">Time</th>
              <th scope="col">Zone</th>
              <th scope="col">Description</th>
              <th scope="col">Objects</th>
            </tr>
          </thead>
          <tbody>
            {items.map((f) => (
              <tr key={f.frame_id} className={f.frame_id === focusFrame ? "is-selected" : undefined}>
                <td>{f.frame_id}</td>
                <td>{fmt.time(f.t)}</td>
                <td>{zones.find((z) => z.id === f.zone)?.name ?? f.zone}</td>
                <td>{f.description}</td>
                <td>
                  <Objects frame={f} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {next !== null && (
        <button type="button" className="more" onClick={() => load(next)}>
          Load more frames
        </button>
      )}
    </div>
  );
}

function Objects({ frame }: { frame: Frame }) {
  if (frame.detections.length === 0) return <span className="muted">none</span>;
  return (
    <span>
      {frame.detections
        .map((d) => `${d.label ?? d.type}${d.entity_id ? ` (${d.entity_id})` : ""}${d.confidence < 0.6 ? ", unsure" : ""}`)
        .join("; ")}
    </span>
  );
}
