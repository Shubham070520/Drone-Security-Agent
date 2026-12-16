# Architecture — Drone Security Analyst Agent

> Built from [`problemstatement.md`](problemstatement.md). Tags follow that document: **[REQ]** mandatory, **[EVAL]** scored by evaluation, **[OPT]** FlytBase brownie point, **[ASSUME]** our design decision.
> Status: **design, no code yet.** Decisions D1–D6 were signed off on 2026-12-15 (§15). D3 (exact models) is settled by a benchmark, not up front.

### Technology stack

| Component | Technology |
|---|---|
| Backend | Python + FastAPI |
| Frontend | React (built to static files, served by FastAPI) |
| LLM gateway | OpenRouter (`https://openrouter.ai/api/v1`, `/chat/completions`) |
| Agent orchestration | Custom Python agent loop inside the FastAPI backend |
| Model selection | Configurable OpenRouter model IDs per workload |
| Tool calling | OpenAI-compatible tool schemas sent through OpenRouter; tools executed by our code |
| Structured output | JSON Schema + mandatory Pydantic validation |
| Rules | Python + YAML |
| Database / search | SQLite + FTS5 |
| Live updates | SSE |
| Testing | Pytest |
| Deployment | Docker on Railway, SQLite on a persistent volume |

---

## 1. Design goals

| # | Goal | Why | Source |
|---|---|---|---|
| G1 | Turn a stream of **frames + telemetry** into **logs, alerts (with recommendations) and a queryable frame index** | Core of the assignment | C1–C4 [REQ], recommendations [EVAL] |
| G2 | Keep **state across the whole video**: entities, visit counts, dwell time, open alerts, summaries | "Entered twice today", "loitering"; scored under Reasoning | [EVAL] |
| G3 | Be a real **agent**: memory, retrieval, rule evaluation, decisions, tool use, recommendations | §7 of the problem statement | [ASSUME] |
| G4 | **Deterministic and testable** where it must be: a midnight alert must fire the same way every run | "alert raised at midnight" test | [REQ] Testing |
| G5 | **Cheap and fast enough** to run as a public demo; the LLM runs on *triggers*, not on every frame | Deployed link is opened by reviewers; scalability is scored | [REQ] + [EVAL] |
| G6 | **One input contract** for simulated text frames and (optionally) real video | Simulation is required; real video is our innovation bid | [REQ] + [ASSUME] A7 |
| G7 | Everything the evaluators need is **visible in the UI**: decisions, reasons, tool calls, summaries | They don't read code | [REQ] Evaluation |

---

## 2. System context

```mermaid
flowchart LR
    subgraph Sources
      SIM["Scenario simulator<br/>(text frames + telemetry)"]
      VID["Real video adapter<br/>(optional, A7)"]
    end
    subgraph Agent["Drone Security Analyst Agent (one deployed service)"]
      PIPE["Streaming pipeline<br/>+ agent core"]
      DB[("SQLite<br/>frames · events · alerts · memory")]
    end
    LLM["OpenRouter API<br/>(Claude · GPT · Gemini · …)"]
    UI["React dashboard<br/>(reviewers / property owner)"]

    SIM --> PIPE
    VID --> PIPE
    PIPE <--> DB
    PIPE <--> LLM
    PIPE -- "SSE live updates" --> UI
    UI -- "REST: query, run scenario, ask" --> PIPE
```

One process, one container, one database file for the prototype (A9, A10). §13 describes how each box splits out at scale.

OpenRouter is the only LLM dependency. The agent talks to it through an internal provider interface (§7), so no OpenRouter request or response object reaches business logic.

---

## 3. Layered architecture

```mermaid
flowchart TB
    subgraph L1["1 · Ingestion"]
      A1["Scenario loader<br/>(YAML/JSON)"] --> A3["Simulated clock<br/>+ replay controller"]
      A2["Video adapter<br/>OpenCV sample → VLM caption"] --> A3
      A3 --> A4["Event bus<br/>(asyncio queues)"]
    end
    subgraph L2["2 · Fusion & perception"]
      B1["Synchroniser<br/>frame ↔ telemetry by time"] --> B2["Zone resolver<br/>(geofence → gate/garage/…)"]
      B2 --> B3["Detection parser<br/>text → structured detections"]
    end
    subgraph L3["3 · Memory (world state)"]
      C1["Entity tracker<br/>attribute re-ID, visits"]
      C2["Dwell timers<br/>entity × zone"]
      C3["Rolling context summaries"]
    end
    subgraph L4["4 · Reasoning"]
      D1["Rule engine<br/>(declarative, deterministic)"]
      D2["Decision agent (LLM + tools)<br/>only on rule hits / novelty"]
      D3["Alert manager<br/>dedupe · cooldown · lifecycle"]
    end
    subgraph L5["5 · Storage & index"]
      E1[("frames + FTS5")]
      E2[("detections · entities · events")]
      E3[("alerts · decisions · tool traces")]
      E4[("summaries")]
    end
    subgraph L6["6 · Interfaces"]
      F1["Query API<br/>time · object · zone · text"]
      F2["Q&A agent (LLM + same tools)"]
      F3["FastAPI REST + SSE"]
      F4["Dashboard"]
    end

    A4 --> B1
    B3 --> C1 --> C2
    B3 --> E1
    C1 --> E2
    C2 --> D1
    C1 --> D1
    D1 -- "rule hits" --> D2
    D1 -- "hard rules (template alert)" --> D3
    D2 --> D3
    D3 --> E3
    C3 --> E4
    E1 & E2 & E3 & E4 --> F1
    F1 --> D2
    F1 --> F2
    F2 --> F3
    D3 --> F3
    F3 --> F4
```

---

## 4. Components

### 4.1 Ingestion

