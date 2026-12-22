"""Time helpers. All stored timestamps are UTC ISO-8601 strings ending in ``Z``."""

from __future__ import annotations

from datetime import datetime, timezone

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> datetime:
    """Return the current time as an aware UTC datetime."""
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    """Format an aware datetime as a UTC ISO string with second precision."""
    return value.astimezone(timezone.utc).strftime(ISO_FORMAT)


def utc_now_iso() -> str:
    """Return the current UTC time as an ISO string."""
    return to_iso(utc_now())
