"""Ingestion tests: idempotency, order independence, dead letter, threshold, crash."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.config import Settings
from app.domain.safety import is_contactable
from app.ingest.loader import (
    run_claims_pull,
    run_load,
    run_members_pull,
    table_counts,
)
from app.store.base import StoreError
from app.store.sqlite import SqliteMemberStore

DATA = Path(__file__).resolve().parent.parent / "data"
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
TENANT = "cascadia"


def read(name: str) -> Dict[str, Any]:
    """Read one bundled export."""
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def pages() -> List[Dict[str, Any]]:
    """Return fresh copies of the two member pages."""
    return [copy.deepcopy(read("members_page_1.json")), copy.deepcopy(read("members_page_2.json"))]


def make_store(tmp_path: Path, name: str = "t.db") -> SqliteMemberStore:
    """Create an initialized store on a temporary file."""
    store = SqliteMemberStore(str(tmp_path / name))
    store.init_schema()
    return store


def fingerprint(store: SqliteMemberStore, semantic: bool = False) -> str:
    """Hash every row of the three data tables.

    ``semantic`` ignores row versions and write times so two different load orders can be
    compared. The full form proves a replay did not touch any row.
    """
    skip = {"record_version", "created_at", "updated_at", "recorded_at"} if semantic else set()
    conn = sqlite3.connect(store._path)  # noqa: SLF001 - test reads the file directly
    try:
        digest = hashlib.sha256()
        for table in ("golden_member", "claim_event", "contact_outcome"):
            cursor = conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3, 4")  # noqa: S608
            names = [d[0] for d in cursor.description]
            for row in cursor.fetchall():
                kept = [(n, v) for n, v in zip(names, row) if n not in skip]
                digest.update(json.dumps(kept, sort_keys=True, default=str).encode())
        return digest.hexdigest()
    finally:
        conn.close()


@pytest.fixture()
def settings() -> Settings:
    """Settings that read the bundled data."""
    return Settings(data_dir=str(DATA))


def test_real_files_load_and_replay_changes_nothing(tmp_path: Path, settings: Settings) -> None:
    """Loading twice leaves counts, values, versions and write times identical."""
    store = make_store(tmp_path)
    first = run_load(store, settings, ingest_time=NOW)
    assert [r.status for r in first] == ["complete", "complete"]
    counts = table_counts(store, TENANT)
    assert counts == {"members": 112, "claims": 8, "outcomes": 0, "unmatched_claims": 0}
    before = fingerprint(store)
    second = run_load(store, settings, ingest_time=NOW)
    assert [r.status for r in second] == ["complete", "complete"]
    assert second[0].counts["unchanged"] == 112 and second[0].counts["created"] == 0
    assert second[1].counts["unchanged"] == 8
    assert table_counts(store, TENANT) == counts
    assert fingerprint(store) == before


def test_real_data_safety_and_gap_facts(tmp_path: Path, settings: Settings) -> None:
    """Deceased, pending and opted-out members are not contactable. Claims close gaps."""
    store = make_store(tmp_path)
    run_load(store, settings, ingest_time=NOW)
    for key in ("SYN-M-581163", "SYN-M-786238", "SYN-M-672661"):
        member = store.get_member(TENANT, key)
        assert member["deceased"] is True and is_contactable(member) is False
    for key in ("SYN-M-472670", "SYN-M-268952", "SYN-M-029581", "SYN-M-954255"):
        assert is_contactable(store.get_member(TENANT, key)) is False
    members = store.list_members(TENANT, limit=500)
    opted_out = [m for m in members if m["do_not_contact"] is True]
    assert len(opted_out) == 16 and not any(is_contactable(m) for m in opted_out)
    assert store.get_member(TENANT, "SYN-M-385645")["open_gaps"] == []
    assert store.get_member(TENANT, "SYN-M-728209")["open_gaps"] == ["COL-E"]
    assert store.get_member(TENANT, "SYN-M-574003")["open_gaps"] == ["GSD"]


def test_claims_first_equals_members_first(tmp_path: Path, settings: Settings) -> None:
    """Load order of the two files does not change the result."""
    normal = make_store(tmp_path, "a.db")
    run_load(normal, settings, ingest_time=NOW)
    flipped = make_store(tmp_path, "b.db")
    claims = run_claims_pull(flipped, settings, TENANT, read("recent_claims.json"))
    assert claims.counts["unmatched"] == 8
    run_members_pull(flipped, settings, TENANT, pages(), NOW)
    assert table_counts(flipped, TENANT)["unmatched_claims"] == 0
    assert fingerprint(flipped, semantic=True) == fingerprint(normal, semantic=True)


def test_page_order_does_not_matter(tmp_path: Path, settings: Settings) -> None:
    """Page 2 before page 1 gives the same data."""
    one = make_store(tmp_path, "a.db")
    run_members_pull(one, settings, TENANT, pages(), NOW)
    two = make_store(tmp_path, "b.db")
    run_members_pull(two, settings, TENANT, list(reversed(pages())), NOW)
    assert fingerprint(one, semantic=True) == fingerprint(two, semantic=True)


def test_late_older_snapshot_changes_nothing(tmp_path: Path, settings: Settings) -> None:
    """A snapshot with an older date and different values is ignored field by field."""
    store = make_store(tmp_path)
    run_load(store, settings, ingest_time=NOW)
    before = fingerprint(store)
    old = pages()
    for page in old:
        page["snapshot_date"] = "2026-11-01"
        for row in page["data"]:
            row["risk_level"] = "Low"
            row["phone"] = "(000) 000-0000"
            row["open_gaps"] = ["GSD"]
            row["contact_prefs"]["do_not_contact"] = False
    result = run_members_pull(store, settings, TENANT, old, NOW)
    assert result.status == "complete" and result.counts["updated"] == 0
    assert fingerprint(store) == before


def test_bad_record_is_quarantined_and_previous_record_kept(tmp_path: Path,
                                                            settings: Settings) -> None:
    """A bad timestamp goes to dead letter with a code only, and the old record stays."""
    store = make_store(tmp_path)
    run_load(store, settings, ingest_time=NOW)
    target = pages()[0]["data"][0]
    key = target["member_key"]
    before = store.get_member(TENANT, key)
    broken = pages()
    broken[0]["snapshot_date"] = "2026-12-20"
    broken[0]["data"][0]["last_contact_at"] = "garbage-value"
    broken[0]["data"][0]["risk_level"] = "Low"
    result = run_members_pull(store, settings, TENANT, broken, NOW)
    assert result.status == "complete" and result.counts["quarantined"] == 1
    assert store.get_member(TENANT, key)["risk_level"] == before["risk_level"]
    assert store.dead_letter_counts(TENANT) == {"BAD_TIMESTAMP": 1}
    conn = sqlite3.connect(store._path)  # noqa: SLF001
    try:
        stored = json.dumps(conn.execute("SELECT * FROM dead_letter").fetchall())
    finally:
        conn.close()
    assert key not in stored and "garbage" not in stored and target["last_name"] not in stored


def test_quarantined_record_still_applies_its_opt_out(tmp_path: Path, settings: Settings) -> None:
    """A rejected row that says do-not-contact still sets the flag."""
    store = make_store(tmp_path)
    run_load(store, settings, ingest_time=NOW)
    member = next(m for m in store.list_members(TENANT, limit=500)
                  if m["do_not_contact"] is False and m["enrollment_status"] == "active")
    broken = pages()
    for page in broken:
        for row in page["data"]:
            if row["member_key"] == member["member_key"]:
                row["last_contact_at"] = "garbage"
                row["contact_prefs"]["do_not_contact"] = True
    run_members_pull(store, settings, TENANT, broken, NOW)
    assert store.get_member(TENANT, member["member_key"])["do_not_contact"] is True


def test_more_than_five_percent_bad_is_not_applied_and_alerts(
    tmp_path: Path, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """6 bad rows out of 112 fails the pull, applies nothing and raises an alert."""
    store = make_store(tmp_path)
    broken = pages()
    for row in broken[0]["data"][:6]:
        row["last_contact_at"] = "garbage"
    with caplog.at_level(logging.INFO, logger="app"):
        result = run_members_pull(store, settings, TENANT, broken, NOW)
    assert result.status == "failed" and result.reason_code == "BAD_RECORD_THRESHOLD"
    assert store.count_members(TENANT) == 0
    alerts = [r.fields for r in caplog.records if getattr(r, "fields", {}).get("alert")]
    assert any(a["alert"] == "bad_record_threshold" for a in alerts)
    assert store.dead_letter_counts(TENANT) == {"BAD_TIMESTAMP": 6}


def test_crash_mid_pull_keeps_committed_pages_and_rerun_completes(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure on page 2 leaves page 1 committed, marks the pull partial, and heals on rerun."""
    store = make_store(tmp_path)
    original = store.set_checkpoint

    def explode(pull_id: str, page: int) -> None:
        if page == 2:
            raise StoreError("simulated_crash")
        original(pull_id, page)

    monkeypatch.setattr(store, "set_checkpoint", explode)
    result = run_members_pull(store, settings, TENANT, pages(), NOW)
    assert result.status == "partial" and result.reason_code == "SIMULATED_CRASH"
    assert store.count_members(TENANT) == 100
    pull = store.recent_pulls(TENANT)[0]
    assert pull["status"] == "partial" and store.get_checkpoint(pull["pull_id"]) == 1
    monkeypatch.undo()
    rerun = run_members_pull(store, settings, TENANT, pages(), NOW)
    assert rerun.status == "complete" and store.count_members(TENANT) == 112
    clean = make_store(tmp_path, "clean.db")
    run_members_pull(clean, settings, TENANT, pages(), NOW)
    assert fingerprint(store, semantic=True) == fingerprint(clean, semantic=True)