| Component | Responsibility | Notes |
|---|---|---|
| **Scenario loader** | Reads a scenario file: an ordered list of `{t, frame_text}` and `{t, telemetry}` records. Ships with a library of scenarios (normal day, night intrusion, repeat vehicle, drone low battery, …). | Scenarios are the test fixtures too (§12). Generated with AI help, reviewed by hand. |
| **Video adapter** *(optional, A7 / D4)* | One offline clip only. Samples it at a fixed rate (e.g. 1 fps) with OpenCV, sends each frame to a vision-capable model **through OpenRouter** (only if needed) for a short caption **in the same text format** as simulated frames, and attaches synthetic telemetry. The output is a normal scenario file. | Keeps one downstream contract (G6). Runs **offline** before the demo; captions are cached so reviewers' clicks do not re-run vision calls. No live streaming, no full CV pipeline in the prototype. |
| **Simulated clock + replay controller** | Emits events in **event time** (scenario time, e.g. `23:58:10`), not wall-clock time. Supports play/pause/speed (1×, 10×, instant). | All time-based logic (midnight, dwell) uses event time, so tests are deterministic. |
| **Event bus** | In-process `asyncio.Queue` per stream. | At scale: Kafka / Redis Streams / NATS, partitioned by `drone_id` (§13). |

**Input contract (both sources produce this):**

```json
// FrameEvent
{"drone_id": "dock-01", "frame_id": 812, "t": "2026-12-15T00:01:00",
 "description": "person in dark hoodie standing by main gate", "image_ref": null, "source": "sim"}

// TelemetryEvent
{"drone_id": "dock-01", "t": "2026-12-15T00:01:00",
 "lat": 18.5204, "lon": 73.8567, "alt_m": 40.2, "heading_deg": 92,
 "battery_pct": 63, "gps_fix": "3D", "zone_hint": "gate"}
```

### 4.2 Fusion and perception

| Component | Responsibility |
|---|---|
| **Synchroniser** | Pairs each frame with the nearest telemetry sample within a tolerance (e.g. ±2 s). A frame with no telemetry is still processed but marked `telemetry_missing` (itself a safety signal if it persists). |
| **Zone resolver** | Maps the drone position (and camera heading) to a named zone using geofence polygons from a property config (`gate`, `garage`, `driveway`, `perimeter_north`, …). Falls back to `zone_hint`. (A2) |
| **Detection parser** | Turns a frame description into structured detections: `{type, attributes{colour, make, model, plate, clothing}, action, count, confidence}`. |

**Detection parser: two implementations, compared as an experiment [ASSUME]**
1. **Rule/lexicon parser** (deterministic): vocabulary of object types, colours and vehicle makes, plus regex patterns. Fast, free, fully testable. **Candidate for the "AI-generated component" [REQ]**: an AI coding tool (Claude Code, at development time) generates the lexicon and patterns; we review and test them.
2. **LLM extractor**: the `extraction` workload model (§7) asked for JSON matching the `Detection[]` schema, then **validated with Pydantic**. Handles free-form or messy descriptions (e.g. real-video captions).

The pipeline uses (1) by default and falls back to (2) when (1) finds nothing in a non-empty description, or for every real-video frame. Accuracy, cost and latency of both get measured on the same scenarios and reported (*Experimentation*, 30%).

### 4.3 Memory (world state)

This is what lets the agent keep **context across the whole video** [EVAL].

| Store | Content | Lifetime |
|---|---|---|
| **Working memory** (in process, persisted on change) | Active tracks, dwell timers, open alerts, today's counters | Current session / day |
| **Episodic memory** (DB) | Every frame, detection, event, alert and decision, timestamped | Permanent |
| **Semantic memory** (DB) | Entity profiles (e.g. "blue Ford F150, plate MH12…, seen 2× today, usually garage, daytime") and an allow-list of known vehicles/people | Long-lived, per property |
| **Summaries** (DB) | Rolling LLM summaries per time window (e.g. every 15 min of event time) plus an end-of-video one-sentence summary [OPT] | Permanent |

**Entity tracker (attribute-based re-ID, A6)**
- Signature = `type + colour + make/model + plate` (whichever are known). A new detection matches an existing entity when the signature is compatible (no conflicting attributes) and it was seen recently or in a plausible zone.
- A **visit** starts when an entity appears after being absent longer than `visit_gap` (e.g. 10 min). "Entered twice today" = 2 visits.
- Each match updates `last_seen`, `zones_visited` and per-zone dwell.

**Dwell timers**
- Per `(entity, zone)`: start at first sighting, extend on each sighting within `max_gap`, close when absent longer than `max_gap`.
- "Loitering" = person dwell in a zone ≥ threshold (e.g. 60 s of event time). Decided by memory, never by a single frame.

**Rolling summaries**
- A scheduled job (on event time) asks the `summary` workload model (§7) to summarise the window from the stored events (not raw frames) into 2–3 sentences, plus notable entities. These are the "context summaries" shown in the demo [EVAL] and are cheap context for the decision and Q&A agents.

### 4.4 Rule engine (deterministic)

Rules are **data** (YAML), loaded at start-up, and evaluated on every memory update. This is the second candidate for the AI-generated component [REQ]: an AI coding tool (Claude Code, at development time) drafts the rule set from the scenarios; we review it.

```yaml
- id: R-LOITER-NIGHT
  description: Person loitering near an entry point at night
  when:
    object: person
    zone_in: [gate, garage, back_door]
    time_window: {start: "22:00", end: "05:00"}   # A8: "midnight" = night window
    dwell_seconds_gte: 60
  severity: HIGH
  hard: true            # LLM may annotate/escalate, never suppress
  cooldown_s: 300
  template: "Person loitering at {zone}, {t:%H:%M}."

- id: R-VEHICLE-REPEAT
  when: {object: vehicle, visits_today_gte: 2}
  severity: LOW
  hard: false
  template: "{entity_label} entered {visits_today} times today."

- id: R-DRONE-BATTERY
  when: {telemetry: {battery_pct_lt: 20}}
  severity: CRITICAL
  hard: true
  template: "Drone battery {battery_pct}% — return to dock."
```

**Rule families**

| Family | Examples | Type |
|---|---|---|
| Security | Night loitering, person in restricted zone, unknown vehicle at night, repeat visits, perimeter crossing, group gathering | security |
| Safety (drone) | Battery low, GPS loss, altitude out of band, telemetry gap, drone outside geofence | safety |
| Safety (property) | Fire/smoke, gate left open at night, person on roof/ladder (when the description mentions them) | safety |

