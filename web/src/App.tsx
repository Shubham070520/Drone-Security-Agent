import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Mode, RunInfo, Scenario, Status } from "./api";
import { api, makeFormat } from "./api";
import { AlertsPanel } from "./components/AlertsPanel";
import { AskPanel } from "./components/AskPanel";
import { EntitiesPanel } from "./components/EntitiesPanel";
import { FeedPanel } from "./components/FeedPanel";
import { FramesPanel } from "./components/FramesPanel";
import { PatrolStrip } from "./components/PatrolStrip";
import { TracePanel } from "./components/TracePanel";
import { useRunStream } from "./useRunStream";

type Tab = "trace" | "frames" | "entities" | "ask";
const TABS: { id: Tab; label: string }[] = [
  { id: "trace", label: "Agent trace" },
  { id: "frames", label: "Frames" },
  { id: "entities", label: "People and vehicles" },
  { id: "ask", label: "Ask and summaries" },
];

const SPEEDS: { value: string; label: string }[] = [
  { value: "60", label: "60× (a minute per second)" },
  { value: "600", label: "600×" },
  { value: "10", label: "10×" },
  { value: "1", label: "Real time" },
  { value: "", label: "Instant" },
];

const MODES: { value: Mode; label: string }[] = [
  { value: "precomputed", label: "Recorded agent (no model calls)" },
  { value: "live", label: "Live models" },
  { value: "rules", label: "Rules only (no agent)" },
];

