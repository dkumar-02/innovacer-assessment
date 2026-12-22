"""Worklist priority. Pure and deterministic: it never reads the clock."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.domain.safety import channels, is_contactable

Member = Dict[str, Any]

RISK_RANK = {"very high": 4, "high": 3, "moderate": 2, "low": 1}


def risk_rank(value: Optional[str]) -> int:
    """Return the numeric rank of a risk level. Unknown ranks 0."""
    return RISK_RANK.get((value or "").strip().lower(), 0)


def priority_key(member: Member) -> Tuple[int, int, str, str]:
    """Return a sort key (lowest first = highest priority).

    Order: higher risk, more open gaps, longer since last contact (never contacted first),
    then ``member_key`` so ties are stable.
    """
    return (
        -risk_rank(member.get("risk_level")),
        -len(member.get("open_gaps") or []),
        member.get("last_contact_at") or "",
        member["member_key"],
    )


def worklist_row(member: Member, rank: int) -> Dict[str, Any]:
    """Return the minimum fields an outreach caller needs. No name is included."""
    return {
        "rank": rank,
        "member_key": member["member_key"],
        "risk_level": member.get("risk_level"),
        "open_gaps": list(member.get("open_gaps") or []),
        "care_manager": member.get("care_manager"),
        "preferred_language": member.get("preferred_language"),
        "last_contact_at": member.get("last_contact_at"),
        "last_contact_outcome": member.get("last_contact_outcome"),
        "channels": channels(member),
        "phone": member.get("phone"),
        "verify_phone": member.get("last_contact_outcome") == "wrong_number",
        "contactable": True,
    }


def build_worklist(
    members: Iterable[Member], *, gap: Optional[str] = None, limit: int = 25
) -> List[Dict[str, Any]]:
    """Return the prioritised worklist.

    Members that are not contactable, or have no open gap (or not the requested ``gap``),
    are dropped here regardless of what the caller passed in.
    """
    eligible = [
        m
        for m in members
        if is_contactable(m)
        and (m.get("open_gaps") or [])
        and (gap is None or gap in m["open_gaps"])
    ]
    eligible.sort(key=priority_key)
    return [worklist_row(m, i + 1) for i, m in enumerate(eligible[: max(limit, 0)])]
