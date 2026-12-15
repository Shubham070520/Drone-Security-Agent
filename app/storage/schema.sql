-- Migration 001: initial schema (architecture §4.7, task 1.9).
-- Times are UTC text 'YYYY-MM-DDTHH:MM:SS.ffffffZ' (fixed width, so text order = time order).
-- Every table is scoped by run_id: runs never share memory or alerts (EC-CLK-05/06).

CREATE TABLE runs (
    run_id            INTEGER PRIMARY KEY,
    scenario_id       TEXT    NOT NULL,
    title             TEXT,
    mode              TEXT    NOT NULL DEFAULT 'live',
    speed             REAL,
    status            TEXT    NOT NULL,          -- running | completed | stopped | failed
    started_at        TEXT    NOT NULL,
    finished_at       TEXT,
    first_event_t     TEXT,
    last_event_t      TEXT
);

CREATE TABLE rejected_records (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(run_id),
    record_no   INTEGER NOT NULL,
    reason      TEXT    NOT NULL,
    raw         TEXT
);

CREATE TABLE frames (
    id                INTEGER PRIMARY KEY,
    run_id            INTEGER NOT NULL REFERENCES runs(run_id),
    frame_id          INTEGER NOT NULL,
    drone_id          TEXT    NOT NULL,
    t                 TEXT    NOT NULL,
    description       TEXT    NOT NULL,
    image_ref         TEXT,
    source            TEXT    NOT NULL,
    zone              TEXT    NOT NULL,
    mentioned_zones   TEXT,                       -- JSON list (EC-ZONE-06)
    lat               REAL,
    lon               REAL,
    alt_m             REAL,
    telemetry_missing INTEGER NOT NULL,
    late              INTEGER NOT NULL DEFAULT 0,
    UNIQUE (run_id, frame_id)
);

CREATE TABLE telemetry (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES runs(run_id),
    drone_id        TEXT    NOT NULL,
    t               TEXT    NOT NULL,
    lat             REAL,
    lon             REAL,
    alt_m           REAL,
    heading_deg     REAL,
    battery_pct     REAL,
    gps_fix         TEXT,
    zone_hint       TEXT,
    invalid_fields  TEXT                          -- JSON list (EC-IN-15)
);

CREATE TABLE detections (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES runs(run_id),
    frame_pk      INTEGER NOT NULL REFERENCES frames(id),
    t             TEXT    NOT NULL,
    type          TEXT    NOT NULL,
    category      TEXT    NOT NULL,
    label         TEXT    NOT NULL,
    colour        TEXT,
    make          TEXT,
    model         TEXT,
    plate         TEXT,
    plate_partial INTEGER NOT NULL DEFAULT 0,
    clothing      TEXT,                           -- JSON list
    action        TEXT,
    count         INTEGER NOT NULL,
    confidence    REAL    NOT NULL,
    zone          TEXT    NOT NULL,
    entity_id     TEXT
);

CREATE TABLE entities (
    run_id        INTEGER NOT NULL REFERENCES runs(run_id),
    entity_id     TEXT    NOT NULL,
    type          TEXT    NOT NULL,
    signature     TEXT    NOT NULL,
    label         TEXT    NOT NULL,
    first_seen    TEXT    NOT NULL,
    last_seen     TEXT    NOT NULL,
    visits_today  INTEGER NOT NULL DEFAULT 0,
    allow_listed  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, entity_id)
);

CREATE TABLE events (
    id         INTEGER PRIMARY KEY,
    run_id     INTEGER NOT NULL REFERENCES runs(run_id),
    t          TEXT    NOT NULL,
    kind       TEXT    NOT NULL,                  -- detection | alert | system | ...
    entity_id  TEXT,
    zone       TEXT,
    frame_id   INTEGER,
    text       TEXT    NOT NULL
);

CREATE TABLE alerts (
    alert_id            INTEGER PRIMARY KEY,
    run_id              INTEGER NOT NULL REFERENCES runs(run_id),
    rule_id             TEXT    NOT NULL,
    severity            TEXT    NOT NULL,
    status              TEXT    NOT NULL,
    hard                INTEGER NOT NULL,
    entity_id           TEXT,
    zone                TEXT,
    first_t             TEXT    NOT NULL,
    last_t              TEXT    NOT NULL,
    message             TEXT    NOT NULL,
    rationale           TEXT,
    recommendation      TEXT,
    evidence_frame_ids  TEXT                       -- JSON list
);

CREATE TABLE decisions (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(run_id),
    alert_id    INTEGER REFERENCES alerts(alert_id),
    t           TEXT    NOT NULL,
    trigger     TEXT    NOT NULL,
    workload    TEXT    NOT NULL,
    model       TEXT,
    status      TEXT    NOT NULL,
    tool_trace  TEXT,                              -- JSON
    output      TEXT                               -- JSON
);

CREATE TABLE llm_calls (
    id             INTEGER PRIMARY KEY,
    run_id         INTEGER REFERENCES runs(run_id),
    decision_id    INTEGER REFERENCES decisions(id),
    t              TEXT    NOT NULL,
    workload       TEXT    NOT NULL,
    model          TEXT,
    provider       TEXT,
    generation_id  TEXT,
    input_tokens   INTEGER,
    output_tokens  INTEGER,
    cached_tokens  INTEGER,
    cost_usd       REAL,
    latency_ms     INTEGER,
    finish_reason  TEXT,
    status         TEXT    NOT NULL,
    error          TEXT
);

CREATE TABLE summaries (
    id       INTEGER PRIMARY KEY,
    run_id   INTEGER NOT NULL REFERENCES runs(run_id),
    start_t  TEXT    NOT NULL,
    end_t    TEXT    NOT NULL,
    text     TEXT    NOT NULL
);

-- Full-text index over frame descriptions, kept in sync by triggers.
CREATE VIRTUAL TABLE frames_fts USING fts5(description, content='frames', content_rowid='id');

CREATE TRIGGER frames_ai AFTER INSERT ON frames BEGIN
    INSERT INTO frames_fts(rowid, description) VALUES (new.id, new.description);
END;
CREATE TRIGGER frames_ad AFTER DELETE ON frames BEGIN
    INSERT INTO frames_fts(frames_fts, rowid, description) VALUES ('delete', old.id, old.description);
END;
CREATE TRIGGER frames_au AFTER UPDATE OF description ON frames BEGIN
    INSERT INTO frames_fts(frames_fts, rowid, description) VALUES ('delete', old.id, old.description);
    INSERT INTO frames_fts(rowid, description) VALUES (new.id, new.description);
END;

CREATE INDEX idx_frames_run_t        ON frames(run_id, t);
CREATE INDEX idx_frames_zone_t       ON frames(run_id, zone, t);
CREATE INDEX idx_telemetry_run_t     ON telemetry(run_id, t);
CREATE INDEX idx_detections_frame    ON detections(frame_pk);
CREATE INDEX idx_detections_type_t   ON detections(run_id, type, t);
CREATE INDEX idx_detections_zone_t   ON detections(run_id, zone, t);
CREATE INDEX idx_detections_entity   ON detections(run_id, entity_id);
CREATE INDEX idx_events_run_t        ON events(run_id, t);
CREATE INDEX idx_alerts_run_t        ON alerts(run_id, first_t);
