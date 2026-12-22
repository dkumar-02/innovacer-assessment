"""Shared builders for tests."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.config import DEFAULT_SOURCE_PRIORITY
from app.domain.merge import merge_record
from app.domain.records import parse_member_record
from app.domain.types import MergeResult

SNAPSHOT = datetime(2026, 12, 10, tzinfo=timezone.utc)
INGEST = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)


def raw_member(key: str = "SYN-M-000001", **overrides: Any) -> Dict[str, Any]:
    """Return a raw member row shaped like the source export."""
    row: Dict[str, Any] = {
        "member_key": key,
        "first_name": "Ana",
        "last_name": "Test",
        "sex": "F",
        "birth_year": 1950,
        "preferred_language": "en",
        "phone": "(585) 555-0100",
        "care_manager": "Gomez L.",
        "risk_level": "High",
        "open_gaps": ["GSD"],
        "last_contact_at": "2026-10-01T10:00:00Z",
        "last_contact_outcome": "voicemail",
        "contact_prefs": {"phone": True, "sms": False, "do_not_contact": False},
        "enrollment_status": "active",
    }
    row.update(overrides)
    return row


def merge_raw(
    stored: Optional[Dict[str, Any]],
    raw: Dict[str, Any],
    *,
    source: str = "member_snapshot",
    snapshot: datetime = SNAPSHOT,
    claims: Optional[List[Dict[str, Any]]] = None,
) -> MergeResult:
    """Parse a raw row and merge it into ``stored``."""
    incoming = parse_member_record(
        raw, source=source, snapshot_time=snapshot, ingest_time=INGEST
    )
    return merge_record(stored, incoming, claims or [], DEFAULT_SOURCE_PRIORITY)
