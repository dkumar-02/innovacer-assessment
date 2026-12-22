"""Gap derivation and worklist priority tests."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

from app.domain.gaps import open_gaps
from app.domain.merge import refresh_derived
from app.domain.priority import build_worklist, priority_key
from tests.helpers import merge_raw, raw_member

SNAP = "2026-12-10T00:00:00Z"


def claim(code: str, service: str, note: str = "closes_gap") -> Dict[str, Any]:
    """Build a claim row."""
    return {"code": code, "service_date": service, "note": note}


def test_closing_claim_after_snapshot_closes_the_gap() -> None:
    """A claim dated after the snapshot removes the gap."""
    assert open_gaps(["GSD", "COL-E"], SNAP, [claim("GSD", "2026-12-12")]) == ["COL-E"]


def test_claim_before_snapshot_is_assumed_already_reflected() -> None:
    """An older claim does not close a gap the snapshot still lists."""
    assert open_gaps(["GSD"], SNAP, [claim("GSD", "2026-12-01")]) == ["GSD"]


def test_informational_and_non_measure_claims_do_nothing() -> None:
    """Only closes_gap on a measure code counts."""
    claims = [claim("GSD", "2026-12-12", "informational"), claim("FLU", "2026-12-12")]
    assert open_gaps(["GSD"], SNAP, claims) == ["GSD"]


def test_claims_and_members_give_the_same_result_in_either_order() -> None:
    """Loading the claim first or the member first ends in the same gaps."""
    claims = [claim("GSD", "2026-12-12")]
    members_first = merge_raw(None, raw_member(open_gaps=["GSD", "BCS-E"])).member
    refresh_derived(members_first, claims)
    claims_first = merge_raw(None, raw_member(open_gaps=["GSD", "BCS-E"]), claims=claims).member
    assert members_first["open_gaps"] == claims_first["open_gaps"] == ["BCS-E"]


def test_newer_snapshot_still_listing_a_gap_reopens_it() -> None:
    """Newest event time wins, so a later snapshot can reopen a gap."""
    claims = [claim("GSD", "2026-12-12")]
    first = merge_raw(None, raw_member(open_gaps=["GSD"]), claims=claims).member
    assert first["open_gaps"] == []
    later = merge_raw(first, raw_member(open_gaps=["GSD"]),
                      snapshot=datetime(2026, 12, 20, tzinfo=timezone.utc), claims=claims)
    assert later.member["open_gaps"] == ["GSD"]


def member(key: str, risk: str, gaps: List[str], last: Any = None, **over: Any) -> Dict[str, Any]:
    """Build a stored-shape member through the real merge."""
    row = raw_member(key, risk_level=risk, open_gaps=gaps,
                     last_contact_at=last, last_contact_outcome="reached" if last else None,
                     **over)
    return merge_raw(None, row).member


def keys(rows: List[Dict[str, Any]]) -> List[str]:
    """Return the member keys of worklist rows."""
    return [row["member_key"] for row in rows]


def test_risk_beats_gap_count() -> None:
    """Higher risk ranks first even with fewer gaps."""
    members = [member("A", "Low", ["GSD", "COL-E", "BCS-E"]), member("B", "Very High", ["GSD"]),
               member("C", "High", ["GSD", "COL-E"])]
    assert keys(build_worklist(members)) == ["B", "C", "A"]


def test_gap_count_beats_recency_and_oldest_contact_comes_first() -> None:
    """Within a risk level: more gaps first, then never contacted, then oldest contact."""
    members = [
        member("A", "High", ["GSD"], "2026-10-01T10:00:00Z"),
        member("B", "High", ["GSD"], "2026-08-01T10:00:00Z"),
        member("C", "High", ["GSD"], None),
        member("D", "High", ["GSD", "COL-E"], "2026-12-01T10:00:00Z"),
    ]
    assert keys(build_worklist(members)) == ["D", "C", "B", "A"]


def test_ties_are_stable_by_member_key() -> None:
    """Identical priority orders by key, in any input order."""
    members = [member("B", "High", ["GSD"]), member("A", "High", ["GSD"])]
    assert keys(build_worklist(members)) == keys(build_worklist(list(reversed(members)))) == ["A", "B"]


def test_non_contactable_members_never_appear() -> None:
    """Opt-out, deceased, pending, unknown status and no-gap members are dropped."""
    prefs_true = {"phone": True, "sms": False, "do_not_contact": True}
    members = [
        member("OK", "High", ["GSD"]),
        member("DNC", "Very High", ["GSD"], contact_prefs=prefs_true),
        member("DEAD", "Very High", ["GSD"], enrollment_status="deceased"),
        member("PEND", "Very High", ["GSD"], enrollment_status="pending"),
        member("UNK", "Very High", ["GSD"], contact_prefs=None),
        member("NOGAP", "Very High", []),
    ]
    assert keys(build_worklist(members)) == ["OK"]


def test_wrong_number_is_flagged_not_demoted() -> None:
    """The flag is set and the rank is unchanged."""
    wrong = merge_raw(None, raw_member("W", last_contact_outcome="wrong_number")).member
    rows = build_worklist([wrong])
    assert rows[0]["verify_phone"] is True and rows[0]["rank"] == 1


def test_worklist_rows_hold_the_minimum_fields() -> None:
    """No name or birth year is returned, and gap and limit filters apply."""
    members = [member("A", "High", ["GSD"]), member("B", "High", ["COL-E"])]
    rows = build_worklist(members, gap="COL-E", limit=5)
    assert keys(rows) == ["B"]
    assert not {"first_name", "last_name", "birth_year", "sex"} & set(rows[0])
    assert len(build_worklist(members, limit=1)) == 1


def test_priority_key_uses_no_clock() -> None:
    """Same input, same key, every time."""
    m = member("A", "High", ["GSD"], "2026-10-01T10:00:00Z")
    assert priority_key(m) == priority_key(dict(m))
