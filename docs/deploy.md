# Deploying the demo

The app is one Docker image (`Dockerfile`): the API plus the built dashboard, with SQLite for storage. Any host that builds a Dockerfile and can mount a volume at `/data` works.

**Deployed on Railway:** <https://drone-security-agent-production-77cd2473.up.railway.app/> (2026-12-16), built from the `main` branch with a volume at `/data`. Render's free tier (`render.yaml`) is kept below as a no-cost alternative that loses data on restart.

Host facts were checked against each host's docs on 2026-12-16; sources at the end.

## Railway (deployed)

### What it costs and how it behaves

- Usage-based billing: memory, CPU, volume and network as used, paid from the account's credit. This app is light (roughly 150–250 MB of memory at idle, almost no CPU between runs, a few MB of SQLite), so a $5 credit should cover about a month of always-on running. Check **Usage** in the Railway dashboard for the real figure and projection.
- To stretch the credit: turn on **Serverless** (app sleeping) in the service settings, so it sleeps when idle and wakes on the next request (data stays on the volume); and set a **usage limit** in the workspace's billing settings. When the credit runs out Railway stops the service rather than billing more.
- **The volume keeps data across restarts and redeploys**: runs, alerts, questions, and the `llm_calls` table the daily LLM budget is summed from, so the $2/day cap holds across restarts.
- Redeploying with a volume has a short downtime. Requests idle for 5 minutes are closed and all are capped at 15 minutes; the SSE heartbeat (every 15 s) and `Last-Event-ID` reconnects cover both.
- Railway's proxy sets `X-Real-IP`, so with `CLIENT_IP_HEADER=X-Real-IP` the per-visitor limits really are per visitor.

LLM spend is separate from Railway's bill: it goes to OpenRouter, capped by `DAILY_LLM_BUDGET_USD`. A credit limit on the OpenRouter key adds a hard ceiling on top. Without a key the demo still works: recorded runs replay with the agent's decisions, and live mode shows as unavailable.

### Steps (as done for the deployment above)

1. **New project → Deploy from GitHub repo**, pick this repository. Railway deploys the repository's default branch, `main`; to deploy another branch, change it under **Settings → Source**.
   Railway builds the root `Dockerfile` when there is one. If the branch has no Dockerfile it falls back to its Railpack builder, which fails with "could not determine how to build the app" (that happened while `main` held only the README).
2. **Add a volume** mounted at `/data` (or `railway volume add --mount-path /data`). Railway mounts volumes as root; the entrypoint takes ownership, then runs the server as the `app` user. The Dockerfile has no `VOLUME` instruction: Railway rejects Dockerfiles that declare one.
3. **Variables → Raw Editor**, paste:
   ```
   DATABASE_PATH=/data/agent.db
   DECISION_MODEL=anthropic/claude-sonnet-5.5
   DECISION_ESCALATION_MODEL=anthropic/claude-opus-5.5
   EXTRACTION_MODEL=anthropic/claude-haiku-5.5
   SUMMARY_MODEL=anthropic/claude-haiku-5.5
   QA_MODEL=anthropic/claude-haiku-5.5
   DAILY_LLM_BUDGET_USD=2.0
   LIVE_RUNS_PER_CLIENT_PER_DAY=10
   ASK_PER_CLIENT_PER_DAY=60
   CLIENT_IP_HEADER=X-Real-IP
   LOG_LEVEL=INFO
   ```
   Then add `OPENROUTER_API_KEY` as its own variable and paste the key there. It lives only in Railway's variables and is read only by the backend. Don't set `PORT`: Railway injects it (8080 for this service) and the entrypoint uses it.
4. **Settings → Deploy:** healthcheck path `/healthz`. **Settings → Networking:** Generate Domain, target port 8080.
5. Watch the deploy log for `seeded 5 pre-computed runs` and `Application startup complete`. On the next restart that seeding line should **not** appear: the database is already on the volume. If it appears again, the volume isn't mounted at `/data`.

Code reaches the deployment through `main`: work is committed on `development` and `main` is fast-forwarded to it (`git push origin development:main`).

CLI alternative: `npm i -g @railway/cli`, `railway login`, `railway init`, `railway up --detach`. Railway's config files are deprecated for new services, so settings are made in the dashboard or CLI.

## Smoke checks after each deploy (task 7.6)

