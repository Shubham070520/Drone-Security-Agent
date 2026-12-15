// Q&A about the run, with clickable frame citations, plus the run's summaries.

import { type FormEvent, useEffect, useState } from "react";
import type { Answer, Format, Summary } from "../api";
import { api } from "../api";

interface Props {
  runId: number;
  refreshKey: number;
  onShowFrame: (frameId: number) => void;
  zoneName: (id: string | null) => string;
  fmt: Format;
}

const EXAMPLES = ["What objects were in the video?", "Was anyone at the gate after 23:00?", "Was there a fire?"];

export function AskPanel({ runId, refreshKey, onShowFrame, zoneName, fmt }: Props) {
  const [question, setQuestion] = useState("");
  const [asked, setAsked] = useState<{ q: string; a: Answer }[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<{ video: Summary | null; windows: Summary[] } | null>(null);

  useEffect(() => setAsked([]), [runId]);
  useEffect(() => {
    api.summary(runId).then(setSummary).catch(() => setSummary(null));
  }, [runId, refreshKey]);

  async function ask(e?: FormEvent, text?: string) {
    e?.preventDefault();
    const q = (text ?? question).trim();
    if (!q) return;
    setBusy(true);
    setError(null);
    try {
      const a = await api.ask(runId, q);
      setAsked((prev) => [{ q, a }, ...prev]);
      setQuestion("");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const windows = summary?.windows.filter((w) => w.status !== "empty") ?? [];

  return (
    <div className="ask">
      <div className="ask__qa">
        <form onSubmit={ask} className="ask__form">
          <label htmlFor="question">Ask about this run</label>
          <textarea
            id="question"
            rows={2}
            maxLength={2000}
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) void ask(e as unknown as FormEvent);
            }}
            placeholder="When did the F150 leave?"
          />
          <div className="ask__actions">
            <button type="submit" disabled={busy || !question.trim()}>
              {busy ? "Asking…" : "Ask"}
            </button>
            {EXAMPLES.map((x) => (
              <button key={x} type="button" className="ghost" disabled={busy} onClick={() => ask(undefined, x)}>
                {x}
              </button>
            ))}
          </div>
        </form>
        {error && <p className="error">{error}</p>}
        <ol className="answers">
          {asked.map(({ q, a }, i) => (
            <li key={i}>
              <p className="answers__q">{q}</p>
              <p className="answers__a">{a.answer}</p>
              {a.citations.length > 0 && (
                <p className="answers__cites">
                  Based on:{" "}
                  {a.citations.map((c) => (
                    <button key={c.frame_id} type="button" className="link" onClick={() => onShowFrame(c.frame_id)} title={c.description}>
                      frame {c.frame_id} ({c.time.slice(11, 16)}, {zoneName(c.zone)})
                    </button>
                  ))}
                </p>
              )}
              {a.model && <p className="muted small">Answered by {a.model}</p>}
            </li>
          ))}
        </ol>
      </div>
      <aside className="ask__summaries" aria-label="Summaries">
        <h3>The run in one sentence</h3>
        {summary?.video?.text ? (
          <p className="agent-note">
            {summary.video.text}
            {summary.video.partial ? " (partial: the run was stopped)" : ""}
          </p>
        ) : (
          <p className="empty">Written when the run ends.</p>
        )}
        <h3>Every 15 minutes</h3>
        {windows.length === 0 ? (
          <p className="empty">No summaries yet.</p>
        ) : (
          <ol className="windows">
            {windows.map((w) => (
              <li key={w.start_t}>
                <time>
                  {fmt.short(w.start_t)}–{fmt.short(w.end_t)}
                </time>
                <p>{w.status === "ok" ? w.text : "Summary unavailable for this window."}</p>
                {w.flagged && <p className="warn small">Check this summary: it {w.flagged}.</p>}
              </li>
            ))}
          </ol>
        )}
      </aside>
    </div>
  );
}
