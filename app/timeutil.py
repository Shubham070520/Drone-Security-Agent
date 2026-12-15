"""Event-time helpers. Times are stored as fixed-width UTC text, so text order is time order."""

from datetime import UTC, datetime

_DB_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value


def to_db(value: datetime) -> str:
    """Aware datetime -> 'YYYY-MM-DDTHH:MM:SS.ffffffZ' (UTC)."""
    return require_aware(value).astimezone(UTC).strftime(_DB_FORMAT)


def from_db(value: str) -> datetime:
    return datetime.strptime(value, _DB_FORMAT).replace(tzinfo=UTC)
