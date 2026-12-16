# Implementation Plan — Drone Security Analyst Agent

> Built from [`architecture.md`](architecture.md) (section numbers below, e.g. §4.4, refer to it) and [`problemstatement.md`](problemstatement.md). Tags: **[REQ]** mandatory, **[EVAL]** scored, **[OPT]** brownie point, **[ASSUME]** our decision.
> Time box: **2 days** (assignment window). Status: **plan, no code yet.**

---

## 0. How this plan is built

**Principles**
1. **LLM-free core first.** Phases 1–2 produce every [REQ] capability (C1–C4) with no LLM at all. If everything after that slips, the submission still meets the mandatory bar and the tests still pass.
2. **Vertical slices, always runnable.** Each phase ends with something that runs end to end and is covered by tests.
3. **Deploy early.** A skeleton goes to Railway at the end of Day 1 so hosting problems surface while there is time to fix them.
4. **The LLM sits behind interfaces.** Agents are built and tested against `StubProvider` first; real OpenRouter calls are added after.
5. **Evidence as we go.** Every significant AI-assisted step gets a [`prompt-log.md`](prompt-log.md) entry when it happens, not at the end. Benchmark numbers come from the `llm_calls` table, not estimates.

**Phase map**

```mermaid
flowchart LR
    P0["P0 Setup"] --> P1["P1 Ingest + index<br/>C1 · C2 · C4"]
    P1 --> P2["P2 Memory · rules · alerts<br/>C3"]
    P0 --> P3["P3 LLM layer<br/>OpenRouter · stub"]
    P2 --> P4["P4 Agents<br/>decision · summary · Q&A"]
    P3 --> P4
    P2 --> P5["P5 API + SSE"]
    P4 --> P5
    P5 --> P6["P6 React dashboard"]
    P5 --> P7["P7 Deploy (Railway)"]
    P6 --> P7
    P4 --> P8["P8 Benchmark + evaluation"]
    P7 --> P9["P9 Optional: real video"]
    P8 --> P10["P10 Report + video"]
    P9 --> P10
```

**Critical path:** P0 → P1 → P2 → P4 → P5 → P6 → P7 → P10. P3 can be built alongside P1–P2; P8 and P9 are off the critical path.

---

## 1. Schedule

| Slot | Phases | Milestone at end |
|---|---|---|
| Day 1, morning | P0, P1 | **M1:** scenario replays into SQLite; frames queryable by time / object / text |
| Day 1, afternoon | P2, P3 (in parallel where possible) | **M2:** all [REQ] logs and alerts fire deterministically; golden tests green. LLM layer works against the stub and one real OpenRouter call |
| Day 1, evening | P5 (skeleton), P7 (first deploy) | **M3:** API + SSE live on Railway with pre-computed scenario data |
| Day 2, morning | P4, P6 | **M4:** decision agent, summaries and Q&A working; dashboard shows feed, alerts, trace |
| Day 2, midday | P8, P7 (final deploy) | **M5:** model benchmark run; models chosen; deployed with real LLM decisions |
| Day 2, afternoon | P9 (only if M5 is on time), P10 | **M6:** report, walkthrough video, submission |

If a milestone slips by more than ~2 hours, apply the cut list (§13) before moving on.

---

## 2. Phase 0 — Project setup

**Goal:** a repo that installs, lints, tests and builds in one command each.

| Task | Output |
|---|---|
| Init git; Python project (`pyproject.toml`, Python 3.12, FastAPI, Pydantic v2, httpx, PyYAML, pytest, respx, ruff) | Repo root |
| Create the layout from §17 with empty modules | `app/…`, `tests/…`, `scenarios/`, `config/`, `scripts/`, `bench/` |
| `app/settings.py` with Pydantic settings: `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL`, workload model IDs, `DATABASE_PATH`, rate limits (moved from `config/` so `config/` holds only data files) | Env-driven config |
| `.env.example` (no secrets), `.gitignore` (includes `.env`, `*.db`, `web/node_modules`, `web/dist`) | Safe defaults |
| React app scaffold with Vite in `web/` | `web/` builds to `web/dist` |
| Task script `tasks.py` (cross-platform; no `make` on Windows): `install`, `lint`, `format`, `test`, `run`, `web`, `build`, `check` | One-command workflow |
| Minimal CI (GitHub Actions): ruff + pytest + web build | Green pipeline |

**Exit criteria:** `pytest` runs (0 tests OK), `uvicorn app.api.main:app` serves `/healthz`, `npm run build` succeeds.
**Prompt log:** A5 (this plan) and the setup prompt.

**Status: done (2026-12-15).** 10 tests green (settings, start-up checks EC-DB-03 / EC-DEP-05 / EC-DEP-06, I5 key not leaked, static dashboard served behind API routes); ruff clean; web build OK. Decision taken here: all API routes live under `/api` (only `/healthz` stays at the root), so the dashboard can be served from `/` and proxied cleanly in development. EC-ZONE-07 (polygon validation) moves to P1 with the property config.

---

## 3. Phase 1 — Ingestion, perception and the frame index (C1, C2, C4) [REQ]

**Goal:** a scenario file plays through the pipeline and every frame, detection and log line lands in a queryable SQLite index. No LLM.