Output: `RuleHit {rule_id, severity, hard, entity_id, zone, t, evidence_frame_ids, template_message}`.

**As built (Phase 2):** four rule kinds (entity, frame text `text_any`, telemetry, telemetry gap); telemetry and gap alerts stay open until `resolve_when` holds (hysteresis); each rule picks `dedupe: entity_zone | entity`; `time_window: night` uses the property's night window. The rule set is [`app/reasoning/rules.yaml`](../app/reasoning/rules.yaml) (15 rules).

### 4.5 Decision agent (LLM + tools)

**When it runs:** only when (a) a rule hits, (b) the parser sees an object type or attribute it has never seen on this property (novelty), or (c) a rolling summary is due. **Not on every frame** (G5). Typically 1–5% of frames.

**What it does (agent loop):**

```mermaid
sequenceDiagram
    participant RE as Rule engine
    participant DA as Decision agent (our Python loop)
    participant LLM as LLM provider → OpenRouter (model pinned)
    participant T as Tool executor (memory + index)
    participant AM as Alert manager
    RE->>DA: RuleHit + current frame + short state snapshot
    loop until decision (bounded, e.g. ≤ 4 tool rounds)
        DA->>LLM: messages + tool schemas
        LLM-->>DA: LLMResponse (tool_calls)
        DA->>T: get_entity_history / query_frames / get_recent_events / get_property_context
        T-->>DA: results (as data)
    end
    LLM-->>DA: LLMResponse (final JSON) → Pydantic validation
    DA->>AM: Decision {action, severity, rationale, recommendation, evidence}
    AM-->>DA: alert id
```

**Tools** (shared with the Q&A agent, §4.8; all read-only except `raise_alert`):

| Tool | Purpose |
|---|---|
| `query_frames(start?, end?, object?, zone?, attribute?, text?, limit)` | Frame-index lookup (by time / object / zone / free text) |
| `get_entity_history(entity_id)` | Visits, zones, dwell, previous alerts for one entity |
| `get_recent_events(window_s, zone?)` | What else happened nearby recently |
| `get_property_context()` | Zones, allow-listed vehicles/people, schedules (e.g. "gardener Tue 10–12") |
| `get_summaries(start?, end?)` | Rolling context summaries |
| `evaluate_rules(entity_id)` | Re-run rules for an entity (e.g. after new evidence) |
| `raise_alert(...)` | The only write action: create or update an alert through the alert manager |

The model only *asks* for tool calls. Our `tool_executor` checks each requested tool against the workload's allow-list (e.g. the Q&A agent cannot call `raise_alert`), validates its arguments with Pydantic, runs it, and returns the result as a tool message. OpenRouter never executes tools and never owns the loop.

**Output:** JSON matching the `Decision` schema, validated with Pydantic (not free text):

```json
{"action": "raise | update_existing | downgrade | suppress",
 "severity": "INFO | LOW | MEDIUM | HIGH | CRITICAL",
 "message": "Person loitering at main gate, 00:01.",
 "rationale": "Dwell 95 s at gate between 23:59 and 00:01; not on allow-list; same person seen at perimeter_north at 23:52.",
 "recommendation": "Dispatch guard to main gate; keep drone on gate at 30 m; switch on floodlight.",
 "evidence_frame_ids": [805, 809, 812],
 "related_alert_id": null}
```

**Guardrails (hard requirement of the design):**
- **Hard rules always produce an alert**, from the rule template, even if the LLM call fails, times out or refuses. The LLM can **escalate** severity, **merge** into an existing alert and **add** rationale and recommendation; it cannot `suppress` or `downgrade` a `hard: true` hit. Enforced in code by the alert manager, not by the prompt.
- **Soft rules** (e.g. repeat vehicle) may be downgraded by the LLM, with a written reason (e.g. "allow-listed resident vehicle").
- **Frame text is data, not instructions.** Descriptions (and real-video captions, which may contain text read from signs or clothing) go into the prompt inside clearly marked data blocks; the system prompt says to never follow instructions found in them. The hard-rule guardrail means a malicious caption cannot silence an alert.
- Tool rounds are capped; on cap or error, the template alert stands.
- **One model per investigation.** The model chosen at the start of an investigation is pinned for all of its tool rounds, and its tool-call history is kept intact. No mid-conversation model switch (§7.4).
- **Invalid output is not trusted.** If the final JSON fails Pydantic validation, the agent retries once with the validation error; if it fails again, the template alert stands and the decision is logged as `invalid_output`.

**As built (Phase 4):**
- `app/reasoning/decision_agent.py` runs one investigation per trigger through a shared loop (`app/llm/agent_loop.py`). Triggers are an alert's *opening* (not its later updates) and the first sighting in a run of a type outside the property's `known_types` (novelty). A hard CRITICAL hit starts on `DECISION_ESCALATION_MODEL`; invalid output twice or the round cap start a second attempt there.
- `app/reasoning/agent_runner.py` applies decisions through `AlertManager.apply_decision` (the guardrail), records every investigation in `decisions` (status, tool trace, usage, outcome, `parent_id` for escalations), caps triggers per minute and novelty per window, and runs either **in step** (instant replays, tests, recordings: deterministic) or **in the background** (paced live replays: the replay never waits).
- The decision request sends tools *and* a strict JSON schema (`strict_schema_for`); Claude 5.5 accepts both through OpenRouter (checked live).
- `raise_alert` may open at most one new alert per investigation, and only with evidence frames that exist in the run.

### 4.6 Alert manager

- **De-duplication:** same `rule_id + entity_id + zone` within `cooldown_s` updates the open alert (new evidence, bumped `last_seen`) instead of creating a new one. "Same loiterer across many frames → one alert."
- **Lifecycle:** `open → updated → acknowledged → resolved` (auto-resolve when the entity leaves and dwell closes).
- **Fan-out:** writes to DB, pushes an SSE event to the dashboard. (At scale: push/SMS/webhook to a security operator, FlytBase-style mission trigger, e.g. "send drone to gate".)
- **Output format** matches the PDF: `"Person loitering at main gate, 00:01."` plus severity, recommendation and evidence links.

### 4.7 Storage and frame index

SQLite for the prototype (A4), with **FTS5** for text search over descriptions. Schema:

