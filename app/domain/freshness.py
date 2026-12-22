"""Staleness of served data. Pure: the caller passes the clock."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from app.domain.normalize import parse_timestamp


def is_stale(last_synced_at: Optional[str], now: datetime, stale_after_minutes: int) -> bool:
    """Return True when there is no completed sync or it is older than the threshold."""
    if not last_synced_at:
        return True
    synced = parse_timestamp(last_synced_at).utc
    return now - synced > timedelta(minutes=stale_after_minutes)
