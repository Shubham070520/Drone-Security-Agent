#!/bin/sh
# Start the server as the unprivileged `app` user.
#
# Railway (and Docker named volumes) mount the data volume owned by root, so when started as
# root we first make the database directory writable by `app`, then drop privileges with
# setpriv. Started as any other user, we just run.
#
# Proxy headers are off: uvicorn would otherwise take the client address from headers a client
# can write. The app reads the platform's own header instead (CLIENT_IP_HEADER, EC-API-09).
set -eu

DATA_DIR="$(dirname "${DATABASE_PATH:-/data/agent.db}")"
set -- python -m uvicorn app.api.main:app \
    --host 0.0.0.0 --port "${PORT:-8000}" \
    --no-proxy-headers --timeout-graceful-shutdown 10

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR"
    chown -R app:app "$DATA_DIR"
    exec setpriv --reuid=app --regid=app --init-groups "$@"
fi

# Hosts that start the container as a fixed non-root user (e.g. Hugging Face Spaces, uid 1000)
# may not let it write the volume path. Fall back to a temporary database: an empty database is
# re-seeded from the bundled recordings at start-up, so the demo still works.
if ! mkdir -p "$DATA_DIR" 2>/dev/null || [ ! -w "$DATA_DIR" ]; then
    export DATABASE_PATH="${TMPDIR:-/tmp}/drone-agent/agent.db"
    mkdir -p "$(dirname "$DATABASE_PATH")"
    echo "entrypoint: $DATA_DIR is not writable; using $DATABASE_PATH (data resets on restart)" >&2
fi
exec "$@"