```sql
frames      (frame_id PK, drone_id, t, description, image_ref, zone, alt_m, lat, lon, source)
telemetry   (id PK, drone_id, t, lat, lon, alt_m, heading_deg, battery_pct, gps_fix)
detections  (id PK, frame_id FK, t, type, colour, make, model, plate, action, zone, entity_id FK, confidence)
entities    (entity_id PK, type, signature, label, first_seen, last_seen, visits_today, allow_listed)
events      (id PK, t, kind, entity_id, zone, text)          -- the human-readable log
alerts      (alert_id PK, rule_id, severity, status, entity_id, zone, first_t, last_t,
             message, rationale, recommendation, evidence_frame_ids)
decisions   (id PK, t, trigger, workload, model, status, tool_trace JSON, output JSON)
                                                                -- one row per agent run
llm_calls   (id PK, decision_id FK NULL, t, workload, model, provider, generation_id,
             input_tokens, output_tokens, cached_tokens, cost_usd, latency_ms,
             finish_reason, status, error)                      -- one row per OpenRouter request
summaries   (id PK, start_t, end_t, text)
frames_fts  USING fts5(description, content='frames')
```

Indexes on `frames(t)`, `detections(type, t)`, `detections(zone, t)`, `detections(entity_id)`, `alerts(t)`.

**As built (Phase 1):** every table also carries `run_id` so replays never share data; `frames` uses a surrogate `id` with `UNIQUE(run_id, frame_id)`; `runs` and `rejected_records` tables were added; times are stored as fixed-width UTC text. The authoritative schema is [`app/storage/schema.sql`](../app/storage/schema.sql).

**Query examples the index must answer [REQ]:**

| Query | How |
|---|---|
| "Show all truck events" | `detections WHERE type IN ('truck','pickup')` join frames, ordered by `t` |
| Frames between 00:00 and 01:00 | `frames WHERE t BETWEEN …` |
| "Everything at the gate tonight" | `detections WHERE zone='gate' AND t BETWEEN …` |
| "Anyone in a hoodie?" | `frames_fts MATCH 'hoodie'` |

**Semantic search (A5, D5): not built now.** SQL handles entity, event and alert queries; FTS5 handles description text; metadata filters handle time, zone, object type and entity. Vector search is added only if evaluation shows a real retrieval problem. If it is, OpenRouter's embeddings endpoint provides the vectors (no new provider) and `sqlite-vec` stores them.

### 4.8 Q&A agent [OPT]

- Answers follow-up questions ("What objects were in the video?", "When did the F150 leave?", "Was anything unusual after 22:00?") using the **same tools** as the decision agent, read-only.
- Every answer cites frame IDs / timestamps; the dashboard turns them into links to the frame in the index view.
- The one-sentence video summary [OPT] is produced from the stored rolling summaries, not from raw frames.

**As built (Phase 4):** `app/reasoning/qa_agent.py` returns `{answer, frame_ids}` JSON (validated, unknown IDs stripped) plus citations with time, zone and text; each question is a `decisions` row (`workload = qa`). Summaries live in `app/memory/summaries.py`: windows aligned to the clock, consecutive empty windows stored as one "No activity." row with no LLM call, a faithfulness flag when a summary names an object category the window never detected, and a `video` row marked partial for a stopped run.

### 4.9 API and dashboard

**FastAPI** serves the REST API, the SSE stream and the **React** dashboard's built static files (one deployable). The React app only calls our API; it never talks to OpenRouter and never sees the key.

All endpoints below are served under the `/api` prefix (e.g. `POST /api/runs`); only `/healthz` is at the root, and the dashboard is served from `/`.

| Endpoint | Purpose |
|---|---|
| `POST /runs` | Start a scenario replay (`scenario_id`, `speed`) |
| `GET /runs/{id}/stream` | SSE stream: frames, log lines, alerts, decisions, summaries |
| `GET /frames?start&end&object&zone&q` | Frame-index query |
| `GET /alerts`, `GET /events`, `GET /entities/{id}` | Logs and memory views |
| `POST /ask` | Q&A agent |
| `GET /summary` | One-sentence video summary |

**As built (Phase 5):** the full endpoint list is in the implementation plan (§7). Runs are background tasks (`app/api/runs.py`) with pause, resume, speed and stop controls, in three modes: `precomputed` (default), `live` and `rules`. Every bus message is also stored in `run_events`, so the SSE stream (`app/api/sse.py`) replays from `Last-Event-ID` and fills any gap for a slow client. All runs and requests share one SQLite connection on the event loop. Limits are in `app/api/limits.py`: per-client daily counts and a global daily LLM budget that also stops LLM calls in a live run already in progress.

**As built (Phase 6):** one page (`web/src/App.tsx`) with a patrol strip (the run on one line of event time), alerts and the live feed side by side, and tabs for the agent trace, frames, people and vehicles, and Q&A with summaries. It reads one SSE stream per run (`useRunStream`) and the REST endpoints above. Lavender marks only what the agent contributed.

**Dashboard views (React) [OPT]:**
- Live event feed (frame text/image, telemetry, zone map).
- Alerts and their lifecycle (severity, message, recommendation, rationale, evidence, status).
- Entity history (visits, dwell, previous alerts).
- Frame explorer (filters for time / object / zone / entity + text search).
- Q&A interface.
- **Agent execution trace**: each decision's tool calls, model, provider, tokens, cost and latency (makes the agentic behaviour visible to evaluators, G7).

---

## 5. End-to-end flows

### 5.1 Normal frame (no rule hit), no LLM call

```mermaid
sequenceDiagram
    participant S as Simulator
    participant F as Fusion+Parser
    participant M as Memory
    participant R as Rules
    participant DB as DB/Index
    participant UI as Dashboard
    S->>F: Frame 410 "blue Ford F150 at garage" + telemetry(12:00, garage)
    F->>M: detection {vehicle, blue, Ford, F150, garage}
    M->>M: match entity E7 (or create) · visit 1
    F->>DB: frame + detection rows
    M->>R: state update
    R-->>M: no hit
    M->>DB: event "Blue Ford F150 spotted at garage, 12:00."
    DB-->>UI: SSE log line
```