export default function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [runs, setRuns] = useState<RunInfo[]>([]);
  const [runId, setRunId] = useState<number | null>(null);
  const [scenario, setScenario] = useState("night_intrusion");
  const [mode, setMode] = useState<Mode>("precomputed");
  const [speed, setSpeed] = useState("60");
  const [startError, setStartError] = useState<string | null>(null);
  const [selectedAlert, setSelectedAlert] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>("trace");
  const [focusDecision, setFocusDecision] = useState<number | null>(null);
  const [focusFrame, setFocusFrame] = useState<number | null>(null);

  const stream = useRunStream(runId);
  const tabsRef = useRef<HTMLElement>(null);
  const fmt = useMemo(() => makeFormat(status?.property.timezone ?? "UTC"), [status]);
  const zoneName = useCallback(
    (id: string | null) => status?.property.zones.find((z) => z.id === id)?.name ?? id ?? "unknown",
    [status],
  );

  const refreshRuns = useCallback(async () => {
    const list = await api.runs();
    setRuns(list);
    return list;
  }, []);

  useEffect(() => {
    api.status().then(setStatus).catch(() => setStatus(null));
    api.scenarios().then(setScenarios).catch(() => setScenarios([]));
    refreshRuns()
      .then((list) => {
        const first = list.find((r) => r.scenario_id === "night_intrusion") ?? list[0];
        if (first) setRunId(first.run_id);
      })
      .catch(() => setRuns([]));
  }, [refreshRuns]);

  // When a run ends, refresh the list (status, counts) and the budget line.
  useEffect(() => {
    if (stream.ended) {
      void refreshRuns();
      api.status().then(setStatus).catch(() => undefined);
    }
  }, [stream.ended, refreshRuns]);

  useEffect(() => {
    setSelectedAlert(null);
    setFocusDecision(null);
    setFocusFrame(null);
  }, [runId]);

  async function start() {
    setStartError(null);
    try {
      const run = await api.startRun(scenario, mode, speed ? Number(speed) : null);
      await refreshRuns();
      setRunId(run.run_id);
      setTab("trace");
    } catch (e) {
      setStartError((e as Error).message);
    }
  }

  async function control(action: "pause" | "resume" | "stop" | "speed", value?: number | null) {
    if (runId === null) return;
    try {
      await api.control(runId, action, value);
    } catch (e) {
      setStartError((e as Error).message);
    }
  }

  // Opens the alert's investigation in the trace tab and scrolls to it. When there is none, says
  // why in the alert itself instead of opening an empty tab further down the page.
  async function showTrace(alertId: number): Promise<string | null> {
    const alert = await api.alert(alertId);
    const root = alert.decisions.find((d) => d.parent_id === null && d.workload === "decision");
    if (!root) {
      return stream.mode === "rules"
        ? "No agent trace: this run is rules only, so the agent was off."
        : "No agent trace: the agent didn't investigate this alert, so the rule's alert stands as written.";
    }
    setFocusDecision(root.id);
    setTab("trace");
    requestAnimationFrame(() => tabsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }));
    return null;
  }

  function showFrame(frameId: number) {
    setFocusFrame(frameId);
    setTab("frames");
  }

  const alerts = Object.values(stream.alerts);
  const telemetry = Object.values(stream.telemetry);
  const running = runId !== null && !stream.ended && stream.status !== "connecting";
  const current = runs.find((r) => r.run_id === runId);
  const refreshKey = stream.decisions.length + (stream.ended ? 100000 : 0);

  return (
    <div className="app">
      <header className="top">
        <div className="top__title">
          <h1>{status?.property.name ?? "Property"} patrol</h1>
          <p className="muted">
            {current ? `${current.title}, run ${current.run_id}` : "No run selected"}
            {stream.mode ? `, ${MODES.find((m) => m.value === stream.mode)?.label.toLowerCase() ?? stream.mode}` : ""}
          </p>
        </div>

        <div className="top__controls">
          <label>
            Run
            <select value={runId ?? ""} onChange={(e) => setRunId(e.target.value ? Number(e.target.value) : null)}>
              {runs.length === 0 && <option value="">No runs yet</option>}
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_id}: {r.title} ({r.mode}, {r.status})
                </option>
              ))}
            </select>
          </label>

          <fieldset className="start">
            <legend>New run</legend>
            <label>
              Scenario
              <select value={scenario} onChange={(e) => setScenario(e.target.value)}>
                {scenarios.map((s) => (
                  <option key={s.id} value={s.id} title={s.description}>
                    {s.title}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Agent
              <select value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
                {MODES.map((m) => (
                  <option key={m.value} value={m.value} disabled={m.value === "live" && !status?.live_available}>
                    {m.label}
                    {m.value === "live" && !status?.live_available ? " (not available)" : ""}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Speed
              <select value={speed} onChange={(e) => setSpeed(e.target.value)}>
                {SPEEDS.map((s) => (
                  <option key={s.label} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
            <button type="button" className="primary" onClick={start}>
              Start run
            </button>
          </fieldset>

          {running && (
            <div className="playback" role="group" aria-label="Playback">
              {stream.paused ? (
                <button type="button" onClick={() => control("resume")}>
                  Resume
                </button>
              ) : (
                <button type="button" onClick={() => control("pause")}>
                  Pause
                </button>
              )}
              <button type="button" onClick={() => control("speed", 600)}>
                Faster
              </button>
              <button type="button" onClick={() => control("stop")}>
                Stop
              </button>
            </div>
          )}
        </div>

        {status && (
          <p className="budget muted small">
            Model spend today ${status.llm_spent_today_usd.toFixed(2)} of ${status.llm_budget_usd.toFixed(2)}
            {status.budget_reached ? ". Budget reached: live runs and questions are paused until tomorrow." : "."}
            {!status.live_available ? " Live models are off on this server; recorded runs work as usual." : ""}
          </p>
        )}
        {startError && <p className="error">{startError}</p>}
        {stream.note && <p className="notice">{stream.note}</p>}
      </header>

      <PatrolStrip
        frameTimes={stream.frameTimes}
        alerts={alerts}
        agentTouched={stream.agentTouched}
        selectedAlert={selectedAlert}
        onSelectAlert={setSelectedAlert}
        live={running}
        fmt={fmt}
      />
      <p className="strip-status muted small" aria-live="polite">
        {runId === null
          ? "Start a run to watch the drone's patrol."
          : stream.ended
            ? `Run ${stream.status}. ${stream.videoSummary ?? ""}`
            : stream.paused
              ? "Paused."
              : stream.connected
                ? "Receiving events."
                : "Connecting…"}
      </p>

      <main className="grid">
        <AlertsPanel
          alerts={alerts}
          selected={selectedAlert}
          onSelect={(id) => setSelectedAlert(selectedAlert === id ? null : id)}
          onShowFrame={showFrame}
          onShowTrace={showTrace}
          onChanged={(a) => stream.setAlerts([a])}
          zoneName={zoneName}
          fmt={fmt}
        />
        <FeedPanel
          telemetry={telemetry}
          latest={stream.frames[0] ?? null}
          log={stream.log}
          zoneName={zoneName}
          onShowFrame={showFrame}
          fmt={fmt}
        />
      </main>

      {runId !== null && (
        <section className="tabs" ref={tabsRef}>
          <div role="tablist" aria-label="Details" className="tabs__list">
            {TABS.map((t) => (
              <button
                key={t.id}
                role="tab"
                id={`tab-${t.id}`}
                aria-selected={tab === t.id}
                aria-controls={`panel-${t.id}`}
                className={tab === t.id ? "is-selected" : undefined}
                onClick={() => setTab(t.id)}
              >
                {t.label}
              </button>
            ))}
          </div>
          <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="tabs__panel">
            {tab === "trace" && (
              <TracePanel runId={runId} focus={focusDecision} onFocus={setFocusDecision} refreshKey={refreshKey} onShowFrame={showFrame} fmt={fmt} />
            )}
            {tab === "frames" && (
              <FramesPanel
                runId={runId}
                zones={status?.property.zones ?? []}
                focusFrame={focusFrame}
                onClearFocus={() => setFocusFrame(null)}
                refreshKey={stream.ended ? 1 : 0}
                fmt={fmt}
              />
            )}
            {tab === "entities" && <EntitiesPanel runId={runId} refreshKey={refreshKey} zoneName={zoneName} onShowFrame={showFrame} fmt={fmt} />}
            {tab === "ask" && <AskPanel runId={runId} refreshKey={refreshKey} onShowFrame={showFrame} zoneName={zoneName} fmt={fmt} />}
          </div>
        </section>
      )}
    </div>
  );
}
