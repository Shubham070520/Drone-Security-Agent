-- Migration 002: working-memory persistence (task 2.3) and alert lifecycle fields (task 2.6).

ALTER TABLE entities ADD COLUMN category TEXT;
ALTER TABLE entities ADD COLUMN state TEXT;        -- full entity state as JSON, for reload
ALTER TABLE entities ADD COLUMN visit_count INTEGER NOT NULL DEFAULT 1;

CREATE TABLE dwell_timers (
    run_id     INTEGER NOT NULL REFERENCES runs(run_id),
    entity_id  TEXT    NOT NULL,
    zone       TEXT    NOT NULL,
    start_t    TEXT    NOT NULL,
    last_seen  TEXT    NOT NULL,
    PRIMARY KEY (run_id, entity_id, zone)
);

ALTER TABLE alerts ADD COLUMN resolved_t TEXT;
ALTER TABLE alerts ADD COLUMN note TEXT;
ALTER TABLE alerts ADD COLUMN updates INTEGER NOT NULL DEFAULT 0;

CREATE INDEX idx_alerts_rule ON alerts(run_id, rule_id, entity_id, zone);