def test_missing_total_pages_marks_pull_partial(tmp_path: Path, settings: Settings) -> None:
    """Fewer pages than ``total_pages`` is partial, and the loaded page stays."""
    store = make_store(tmp_path)
    result = run_members_pull(store, settings, TENANT, pages()[:1], NOW)
    assert result.status == "partial" and result.reason_code == "PAGES_MISSING"
    assert store.count_members(TENANT) == 100


def test_bad_snapshot_date_fails_the_pull(tmp_path: Path, settings: Settings) -> None:
    """A page with no usable snapshot date applies nothing."""
    store = make_store(tmp_path)
    broken = pages()
    broken[0]["snapshot_date"] = "yesterday"
    result = run_members_pull(store, settings, TENANT, broken, NOW)
    assert result.status == "failed" and result.reason_code == "BAD_SNAPSHOT_DATE"
    assert store.count_members(TENANT) == 0


def test_missing_input_files_fail_cleanly(tmp_path: Path) -> None:
    """An empty data directory gives failed pulls and an alert-worthy status."""
    store = make_store(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    results = run_load(store, Settings(data_dir=str(empty)), ingest_time=NOW)
    assert [r.status for r in results] == ["failed", "failed"]
    assert results[0].reason_code == "NO_INPUT" and results[1].reason_code == "FILE_ERROR"


def test_duplicate_row_in_one_pull_is_harmless(tmp_path: Path, settings: Settings) -> None:
    """Pagination drift can repeat a row. The second copy changes nothing."""
    store = make_store(tmp_path)
    drifted = pages()
    drifted[1]["data"].append(copy.deepcopy(drifted[0]["data"][0]))
    result = run_members_pull(store, settings, TENANT, drifted, NOW)
    assert result.counts["created"] == 112 and result.counts["unchanged"] == 1
    assert store.count_members(TENANT) == 112