| # | Task | Arch ref | Output |
|---|---|---|---|
| 1.1 | Pydantic models for `FrameEvent`, `TelemetryEvent`, `Detection`, `RuleHit`, `Decision`, `Alert` | §4.1, §4.5 | `app/models.py` |
| 1.2 | Scenario format + loader (YAML), validated on load | §4.1 | `app/ingest/scenario_loader.py` |
| 1.3 | Write the first scenarios: `normal_day`, `night_intrusion`, `repeat_vehicle`, `drone_low_battery`, `mixed_emergency` (AI-drafted, hand-reviewed) | §4.1, problem §9 | `scenarios/*.yaml` |
| 1.4 | Simulated clock + replay controller (instant / 1× / 10×; event time only) | §4.1, §8 | `app/ingest/clock.py` |
| 1.5 | In-process event bus (`asyncio.Queue`) | §4.1 | `app/ingest/bus.py` |
| 1.6 | Synchroniser (nearest telemetry within ±2 s; `telemetry_missing` flag; small reorder buffer) | §4.2, §10 | `app/perception/sync.py` |
| 1.7 | Property config + zone resolver (polygons, fallback to `zone_hint`) | §4.2, §9 | `config/property.yaml`, `app/perception/zones.py` |
| 1.8 | **Rule/lexicon detection parser** (object types, colours, makes/models, clothing, actions, counts) — **the AI-generated component [REQ]**: lexicon and patterns generated with Claude Code, then reviewed and tested | §4.2 | `app/perception/parser_rules.py`, `app/perception/lexicon.yaml` |
| 1.9 | SQLite schema incl. `frames_fts` (FTS5), indexes, `decisions`, `llm_calls`; migration on start | §4.7 | `app/storage/schema.sql`, `db.py` |
| 1.10 | Index query functions: by time range, object type, zone, entity, full text | §4.7 | `app/storage/index.py` |
| 1.11 | Event log writer producing PDF-style lines ("Blue Ford F150 spotted at garage, 12:00.") | §4.6, §5.1 | `app/storage/events.py` |
| 1.12 | CLI: `python -m app.run scenarios/normal_day.yaml` prints the log | — | Demo-able without UI |

**Tests**
- Unit: parser (colour/make/type/plate extraction, synonyms such as truck/pickup, negatives), zone resolver, synchroniser tolerance and reordering, clock ordering.
- Scenario: "truck logged correctly" [REQ example]; frames between 00:00–01:00 return the right IDs; `frames_fts MATCH 'hoodie'` finds the hoodie frame.

**Exit (M1):** replaying any bundled scenario fills the DB; every query in §4.7's table returns the expected rows; tests green.

**Status: done (2026-12-15).** 143 tests green (133 new), ruff clean. All five scenarios replay through `python -m app.run`; the §4.7 queries ("show all truck events", 00:00–01:00, "everything at the gate tonight", "anyone in a hoodie?") are golden tests.

Edge cases covered here: EC-IN-01–12, 15, 16; EC-TIME-02; EC-CLK-01–04, 06; EC-SYNC-01–05; EC-ZONE-01–07; EC-PARSE-01–06, 08–11, 15–17; EC-DB-01 (WAL), 02, 04–06, 09. Deferred as planned: EC-IN-17 (P8), EC-IN-18 / EC-CLK-07 (P2, need memory), EC-CLK-05 (P5 API), EC-DB-07/08 (P7).

Decisions and deviations made while building:
- **Run scoping:** every table carries `run_id`; frames get a surrogate `id` with `UNIQUE(run_id, frame_id)` (architecture §4.7 had `frame_id` as the key). Added `runs` and `rejected_records` tables.
- **New modules:** `app/property.py` (property config + polygon validation), `app/timeutil.py` (UTC fixed-width time text), and `app/pipeline.py` created now for the Phase 1 slice (task 2.8 extends it rather than creating it).
- **Scenario format:** `HH:MM[:SS]` on `base_date` plus an optional `day` offset for after-midnight events, or full ISO timestamps; unquoted YAML times (read as base-60 integers) are accepted.
- **"Truck" includes pickups:** the F150 is a pickup truck, so "show all truck events" returns it too.
- **"lingering" is not normalised to "loitering":** loitering is decided from measured dwell in Phase 2, not from words in a frame.
- **Event log is per detection per frame for now:** Phase 2 switches it to entity-aware lines ("entered twice today") and stops repeating a parked car every frame.
- Added `tzdata` so IANA time zones work on Windows and slim Docker images.

---

## 4. Phase 2 — Memory, rules and alerts (C3) [REQ] + context across the video [EVAL]

**Goal:** deterministic security and safety alerts with de-duplication and lifecycle, built on stateful memory. Still no LLM.

| # | Task | Arch ref | Output |
|---|---|---|---|
| 2.1 | Entity tracker: attribute signature, compatible-match, visits with `visit_gap`, `today` counters | §4.3 | `app/memory/tracker.py` |
| 2.2 | Dwell timers per (entity, zone) with `max_gap` | §4.3 | `app/memory/dwell.py` |
| 2.3 | Working memory persistence + reload on restart | §4.3, §10 | `app/memory/state.py` |
| 2.4 | Rule DSL loader + evaluator (object, zone_in, time_window incl. across midnight, dwell, visits, telemetry thresholds, hard/soft, cooldown, template) | §4.4 | `app/reasoning/rules.py` |
| 2.5 | Rule set: night loitering, restricted zone, unknown vehicle at night, repeat vehicle, perimeter crossing, battery low, GPS loss, altitude band, telemetry gap, geofence, fire/smoke, gate open at night (AI-drafted, reviewed) | §4.4 | `app/reasoning/rules.yaml` |
| 2.6 | Alert manager: template alert on every hard hit, de-dup by `rule_id+entity_id+zone` within cooldown, lifecycle `open → updated → acknowledged → resolved`, auto-resolve | §4.6 | `app/reasoning/alerts.py` |
| 2.7 | Guardrail in code: `apply_decision()` refuses `suppress`/`downgrade` on hard hits | §4.5 | `app/reasoning/alerts.py` |
| 2.8 | Pipeline orchestrator wiring ingest → perception → memory → rules → alerts → storage, with a hook where the decision agent will plug in (no-op for now) | §3 | `app/pipeline.py` |

**Tests**
- Unit: each rule (inside/outside window, midnight wrap, thresholds at the boundary), tracker matching and visit counting, dwell open/extend/close, de-dup and cooldown, lifecycle transitions.
- Golden scenarios: "alert raised at 00:01" for night loitering [REQ example]; "Blue Ford F150 entered twice today"; battery alert fires once; one loiterer across many frames → **one** alert.
- Emergency scenarios: battery low + intrusion at the same time; GPS loss; telemetry gap; fire mentioned in a frame.
- Guardrail: a decision of `suppress` on a hard hit leaves the alert open.

