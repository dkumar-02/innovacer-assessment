"""Response shapes. Each caller gets only the fields it needs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.domain.freshness import is_stale
from app.domain.safety import block_reasons, channels, effective_status, is_contactable
from app.store.base import MemberStore

SOURCE_FOR_FRESHNESS = "member_snapshot"
_PROVENANCE_KEYS = ("source", "event_time", "tz_assumed")


def freshness(
    store: MemberStore, tenant_id: str, now: datetime, stale_after_minutes: int
) -> Tuple[Optional[str], bool]:
    """Return ``(last_synced_at, stale)`` for a tenant."""
    last = store.last_complete_pull_at(tenant_id, SOURCE_FOR_FRESHNESS)
    return last, is_stale(last, now, stale_after_minutes)


def member_detail(
    member: Dict[str, Any],
    claims: List[Dict[str, Any]],
    outcomes: List[Dict[str, Any]],
    last_synced_at: Optional[str],
    stale: bool,
) -> Dict[str, Any]:
    """Return the full lookup view. The phone is hidden unless contact is permitted."""
    contactable = is_contactable(member)
    return {
        "member_key": member["member_key"],
        "first_name": member["first_name"],
        "last_name": member["last_name"],
        "sex": member["sex"],
        "birth_year": member["birth_year"],
        "preferred_language": member["preferred_language"],
        "phone": member["phone"] if contactable else None,
        "care_manager": member["care_manager"],
        "risk_level": member["risk_level"],
        "open_gaps": member["open_gaps"],
        "last_contact_at": member["last_contact_at"],
        "last_contact_outcome": member["last_contact_outcome"],
        "enrollment_status": effective_status(member),
        "channels": channels(member),
        "contactable": contactable,
        "contact_blocked_reasons": block_reasons(member),
        "last_synced_at": last_synced_at,
        "stale": stale,
        "claims": [
            {"code": c["code"], "service_date": c["service_date"], "note": c["note"]}
            for c in claims
        ],
        "recent_outcomes": [
            {"contacted_at": o["contacted_at"], "outcome": o["outcome"]} for o in outcomes[:10]
        ],
        "provenance": {
            name: {k: entry.get(k) for k in _PROVENANCE_KEYS}
            for name, entry in sorted(member["provenance"].items())
        },
    }


def member_row(member: Dict[str, Any]) -> Dict[str, Any]:
    """Return the lean row used by search. No name, phone or birth year."""
    return {
        "member_key": member["member_key"],
        "risk_level": member["risk_level"],
        "open_gaps": member["open_gaps"],
        "care_manager": member["care_manager"],
        "enrollment_status": effective_status(member),
        "last_contact_at": member["last_contact_at"],
        "contactable": is_contactable(member),
    }