With `URL` set to the public address:

```
curl $URL/healthz                                   # {"status":"ok","llm":"enabled",...}
curl $URL/api/status                                # live_available, spend vs budget
curl $URL/api/runs                                  # the completed pre-computed runs
curl "$URL/api/frames?object=truck"                 # the frame index answers
curl -N $URL/api/runs/3/stream | head -20           # SSE events arrive, then "end"
```

Then in a fresh browser window: open the URL, start "Mixed emergency at night" as a recorded run at 60×, watch the alerts arrive live (if they only appear all at once at the end, the host is buffering the stream: note it), open one and press "Show agent trace". If a key is set, ask "What objects were in the video?" in the Ask tab (one cheap model call).

The key must not be in the frontend bundle:

```
curl -s $URL/ | grep -o 'assets/index-[^"]*\.js'     # the bundle's path
curl -s $URL/assets/<that file> | grep -c sk-or        # must print 0
```

### Results on Railway, 2026-12-16

| Check | Result |
|---|---|
| `/healthz` | 200, `llm: enabled` |
| `/api/status` | live mode available, $0.00 of $2.00 spent, property and six zones loaded |
| `/api/scenarios`, `/api/runs` | 5 scenarios, all with recordings; 5 runs seeded at start-up |
| Bundle (JS and CSS) | 0 matches for `sk-or`, `OPENROUTER`, `VITE_`, `openrouter.ai` |
| SSE through Railway's proxy | a recorded "Night intrusion" replay at 600×: 53 events in 1.6 s ending with `end`; 12 frames, 2 alerts, 2 decisions, $0 |
| Dashboard | loads with the patrol strip, alerts and run summary; no console errors |

Not yet checked: a live-model run and a question in the Ask tab on the deployment (they spend from the key), and that a restart keeps data (step 5 above).

## Alternative: Render (free web service)

Use this if paying for Railway isn't an option. The repository's `render.yaml` describes the service: Docker build from the root `Dockerfile`, free plan, Singapore region, branch `development`, health check `/healthz`, the model IDs and limits.

What the free tier means for this demo:

- 512 MB RAM, 0.1 CPU, 750 free instance hours a month (enough for one always-available service).
- **Spins down after 15 minutes without traffic**; the next visit waits about a minute while it starts.
- **No persistent disk.** The SQLite database is lost on every restart, redeploy or spin-down. The app re-seeds the five recorded runs into an empty database at start-up, so the dashboard always opens with data, but visitors' runs and questions are lost when it next sleeps. The daily LLM budget is summed from that same database, so **it resets too**: on Render, rely on a credit limit on the OpenRouter key, or deploy without a key.
- Render doesn't document which header carries the visitor's address, so per-visitor limits act as one shared limit for everyone.

Steps: sign in at <https://dashboard.render.com> and connect GitHub; **New → Blueprint**, pick this repository; when asked for `OPENROUTER_API_KEY`, paste the key or leave it empty for recorded runs only (Render stores it as a secret); apply. Every push to `development` redeploys.

## Running the image yourself

```
docker build -t drone-agent .
docker run -p 8000:8000 -v drone-data:/data --env-file .env -e DATABASE_PATH=/data/agent.db drone-agent
```

The image sets `DATABASE_PATH=/data/agent.db`, but a local `.env` (from `.env.example`) sets `./data/agent.db`, and values from `--env-file` override the image's. The `-e` flag, applied after `--env-file`, puts the database back on the `/data` volume; without it the app runs, but the database lives inside the container and is lost when the container is removed. Railway is not affected: its variables set `/data/agent.db` directly.

If the host starts the container as a fixed non-root user that can't write `/data` (Hugging Face Spaces does), the entrypoint falls back to a temporary database and says so in the log.

Sources: docs.railway.com — config-as-code, guides/dockerfiles, deployments/healthchecks, volumes, reference/volumes, reference/variables, pricing/free-plan, deployments/serverless, networking/public-networking/specs-and-limits, cli; railway.com/pricing. render.com/docs — free, docker, blueprint-spec, health-checks, configure-environment-variables, environment-variables, websocket, web-services, github. huggingface.co/docs/hub — spaces-overview, spaces-sdks-docker, spaces-storage. The rejection of `VOLUME` and the Railpack fallback were seen in Railway's build logs.