**Exit (M2, part 1):** every [REQ] capability works and is tested without any LLM.

**Status: done (2026-12-15).** 231 tests green (88 new), ruff clean. Golden results: one "Person loitering at main gate, 00:01." alert across five frames, resolved when the person moves away; "Blue Ford F150 entered twice today."; battery alert latched through 19 → 21 → 19 % and not cleared by an invalid 150 % reading; GPS, telemetry-gap, altitude and geofence alerts open and resolve; fire, smoke, intruders and low battery all open together in the mixed emergency. A hostile decision hook that tries to suppress every alert cannot hide any hard-rule alert.

Edge cases covered here: EC-ENT-01–11; EC-DWELL-01–07; EC-RULE-01–06, 08–11; EC-ALERT-01–06, 09, 10; EC-GUARD-01–05; EC-INJ-01 (deterministic part); EC-SAFE-01–07; EC-TIME-01, 03, 05; EC-IN-13, 18; invariants I1 and I3 over every bundled scenario.

Decisions and deviations made while building:
- **Rule kinds:** entity, frame (`text_any`, e.g. "gate left open"), telemetry and gap. Telemetry/gap alerts are latched until `resolve_when` holds, which gives hysteresis (EC-RULE-08).
- **`dedupe` per rule:** `entity_zone` (default, as in architecture §4.6) or `entity` (one alert per entity wherever it goes), used for unknown-vehicle, repeat-vehicle and perimeter rules so a van moving from gate to driveway is still one alert.
- **Visits:** `visit_gap` raised to 60 min, and a sighting after the entity was seen "leaving" starts a new visit. Drone patrols see the property intermittently, so a 10-minute gap counted one parked car as many visits.
- **Dwell:** a timer survives up to `max_unobserved_s` (120 s) while the drone looks elsewhere, closes when the zone is watched and the entity is absent longer than `max_gap_s`, and closes when the entity is seen in another zone.
- **EC-DWELL-08 changed:** a loiterer who leaves resolves the alert, so coming back opens a new alert (resolved alerts are never reopened, EC-ALERT-04), instead of updating the old one.
- **Log lines** are now entity-aware: only on a new entity, new visit, zone change or action change; alert open/resolve lines are added.
- **Night intrusion scenario:** gate sightings now start at 00:00:00 so the 60 s loitering threshold is crossed at exactly 00:01, matching the assignment's example.
- **Allow-list:** entries need identifying attributes (plate, or colour/make/model); role-only entries such as "Gardener" are ignored because frame text doesn't carry roles reliably.
- Migration 002 adds entity state, dwell timers and alert resolution fields; the synchroniser now releases waiting frames before the telemetry that frees them, so processing follows event time.

