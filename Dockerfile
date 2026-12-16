# Drone Security Analyst Agent: one image with the API and the built dashboard (architecture §16).
#
#   docker build -t drone-agent .
#   docker run -p 8000:8000 -v drone-data:/data --env-file .env -e DATABASE_PATH=/data/agent.db drone-agent
#
# (-e keeps the database on the volume: a local .env sets DATABASE_PATH=./data/agent.db, and
# --env-file values override the ENV below.)
#
# Stage 1 builds the React dashboard; stage 2 is the Python runtime. The container starts as
# root only to take ownership of the data volume (Railway mounts volumes as root), then
# docker/entrypoint.sh drops to the unprivileged `app` user before starting the server.

# ---- dashboard -------------------------------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---- runtime ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    DATABASE_PATH=/data/agent.db \
    PORT=8000

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
# Dependencies first (cached until pyproject.toml changes). PYTHONPATH=/app makes the source
# tree below win over the installed copy, so paths like web/dist resolve inside /app.
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install .

COPY config ./config
COPY scenarios ./scenarios
COPY --from=web /web/dist ./web/dist
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/entrypoint.sh \
    && mkdir -p /data && chown app:app /data \
    && python -c "import sqlite3; c = sqlite3.connect(':memory:'); c.execute('CREATE VIRTUAL TABLE t USING fts5(x)')"

# No VOLUME instruction: Railway rejects it. The host mounts its own volume at /data
# (docker run: -v drone-data:/data).
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/healthz', timeout=4)" || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
