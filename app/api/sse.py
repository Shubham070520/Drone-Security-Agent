"""Server-sent events for one run (architecture §4.9, task 5.1).

Order of a stream:
1. everything stored in `run_events` after `Last-Event-ID` (0 on first connect), EC-API-04;
2. live messages from the run's bus. A subscriber whose queue overflowed misses some; the gap
   is filled from `run_events`, so no event, alerts included, is ever lost (EC-API-06);
3. a heartbeat comment every `heartbeat_s` while nothing happens (proxy timeouts, EC-API-05);
4. a final `end` event with the run's status, then the stream closes.
A client that disconnects only ends its own stream; the run goes on (EC-API-03). Every client
of a run gets the same ordered sequence, because ids come from the run's bus (EC-API-07).
"""

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator

from app.api.runs import ActiveRun, dumps


def event(seq: int | None, topic: str, data: str) -> str:
    head = f"id: {seq}\n" if seq is not None else ""
    return f"{head}event: {topic}\ndata: {data}\n\n"


def _stored(conn: sqlite3.Connection, run_id: int, after: int, before: int | None = None):
    sql = "SELECT seq, topic, payload FROM run_events WHERE run_id = ? AND seq > ?"
    params: list = [run_id, after]
    if before is not None:
        sql += " AND seq < ?"
        params.append(before)
    return conn.execute(sql + " ORDER BY seq", params).fetchall()


def _status(conn: sqlite3.Connection, run_id: int) -> str:
    row = conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    return row["status"] if row else "unknown"


async def stream_run(
    conn: sqlite3.Connection,
    run_id: int,
    run: ActiveRun | None,
    last_event_id: int,
    heartbeat_s: float,
) -> AsyncIterator[str]:
    # Subscribe before reading the stored events, so nothing published in between is missed.
    sub = run.bus.subscribe() if run is not None and not run.done.is_set() else None
    last = last_event_id
    try:
        for row in _stored(conn, run_id, last):
            yield event(row["seq"], row["topic"], row["payload"])
            last = row["seq"]
        while sub is not None and run is not None:
            get = asyncio.ensure_future(sub.get())
            finished = asyncio.ensure_future(run.done.wait())
            done, _ = await asyncio.wait(
                {get, finished}, timeout=heartbeat_s, return_when=asyncio.FIRST_COMPLETED
            )
            if get in done:
                finished.cancel()
                message = get.result()
                if message.seq <= last:
                    continue
                for row in _stored(conn, run_id, last, message.seq):  # fell behind: fill the gap
                    yield event(row["seq"], row["topic"], row["payload"])
                yield event(message.seq, message.topic, dumps(message.payload))
                last = message.seq
                continue
            get.cancel()
            finished.cancel()
            if run.done.is_set():
                for row in _stored(conn, run_id, last):
                    yield event(row["seq"], row["topic"], row["payload"])
                    last = row["seq"]
                break
            yield ": heartbeat\n\n"
        yield event(None, "end", json.dumps({"run_id": run_id, "status": _status(conn, run_id)}))
    finally:
        if sub is not None:
            sub.close()
