# Drone Security Analyst Agent

FlytBase assignment: an agent that processes drone telemetry and video frames, logs objects and events with context, raises security and safety alerts, and indexes frames for querying.

Design docs: [problem statement](docs/problemstatement.md) · [architecture](docs/architecture.md) · [implementation plan](docs/implementation-plan.md) · [edge cases](docs/edge-cases.md) · [prompt log](docs/prompt-log.md).

**Status:** Phases 0–2 done: scenarios replay through ingestion, sync, zones and the detection parser into a queryable SQLite frame index; entity memory (visits, dwell) drives 15 security and safety rules and an alert manager with de-duplication, lifecycle and a hard-rule guardrail. Phase 3 adds the OpenRouter LLM layer (provider interface, client, model registry/router, tool executor with the seven agent tools, output validation, call logging); the agents that use it arrive in Phase 4.

To check configured models against the live OpenRouter catalogue (no key needed): `python scripts/check_models.py`. To run the one live API test (needs a key): `pytest -m live`.

## Try it

```bash
python -m app.run scenarios/normal_day.yaml        # instant replay, prints the event log
python -m app.run scenarios/night_intrusion.yaml --speed 60
```

Bundled scenarios: `normal_day`, `night_intrusion`, `repeat_vehicle`, `drone_low_battery`, `mixed_emergency`.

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
