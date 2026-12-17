# Drone Security Analyst Agent

FlytBase assignment: an agent that processes drone telemetry and video frames, logs objects and events with context, raises security and safety alerts, and indexes frames for querying.

**Live app:** <https://drone-security-agent-production-77cd2473.up.railway.app/> · **Report:** [docs/report.md](docs/report.md)

Design docs: [problem statement](docs/problemstatement.md) · [architecture](docs/architecture.md) · [implementation plan](docs/implementation-plan.md) · [edge cases](docs/edge-cases.md) · [prompt log](docs/prompt-log.md) · [evaluation](docs/evaluation.md).

**Status:** all phases built (0–10). Phases 0–2: scenarios replay through ingestion, sync, zones and the detection parser into a queryable SQLite frame index; entity memory (visits, dwell) drives 15 security and safety rules and an alert manager with de-duplication, lifecycle and a hard-rule guardrail. Phase 3 adds the OpenRouter LLM layer (provider interface, client, model registry/router, tool executor with the seven agent tools, output validation, call logging). Phase 4 adds the agents: a decision agent that investigates alerts with tools and adds rationale and recommendations (never able to hide a hard-rule alert), rolling and one-sentence video summaries, an LLM extractor fallback, a read-only Q&A agent with frame citations, and pre-computed recordings of every scenario for the demo. Phase 5 adds the HTTP API: start and control runs, a live SSE stream (with reconnect and catch-up), the frame index, alerts with acknowledge/resolve, entities, Q&A, summaries and agent traces, with per-client limits and a daily LLM budget. Phase 6 adds the React dashboard, Phase 7 the Docker image and the Railway deployment. Phase 8 benchmarks it: six decision models from three families, escalation and two prompt versions on 21 labelled decisions, the lexicon parser against LLM extractors on 90 labelled frames, and 600 randomised scenario variants. Results are in [docs/evaluation.md](docs/evaluation.md). Phase 9 adds one real drone clip: a vision model captions its keyframes offline, and the clip then replays through the same pipeline, with the images shown in the dashboard (five clips are bundled). Phase 10 adds the [report](docs/report.md), with measured throughput and cost for the scalability section.

To check configured models against the live OpenRouter catalogue (no key needed): `python scripts/check_models.py`. To run the one live API test (needs a key): `pytest -m live`. To re-record the pre-computed agent runs after a prompt change (needs a key and the workload model IDs, about $0.65): `python scripts/record_precomputed.py`. To rerun the benchmarks: see [Reproducing](docs/evaluation.md#reproducing) (the robustness and lexicon runs are free).

## Try it

```bash
python -m app.run scenarios/normal_day.yaml        # instant replay, prints the event log
python -m app.run scenarios/night_intrusion.yaml --speed 60
python -m app.run scenarios/mixed_emergency.yaml --agents replay   # recorded agent decisions, no LLM calls
python -m app.run scenarios/mixed_emergency.yaml --agents live     # real models (needs OPENROUTER_API_KEY)
```

Bundled scenarios: eight scripted ones, `normal_day`, `night_intrusion`, `repeat_vehicle`, `drone_low_battery`, `mixed_emergency` (the benchmark set), plus `package_theft` (a parcel taken from the gate after dark), `perimeter_breach` (two intruders over the north fence with a getaway SUV) and `quiet_night` (animals, wind, the resident's truck and a milkman: a false-alarm test); and five real clips captioned frame by frame by a vision model (all from Pexels): `night_car_park`, a 36 s drone view of a car park at night ([4062994](https://www.pexels.com/video/4062994/)); `day_car_park`, a 16 s drone view of a car park by day ([12988863](https://www.pexels.com/video/12988863/)); `gate_watcher_night`, a man photographing a taped-off house at night ([10480747](https://www.pexels.com/video/10480747/)); `garage_motorbike_night`, someone handling a motorbike in a dark garage ([12292107](https://www.pexels.com/video/12292107/)); and `apartment_lot_day`, a drone view of an apartment car park by day ([12485722](https://www.pexels.com/video/12485722/)).

To turn your own clip into a scenario (needs ffmpeg and `OPENROUTER_API_KEY`; a few cents per clip; captions are cached):

```bash
python -m app.ingest.video_adapter clip.mp4 --id my_clip --model anthropic/claude-haiku-5.5 \
    --start 2026-12-15T23:58:00 --zone driveway --every 2
python scripts/record_precomputed.py my_clip   # record its agent run (needs the workload model IDs)
```

### HTTP API

```bash
uvicorn app.api.main:app --port 8000     # on an empty database, seeds every scenario from its recording
curl -X POST localhost:8000/api/runs -H "Content-Type: application/json" \
     -d '{"scenario_id": "night_intrusion", "mode": "precomputed", "speed": 60}'
curl -N localhost:8000/api/runs/6/stream                 # live events (SSE)
curl "localhost:8000/api/frames?object=truck"            # frame index (latest run)
curl -X POST localhost:8000/api/ask -H "Content-Type: application/json" \
     -d '{"question": "What objects were in the video?"}'
```

The dashboard is at `/` once it's built (`cd web && npm install && npm run build`): pick a run or start one, watch the patrol strip and feed, open an alert to see the agent's analysis, and use the tabs for the agent trace, frames, people and vehicles, and Q&A. For frontend development, run `npm run dev` in `web/` (it proxies `/api` to port 8000). Interactive API docs are at `/docs`. Run modes: `precomputed` (default, no LLM calls), `live` (real models, rate-limited and capped by `DAILY_LLM_BUDGET_USD`), `rules` (no agents).

## Requirements

- Python 3.12+
- Node.js 22+

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
python tasks.py install
cp .env.example .env   # then set DATABASE_PATH (and OPENROUTER_API_KEY to enable the agent)
```

## Tasks

| Command | What it does |
|---|---|
| `python tasks.py test` | Run the test suite (live OpenRouter tests excluded) |
| `python tasks.py lint` | Ruff lint + format check |
| `python tasks.py format` | Auto-fix lint and format |
| `python tasks.py run` | Start the API on http://127.0.0.1:8000 (`/healthz`, `/api/...`) |
| `python tasks.py web` | Start the dashboard dev server (proxies `/api` to the backend) |
| `python tasks.py build` | Build the dashboard into `web/dist` (served by FastAPI) |
| `python tasks.py check` | Lint, test and build |

The OpenRouter key is read only by the backend. Never put it in a frontend (`VITE_*`) variable.

## Docker and deployment

```bash
docker build -t drone-agent .
docker run -p 8000:8000 -v drone-data:/data --env-file .env -e DATABASE_PATH=/data/agent.db drone-agent   # then open http://localhost:8000
```

`-e DATABASE_PATH=/data/agent.db` is needed because `.env` sets a local path, and values from `--env-file` override the image's default; without it the database lives inside the container and is lost with it.

One image holds the API and the built dashboard; the SQLite database lives on the `/data` volume, and the server runs as a non-root user. **Live demo:** <https://drone-security-agent-production-77cd2473.up.railway.app/> (Railway, with a volume so data survives restarts). Deploying it yourself (Railway, or Render's free tier via `render.yaml`), with smoke checks: [docs/deploy.md](docs/deploy.md).
