"""Merge tests: event-time winner, blanks, timezones, ties, replays."""

from __future__ import annotations

import itertools
from datetime import datetime, timezone

import pytest

from app.domain.normalize import clean_str, fold_for_search, parse_timestamp
from app.domain.records import parse_member_record
from app.domain.types import RecordError, TimestampError
from tests.helpers import SNAPSHOT, merge_raw, raw_member

LATER = datetime(2026, 12, 20, tzinfo=timezone.utc)
EARLIER = datetime(2026, 11, 1, tzinfo=timezone.utc)


def test_late_older_record_does_not_overwrite_newer_value() -> None:
    """A record with an older event time loses to the stored newer value."""
    first = merge_raw(None, raw_member(risk_level="High"), snapshot=LATER).member
    result = merge_raw(first, raw_member(risk_level="Low"), snapshot=EARLIER)
    assert result.member["risk_level"] == "High"
    assert "risk_level" not in result.changed


def test_newer_record_overwrites() -> None:
    """A newer event time wins."""
    first = merge_raw(None, raw_member(risk_level="Low"), snapshot=EARLIER).member
    result = merge_raw(first, raw_member(risk_level="High"), snapshot=LATER)
    assert result.member["risk_level"] == "High"


def test_null_and_blank_never_erase_populated_values() -> None:
    """Null and blank strings are ignored even when newer."""
    first = merge_raw(None, raw_member(), snapshot=EARLIER).member
    blank = raw_member(phone=None, care_manager="   ", last_contact_at=None,
                       last_contact_outcome=None, open_gaps=None)
    result = merge_raw(first, blank, snapshot=LATER).member
    assert result["phone"] == "(585) 555-0100"
    assert result["care_manager"] == "Gomez L."
    assert result["last_contact_at"] == "2026-10-01T10:00:00Z"
    assert result["snapshot_gaps"] == ["GSD"]


def test_false_and_empty_list_are_real_values() -> None:
    """``false`` and ``[]`` are values and can overwrite when newer."""
    first = merge_raw(None, raw_member(), snapshot=EARLIER).member
    row = raw_member(open_gaps=[], contact_prefs={"phone": False, "sms": False,
                                                  "do_not_contact": False})
    result = merge_raw(first, row, snapshot=LATER).member
    assert result["snapshot_gaps"] == []
    assert result["contact_phone_ok"] is False


def test_mixed_offsets_resolve_to_the_right_winner() -> None:
    """11:00-05:00 is 16:00Z, which is later than 15:00Z."""
    a = merge_raw(None, raw_member(last_contact_at="2026-10-19T15:00:00Z",
                                   last_contact_outcome="no_answer")).member
    b = merge_raw(a, raw_member(last_contact_at="2026-10-19T11:00:00-05:00",
                                last_contact_outcome="reached")).member
    assert b["last_contact_at"] == "2026-10-19T16:00:00Z"
    assert b["last_contact_outcome"] == "reached"
    reverse = merge_raw(
        merge_raw(None, raw_member(last_contact_at="2026-10-19T11:00:00-05:00",
                                   last_contact_outcome="reached")).member,
        raw_member(last_contact_at="2026-10-19T15:00:00Z", last_contact_outcome="no_answer"),
    ).member
    assert reverse["last_contact_outcome"] == "reached"


def test_offsetless_timestamp_is_utc_and_flagged() -> None:
    """No offset means UTC with ``tz_assumed`` in provenance."""
    parsed = parse_timestamp("2026-10-19T11:00:00")
    assert parsed.tz_assumed is True and parsed.utc.hour == 11
    member = merge_raw(None, raw_member(last_contact_at="2026-10-19T11:00:00")).member
    assert member["provenance"]["last_contact"]["tz_assumed"] is True
    assert parse_timestamp("2026-10-19T11:00:00Z").tz_assumed is False


def test_unparseable_timestamp_is_rejected_without_the_value() -> None:
    """A bad timestamp raises a fixed code that does not echo the input."""
    with pytest.raises(RecordError) as caught:
        parse_member_record(raw_member(last_contact_at="not-a-date-XYZ"), source="s",
                            snapshot_time=SNAPSHOT, ingest_time=SNAPSHOT)
    assert caught.value.code == "BAD_TIMESTAMP"
    assert "XYZ" not in str(caught.value)
    with pytest.raises(TimestampError) as err:
        parse_timestamp("not-a-date-XYZ")
    assert "XYZ" not in str(err.value)


def test_contact_time_and_outcome_stay_paired() -> None:
    """The outcome always belongs to the timestamp that won."""
    a = merge_raw(None, raw_member(last_contact_at="2026-10-01T10:00:00Z",
                                   last_contact_outcome="voicemail")).member
    b = merge_raw(a, raw_member(last_contact_at="2026-09-01T10:00:00Z",
                                last_contact_outcome="reached")).member
    assert (b["last_contact_at"], b["last_contact_outcome"]) == (
        "2026-10-01T10:00:00Z", "voicemail")


def test_replay_changes_nothing() -> None:
    """Merging the same record again is a no-op, including provenance."""
    first = merge_raw(None, raw_member()).member
    again = merge_raw(first, raw_member())
    assert again.is_noop is True
    assert again.member == first


def test_equal_time_ties_break_by_source_priority_then_hash() -> None:
    """Higher-priority source wins an exact tie. Same source falls back to the hash."""
    low = merge_raw(None, raw_member(phone="111"), source="claims_feed").member
    high = merge_raw(low, raw_member(phone="222"), source="member_snapshot").member
    assert high["phone"] == "222"
    back = merge_raw(high, raw_member(phone="111"), source="claims_feed").member
    assert back["phone"] == "222"


def test_result_is_independent_of_arrival_order() -> None:
    """Every permutation of three conflicting records gives one answer."""
    rows = [
        (raw_member(phone="111", risk_level="Low"), EARLIER, "member_snapshot"),
        (raw_member(phone="222", risk_level="High"), LATER, "member_snapshot"),
        (raw_member(phone="333", risk_level="Moderate"), LATER, "claims_feed"),
    ]
    outcomes = set()
    for order in itertools.permutations(rows):
        member = None
        for raw, snapshot, source in order:
            member = merge_raw(member, raw, snapshot=snapshot, source=source).member
        outcomes.add((member["phone"], member["risk_level"]))
    assert len(outcomes) == 1
    assert outcomes.pop() == ("222", "High")


def test_provenance_holds_no_extra_phi() -> None:
    """Provenance entries carry only source, times, flags and a hash."""
    member = merge_raw(None, raw_member(first_name="Zelda")).member
    entry = member["provenance"]["first_name"]
    assert set(entry) == {"source", "event_time", "ingest_time", "tz_assumed",
                          "precision", "content_hash"}
    assert "Zelda" not in str(entry)


def test_string_canonicalization() -> None:
    """NFC, trim and inner whitespace collapse. Search form drops accents and case."""
    assert clean_str("  Engstro\u0308m   K. ") == "Engstr\u00f6m K."
    assert fold_for_search("Engstr\u00f6m K.") == "engstrom k."
    member = merge_raw(None, raw_member(care_manager="Engstr\u00f6m K.")).member
    assert member["care_manager_search"] == "engstrom k."
