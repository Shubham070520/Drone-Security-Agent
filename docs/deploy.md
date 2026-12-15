# Deploying the demo

The app is one Docker image (`Dockerfile`): the API plus the built dashboard, with SQLite for storage. Any host that builds a Dockerfile works. The primary target is **Render's free web service** (decided 2026-12-16: the Railway trial had expired, and Hugging Face now needs a paid plan for Docker Spaces). Railway instructions are kept below as an alternative.

Facts below were checked against each host's docs on 2026-12-16; sources at the end.

## Render (free web service)

### What the free tier means for this demo

- 512 MB RAM, 0.1 CPU, 750 free instance hours a month (enough for one always-available service).
- **Spins down after 15 minutes without traffic**; the next visit waits about a minute while it starts (Render shows a loading page).
- **No persistent disk.** The SQLite database is lost on every restart, redeploy or spin-down. The app re-seeds the five recorded scenario runs into an empty database at start-up, so the dashboard always opens with data; runs and questions that visitors add are lost when it next sleeps.
- One instance only, which is what this app needs (one SQLite connection).
- Render doesn't document which header carries the visitor's address, so per-visitor limits act as one shared limit for everyone (`LIVE_RUNS_PER_CLIENT_PER_DAY=10`, `ASK_PER_CLIENT_PER_DAY=60` in `render.yaml`). The daily LLM budget is the hard cap either way.

### 1. Create a dedicated OpenRouter key

In OpenRouter, create a new key just for the demo and give it a **credit limit** (for example $5): the hard ceiling if anything goes wrong. The app's `DAILY_LLM_BUDGET_USD` (default $2) is the daily cap on top. Don't reuse your personal key. Without a key the demo still works: recorded runs replay with the agent's decisions, and live mode shows as unavailable.

### 2. Deploy the Blueprint

The repository's `render.yaml` describes the service: Docker build from the root `Dockerfile`, free plan, Singapore region, branch `development`, health check `/healthz`, the model IDs and limits.

1. Sign in at <https://dashboard.render.com> and connect your GitHub account.
2. **New → Blueprint**, pick this repository and the `development` branch.
3. When asked for `OPENROUTER_API_KEY`, paste the dedicated key (or leave it empty for recorded runs only). It's stored by Render as a secret and never committed.
4. Apply. The first build takes a few minutes (dashboard, then Python image). Every push to `development` redeploys.

The public address is `https://drone-security-agent.onrender.com` (or the name Render assigns if that's taken).

## Smoke checks after each deploy (task 7.6)

With `URL` set to the public address (allow about a minute if it was asleep):

```
curl $URL/healthz                                   # {"status":"ok",...}
curl $URL/api/runs                                  # five completed pre-computed runs
curl "$URL/api/frames?object=truck"                 # the frame index answers
curl -N $URL/api/runs/3/stream | head -20           # SSE events arrive, then "end"
```

Then in a fresh browser window: open the URL, start "Mixed emergency at night" as a recorded run at 60×, watch the alerts arrive live (if they only appear all at once at the end, the host is buffering the stream: note it), open one and press "Show agent trace". If a key is set, ask "What objects were in the video?" in the Ask tab (one cheap model call).

The key must not be in the frontend bundle:

```
curl -s $URL/ | grep -o 'assets/index-[^"]*\.js'     # the bundle's path
curl -s $URL/assets/<that file> | grep -c sk-or        # must print 0
```

## Alternative: Railway

Use this if you have a paid Railway plan (Hobby, $5 a month: always on, a 5 GB volume so data survives restarts). Railway's config files are deprecated for new services, so settings are made in the dashboard or CLI.

1. New project → Deploy from GitHub repo (Railway builds the root `Dockerfile`), or `npm i -g @railway/cli`, `railway login`, `railway init`, `railway up --detach`.
2. Add a volume mounted at `/data` (`railway volume add --mount-path /data`). Volumes are mounted as root; the entrypoint takes ownership, then runs the server as the `app` user.
3. Settings → Deploy: healthcheck path `/healthz`. Settings → Networking: Generate Domain.
4. Variables: the same as in `render.yaml`, plus `CLIENT_IP_HEADER=X-Real-IP` (Railway's proxy sets it, so per-visitor limits work per visitor). Set `OPENROUTER_API_KEY` yourself. `PORT` is injected by Railway.

Notes: redeploying with a volume has a short downtime; requests idle for 5 minutes are closed and all are capped at 15 minutes (the SSE heartbeat and `Last-Event-ID` reconnects cover both); the Free plan sleeps after 5–10 idle minutes.

## Running the image yourself

```
docker build -t drone-agent .
docker run -p 8000:8000 -v drone-data:/data --env-file .env drone-agent
```

If the host starts the container as a fixed non-root user that can't write `/data` (Hugging Face Spaces does), the entrypoint falls back to a temporary database and says so in the log.

Sources: render.com/docs — free, docker, blueprint-spec, health-checks, configure-environment-variables, environment-variables, websocket, web-services, github. docs.railway.com — config-as-code, guides/dockerfiles, deployments/healthchecks, volumes, reference/volumes, reference/variables, pricing/free-plan, deployments/serverless, networking/public-networking/specs-and-limits, cli; railway.com/pricing. huggingface.co/docs/hub — spaces-overview, spaces-sdks-docker, spaces-storage.
