"""Per-field merge by event time with provenance.

A field's candidate beats the stored value only when its sort key
``(event_time, source_priority, content_hash)`` is strictly greater. Blank values never
win. Arrival order never matters, so replays and late records are safe.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app.clock import to_iso
from app.domain.gaps import open_gaps
from app.domain.normalize import content_hash, fold_for_search, is_blank
from app.domain.safety import apply_safety
from app.domain.types import (
    LAST_CONTACT,
    SIMPLE_FIELDS,
    Candidate,
    IncomingRecord,
    MergeResult,
)

Member = Dict[str, Any]
SortKey = Tuple[str, int, str]


def new_member(member_key: str) -> Member:
    """Return an empty golden record. Unknown safety values fail closed."""
    member: Member = {name: None for name in SIMPLE_FIELDS}
    member.update(
        {
            "member_key": member_key,
            "snapshot_gaps": [],
            "open_gaps": [],
            "care_manager_search": None,
            "last_contact_at": None,
            "last_contact_outcome": None,
            "do_not_contact": None,
            "deceased": False,
            "provenance": {},
        }
    )
    return member


def _stored_key(entry: Optional[Mapping[str, Any]], priority: Mapping[str, int]) -> SortKey:
    """Return the sort key of the stored value from its provenance entry."""
    if not entry:
        return ("", -1, "")
    return (
        str(entry.get("event_time", "")),
        priority.get(str(entry.get("source", "")), 0),
        str(entry.get("content_hash", "")),
    )


def _candidate_key(
    cand: Candidate, digest: str, priority: Mapping[str, int]
) -> SortKey:
    """Return the sort key of an incoming candidate."""
    return (to_iso(cand.event_time), priority.get(cand.source, 0), digest)


def _provenance(cand: Candidate, digest: str, ingest_iso: str) -> Dict[str, Any]:
    """Build a provenance entry. Holds no values beyond what the field itself holds."""
    return {
        "source": cand.source,
        "event_time": to_iso(cand.event_time),
        "ingest_time": ingest_iso,
        "tz_assumed": cand.tz_assumed,
        "precision": cand.precision,
        "content_hash": digest,
    }


def _stored_value(member: Member, name: str) -> Any:
    """Return the stored value for a logical field."""
    if name == LAST_CONTACT:
        stamp = member.get("last_contact_at")
        return None if stamp is None else (stamp, member.get("last_contact_outcome"))
    return member.get(name)


def _is_blank_candidate(name: str, value: Any) -> bool:
    """Return True when a candidate value must never overwrite anything."""
    if name == LAST_CONTACT:
        return value is None or is_blank(value[0])
    return is_blank(value)


def _write_value(member: Member, name: str, value: Any) -> None:
    """Store a winning value in its column(s)."""
    if name == LAST_CONTACT:
        member["last_contact_at"], member["last_contact_outcome"] = value
    else:
        member[name] = list(value) if name == "snapshot_gaps" else value


def _merge_field(
    member: Member,
    name: str,
    cand: Candidate,
    ingest_iso: str,
    priority: Mapping[str, int],
) -> bool:
    """Apply one candidate. Returns True when it won."""
    if _is_blank_candidate(name, cand.value):
        return False
    digest = content_hash(name, list(cand.value) if name == LAST_CONTACT else cand.value)
    incoming_key = _candidate_key(cand, digest, priority)
    stored_blank = _is_blank_candidate(name, _stored_value(member, name))
    if not stored_blank:
        entry = member["provenance"].get(name)
        if incoming_key <= _stored_key(entry, priority):
            return False
    _write_value(member, name, cand.value)
    member["provenance"][name] = _provenance(cand, digest, ingest_iso)
    return True


def refresh_derived(member: Member, claims: Iterable[Dict[str, Any]]) -> List[str]:
    """Recompute derived fields in place. Returns the names that changed."""
    changed: List[str] = []
    search = fold_for_search(member.get("care_manager"))
    if search != member.get("care_manager_search"):
        member["care_manager_search"] = search
        changed.append("care_manager_search")
    entry = member["provenance"].get("snapshot_gaps")
    snapshot_time = entry.get("event_time") if entry else None
    gaps = open_gaps(member.get("snapshot_gaps") or [], snapshot_time, claims)
    if gaps != (member.get("open_gaps") or []):
        member["open_gaps"] = gaps
        changed.append("open_gaps")
    return changed


def merge_record(
    stored: Optional[Member],
    incoming: IncomingRecord,
    claims: Iterable[Dict[str, Any]],
    priority: Mapping[str, int],
) -> MergeResult:
    """Merge an incoming record into the stored golden record.

    Args:
        stored: The current golden record, or None for a new member.
        incoming: The normalized incoming record.
        claims: The member's claim rows (for open-gap derivation).
        priority: Source priority table. Higher wins ties on event time.

    Returns:
        The new golden record, what changed, and ignored safety-clear attempts. A replay
        returns ``is_noop`` True.
    """
    created = stored is None
    member = new_member(incoming.member_key) if stored is None else copy.deepcopy(stored)
    ingest_iso = to_iso(incoming.ingest_time)
    changed: List[str] = []
    for name, cand in incoming.fields.items():
        if _merge_field(member, name, cand, ingest_iso, priority):
            changed.append(name)
    flags, conflicts = apply_safety(
        member, incoming, to_iso(incoming.event_time), ingest_iso
    )
    changed.extend(flags)
    changed.extend(refresh_derived(member, claims))
    if created and not changed:
        changed.append("created")
    return MergeResult(member, created, changed, conflicts)
