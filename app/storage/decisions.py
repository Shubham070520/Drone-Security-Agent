"""`decisions` rows: one per agent investigation, Q&A question or skipped trigger (§4.7).

A row is inserted when an investigation starts (so its `llm_calls` rows can point at it) and
finished when it ends. The agent-trace panel reads these rows.
"""

import json
import sqlite3
from datetime import datetime
from typing import Any

from app.timeutil import to_db


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


def start_decision(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    t: datetime,
    trigger: str,
    workload: str,
    trigger_key: str | None = None,
    alert_id: int | None = None,
    rule_id: str | None = None,
    entity_id: str | None = None,
    zone: str | None = None,
    model: str | None = None,
    parent_id: int | None = None,
    escalation_reason: str | None = None,
    prompt_version: str | None = None,
    source: str = "live",
    question: str | None = None,
    status: str = "running",
) -> int:
    cur = conn.execute(
        "INSERT INTO decisions (run_id, alert_id, t, trigger, workload, model, status, "
        "trigger_key, rule_id, entity_id, zone, parent_id, escalation_reason, prompt_version, "
        "source, question) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            alert_id,
            to_db(t),
            trigger,
            workload,
            model,
            status,
            trigger_key,
            rule_id,
            entity_id,
            zone,
            parent_id,
            escalation_reason,
            prompt_version,
            source,
            question,
        ),
    )
    return int(cur.lastrowid)  # type: ignore[arg-type]


def finish_decision(
    conn: sqlite3.Connection,
    decision_id: int,
    *,
    status: str,
    model: str | None = None,
    tool_trace: list[dict] | None = None,
    output: Any = None,
    usage: list[dict] | None = None,
    error: str | None = None,
) -> None:
    conn.execute(
        "UPDATE decisions SET status = ?, model = COALESCE(?, model), tool_trace = ?, output = ?, "
        "usage = ?, error = ? WHERE id = ?",
        (
            status,
            model,
            _json(tool_trace),
            _json(output),
            _json(usage),
            error[:500] if error else None,
            decision_id,
        ),
    )


def set_outcome(
    conn: sqlite3.Connection,
    decision_id: int,
    outcome: str,
    note: str | None = None,
    alert_id: int | None = None,
) -> None:
    conn.execute(
        "UPDATE decisions SET outcome = ?, note = ?, alert_id = COALESCE(?, alert_id) WHERE id = ?",
        (outcome, note, alert_id, decision_id),
    )


def load_decisions(conn: sqlite3.Connection, run_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM decisions WHERE run_id = ? ORDER BY id", (run_id,))
    out = []
    for r in rows.fetchall():
        d = dict(r)
        for key in ("tool_trace", "output", "usage"):
            d[key] = json.loads(d[key]) if d[key] else None
        out.append(d)
    return out
