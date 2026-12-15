// Agent execution trace: every investigation in the run, and for the chosen one the trigger,
// each tool call with its arguments and result, every model call (model, provider, tokens,
// cost, latency), the decision and what the guardrail did with it.

import { useEffect, useState } from "react";
import type { DecisionTrace, Format, ToolCall } from "../api";
import { api } from "../api";

interface Props {
  runId: number;
  focus: number | null;
  onFocus: (decisionId: number) => void;
  refreshKey: number;
  onShowFrame: (frameId: number) => void;
  fmt: Format;
}

const OUTCOME: Record<string, string> = {
  applied: "Applied to the alert",
  blocked_by_guardrail: "Blocked by the guardrail (hard rule)",
  rejected: "Rejected: no written reason",
  annotation_only: "Kept as a note: the alert had already resolved",
  opened: "Opened a new alert",
  no_alert: "No alert needed",
  template_kept: "Template alert kept",
};

const STATUS: Record<string, string> = {
  ok: "Decided",
  invalid_output: "Invalid answer twice",
  round_cap: "Ran out of tool rounds",
  llm_unavailable: "Model unavailable",
  model_unavailable: "Model failed mid-investigation",
  model_mismatch: "Answered by a different model",
  refused: "Model refused",
  skipped_cap: "Skipped: too many alerts at once",
  no_recording: "No recorded decision",
  disabled: "Agent off",
  running: "Investigating",
};

export function TracePanel({ runId, focus, onFocus, refreshKey, onShowFrame, fmt }: Props) {
  const [list, setList] = useState<DecisionTrace[]>([]);
  const [detail, setDetail] = useState<DecisionTrace | null>(null);
  const [chain, setChain] = useState<DecisionTrace[]>([]);

  useEffect(() => {
    api.runDecisions(runId).then(setList).catch(() => setList([]));
  }, [runId, refreshKey]);

  useEffect(() => {
    if (focus === null) {
      setDetail(null);
      setChain([]);
      return;
    }
    let cancelled = false;
    (async () => {
      const d = await api.decision(focus);
      const rest: DecisionTrace[] = [];
      for (const id of d.escalations ?? []) rest.push(await api.decision(id));
      if (!cancelled) {
        setDetail(d);
        setChain(rest);
      }
    })().catch(() => setDetail(null));
    return () => {
      cancelled = true;
    };
  }, [focus, refreshKey]);

  const roots = list.filter((d) => d.parent_id === null && d.workload === "decision");

  return (
    <div className="trace">
      <nav className="trace__list" aria-label="Investigations">
        {roots.length === 0 ? (
          <p className="empty">No investigations in this run. The agent runs when a rule opens an alert or something new is seen.</p>
        ) : (
          <ol>
            {roots.map((d) => (
              <li key={d.id}>
                <button type="button" className={focus === d.id ? "is-selected" : undefined} onClick={() => onFocus(d.id)}>
                  <span>{d.rule_id ?? `New object: ${d.trigger_key?.split("|")[1] ?? "?"}`}</span>
                  <span className="muted">
                    {fmt.time(d.t)}, {STATUS[d.status] ?? d.status}
                  </span>
                </button>
              </li>
            ))}
          </ol>
        )}
      </nav>
      <div className="trace__detail">
        {detail ? (
          <>
            <Attempt d={detail} onShowFrame={onShowFrame} fmt={fmt} />
            {chain.map((c) => (
              <Attempt key={c.id} d={c} onShowFrame={onShowFrame} fmt={fmt} />
            ))}
          </>
        ) : (
          <p className="empty">Choose an investigation, or press "Show agent trace" on an alert.</p>
        )}
      </div>
    </div>
  );
}