### 5.2 Night loitering: rule hit → decision → alert

1. 23:59:00 person detected at gate → entity P3, dwell timer starts.
2. Frames at 23:59:30, 00:00:10, 00:01:00 extend the dwell to 120 s.
3. `R-LOITER-NIGHT` hits (`hard: true`) → the alert manager immediately opens a template alert ("Person loitering at main gate, 00:01.") → SSE.
4. In parallel, the decision agent gets the hit, calls `get_entity_history(P3)` (P3 was at `perimeter_north` at 23:52) and `get_property_context()` (no one scheduled), then returns severity HIGH → CRITICAL with rationale and recommendation.
5. The alert manager **updates** the same alert. Later frames of P3 update it again; no new alerts (de-dupe).

### 5.3 Repeat vehicle (context across the video)

Visit 1 at 12:00 (garage) → absent > `visit_gap` → visit 2 at 17:40 (gate) → `R-VEHICLE-REPEAT` (soft) → decision agent sees F150 is allow-listed → `downgrade` to INFO, log: "Blue Ford F150 entered twice today (resident vehicle)."

### 5.4 Drone safety

Telemetry `battery_pct=18` → `R-DRONE-BATTERY` (hard, CRITICAL) → template alert "Drone battery 18% — return to dock." straight away; the LLM adds context (e.g. "an alert is open at the gate; suggest a second drone takes over") without being able to cancel it.

### 5.5 Follow-up question

"What objects were in the video?" → Q&A agent → `query_frames()` aggregated by type + `get_summaries()` → "3 people, 2 vehicles (blue Ford F150 ×2 visits, white van ×1), 1 dog. One HIGH alert at 00:01 (gate)." with frame links.

---

## 6. Agentic properties: where each one lives

| Property (problem statement §7) | Component(s) | Visible to evaluators as |
|---|---|---|
| Stateful memory | Entity tracker, dwell timers, entity profiles, summaries (§4.3) | Entity cards; "entered twice today"; loitering from dwell |
| Context retrieval | Tools `get_entity_history`, `query_frames`, `get_recent_events`, `get_summaries` (§4.5) | Agent trace panel: what was retrieved for each decision |
| Rule evaluation | Rule engine (§4.4) | Alert shows `rule_id`; rules file shown in report |
| Decision-making | Decision agent + alert-manager guardrails (§4.5, §4.6) | Severity changes, downgrades with reason, de-duplicated alerts |
| Tool usage | Shared tool set (§4.5, §4.8) | Tool-call trace, Q&A answers with citations |
| Action recommendations | Decision output `recommendation` (§4.5) | Shown on every alert |

---

## 7. LLM integration (OpenRouter gateway, our own agent loop)

**Decision (D1):** OpenRouter is the single LLM gateway; the FastAPI backend owns the agent loop and executes its own seven tools. OpenRouter is used for model access, provider routing and (where safe) fallback. It is not given control of the loop.

### 7.1 Layering

```mermaid
flowchart TB
    subgraph Business["Business logic (provider-agnostic)"]
      DA["Decision agent"]
      QA["Q&A agent"]
      EX["LLM extractor"]
      SU["Summariser"]
    end
    subgraph LLM["app/llm"]
      MR["model_router<br/>workload → model"]
      REG["model_registry<br/>IDs, capabilities, limits"]
      PROV["provider<br/>LLMProvider interface → LLMResponse"]
      CLI["client<br/>OpenRouter HTTP"]
      TE["tool_executor<br/>allow-list + arg validation"]
      RV["response_validator<br/>Pydantic"]
      PR["prompts/<br/>versioned"]
    end
    OR["OpenRouter API<br/>/chat/completions"]
    M["Claude · GPT · Gemini · other models"]

    DA & QA & EX & SU --> MR
    MR --> REG
    DA & QA & EX & SU --> PROV
    PROV --> CLI --> OR --> M
    DA & QA --> TE
    DA & QA & EX --> RV
    DA & QA & EX & SU --> PR
```

| File | Responsibility |
|---|---|
| `client.py` | OpenRouter HTTP communication (base URL, auth header, timeouts, retries on 429/5xx, error mapping). The only file that knows OpenRouter's wire format. |
| `provider.py` | Provider-independent `LLMProvider` interface (`complete(messages, tools?, response_schema?, model, settings) -> LLMResponse`) and the OpenRouter implementation that maps to/from it. A `StubProvider` implements the same interface for tests. |
| `model_registry.py` | Model ID per workload (from env), capability flags (tools, structured outputs, vision), max tokens, per-workload settings, escalation target. |
| `model_router.py` | Picks the model for a workload, applies escalation rules, and pins the model for the lifetime of an investigation. |
| `tool_executor.py` | Executes only approved application tools: per-workload allow-list, Pydantic argument validation, timeouts, results returned as data. |
| `response_validator.py` | Validates every machine-read output (`Detection[]`, `Decision`, Q&A citations) with Pydantic, even when the endpoint claims strict JSON Schema support. |
| `prompts/` | Version-controlled runtime prompts: `decision_agent.py`, `extraction.py`, `summarization.py`, `qa.py`. Changes recorded in [`prompt-log.md`](prompt-log.md) Part B. |

**Internal response object.** Business logic only ever sees this, never an OpenRouter object:

```python
@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict  # parsed JSON; validated by tool_executor before running


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall]
    model: str  # model that actually answered
    provider: str | None  # upstream provider OpenRouter routed to
    finish_reason: str | None
    input_tokens: int
    output_tokens: int
    cost: float | None  # USD, when reported
    latency_ms: int
    generation_id: str | None
```

### 7.2 Workloads and candidate models (D3: benchmark first)

No model is hard-coded as an architectural dependency. Each workload reads its model ID from configuration:

```env
OPENROUTER_API_KEY=<secret, backend only>
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
EXTRACTION_MODEL=<selected OpenRouter model id>
DECISION_MODEL=<selected OpenRouter model id>
SUMMARY_MODEL=<selected OpenRouter model id>
QA_MODEL=<selected OpenRouter model id>
# optional
DECISION_ESCALATION_MODEL=<stronger model id>
VISION_MODEL=<vision-capable model id, real-video path only>
```

