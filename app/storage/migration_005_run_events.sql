-- Migration 005: the live stream of each run, as published on its event bus (Phase 5).
-- SSE clients that reconnect with Last-Event-ID, or fall behind, are caught up from here
-- (EC-API-04, EC-API-06), so no event (alerts included) is ever lost to a client.

CREATE TABLE run_events (
    run_id   INTEGER NOT NULL REFERENCES runs(run_id),
    seq      INTEGER NOT NULL,            -- per run, from 1; also the SSE event id
    topic    TEXT    NOT NULL,            -- frame | telemetry | log | alert | decision | ...
    payload  TEXT    NOT NULL,            -- JSON
    PRIMARY KEY (run_id, seq)
);
