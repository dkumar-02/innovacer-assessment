"""Store tests: durability across restarts and tenant isolation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from app.store.base import StoreError
from app.store.sqlite import SqliteMemberStore


def make_member(key: str, **overrides: Any) -> Dict[str, Any]:
    """Build a minimal golden record for storage tests."""
    member: Dict[str, Any] = {
        "member_key": key,
        "first_name": "Test",
        "last_name": "Person",
        "sex": "F",
        "birth_year": 1950,
        "preferred_language": "en",
        "phone": "(585) 555-0100",
        "care_manager": "Gomez L.",
        "care_manager_search": "gomez l.",
        "risk_level": "High",
        "snapshot_gaps": ["GSD"],
        "open_gaps": ["GSD"],
        "last_contact_at": None,
        "last_contact_outcome": None,
        "contact_phone_ok": True,
        "contact_sms_ok": False,
        "do_not_contact": False,
        "deceased": False,
        "enrollment_status": "active",
        "provenance": {},
    }
    member.update(overrides)
    return member


@pytest.fixture()
def store(tmp_path: Path) -> SqliteMemberStore:
    """Create a store on a temporary file."""
    instance = SqliteMemberStore(str(tmp_path / "t.db"))
    instance.init_schema()
    return instance


def test_schema_is_repeatable(store: SqliteMemberStore) -> None:
    """Creating the schema twice is safe and ping succeeds."""
    store.init_schema()
    assert store.ping() is True


def test_outcome_and_safety_flags_survive_restart(tmp_path: Path) -> None:
    """A new store object on the same file sees earlier writes."""
    path = str(tmp_path / "persist.db")
    first = SqliteMemberStore(path)
    first.init_schema()
    assert first.upsert_member_if_newer("t1", make_member("M1", do_not_contact=True), None)
    assert first.add_outcome(
        "t1",
        {"member_key": "M1", "contacted_at": "2026-12-01T10:00:00Z", "outcome": "reached",
         "recorded_by": "svc"},
    )
    second = SqliteMemberStore(path)
    second.init_schema()
    member = second.get_member("t1", "M1")
    assert member is not None and member["do_not_contact"] is True
    assert len(second.outcomes_for_member("t1", "M1")) == 1


def test_outcome_replay_is_ignored(store: SqliteMemberStore) -> None:
    """The same outcome twice is stored once."""
    outcome = {"member_key": "M1", "contacted_at": "2026-12-01T10:00:00Z",
               "outcome": "reached", "recorded_by": "svc"}
    assert store.add_outcome("t1", outcome) is True
    assert store.add_outcome("t1", outcome) is False
    assert store.count_outcomes("t1") == 1


def test_tenant_isolation_on_every_read(store: SqliteMemberStore) -> None:
    """Rows written for one tenant are invisible to another."""
    store.upsert_member_if_newer("a", make_member("M1"), None)
    store.upsert_claim("a", {"member_key": "M1", "code": "GSD", "service_date": "2026-12-12",
                             "received_date": "2026-12-13", "note": "closes_gap",
                             "content_hash": "h"})
    store.add_outcome("a", {"member_key": "M1", "contacted_at": "2026-12-01T10:00:00Z",
                            "outcome": "reached", "recorded_by": "svc"})
    store.add_dead_letter("a", "p1", "src", "0:1", "BAD_TIMESTAMP")
    store.add_audit("a", "svc", "lookup", "M1")
    assert store.get_member("b", "M1") is None
    assert store.list_members("b") == []
    assert store.count_members("b") == 0
    assert store.claims_for_member("b", "M1") == []
    assert store.count_claims("b") == 0
    assert store.outcomes_for_member("b", "M1") == []
    assert store.dead_letter_counts("b") == {}
    assert store.recent_audit("b") == []
    assert store.count_members("a") == 1


def test_version_check_rejects_stale_writer(store: SqliteMemberStore) -> None:
    """An update with an old version does not apply."""
    store.upsert_member_if_newer("a", make_member("M1"), None)
    assert store.upsert_member_if_newer("a", make_member("M1", risk_level="Low"), 1) is True
    assert store.upsert_member_if_newer("a", make_member("M1", risk_level="Very High"), 1) is False
    member = store.get_member("a", "M1")
    assert member is not None and member["risk_level"] == "Low"
    assert member["record_version"] == 2


def test_transaction_rolls_back_on_error(store: SqliteMemberStore) -> None:
    """Writes inside a failed transaction are discarded."""
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.upsert_member_if_newer("a", make_member("M1"), None)
            raise RuntimeError("boom")
    assert store.count_members("a") == 0


def test_reversal_requires_approval_and_is_audited(store: SqliteMemberStore) -> None:
    """Only the reversal path clears a flag, and it writes an audit row."""
    store.upsert_member_if_newer("a", make_member("M1", do_not_contact=True), None)
    with pytest.raises(StoreError):
        store.reverse_safety_flag("a", "M1", "do_not_contact", " ", "r1")
    assert store.reverse_safety_flag("a", "M1", "do_not_contact", "fatima", "r1") is True
    member = store.get_member("a", "M1")
    assert member is not None and member["do_not_contact"] is False
    assert store.count_audit("a", "safety_reversal") == 1
