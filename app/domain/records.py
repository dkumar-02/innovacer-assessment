"""Turn raw source rows into normalized records, or reject them with a fixed code."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Optional

from app.clock import to_iso
from app.domain.normalize import (
    clean_str,
    content_hash,
    parse_date,
    parse_timestamp,
)
from app.domain.types import (
    LAST_CONTACT,
    Candidate,
    IncomingRecord,
    RecordError,
    TimestampError,
)

_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_STRING_FIELDS = (
    "first_name",
    "last_name",
    "sex",
    "preferred_language",
    "phone",
    "care_manager",
    "risk_level",
)


def validate_member_key(raw: Any) -> str:
    """Return a clean member key or raise ``RecordError``."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise RecordError("MISSING_KEY")
    if not isinstance(raw, str):
        raise RecordError("BAD_KEY")
    key = raw.strip()
    if not _KEY_RE.match(key):
        raise RecordError("BAD_KEY")
    return key


def _optional_bool(value: Any) -> Optional[bool]:
    """Return the value if it is a real boolean, else None (unknown)."""
    return value if isinstance(value, bool) else None


def _parse_gaps(value: Any) -> Optional[list]:
    """Return a sorted unique list of gap codes, or None when the field is absent."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise RecordError("BAD_STRUCTURE")
    codes = set()
    for item in value:
        if not isinstance(item, str):
            raise RecordError("BAD_STRUCTURE")
        cleaned = clean_str(item)
        if cleaned:
            codes.add(cleaned.upper())
    return sorted(codes)


def _parse_last_contact(raw: Dict[str, Any], source: str) -> Optional[Candidate]:
    """Build the (timestamp, outcome) candidate, or None when no contact is recorded."""
    stamp = raw.get("last_contact_at")
    if stamp is None or (isinstance(stamp, str) and not stamp.strip()):
        return None
    try:
        parsed = parse_timestamp(stamp)
    except TimestampError:
        raise RecordError("BAD_TIMESTAMP") from None
    outcome = clean_str(raw.get("last_contact_outcome"))
    if outcome is not None and not isinstance(outcome, str):
        raise RecordError("BAD_STRUCTURE")
    return Candidate(
        value=(to_iso(parsed.utc), outcome),
        event_time=parsed.utc,
        source=source,
        tz_assumed=parsed.tz_assumed,
    )


def parse_member_record(
    raw: Any, *, source: str, snapshot_time: datetime, ingest_time: datetime
) -> IncomingRecord:
    """Normalize one member row.

    Args:
        raw: The row as read from the source.
        source: Source name used for tie-breaks and provenance.
        snapshot_time: Event time (UTC) for fields without their own timestamp.
        ingest_time: When this row was read.

    Raises:
        RecordError: With ``MISSING_KEY``, ``BAD_KEY``, ``BAD_STRUCTURE`` or ``BAD_TIMESTAMP``.
    """
    if not isinstance(raw, dict):
        raise RecordError("BAD_STRUCTURE")
    key = validate_member_key(raw.get("member_key"))
    record = IncomingRecord(
        member_key=key, source=source, ingest_time=ingest_time, event_time=snapshot_time
    )

    def snap(value: Any) -> Candidate:
        return Candidate(value, snapshot_time, source, False, "date")

    for name in _STRING_FIELDS:
        value = raw.get(name)
        if value is not None and not isinstance(value, str):
            raise RecordError("BAD_STRUCTURE")
        record.fields[name] = snap(clean_str(value))
    birth_year = raw.get("birth_year")
    if birth_year is not None and (isinstance(birth_year, bool) or not isinstance(birth_year, int)):
        raise RecordError("BAD_STRUCTURE")
    record.fields["birth_year"] = snap(birth_year)

    status = clean_str(raw.get("enrollment_status"))
    if status is not None and not isinstance(status, str):
        raise RecordError("BAD_STRUCTURE")
    status = status.lower() if status else None
    record.status = status
    record.fields["enrollment_status"] = snap(status)
    record.deceased_seen = status == "deceased"

    prefs = raw.get("contact_prefs")
    prefs = prefs if isinstance(prefs, dict) else {}
    record.fields["contact_phone_ok"] = snap(_optional_bool(prefs.get("phone")))
    record.fields["contact_sms_ok"] = snap(_optional_bool(prefs.get("sms")))
    record.do_not_contact = _optional_bool(prefs.get("do_not_contact"))

    gaps = _parse_gaps(raw.get("open_gaps"))
    if gaps is not None:
        record.fields["snapshot_gaps"] = snap(gaps)

    contact = _parse_last_contact(raw, source)
    if contact is not None:
        record.fields[LAST_CONTACT] = contact
    return record


def extract_safe_values(raw: Any, *, source: str, snapshot_time: datetime,
                        ingest_time: datetime) -> Optional[IncomingRecord]:
    """Pull only the safe values (do-not-contact true, deceased) from a bad record.

    Returns an ``IncomingRecord`` carrying no other field, or None when the row has a
    usable key and no safe value to apply. Used so a quarantined record cannot lose an
    opt-out or a death.
    """
    if not isinstance(raw, dict):
        return None
    try:
        key = validate_member_key(raw.get("member_key"))
    except RecordError:
        return None
    prefs = raw.get("contact_prefs")
    dnc = isinstance(prefs, dict) and prefs.get("do_not_contact") is True
    status = raw.get("enrollment_status")
    deceased = isinstance(status, str) and status.strip().lower() == "deceased"
    if not (dnc or deceased):
        return None
    record = IncomingRecord(
        member_key=key, source=source, ingest_time=ingest_time, event_time=snapshot_time
    )
    record.do_not_contact = True if dnc else None
    record.deceased_seen = deceased
    return record


def parse_claim(raw: Any) -> Dict[str, Any]:
    """Normalize one claim row into the store's shape.

    Raises:
        RecordError: With ``MISSING_KEY``, ``BAD_KEY``, ``BAD_STRUCTURE`` or ``BAD_TIMESTAMP``.
    """
    if not isinstance(raw, dict):
        raise RecordError("BAD_STRUCTURE")
    key = validate_member_key(raw.get("member_key"))
    code = clean_str(raw.get("code"))
    if not isinstance(code, str):
        raise RecordError("BAD_STRUCTURE")
    try:
        service = parse_date(raw.get("service_date"))
        received = parse_date(raw.get("received_date"))
    except TimestampError:
        raise RecordError("BAD_TIMESTAMP") from None
    note = clean_str(raw.get("note"))
    note = note.lower() if isinstance(note, str) else "informational"
    code = code.upper()
    service_date = service.strftime("%Y-%m-%d")
    received_date = received.strftime("%Y-%m-%d")
    return {
        "member_key": key,
        "code": code,
        "service_date": service_date,
        "received_date": received_date,
        "note": note,
        "content_hash": content_hash("claim", [code, service_date, received_date, note]),
    }