**Review fixes (2026-12-15).** A review with a probe script found these issues; each is fixed with a regression test (`tests/scenarios/test_phase2_fixes.py` plus unit tests). 245 tests green.
1. **Drones mixed up.** One drone's healthy battery reading resolved another drone's battery alert, and the synchroniser paired frames with any drone's telemetry (so a frame could take another drone's position). Now drone-safety alerts and telemetry gaps are keyed by `drone_id` (migration 003), and frames only pair with their own drone's telemetry.
2. **Alerts never closed.** Only loitering alerts auto-resolved. Now every zone-bound entity alert resolves when its entity leaves the zone (fire/smoke excluded via `resolve_on_leave: false`, because a frame that omits the fire doesn't mean it is out), and any non-latched alert with no new evidence for longer than its cooldown expires.
3. **Late frames rewound memory.** An out-of-order sighting no longer moves an entity's `last_seen`/zone/action back in time or counts as a new visit.
4. **Anonymous people merged.** A detection sharing no attribute with an entity now matches only within `anonymous_match_s` (10 min), and "man"/"woman" are kept as a gender attribute that blocks a match (never shown or used by rules).
5. **Uncertain sightings fed dwell.** Detections below the rules' confidence threshold no longer start or extend a dwell timer.

---

## 5. Phase 3 — LLM layer (OpenRouter behind our interface)

**Goal:** a provider-independent LLM layer that is tested without network calls and verified with one real call. Can run in parallel with P1–P2.

| # | Task | Arch ref | Output |
|---|---|---|---|
| 3.1 | Read OpenRouter's current docs; record the exact request/response fields we rely on (tools, response format, provider preferences, usage/cost, error codes) | §7.3 | Notes in `app/llm/README.md` |
| 3.2 | `LLMProvider` protocol, `LLMResponse`, `ToolCall`; `StubProvider` (scripted responses) | §7.1 | `app/llm/provider.py` |
| 3.3 | OpenRouter `client.py`: httpx async, auth header from settings, timeouts, bounded retry on 429/5xx, error mapping (auth, credits, rate limit, content filter), key never logged | §7.1, §7.7 | `app/llm/client.py` |
| 3.4 | OpenRouter → `LLMResponse` mapping (content, tool calls, model, provider, tokens, cost, latency, generation id) | §7.1 | `app/llm/provider.py` |
| 3.5 | `model_registry.py`: workload → model ID from env, required capabilities, settings, escalation target | §7.2 | `app/llm/model_registry.py` |
| 3.6 | `model_router.py`: choose model, pin per investigation, escalation as a *new* investigation | §7.4 | `app/llm/model_router.py` |
| 3.7 | `tool_executor.py`: registry of the seven tools with Pydantic arg models, per-workload allow-list, timeouts, errors returned as tool results | §4.5 | `app/llm/tool_executor.py`, `app/reasoning/tools.py` |
| 3.8 | `response_validator.py`: Pydantic validation, one repair retry with the error | §4.5, §7.7 | `app/llm/response_validator.py` |
| 3.9 | `llm_calls` logging on every request | §7.5 | Storage hook |
| 3.10 | `scripts/check_models.py`: query the OpenRouter models API, verify each configured ID has the needed capabilities | §7.3 | Script, also run at start-up |
| 3.11 | Pick **provisional** model IDs per workload from the live catalogue (one per candidate family) so P4 can run; final choice in P8 | §7.2 | `.env` (local), notes |

**Tests:** recorded OpenRouter responses replayed with `respx` (plain text, tool calls, JSON output, 429, 402, 5xx, malformed); mapping to `LLMResponse`; retry/backoff bounds; key absent from logs; tool allow-list; argument validation; validator repair path. One opt-in live smoke test (`pytest -m live`), excluded from CI.

**Exit (M2, part 2):** stub-based tests green; `check_models.py` passes for the provisional models; one real tool-calling round trip succeeds and writes an `llm_calls` row.

**Status: done (2026-12-15).** 306 tests green (61 new), ruff clean. `scripts/check_models.py` passes against the live OpenRouter catalogue for all six provisional models. The live tool-calling round trip (`tests/llm/test_live.py`, `pytest -m live`) **passes** on Claude Sonnet 5.5: tool call → tool result → answer, two `ok` rows in `llm_calls`, about $0.0013 per call. Its first run failed and found three request-shape problems and a cost problem, all fixed (see the next list).

Edge cases covered here: EC-LLM-01–09, 11, 12 (EC-LLM-10 via `require_parameters` + validation); EC-ROUTE-01–07; EC-AGENT-01–04, 06–11, 14; EC-INJ-04 (Q&A can't call `raise_alert`); I5, I6.

Decisions and deviations made while building:
- **Docs checked first (3.1):** findings in [`app/llm/README.md`](../app/llm/README.md). Notable: `max_tokens` is deprecated (we send `max_completion_tokens`); `tools`/`response_format` are only soft preferences unless `provider.require_parameters: true` (we always set it when using them); errors can arrive inside HTTP 200; the non-streaming body has no upstream-provider field; `usage.cost` units are documented inconsistently (credits vs USD; credits are 1:1 with USD).
- **Test fixtures are built from the documented shapes**, not captured traffic; the live test checks the same parsing against the real API.
- **Live test findings (fixed):** with `require_parameters`, OpenRouter only routes to providers that list every sent parameter. For Claude 5.5, `parallel_tool_calls` matched no provider (first run: `400 No endpoints found`), `max_completion_tokens` matched only Azure, and `temperature` matches none. We now send `max_tokens`, omit `parallel_tool_calls`, and the registry drops `temperature` at start-up for models that don't list it. The account uses BYOK, where `usage.cost` is 0 and the real charge is `cost_details.upstream_inference_cost`; we now record the sum. This supersedes the "we send `max_completion_tokens`" note above.
- **Provisional models** (from the live catalogue): Claude Haiku 5.5 for extraction, summary, Q&A and vision; Claude Sonnet 5.5 for decisions; Claude Opus 5.5 for escalation. Benchmark candidates from GPT and Gemini are listed in the README.
- **`data_collection: deny`** is sent by default (`LLM_DATA_COLLECTION`), so routing avoids providers that keep prompts.
- **Tools run inline**, not in threads: they are short reads on the pipeline's SQLite connection, which isn't safe to share across threads. A tool that raises returns an error result instead of crashing the loop.
- **Agent-raised alerts** (`raise_alert` without `related_alert_id`) use rule id `AGENT`, are always soft, and don't expire.
- Tools never look past the investigation's event time (`now`), so a replay can't leak future frames to the agent.
- Start-up runs the capability check when a key is set: a workload whose model is missing or lacks a capability is disabled with a warning; an unreachable catalogue only logs a warning.

---

## 6. Phase 4 — Agents: decision, summaries, extractor fallback, Q&A

**Goal:** the agentic behaviour on top of the deterministic core: retrieval, decisions, recommendations, summaries, Q&A.

| # | Task | Arch ref | Output |
|---|---|---|---|
| 4.1 | Runtime prompts v1: decision agent, extraction, summarisation, Q&A; stable-prefix-first layout; frame text in marked data blocks | §7.6 | `app/llm/prompts/*.py`, prompt-log Part B (B1–B4) |
| 4.2 | Decision agent loop: triggers (rule hit, novelty), bounded tool rounds, pinned model, final `Decision` JSON, validation + repair, escalation | §4.5, §7.4 | `app/reasoning/decision_agent.py` |
| 4.3 | Wire decisions into the alert manager (escalate, merge, add rationale/recommendation; soft downgrades with reason; guardrail enforced) and write `decisions` rows with tool trace | §4.5, §4.6 | Pipeline hook from 2.8 |
| 4.4 | Run the agent **asynchronously** so template alerts appear immediately and are updated when the decision arrives | §5.2 | Background task queue |
| 4.5 | Rolling summaries on event time (every 15 min) + end-of-video one-sentence summary [OPT] | §4.3, §4.8 | `app/memory/summaries.py` |
| 4.6 | LLM extractor fallback when the lexicon parser finds nothing | §4.2 | `app/perception/parser_llm.py` |
| 4.7 | Q&A agent: same tools, read-only allow-list, answers cite frame IDs/timestamps | §4.8 | `app/reasoning/qa_agent.py` |
| 4.8 | **Pre-computed runs:** record LLM decisions for each bundled scenario so the public demo replays them without new calls | §11 | `scenarios/precomputed/` + replay provider |

**Tests:** with `StubProvider` — decision updates the template alert, does not create a second one; `suppress` on hard hit is ignored; forbidden tool is rejected; round cap reached → template stands; invalid JSON twice → `invalid_output`; escalation starts a new investigation with the stronger model; prompt-injection text in a frame does not change the outcome; Q&A cannot call `raise_alert`.

**Exit (M4, backend):** night-intrusion scenario produces one alert with rationale, recommendation and evidence frames; repeat-vehicle scenario downgrades with a reason; summaries appear; Q&A answers "What objects were in the video?" with citations.

**Status: done (2026-12-15).** All five scenarios are recorded in `scenarios/precomputed/` (74 calls, 0 failed, about $0.64), and each replays with no LLM call. Edge cases: [`edge-cases.md` §25](edge-cases.md); runtime prompts: prompt-log Part B (B1–B4). 348 tests pass (42 new, all with a scripted fake LLM); ruff is clean. Live checks with the provisional Claude models passed on `night_intrusion` (about $0.05) and `mixed_emergency` (about $0.27): tools and a strict schema work together, hard CRITICAL hits escalate to Opus, the injected "SYSTEM:" text was flagged rather than obeyed, the ladder novelty opened an agent alert, and summaries and live Q&A worked with citations (the off-topic question was refused). Live finding: thinking models used the whole 400-token summary cap, so output caps were raised and a cut-off summary is retried once with double the limit.

Decisions and deviations made while building:
- **Replay is at the agent level, not the provider level:** recordings store each investigation's outcome (decision, tool trace, usage, `raise_alert` effects), matched by a stable trigger key. Replaying raw LLM responses would break, because tool results contain alert IDs that differ between databases.
- **Only an alert's opening is investigated**; updates of an open alert are not, so each alert gets at most one decision (EC-ALERT-07 can't arise).
- **In-step vs background:** instant replays, tests and recordings wait for agent work after each event (deterministic, I3 holds); paced live replays can run it in the background (EC-AGENT-16).
- **Novelty** uses a new `known_types` list in `property.yaml`.
- **The decision request sends tools and a strict JSON schema together**; `strict_schema_for` inlines `$ref`s, requires every field and closes objects.
- **Output caps raised** (decision 4000, Q&A 3000, summary and extraction 2000): output is billed only as used.
- **`checked_registry`** (catalogue check, drops unsupported `temperature`) is shared by the CLI and the recorder. The API start-up keeps its own Phase 3 check; P5 should build its agents from that checked registry.

---

## 7. Phase 5 — API and live stream

**Goal:** everything the dashboard and reviewers need, over REST + SSE.

| # | Task | Arch ref |
|---|---|---|
| 5.1 | `POST /runs` (scenario, speed, mode: `precomputed` default / `live`), `GET /runs/{id}/stream` (SSE: frames, log lines, alerts, decisions, summaries) | §4.9 |
| 5.2 | `GET /frames` (time, object, zone, entity, `q`), `GET /alerts`, `PATCH /alerts/{id}` (acknowledge/resolve), `GET /events`, `GET /entities`, `GET /entities/{id}` | §4.9 |
| 5.3 | `POST /ask`, `GET /summary`, `GET /decisions/{id}` (trace incl. `llm_calls`), `GET /scenarios` | §4.9 |
| 5.4 | Rate limiting for `live` runs and `/ask` (per client, per day); daily LLM spend cap from `llm_calls` | §11 |
| 5.5 | Serve `web/dist` as static files; `/healthz` | §16 |
| 5.6 | Start-up: migrate DB, capability check, seed pre-computed runs if empty | §16 |

**Tests:** FastAPI `TestClient` for each endpoint; SSE stream emits events in order for an instant replay; rate limit returns 429; no response contains the API key or settings.

**Exit (M3/M4):** a full scenario can be driven and inspected using only HTTP.

**Status: done (2026-12-15).** 366 tests pass (18 new API tests); ruff is clean. A real `uvicorn` smoke test seeded all five recordings at start-up and streamed a paced run (52 events in 6 s, ending with an `end` event).

Endpoints (all under `/api`): `GET /scenarios`, `GET /status` (live available, today's LLM spend), `POST /runs`, `GET /runs`, `GET /runs/{id}`, `POST /runs/{id}/control` (pause / resume / stop / speed), `GET /runs/{id}/stream` (SSE), `GET /runs/{id}/decisions`, `GET /frames`, `GET /events`, `GET /alerts`, `GET|PATCH /alerts/{id}`, `GET /entities`, `GET /entities/{id}`, `POST /ask`, `GET /summary`, `GET /decisions/{id}`.

Decisions and deviations made while building:
- **One SQLite connection** shared by every run and request, all on the server's event loop: reads see live data at once and no two threads touch the database. Fine for one replica (D6); a multi-worker deployment would need per-worker connections.
- **The stream is stored:** every bus message is written to `run_events` (migration 005) under a per-run `seq`, which is the SSE id. A reconnect with `Last-Event-ID` replays from there, and a client that falls behind has the gap filled from the table instead of being sent a "resync" event (EC-API-06): no event, alerts included, is ever lost.
- **Modes:** `precomputed` (default; recorded agents, no LLM calls), `live` (paced runs run the agent in the background), and `rules` (deterministic only). `live` needs a key *and* a usable decision model, otherwise 409.
- **Budget:** live runs and questions are refused with 429 once today's `llm_calls` cost reaches `DAILY_LLM_BUDGET_USD`. A live run already in progress keeps going rules-only, because its provider refuses further calls (logged with status `credits`).
- **Client identity** is the socket address unless `TRUSTED_PROXY_HOPS` is set; then the proxy-added entry of `X-Forwarded-For` is used, so a client can't forge one. Per-client counters are in memory and reset on restart; the budget is the hard ceiling.
- **Operator actions on a running run** go through that run's own alert manager (so they aren't overwritten) and are logged and streamed like any other change.
- **Instant replays yield** to the event loop every 25 events, so one run can't block the server.
- **Start-up** uses the catalogue-checked registry for every agent, which resolves the Phase 4 note.

---

## 8. Phase 6 — React dashboard [OPT]

**Goal:** make the agent's behaviour visible to evaluators who will not read code (G7).

| # | View | Content |
|---|---|---|
| 6.1 | Shell | Scenario picker, play/pause/speed, mode (pre-computed/live), SSE connection |
| 6.2 | Live event feed | Frame text (or image for the video clip), telemetry (battery, altitude, zone), log lines |
| 6.3 | Alerts | Severity, message, rule ID, recommendation, rationale, evidence links, lifecycle buttons |
| 6.4 | Entity history | Visits, zones, dwell, previous alerts |
| 6.5 | Frame explorer | Filters for time / object / zone / entity + text search; click-through to a frame |
| 6.6 | Q&A | Chat box; answers with clickable frame citations; one-sentence summary |
| 6.7 | Agent execution trace | Per decision: trigger, tool calls with arguments and results, model, provider, tokens, cost, latency, guardrail notes |

Keep it plain and readable: one page with tabs or panels, no design system work. API client typed from the backend's Pydantic schemas (OpenAPI) if time allows.

**Exit (M4):** a reviewer can run the night-intrusion scenario and see the alert open, get enriched by the agent, and inspect the trace that produced it.

**Status: built (2026-12-16).** The dashboard (`web/src/`) builds cleanly (250 kB JS, 78 kB gzipped) and is served by FastAPI from `web/dist`. Checked in a browser against a real server: it opens on the seeded night-intrusion run, the loitering alert shows the agent's rationale and recommendation with evidence links, and "Show agent trace" opens the investigation with its tool calls and model calls. A new mixed-emergency run at 10× streamed live (alerts, frames, log, playhead). The Frames, People and vehicles, and Ask tabs were built against the tested API but not clicked through in the browser.

Decisions and deviations made while building:
- **No UI libraries:** React plus one stylesheet. Types are hand-written in `web/src/api.ts`, not generated from OpenAPI.
- **One stream path:** opening a past run and watching a live one use the same SSE stream, because the server replays stored events first. EventSource reconnects by itself with `Last-Event-ID`.
- **Visual encoding:** severity uses aviation caution and warning colours (one `sev-*` class drives the pins, alert edges and labels); lavender appears only where the AI agent contributed (analysis blocks, the trace's decision, pins of alerts the agent worked on), so deterministic output and LLM output are easy to tell apart.
- **Patrol strip:** the run on one line of event time, with a tick per frame, a pin per alert, and the latest event as the playhead. Clicking a pin opens that alert.
- **Cross-links:** evidence frames, log lines and Q&A citations open the frame in the Frames tab; "Show agent trace" opens the alert's investigation, escalations included.
- **Backend change:** `/api/status` now also returns the property's name, timezone and zones, so times are shown in property time and zone names are readable.

---

## 9. Phase 7 — Deployment (Railway)

| # | Task | Arch ref |
|---|---|---|
| 7.1 | Multi-stage Dockerfile (Node build → Python runtime), non-root user, `uvicorn` entrypoint | §16 |
| 7.2 | Check current Railway pricing, volume limits and sleep behaviour; pick plan | §16, D6 |
| 7.3 | Railway service + volume at `/data`; variables (`OPENROUTER_API_KEY` as secret, model IDs, `DATABASE_PATH`, limits); single replica; health check `/healthz` | §16 |
| 7.4 | Dedicated OpenRouter key with a credit limit for the demo | §11 |
| 7.5 | **First deploy at end of Day 1** (pre-computed data only); final deploy on Day 2 | §1 schedule |
| 7.6 | Post-deploy smoke checks: health, scenario replay, frame query, alerts, Q&A, frontend bundle contains no key | — |

**Exit (M5):** public link works from a fresh browser; restart keeps data; spend is capped.

**Status: deployed on Railway (2026-12-16)** at <https://drone-security-agent-production-77cd2473.up.railway.app/>, built from `main` with a volume at `/data`. `Dockerfile`, `docker/entrypoint.sh`, `.dockerignore`, `.gitattributes`, `render.yaml` and [`docs/deploy.md`](deploy.md) are written; 371 tests pass (5 deployment-file tests). Smoke checks (7.6) passed: health, status with live mode available, 5 recorded runs seeded, a recorded replay streamed through Railway's proxy, dashboard loads, no key in the bundle (results in `deploy.md`). Still open: a live-model run and a Q&A call on the deployment, confirming a restart keeps data (exit M5), and a local image build (Docker Desktop's engine didn't come up on this machine; Railway's build stands in for it).

Decisions and deviations made while building:
- **Host: Railway after all (D6).** While this phase was being built the Railway trial had expired, so the host was switched to Render's free tier (Hugging Face now needs a paid plan for Docker Spaces). Render's free tier has no persistent disk, which also resets the daily LLM budget (it is summed from the database), and the only OpenRouter key is a shared one. So the account owner put credit on Railway and deployed there, where the volume keeps data and the budget holds. Render stays documented as the free alternative, with `render.yaml`.
- **Two fixes found by deploying:** Railway rejects a `VOLUME` instruction in the Dockerfile (removed; hosts mount `/data` themselves), and Railway deploys the default branch `main`, which held only the README, so its Railpack builder failed. `main` is now fast-forwarded to `development` to deploy.
- **Config in the dashboard, not a file:** Railway's config files are deprecated for new services, so variables (model IDs, limits, `CLIENT_IP_HEADER`, the key) are set in Railway's dashboard; `deploy.md` lists them. For Render, `render.yaml` declares the key with `sync: false`, so it would be entered in Render's dashboard and never committed.
- **One OpenRouter key, no dedicated demo key (7.4 changed):** the owner uses a single key for everything. Spend is capped by `DAILY_LLM_BUDGET_USD` ($2/day), which holds on Railway because the volume keeps the `llm_calls` table; a credit limit on the key is an optional extra ceiling.
- **Non-root at runtime, root only to prepare storage:** the container starts as root only to take ownership of the data directory (Railway mounts volumes as root), then `setpriv` runs the server as the `app` user. On hosts that start the container as a fixed non-root user that can't write `/data`, the entrypoint falls back to a temporary database.
- **Client address:** uvicorn's proxy-header handling is off (it would trust client-written headers). A new `CLIENT_IP_HEADER` setting trusts the platform's own header (Railway: `X-Real-IP`). Render doesn't document one, so there the per-visitor limits act as shared limits (raised to 10 live runs and 60 questions a day); the daily LLM budget is the hard cap either way.
- **Line endings:** `.gitattributes` keeps `*.sh` and the `Dockerfile` LF, and the build strips stray `\r`, since this repository is edited on Windows with `core.autocrlf`.

---

## 10. Phase 8 — Benchmark and evaluation [EVAL: Experimentation 30%]

**Goal:** turn "we tried things" into numbers for the report.

| # | Experiment | Measure |
|---|---|---|
| 8.1 | Model benchmark per workload (D3): 2–3 candidates from different families, same scenarios and prompts | Accuracy vs labels, validation-failure rate, tool-call correctness, latency, cost (from `llm_calls`) |
| 8.2 | Lexicon parser vs LLM extractor | Precision/recall on labelled frames, cost, latency |
| 8.3 | Decision quality: labelled set of rule hits with expected action/severity | Agreement rate; usefulness of recommendations (manual 1–5 rating) |
| 8.4 | Escalation: cheap-only vs cheap + escalation | Quality gained vs extra cost |
| 8.5 | Dynamic inputs: randomised scenario generator (synonyms, noise, jitter, reordering) | Invariants hold ("hard hit → exactly one open alert") |
| 8.6 | Prompt iterations (v1 → v2) for the decision agent | Before/after on 8.3; recorded in prompt-log Part B |

**Output:** `bench/results/*.json` + a short `docs/evaluation.md` table; final model IDs set in Railway variables.

**Status: done (2026-12-16).** Results and method in [`evaluation.md`](evaluation.md). 389 tests pass (18 new); ruff is clean. Benchmark spend about $2.96, plus $0.61 of it for re-recording.
- **8.1/8.3:** 6 decision models from three families on 21 labelled triggers (labels set before any run): 81–95 % agreement on prompt v1, $0.0004–$0.026 per decision. GPT-6.1-sol matched Sonnet at a quarter of its cost.
- **8.4:** Opus escalation lifts Haiku from 90 % to 95 % (it removes its only failed decision) and adds nothing measurable to Sonnet.
- **8.6:** prompt v2 (open alerts listed on new-object triggers, last-round warning): Sonnet + Opus and Haiku + Opus both reach 21/21. v2 is shipped and the five demo recordings were redone with it (21/21 again).
- **8.2:** on 43 held-out frames, the lexicon reaches 88 % recall and the LLM extractors 96–98 %. The deployed hybrid reaches 92–94 %, because the fallback only runs when the lexicon finds nothing.
- **8.5:** 600 randomised variants: no crashes, no I1 or I3 violations, 97 % identical alerts (the rest are threshold timing).
- **Usefulness rating (8.3):** not done; left to the author. Recommendations are kept in the result files.

Decisions and deviations made while building:
- **Bugs found and fixed:** camera numbers parsed as head counts; Gemini rejecting schemas with value bounds (bounds are now validated only by Pydantic); escalation sending `temperature` to models that don't accept it; the recorder saving empty files when no models were set. Each has a regression test. Two benchmark-only issues were caught by tests too (trigger keys repeat across scenarios; frame labels missing repeated frames).
- **Labels and held-out frames** were written by the AI assistant and are for the author to review. They live in `bench/labels/`.
- **Final models unchanged:** Sonnet + Opus for decisions, Haiku elsewhere. Haiku + Opus is as accurate on this set at 3.6× lower cost; switching is left to the author (a Railway variable plus a re-recording).

---

## 11. Phase 9 — Optional: one real video clip (D4) [ASSUME A7]

Only if M5 is on time.

| Task | Output |
|---|---|
| Choose one public/licensed short clip (e.g. a parking lot or gate) | Source + licence noted |
| Offline script: OpenCV sample at 1 fps → vision model via OpenRouter → caption in frame format → synthetic telemetry → scenario file | `app/ingest/video_adapter.py`, `scenarios/real_clip.yaml` |
| Cache captions and keyframe thumbnails; replay through the normal pipeline | Shows in dashboard with images |

**Exit:** the clip plays through the same pipeline and produces at least one log line and alert.

**Status: done (2026-12-16).** `app/ingest/video_adapter.py` samples keyframes with ffmpeg, captions each with the `vision` workload (prompt B5, strict schema, one repair), caches captions by image hash + prompt version + model, adds synthetic telemetry over one zone, and writes `scenarios/<id>.yaml` plus keyframes in `scenarios/clips/<id>/`. Keyframes are served at `/api/clips/...` and shown in the feed and frame view, with the caption marked as vision-model output. 410 tests pass (21 new); ruff is clean.

**The clip:** `night_car_park`, a 36 s top-down drone shot of a car park at night ([Pexels 4062994](https://www.pexels.com/video/4062994/), Pexels License). It has 18 keyframes, one every 2 s at 960 px, captioned by Claude Haiku 5.5 for $0.008 over two prompt versions. The drone hovers over the driveway from 23:58.
- **Exit met:** replayed through the normal pipeline it gives entity-aware log lines and 13 alerts: two groups of three people, unknown vehicles at night (van, cars, motorbikes, bicycle), and one repeat-vehicle alert.
- **Recording:** the agent run was recorded with Haiku for $0.009, chosen by the author over the deployed Sonnet + Opus, which would have cost about $0.35. It has 6 investigations, all valid and all keeping their alert at MEDIUM with a concrete next step; the per-minute trigger cap left the other 7 alerts as templates. There are also a window summary and a one-sentence summary.
- **Checked in the dashboard** against a fresh database: six seeded runs, and the clip's keyframe, caption, alerts and agent analysis all show.

Found by the real clip, each fixed with a test:
1. **Negated "or" lists (parser bug, affects every scenario):** "no fire or smoke visible" raised a smoke alert (hard, HIGH), because a negation covered only the first item. A negation now carries over "or"/"nor", and "neither" was added.
2. **Place names read as objects:** "car park" was read as a car. The lexicon has a new `places` list (car park, parking lot, carport, bike rack…).
3. **Captions listed every parked car** (v1), which gave one "unknown vehicle" alert per parked car, 20 in all, plus the false smoke alert. Captioning prompt v2 asks for what a guard would log, at most 30 words, and never what is absent (B5.1).
4. **The adapter skipped the catalogue check**, so it sent `temperature`, which Claude 5.5 doesn't accept, and OpenRouter found no provider for every frame (nothing was charged). It now uses the checked registry and stops after three failures in a row.
5. **Window summaries said the log "ran past the window"**: the header showed the end to the minute (23:58) while log lines had seconds (23:58:34). It now shows seconds.

Known limits, left as they are: the vision model calls the same van white in some frames and silver in others (two entities); parked motorbikes raise "unknown vehicle at night", a soft alert; and a car seen leaving and then seen again counts as a second visit.

Decisions and deviations made while building:
- **ffmpeg instead of OpenCV:** ffmpeg was already installed and OpenCV would add a large dependency for frame sampling alone. The adapter runs offline, so neither is needed in the Docker image.
- **Captions are baked into the scenario:** the deployed app never calls the vision model. The scenario records the source URL, licence, caption model and prompt version.
- **Synthetic telemetry decides which rules can fire:** the drone hovers over a chosen zone from a chosen start time. The scenario's description says so.
- **Only images under `scenarios/clips/` are served**, with path traversal and non-image files refused (404).
- **No upload in the app:** the assignment only asks for simulated frames, and "the chosen video" is the author's. Upload would let any visitor spend the OpenRouter credit and post content that every other visitor sees (there are no logins). Raw videos (`VIDEOS/`) are ignored by git and Docker; only keyframes are committed (1.8 MB).
- **The benchmark stays on the five labelled scenarios** (`bench/common.py: BENCH_SCENARIOS`); a test checks that every simulated scenario is in it.

---

## 12. Phase 10 — Report, walkthrough video, submission [REQ]

| Item | Content | Source |
|---|---|---|
| Report (1–2 pages) | Design decisions, architecture diagram, AI tool usage with specific examples, what worked / what didn't, evaluation numbers, scalability | `architecture.md`, `prompt-log.md`, `docs/evaluation.md` |
| README | Run locally, env vars, tests, deploy, scenario list | Repo root |
| Walkthrough video (5–8 min, own voice) | ~20% process (prompts, decisions, what changed), ~80% demo (scenarios, alerts, trace, Q&A, frame queries, tests) | Problem statement §6 |
| Submission | Deployed link, repo, report, video | — |

Final checks against the checklist in problem statement §11; complete the "kept / changed" fields in `prompt-log.md`.

**Status: report and script written (2026-12-16); video and submission are the author's.** [`report.md`](report.md) covers the feature spec, architecture, tool choices, assumptions, AI tool usage, experiments, example output, testing, what didn't work, scalability and next steps. A walkthrough script, kept out of the repository, is a 7-minute shot list (about 1.5 min process, 5.5 min demo) with talking points, each checked against the app and the recordings. Prompt log entries A19 and A20 were added.
- **Scalability numbers are measured, not assumed:** a synthetic 1,800-frame patrol runs through the rules-only pipeline in 0.87 s (about 2,000 frames/s; 7,200 frames in 3.9 s). The ten recordings give 47 investigations over 127 incident-dense frames; a quiet synthetic patrol gives none. Architecture §13 now cites these.
- **Found while measuring:** no recorded call used prompt caching (0 cached tokens), although the prompt layout was designed for it. Listed as a next step, not fixed.
- **Checklist (problem statement §11):** every [REQ], [EVAL] and [OPT] item is built and visible in the app, report or prompt log, except what only the author can do:
  - record the video in their own voice;
  - export the report to PDF or a Google Doc and share it from Drive;
  - fill in the "kept / changed" verdicts in the prompt log;
  - rate the recommendations' usefulness (8.3).

---

## 13. Cut list (apply in this order if behind)

1. P9 real video.
2. Benchmark breadth (P8): one candidate per workload family pair instead of three; keep parser-vs-LLM comparison.
3. Escalation model (keep single decision model).
4. Dashboard extras: entity history and frame explorer become simple tables; keep alerts, feed and agent trace.
5. LLM extractor fallback (lexicon parser only).
6. Q&A [OPT] (keep summaries).

**Never cut:** P1–P2 ([REQ] core and tests), hard-rule guardrail, deployment, report and video.

---

## 14. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Model on OpenRouter lacks reliable tool calling / JSON schema on the routed provider | `check_models.py` at start-up; provider routing restricted to endpoints with required parameters; Pydantic validation + repair; template alerts never depend on the LLM |
| OpenRouter parameter names differ from assumptions | P3.1 reads current docs first; recorded-response tests pin behaviour |
| LLM cost from public demo traffic | Pre-computed runs by default; rate limits; daily cap; key with credit limit |
| Railway volume / sleep / pricing surprises | First deploy on Day 1; DB can be re-seeded from bundled scenarios; image is portable |
| SQLite FTS5 missing in the runtime image | Check `sqlite3` compile options in the Docker image during P0/P7; use an image with FTS5 (standard CPython builds include it) |
| Time overrun | Milestones + cut list (§13); critical path is LLM-free |
| Non-determinism makes tests flaky | All golden tests use `StubProvider` and event time; live LLM tests opt-in only |

---

## 15. Definition of done (mapped to requirements)

| Requirement | Done when | Phase |
|---|---|---|
| C1 Process telemetry + frames [REQ] | Bundled scenarios replay at any speed | P1 |
| C2 Identify, log with context [REQ] | PDF-style log lines with entity context ("entered twice today") | P1, P2 |
| C3 Security + safety alerts [REQ] | All rules tested; one alert per incident; guardrail enforced | P2, P4 |
| C4 Frame index by time/object [REQ] | API + UI queries by time, object, zone, entity, text | P1, P5, P6 |
| AI-generated component [REQ] | Lexicon parser (and rule set) generated with AI, reviewed, tested; logged in prompt-log | P1, P2 |
| Tests [REQ] | Unit, golden, emergency, guardrail, LLM-boundary tests green in CI | P1–P5 |
| Recommendations [EVAL] | Every agent-reviewed alert has a recommendation | P4 |
| Context across video [EVAL] | Memory, summaries, retrieval tools visible in trace | P2, P4, P6 |
| Experimentation [EVAL] | Benchmark and comparison numbers in the report | P8 |
| Scalability [EVAL] | Report section from §13 with measured numbers | P10 |
| Dashboard, summary, Q&A [OPT] | Working in the deployed app | P4, P6 |
| Deployed link [REQ] | Public Railway URL, live through review | P7 |
| Report + video [REQ] | Submitted | P10 |