function Attempt({ d, onShowFrame, fmt }: { d: DecisionTrace; onShowFrame: (f: number) => void; fmt: Format }) {
  const calls = d.llm_calls?.length ? d.llm_calls : (d.usage ?? []).map((u, i) => ({ id: i, status: "ok", error: null, finish_reason: null, cached_tokens: null, ...u }));
  const cost = calls.reduce((sum, c) => sum + (c.cost_usd ?? 0), 0);
  return (
    <article className="attempt">
      <header>
        <h3>
          {d.parent_id ? "Escalated attempt" : "Investigation"} #{d.id}
        </h3>
        <p className="muted">
          {d.trigger === "rule" ? `Rule ${d.rule_id} opened alert #${d.alert_id}` : `First sighting of ${d.trigger_key?.split("|")[1]}`}
          {d.zone ? ` at ${d.zone}` : ""}, {fmt.time(d.t)}. Model {d.model ?? "none"}
          {d.escalation_reason ? ` (escalated: ${d.escalation_reason.replace("_", " ")})` : ""}.
          {d.source === "precomputed" ? " Replayed from a recording." : ""}
        </p>
      </header>
      <p>
        <strong>{STATUS[d.status] ?? d.status}.</strong> {d.outcome ? OUTCOME[d.outcome] ?? d.outcome : ""}
        {d.note && d.outcome !== "applied" ? `: ${d.note}` : ""}
        {d.error ? ` (${d.error})` : ""}
      </p>

      {d.tool_trace && d.tool_trace.length > 0 && (
        <>
          <h4>Tool calls</h4>
          <ol className="tools">
            {d.tool_trace.map((t, i) => (
              <ToolRow key={`${t.call_id}-${i}`} call={t} />
            ))}
          </ol>
        </>
      )}

      {d.output && "action" in d.output && (
        <div className="agent-note">
          <h4>
            Decision: {d.output.action.replace("_", " ")}, {d.output.severity}
          </h4>
          <p>{d.output.message}</p>
          <p>
            <strong>Why:</strong> {d.output.rationale}
          </p>
          <p>
            <strong>Do:</strong> {d.output.recommendation}
          </p>
          {d.output.evidence_frame_ids.length > 0 && (
            <p>
              Evidence:{" "}
              {d.output.evidence_frame_ids.map((f) => (
                <button key={f} type="button" className="link" onClick={() => onShowFrame(f)}>
                  frame {f}
                </button>
              ))}
            </p>
          )}
        </div>
      )}

      {calls.length > 0 && (
        <table className="calls">
          <caption>
            Model calls: {calls.length}, ${cost.toFixed(4)}
          </caption>
          <thead>
            <tr>
              <th scope="col">Model</th>
              <th scope="col">Provider</th>
              <th scope="col">Tokens in / out</th>
              <th scope="col">Cost</th>
              <th scope="col">Latency</th>
              <th scope="col">Result</th>
            </tr>
          </thead>
          <tbody>
            {calls.map((c) => (
              <tr key={c.id}>
                <td>{c.model}</td>
                <td>{c.provider ?? "–"}</td>
                <td>
                  {c.input_tokens ?? "–"} / {c.output_tokens ?? "–"}
                </td>
                <td>{c.cost_usd === null || c.cost_usd === undefined ? "–" : `$${c.cost_usd.toFixed(4)}`}</td>
                <td>{c.latency_ms ? `${(c.latency_ms / 1000).toFixed(1)} s` : "–"}</td>
                <td>{c.status === "ok" ? (c.finish_reason ?? "ok") : c.status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {d.prompt_version && <p className="muted small">Prompt {d.prompt_version}</p>}
    </article>
  );
}

function ToolRow({ call }: { call: ToolCall }) {
  let pretty = call.result;
  try {
    pretty = JSON.stringify(JSON.parse(call.result), null, 1);
  } catch {
    /* keep raw */
  }
  return (
    <li className={call.ok ? undefined : "is-error"}>
      <details>
        <summary>
          {call.tool}({call.arguments && typeof call.arguments === "object" ? Object.entries(call.arguments as Record<string, unknown>).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ") : String(call.arguments ?? "")})
          {call.cached ? " (cached)" : ""}
          {call.ok ? "" : " failed"}
        </summary>
        <pre>{pretty.length > 4000 ? `${pretty.slice(0, 4000)}\n…` : pretty}</pre>
      </details>
    </li>
  );
}
