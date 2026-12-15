-- Migration 004: agent runs and summaries (Phase 4).
-- decisions: one row per investigation (an escalation is a new row pointing at its parent),
-- per Q&A question, and per skipped trigger. llm_calls.decision_id points here.

ALTER TABLE decisions ADD COLUMN parent_id INTEGER REFERENCES decisions(id);
ALTER TABLE decisions ADD COLUMN trigger_key TEXT;        -- stable key, used by pre-computed runs
ALTER TABLE decisions ADD COLUMN rule_id TEXT;
ALTER TABLE decisions ADD COLUMN entity_id TEXT;
ALTER TABLE decisions ADD COLUMN zone TEXT;
ALTER TABLE decisions ADD COLUMN escalation_reason TEXT;
ALTER TABLE decisions ADD COLUMN prompt_version TEXT;
ALTER TABLE decisions ADD COLUMN outcome TEXT;            -- applied | blocked_by_guardrail | ...
ALTER TABLE decisions ADD COLUMN note TEXT;
ALTER TABLE decisions ADD COLUMN error TEXT;
ALTER TABLE decisions ADD COLUMN usage TEXT;              -- JSON list: model, tokens, cost, latency
ALTER TABLE decisions ADD COLUMN source TEXT NOT NULL DEFAULT 'live';  -- live | precomputed
ALTER TABLE decisions ADD COLUMN question TEXT;           -- Q&A only

-- summaries: rolling windows (kind 'window') and the one-sentence video summary (kind 'video').
ALTER TABLE summaries ADD COLUMN kind TEXT NOT NULL DEFAULT 'window';
ALTER TABLE summaries ADD COLUMN status TEXT NOT NULL DEFAULT 'ok';  -- ok | empty | summary_missing
ALTER TABLE summaries ADD COLUMN flagged TEXT;            -- faithfulness warning (EC-SUM-03)
ALTER TABLE summaries ADD COLUMN model TEXT;
ALTER TABLE summaries ADD COLUMN partial INTEGER NOT NULL DEFAULT 0;  -- EC-SUM-04
ALTER TABLE summaries ADD COLUMN source TEXT NOT NULL DEFAULT 'live';

CREATE INDEX idx_decisions_run_t ON decisions(run_id, t);
CREATE INDEX idx_decisions_alert ON decisions(alert_id);
CREATE INDEX idx_summaries_run   ON summaries(run_id, kind, start_t);
