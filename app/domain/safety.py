"""Safety rules: sticky opt-out and deceased flags, and the fail-closed contactable test."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.domain.types import IncomingRecord

Member = Dict[str, Any]


def effective_status(member: Member) -> Optional[str]:
    """Return ``deceased`` when the sticky flag is set, else the merged status."""
    if member.get("deceased"):
        return "deceased"
    return member.get("enrollment_status")


def channels(member: Member) -> List[str]:
    """Return the contact channels the member allows."""
    allowed = []
    if member.get("contact_phone_ok") is True:
        allowed.append("phone")
    if member.get("contact_sms_ok") is True:
        allowed.append("sms")
    return allowed


def block_reasons(member: Member) -> List[str]:
    """Return fixed codes explaining why a member must not be contacted.

    An empty list means contact is permitted. Any missing or unknown input adds a reason,
    so the check fails closed.
    """
    reasons: List[str] = []
    deceased = member.get("deceased")
    if deceased is True:
        reasons.append("deceased")
    elif deceased is not False:
        reasons.append("unknown_deceased_status")
    dnc = member.get("do_not_contact")
    if dnc is True:
        reasons.append("do_not_contact")
    elif dnc is not False:
        reasons.append("unknown_opt_out_status")
    status = effective_status(member)
    if status == "pending":
        reasons.append("pending_enrollment")
    elif status not in ("active", "deceased"):
        reasons.append("unknown_enrollment_status")
    if not channels(member):
        reasons.append("no_allowed_channel")
    return reasons


def is_contactable(member: Member) -> bool:
    """Return True only when every safety input is known and permits contact.

    Fails closed: a missing or unknown value gives False. Pending members, deceased
    members, opted-out members and members with no allowed channel are not contactable.
    """
    return not block_reasons(member)


def _set_flag(
    member: Member, name: str, incoming: IncomingRecord, event_iso: str, ingest_iso: str
) -> None:
    """Set a safety flag to its safe value and record provenance."""
    member[name] = True
    member["provenance"][name] = {
        "source": incoming.source,
        "event_time": event_iso,
        "ingest_time": ingest_iso,
        "tz_assumed": False,
        "precision": "date",
        "content_hash": "safe-value",
    }


def apply_safety(
    member: Member, incoming: IncomingRecord, event_iso: str, ingest_iso: str
) -> Tuple[List[str], int]:
    """Apply incoming safety values to ``member`` in place.

    ``True`` for ``do_not_contact`` or a deceased status always sticks. An incoming
    ``False``, unknown or non-deceased value never clears a stored safe value. A known
    ``False`` may fill an unknown ``do_not_contact``.

    Returns:
        The changed flag names and the number of ignored attempts to clear a flag.
    """
    changed: List[str] = []
    conflicts = 0
    stored_dnc = member.get("do_not_contact")
    if incoming.do_not_contact is True:
        if stored_dnc is not True:
            _set_flag(member, "do_not_contact", incoming, event_iso, ingest_iso)
            changed.append("do_not_contact")
    elif incoming.do_not_contact is False:
        if stored_dnc is True:
            conflicts += 1
        elif stored_dnc is None:
            member["do_not_contact"] = False
            member["provenance"]["do_not_contact"] = {
                "source": incoming.source,
                "event_time": event_iso,
                "ingest_time": ingest_iso,
                "tz_assumed": False,
                "precision": "date",
                "content_hash": "known-false",
            }
            changed.append("do_not_contact")
    if incoming.deceased_seen:
        if not member.get("deceased"):
            _set_flag(member, "deceased", incoming, event_iso, ingest_iso)
            changed.append("deceased")
    elif member.get("deceased") and incoming.status not in (None, "deceased"):
        conflicts += 1
    return changed, conflicts


def reverse_safety_flag(
    store: Any, tenant_id: str, member_key: str, flag: str, approved_by: str, reason_code: str
) -> bool:
    """Clear a sticky flag through the audited path. Never called by ingest.

    Args:
        store: A ``MemberStore``.
        tenant_id: Tenant of the member.
        member_key: The member.
        flag: ``do_not_contact`` or ``deceased``.
        approved_by: Who approved the reversal (required).
        reason_code: Fixed reason code (required, no free text).

    Returns:
        True if a row was changed.
    """
    return store.reverse_safety_flag(tenant_id, member_key, flag, approved_by, reason_code)
