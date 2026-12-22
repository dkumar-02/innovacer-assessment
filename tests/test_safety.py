"""Safety tests: sticky flags and fail-closed contactable."""

from __future__ import annotations

from datetime import datetime, timezone

from app.domain.records import extract_safe_values
from app.domain.safety import effective_status, is_contactable
from tests.helpers import INGEST, SNAPSHOT, merge_raw, raw_member

LATER = datetime(2026, 12, 20, tzinfo=timezone.utc)
EARLIER = datetime(2026, 11, 1, tzinfo=timezone.utc)


def prefs(dnc: object) -> dict:
    """Build a contact_prefs object."""
    return {"phone": True, "sms": False, "do_not_contact": dnc}


def test_active_member_with_known_false_flags_is_contactable() -> None:
    """The happy path."""
    assert is_contactable(merge_raw(None, raw_member()).member) is True


def test_newer_record_cannot_clear_do_not_contact() -> None:
    """Once true it stays true, and the attempt is counted."""
    first = merge_raw(None, raw_member(contact_prefs=prefs(True)), snapshot=EARLIER).member
    result = merge_raw(first, raw_member(contact_prefs=prefs(False)), snapshot=LATER)
    assert result.member["do_not_contact"] is True
    assert result.safety_conflicts == 1
    assert is_contactable(result.member) is False


def test_older_opt_out_still_wins_over_newer_false() -> None:
    """Safe value wins regardless of timestamps, in either order."""
    newer_false = merge_raw(None, raw_member(contact_prefs=prefs(False)), snapshot=LATER).member
    result = merge_raw(newer_false, raw_member(contact_prefs=prefs(True)), snapshot=EARLIER)
    assert result.member["do_not_contact"] is True


def test_newer_active_cannot_clear_deceased() -> None:
    """A deceased flag survives a newer ``active`` status."""
    first = merge_raw(None, raw_member(enrollment_status="deceased"), snapshot=EARLIER).member
    result = merge_raw(first, raw_member(enrollment_status="active"), snapshot=LATER)
    assert result.member["deceased"] is True
    assert result.safety_conflicts == 1
    assert effective_status(result.member) == "deceased"
    assert is_contactable(result.member) is False


def test_deceased_with_do_not_contact_false_is_not_contactable() -> None:
    """The three real cases in the export: deceased but opt-out false."""
    member = merge_raw(None, raw_member(enrollment_status="deceased",
                                        contact_prefs=prefs(False))).member
    assert is_contactable(member) is False


def test_pending_is_not_contactable() -> None:
    """Only ``active`` members are contactable."""
    assert is_contactable(merge_raw(None, raw_member(enrollment_status="pending")).member) is False


def test_unknown_safety_status_is_not_contactable() -> None:
    """Missing or unparseable values fail closed."""
    for bad in (None, "yes", 1, "false"):
        member = merge_raw(None, raw_member(contact_prefs=prefs(bad))).member
        assert member["do_not_contact"] is None
        assert is_contactable(member) is False
    no_prefs = merge_raw(None, raw_member(contact_prefs=None)).member
    assert is_contactable(no_prefs) is False
    no_status = merge_raw(None, raw_member(enrollment_status=None)).member
    assert is_contactable(no_status) is False


def test_known_false_can_fill_unknown_but_unknown_cannot_clear() -> None:
    """Unknown never clears a safe value, and False may resolve an unknown."""
    unknown = merge_raw(None, raw_member(contact_prefs=prefs(None)), snapshot=EARLIER).member
    resolved = merge_raw(unknown, raw_member(contact_prefs=prefs(False)), snapshot=LATER).member
    assert resolved["do_not_contact"] is False
    safe = merge_raw(None, raw_member(contact_prefs=prefs(True))).member
    still = merge_raw(safe, raw_member(contact_prefs=prefs(None)), snapshot=LATER).member
    assert still["do_not_contact"] is True


def test_no_allowed_channel_is_not_contactable() -> None:
    """Both channels off means no contact."""
    row = raw_member(contact_prefs={"phone": False, "sms": False, "do_not_contact": False})
    assert is_contactable(merge_raw(None, row).member) is False


def test_safe_values_survive_quarantine() -> None:
    """A rejected record still yields its opt-out or deceased marker, and nothing else."""
    bad = raw_member(last_contact_at="garbage", contact_prefs=prefs(True))
    safe = extract_safe_values(bad, source="member_snapshot", snapshot_time=SNAPSHOT,
                               ingest_time=INGEST)
    assert safe is not None and safe.do_not_contact is True and safe.fields == {}
    assert extract_safe_values(raw_member(last_contact_at="garbage"), source="s",
                               snapshot_time=SNAPSHOT, ingest_time=INGEST) is None


def test_ingest_package_cannot_reach_the_reversal() -> None:
    """The audited reversal is not referenced anywhere in the ingest or merge code."""
    from pathlib import Path

    for folder in ("app/ingest", "app/domain/merge.py", "app/domain/records.py"):
        path = Path(folder)
        files = [path] if path.is_file() else list(path.glob("*.py"))
        for file in files:
            assert "reverse_safety_flag" not in file.read_text(encoding="utf-8")
