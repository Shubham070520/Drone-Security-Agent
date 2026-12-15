# Drone Security Analyst Agent

FlytBase assignment: an agent that processes drone telemetry and video frames, logs objects and events with context, raises security and safety alerts, and indexes frames for querying.

Design docs: [problem statement](docs/problemstatement.md) · [architecture](docs/architecture.md) · [implementation plan](docs/implementation-plan.md) · [edge cases](docs/edge-cases.md) · [prompt log](docs/prompt-log.md).

**Status:** Phase 0 (project setup) done; no features yet.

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