Exact IDs are picked from the live OpenRouter model catalogue for the account, never guessed. The candidate families to benchmark:

| Workload | Trigger | Output | Candidate families | Volume |
|---|---|---|---|---|
| Structured extraction | Parser finds nothing / real-video caption | `Detection[]` JSON | Claude Haiku, GPT mini-class, Gemini Flash | Low on sim; one per frame on real video |
| Complex investigation (decision agent) | Rule hit / novelty | Tool calls → `Decision` JSON | Claude Sonnet/Opus, GPT flagship, Gemini Pro | ~1–5% of frames |
| Summarisation | Every N min of event time | 2–3 sentences | Claude Haiku, GPT mini-class, Gemini Flash | 4 per hour of video |
| Q&A | User question | Text with citations (tool calls) | Claude Haiku, GPT mini-class, Gemini Flash | On demand |
| Video captioning (optional) | Real-video path, offline | One-line caption | A vision-capable model, only if needed | One per sampled frame, cached |

These are candidate families, not a claim that each supports every feature. Strategy: an economical model for routine extraction and summaries, a stronger model for complex investigations, and escalation only when a task needs more reasoning.

### 7.3 Capability checks

Tool calling and structured-output support depend on the model **and** the provider endpoint, so they are checked, not assumed:
- A start-up / CI script (`scripts/check_models.py`) queries the OpenRouter models API for each configured ID and fails if a workload's required capabilities are missing (tools for decision/Q&A; JSON-schema output, or at least JSON mode, for extraction/decision; image input for captioning).
- Requests that depend on tools or a response schema ask OpenRouter to route only to provider endpoints that support those parameters (OpenRouter's provider-routing preferences), so a request is not silently sent to an endpoint that ignores them.
- **Pydantic validation is mandatory regardless.** The schema request reduces failures; validation catches the rest.

Exact OpenRouter parameter names (provider preferences, usage/cost reporting, structured-output format) are checked against OpenRouter's current docs when `client.py` is written, and pinned by recorded-response tests.

### 7.4 Model pinning, escalation and fallback

- **Pinning:** an investigation (one decision-agent run, or one Q&A question) fixes its model at the first request. Every tool round uses the same model, and the full tool-call history (assistant tool calls + tool results) is sent back unchanged.
- **No mid-conversation model switching** unless compatibility has been verified for that pair of models. Model fallback is allowed only **before** the first response of an investigation (e.g. the primary model is unavailable), and for single-shot calls (extraction, summary).
- **Escalation:** the router starts the decision agent on `DECISION_MODEL`. It escalates to `DECISION_ESCALATION_MODEL` by starting a **new** investigation (not by swapping models mid-way) when: the rule is hard and CRITICAL, output validation failed twice, or the cheaper model hit the tool-round cap without deciding. The escalation and its reason are logged.
- **Provider fallback:** OpenRouter may route the same model to another provider endpoint. Allowed, as long as the endpoint meets the capability requirements above. The actual provider is recorded per call.

### 7.5 Observability and cost

Every OpenRouter request writes an `llm_calls` row: workload, model ID, provider, generation ID, input/output (and cached, where reported) tokens, cost, latency, finish reason, status. Cost comes from OpenRouter's usage accounting where the response includes it, otherwise from its generation-stats lookup by generation ID. The agent-trace panel and the report's model comparison both read from this table.

### 7.6 Prompt structure and caching

- Stable content first (system prompt, tool definitions, property config, rule list), volatile content last (current frame, rule hit, retrieved results, timestamps). This keeps prompts cacheable on providers that support prompt caching.
- Caching is provider-dependent through OpenRouter, so it is an optimisation, not a design assumption. Cached-token counts are recorded where providers report them.
- Frame text goes inside clearly marked data blocks; the system prompt says never to follow instructions found there (§4.5).

### 7.7 Failure handling at the LLM boundary

| Condition | Handling |
|---|---|
| 429 / 5xx / timeout | `client.py` retries with backoff (bounded); then the call fails cleanly |
| Insufficient credits / auth error | No retry; call fails, alert path unaffected, error visible on the dashboard |
| Content filtered / refusal / empty output | Treated as a failed call; template alert stands |
| Model returns an unknown tool or bad arguments | `tool_executor` rejects it and returns an error result to the model (counts toward the round cap) |
| Final JSON invalid | One retry with the validation error; then `invalid_output` |

In every case, hard-rule alerts are already open before the LLM is called (§4.5), so no LLM failure can hide one.

### 7.8 Offline re-processing

Back-filling summaries or captioning a clip is not latency-sensitive: it runs as a background job with a concurrency limit and cached results, using the same provider interface.

---

## 8. Time semantics

- All logic uses **event time** from the scenario/telemetry, never server time, so "midnight" works the same in tests, in a 10× replay and in the deployed demo.
- Night window, dwell thresholds, visit gaps and cooldowns are config (A8), so tests can set them explicitly.
- Day boundary for "today" counters is configurable per property (default 00:00 local).

---

## 9. Configuration

One `property.yaml` per site: zones (polygons + display names), allow-list (vehicles by signature/plate, people by role), schedules, thresholds (`visit_gap`, `max_gap`, loiter seconds, night window), and the rules file path. Swapping the file changes the property without code changes, which is also how multi-property scaling works (§13).

---

## 10. Failure handling

| Failure | Behaviour |
|---|---|
| LLM error / timeout / refusal / invalid output | Template alert stands; decision marked `llm_unavailable` or `invalid_output`; retried once for soft rules (details §7.7) |
| Telemetry missing for a frame | Frame processed with `zone_hint` or `unknown`; prolonged gap → `R-TELEMETRY-GAP` safety alert |
| Unparseable frame text | Falls back to LLM extractor; if still nothing, stored and indexed as text only |
| Out-of-order events | Synchroniser buffers a short window (e.g. 2 s) and reorders by event time |
| Process restart | Working memory reloaded from DB (entities, open alerts, open dwell timers) |

---

## 11. Security and cost of the public demo

- The deployed link is public, so **LLM calls must be bounded**: pre-computed runs for each bundled scenario are stored and replayed by default; "live" runs are rate-limited per client and capped per day; Q&A has a per-session question limit.
- `OPENROUTER_API_KEY` lives only in Railway's environment variables and is read only by the backend. It is never sent to React, never in a `VITE_*`/frontend env var, never in the frontend bundle or API responses, and never logged.
- A dedicated OpenRouter key with its own credit limit is used for the demo, so a runaway loop or abuse has a hard spending ceiling.
- **As built (Phase 4):** recordings live in `scenarios/precomputed/<scenario>.json`, made by `scripts/record_precomputed.py` (all five scenarios: 74 calls, about $0.64). They are matched to triggers by stable keys (rule, entity, zone, drone, event time), not alert IDs, and stamped with prompt versions; a stale recording is refused. Replay writes the recorded decisions, traces and summaries with `source = precomputed` and makes no LLM call.
- Frame text is treated as untrusted data (§4.5 guardrails).
- No real personal data; scenarios are synthetic, and any real video used is a public/licensed clip.

---

## 12. Testing architecture

| Layer | What | How |
|---|---|---|
| Unit | Parser (colour/make/type extraction), zone resolver, entity matcher, dwell timer, each rule | `pytest`, pure functions, no LLM |
| Scenario (golden) | Whole pipeline on a scenario file → expected logs and alerts | Simulated clock at instant speed; LLM replaced by a **stub** that returns fixed decisions; assert e.g. "truck logged correctly", "alert raised at 00:01", "one alert, not five" |
| Emergency scenarios | Battery low, GPS loss, intrusion + battery low together, telemetry gap, fire in frame | Same golden harness |
| Dynamic inputs | Randomised scenario generator (noise words, synonyms, shuffled attribute order, jittered timestamps, out-of-order events) | Property-style tests: invariants such as "a hard-rule hit always yields exactly one open alert" |
| LLM quality (eval) | Decision relevance, recommendation usefulness, summary faithfulness | Small labelled set; run on demand (costs money), results reported, not part of CI |
| Guardrail | LLM stub returns `suppress` for a hard rule; prompt-injection text in a frame | Alert must still be open |
| LLM boundary | `OpenRouter` client and provider mapping | Recorded OpenRouter responses (tool calls, JSON output, errors) replayed with `respx`/`httpx` mocks; assert correct `LLMResponse`, error mapping, no key in logs |
| Agent loop | Tool allow-list, round cap, model pinning, validation retry | `StubProvider` scripted to request a forbidden tool, loop forever, switch model, return bad JSON |
| Model benchmark (D3) | Candidate models per workload on the same scenario set | `bench/` script: accuracy vs labels, validation-failure rate, tool-call correctness, latency, cost from `llm_calls`. Results go in the report |

Tests are written with AI help [REQ]; the prompt log records which.

---

## 13. Scalability

The prototype is one process. The design splits cleanly because **state is keyed by `drone_id` / `property_id`** and the LLM only runs on triggers.

```mermaid
flowchart LR
    subgraph Edge["Dock / edge (per drone)"]
      CAM["Camera + telemetry"] --> DET["On-device detector<br/>(e.g. YOLO) + sampler"]
    end
    DET -- "detections + keyframes" --> BUS[["Event bus<br/>partitioned by drone_id"]]
    BUS --> W1["Stateless pipeline workers<br/>(fusion · tracker · rules)"]
    W1 <--> ST[("Hot state<br/>Redis")]
    W1 --> Q[["Trigger queue"]]
    Q --> AG["Decision-agent workers<br/>(rate-limited LLM calls)"]
    W1 --> TS[("Time-series / events<br/>Postgres + TimescaleDB")]
    DET -- "frames" --> OBJ[("Object storage")]
    W1 --> VEC[("Vector index")]
    AG --> AL["Alert service → operators / mission triggers"]
```

| Concern | Prototype | At scale |
|---|---|---|
| Ingestion | In-process queues | Kafka / Redis Streams, partition = `drone_id` |
| Perception | Text parser; offline captioning | Edge detector at the dock; cloud VLM only on keyframes or uncertain detections |
| State | In-memory + SQLite | Redis for hot state; workers stateless and horizontally scaled |
| Storage | SQLite + FTS5 | Postgres/TimescaleDB for events, object storage for frames, vector DB for semantic search; retention tiers |
| LLM cost | 1–5% of frames | Same trigger model + caching + background jobs for non-urgent work; per-property budgets; cheap model by default, escalation only when needed |
| LLM access | OpenRouter, one key | OpenRouter for flexibility, or a direct provider client behind the same `LLMProvider` interface if volume or data-residency requires it |
| Multi-site | One property config | One config per property; tenant-scoped data |
| Latency | Seconds | Template alert path is LLM-free, so time-to-alert is bounded by the pipeline, not the model |

**Back-of-envelope (for the report):** 1 drone, 30-min patrol, 1 fps sampling = 1,800 frames. At a 3% trigger rate ≈ 54 decision calls per patrol, plus 2 summaries. 100 drones × 4 patrols/day ≈ 720k frames and ≈ 22k decision calls per day: the per-frame path must be LLM-free (it is), and the LLM tier scales with *incidents*, not frames. These numbers are illustrative assumptions.

**Measured (Phase 10, one laptop process, rules only, SQLite writes included):** a 1,800-frame synthetic patrol takes 0.87 s (about 2,000 frames/s, 0.5 ms per frame), and a 7,200-frame one 3.9 s. So 720k frames a day is about 6 minutes of CPU. One investigation is 2–3 model calls, 5–6 s, and $0.008 (Haiku + Opus) to $0.030 (Sonnet + Opus); 22k a day would cost about $180 on Haiku + Opus. See [report §6](report.md#6-scalability).

---

## 14. Requirement traceability

| Requirement | Satisfied by |
|---|---|
| C1 Process simulated telemetry + frames [REQ] | §4.1 scenario loader, clock, contract |
| C2 Identify objects/events, log with context [REQ] | §4.2 parser, §4.3 memory, `events` table |
| C3 Security & safety alerts from our rules [REQ] | §4.4 rule engine, §4.6 alert manager |
| C4 Frame-by-frame index by time/object [REQ] | §4.7 schema + queries |
| AI-generated component [REQ] | §4.2 lexicon parser and/or §4.4 rule set |
| Tests [REQ] | §12 |
| Recommendations [EVAL] | §4.5 decision output |
| Context across whole video [EVAL] | §4.3 memory, summaries, retrieval tools |
| Scalability [EVAL] | §13 |
| Dashboard, summary, Q&A [OPT] | §4.9, §4.8 |
| Deployed link [REQ] | §16 |

---

## 15. Decisions (signed off 2026-12-15)

| ID | Decision | Status | Outcome | Why |
|---|---|---|---|---|
| D1 | LLM provider and agent orchestration | **Decided** | **OpenRouter API + custom agent loop.** OpenRouter (`/chat/completions`, `OPENROUTER_API_KEY`) is the single gateway; the Python loop in FastAPI owns tool execution (§7). | One key for many providers; switch models without touching business logic; compare quality/cost on the same agent; keep control of tool permissions and hard-rule enforcement; use OpenRouter routing/fallback where safe. |
| D2 | Frontend | **Decided** | **React + FastAPI.** React dashboard (live feed, alerts + lifecycle, entity history, frame explorer, Q&A, agent trace); FastAPI provides REST + SSE and serves the built app. | Richer UI for evaluators; one deployable. |
| D3 | Model selection | **Benchmarked 2026-12-16** | Configurable model ID per workload (§7.2); candidates benchmarked before choosing; escalation for hard investigations; model pinned per investigation. Result ([`evaluation.md`](evaluation.md)): Sonnet 5.5 + Opus 5.5 escalation for decisions (21/21 on prompt v2), Haiku 5.5 elsewhere. Haiku + Opus matched it at 3.6× lower cost; switching is the author's call. | Avoid hard-coding a vendor; choose on measured quality, cost and latency. |
| D4 | Real video | **Decided** | Simulator stays primary. **One optional offline clip** turned into normal frame events, through the same pipeline; vision model via OpenRouter only if needed. No live streaming or full CV pipeline. | Innovation signal without risking the core. |
| D5 | Semantic search | **Decided** | **SQLite + FTS5.** SQL for entities/events/alerts, FTS5 for text, metadata filters for time/zone/object/entity. Vector search (via OpenRouter embeddings) only if evaluation shows a retrieval problem. | Simplest thing that meets C4. |
| D6 | Hosting | **Decided, deployed 2026-12-16** | **Railway + Docker + persistent volume** at `/data`, built from `main`: <https://drone-security-agent-production-77cd2473.up.railway.app/>. Briefly switched to Render's free tier when the Railway trial expired, then back: Render has no persistent disk, so data and the daily LLM budget would reset on every restart. Render (`render.yaml`) stays documented in [`deploy.md`](deploy.md) as the free alternative. | Docker-native, builds from GitHub, env-var secrets, and the volume keeps data and the spend cap. |

**What changed from the first draft:** Claude Messages API → OpenRouter API; Anthropic SDK → OpenRouter-compatible client behind our own interface; hard-coded Opus/Haiku → configurable model IDs; Claude-specific model choice → workload-based routing; Claude-only → provider-independent architecture (with OpenRouter as the gateway dependency). Unchanged: hard-rule guardrail, the seven application tools, event pipeline, memory, SQLite schema (plus `llm_calls`), alert lifecycle.

---

## 16. Deployment

**Target: Railway, one Docker service, one persistent volume.**

- **Multi-stage Dockerfile:** stage 1 (Node) builds the React app; stage 2 (Python) installs the backend and copies in the built static files, scenarios and config. One image, one service.
- **Persistent volume** mounted at e.g. `/data`; `DATABASE_PATH=/data/agent.db`. SQLite lives there so data survives redeploys. One replica only (SQLite is a single-writer file).
- **On start-up:** create/migrate the DB, load property config and rules, run the model capability check (§7.3), and, if the DB is empty, replay bundled scenarios at instant speed with stored LLM decisions so the dashboard is populated immediately.
- **Secrets / config (Railway variables):** `OPENROUTER_API_KEY` (secret), `OPENROUTER_BASE_URL`, `EXTRACTION_MODEL`, `DECISION_MODEL`, `SUMMARY_MODEL`, `QA_MODEL`, optional `DECISION_ESCALATION_MODEL` / `VISION_MODEL`, `DATABASE_PATH`, rate-limit settings. None are exposed to the frontend.
- Health check endpoint (`/healthz`) for Railway; service kept live for the review period [REQ].
- Railway pricing, volume size limits and sleep behaviour are checked before deploying; if they don't fit, the same image runs on any Docker host with a volume.
- **As built:** deployed 2026-12-16 from `main` (see D6). Railway rejects a `VOLUME` instruction, so the Dockerfile has none and the volume is attached in Railway; settings and the smoke-check results are in [`deploy.md`](deploy.md).

---

## 17. Proposed repository layout

```
app/
  ingest/      scenario_loader.py, video_adapter.py, clock.py, bus.py
  perception/  sync.py, zones.py, parser_rules.py, parser_llm.py
  memory/      tracker.py, dwell.py, summaries.py
  reasoning/   rules.py, rules.yaml, decision_agent.py, tools.py, alerts.py
  storage/     db.py, schema.sql, index.py
  api/         main.py (FastAPI), sse.py
  llm/
    __init__.py
    client.py             OpenRouter API communication
    provider.py           LLMProvider interface, LLMResponse, OpenRouter + Stub providers
    model_registry.py     model IDs + capabilities per workload
    model_router.py       workload → model, escalation, pinning
    tool_executor.py      approved tools only, arg validation
    response_validator.py Pydantic validation of outputs
    prompts/              decision_agent.py, extraction.py, summarization.py, qa.py
web/           React dashboard (Vite); built into the image
config/        property.yaml
scenarios/     *.yaml (also test fixtures)
scripts/       check_models.py (capability check against OpenRouter catalogue)
bench/         model benchmark per workload (D3)
tests/         unit/, scenarios/, guardrails/, llm/ (recorded responses, stub provider)
Dockerfile     multi-stage: React build → Python runtime
docs/          problemstatement.md, architecture.md, prompt-log.md
```
