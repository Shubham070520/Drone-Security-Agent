"""Limits for the public demo (architecture §11, task 5.4).

- Client identity: a header the platform proxy sets (Railway: `X-Real-IP`) if configured; else,
  behind a known number of proxies, the matching entry of `X-Forwarded-For`, counted from the
  right (entries a client adds itself sit further left and are ignored); else the socket
  address. So no client-written header can be used to dodge limits (EC-API-09).
- Per-client daily counters (UTC day) for live runs and questions. In memory: a restart resets
  them, which is acceptable for a demo; the hard ceiling is the daily LLM budget below.
- Daily LLM budget: the sum of today's `llm_calls.cost_usd`.
"""

import sqlite3
from collections import defaultdict
from datetime import UTC, datetime

from fastapi import Request

from app.timeutil import to_db


def client_id(request: Request, trusted_hops: int, ip_header: str | None = None) -> str:
    if ip_header:  # set by the platform proxy (Railway: X-Real-IP), which overwrites it
        value = request.headers.get(ip_header, "").strip()
        if value:
            return value
    if trusted_hops > 0:
        forwarded = request.headers.get("x-forwarded-for", "")
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if len(hops) >= trusted_hops:
            return hops[-trusted_hops]
    return request.client.host if request.client else "unknown"


class DailyLimiter:
    def __init__(self, now=lambda: datetime.now(UTC)) -> None:
        self._now = now
        self._counts: dict[tuple[str, str, str], int] = defaultdict(int)

    def _key(self, kind: str, client: str) -> tuple[str, str, str]:
        return (self._now().date().isoformat(), kind, client)

    def allow(self, kind: str, client: str, limit: int) -> bool:
        """Count one use and return True, or return False if the limit is reached."""
        key = self._key(kind, client)
        if self._counts[key] >= limit:
            return False
        self._counts[key] += 1
        return True

    def used(self, kind: str, client: str) -> int:
        return self._counts[self._key(kind, client)]


def spent_today(conn: sqlite3.Connection, now: datetime | None = None) -> float:
    now = now or datetime.now(UTC)
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) AS usd FROM llm_calls WHERE t >= ?", (to_db(start),)
    ).fetchone()
    return float(row["usd"])
