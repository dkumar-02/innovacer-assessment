"""API tests: auth, tenant scope, serving rules, outcomes, errors."""

from __future__ import annotations

from datetime import timedelta
from typing import Tuple

import pytest
from fastapi.testclient import TestClient

from app.clock import to_iso, utc_now
from app.config import Settings
from app.domain.priority import priority_key
from app.main import create_app
from app.store.sqlite import SqliteMemberStore
from tests.conftest import ADMIN, OTHER, READER, body_text, first_key

Env = Tuple[TestClient, SqliteMemberStore, Settings]

DECEASED = "SYN-M-581163"
PENDING = "SYN-M-472670"
PAGE1_ONLY = "SYN-M-060892"


def test_health_and_ready_need_no_auth(client: TestClient) -> None:
    """Probes answer without a key and return no data."""
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}


def test_readyz_reports_503_when_the_database_is_down(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing ping gives 503."""
    client, store, _ = env
    monkeypatch.setattr(store, "ping", lambda: False)
    assert client.get("/readyz").status_code == 503


def test_every_data_endpoint_requires_a_valid_key(client: TestClient) -> None:
    """Missing, malformed and unknown keys give 401."""
    paths = ["/v1/members", "/v1/worklist", f"/v1/members/{PAGE1_ONLY}"]
    for path in paths:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.get(path, headers={"Authorization": "Basic abc"}).status_code == 401
    assert client.post(f"/v1/members/{PAGE1_ONLY}/outcomes", json={"outcome": "reached"}).status_code == 401


def test_reader_cannot_use_admin_endpoints(client: TestClient) -> None:
    """A reader key gets 403 on ingest."""
    assert client.post("/admin/ingest", headers=READER).status_code == 403


def test_lookup_returns_safety_and_freshness_fields(client: TestClient) -> None:
    """Every lookup carries contactable, stale and last_synced_at."""
    data = client.get(f"/v1/members/{PAGE1_ONLY}", headers=READER).json()
    assert data["contactable"] is True and data["stale"] is False
    assert data["last_synced_at"] and data["phone"]
    assert data["contact_blocked_reasons"] == []


def test_deceased_and_pending_are_not_contactable_and_hide_the_phone(client: TestClient) -> None:
    """Fail closed on lookup for the real deceased and pending rows."""
    for key, reason in ((DECEASED, "deceased"), (PENDING, "pending_enrollment")):
        data = client.get(f"/v1/members/{key}", headers=READER).json()
        assert data["contactable"] is False and data["phone"] is None
        assert reason in data["contact_blocked_reasons"]
    assert client.get(f"/v1/members/{DECEASED}", headers=READER).json()["enrollment_status"] == "deceased"


def test_data_goes_stale_after_the_threshold(env: Env) -> None:
    """After 15 minutes the response says stale but still serves the data."""
    _, store, settings = env
    later = create_app(settings, store=store, clock=lambda: utc_now() + timedelta(minutes=20))
    data = TestClient(later).get(f"/v1/members/{PAGE1_ONLY}", headers=READER).json()
    assert data["stale"] is True and data["first_name"]


def test_unknown_and_malformed_keys_are_404_without_echo(client: TestClient) -> None:
    """Not found for both, and the body never repeats the key."""
    for key in ("SYN-M-999999", "bad key!"):
        response = client.get(f"/v1/members/{key}", headers=READER)
        assert response.status_code == 404
        assert "999999" not in body_text(response) and "bad key" not in body_text(response)


def test_tenant_cannot_read_another_tenants_data(env: Env) -> None:
    """The other tenant sees only its own 12 members and gets 404 for a cascadia key."""
    client, store, _ = env
    assert client.get(f"/v1/members/{PAGE1_ONLY}", headers=OTHER).status_code == 404
    other = client.get("/v1/members?limit=100", headers=OTHER).json()
    mine = client.get("/v1/members?limit=100", headers=READER).json()
    assert other["count"] == 12 and mine["count"] == 100
    keys = {row["member_key"] for row in other["items"]}
    assert PAGE1_ONLY not in keys
    cascadia_only = {m["member_key"] for m in store.list_members("cascadia", limit=1000)} - keys
    assert len(cascadia_only) == 100
    for key in list(cascadia_only)[:5]:
        assert client.get(f"/v1/members/{key}", headers=OTHER).status_code == 404
    assert client.get("/v1/worklist", headers=OTHER).json()["count"] <= 12
    outcome = client.post(f"/v1/members/{PAGE1_ONLY}/outcomes", headers=OTHER, json={"outcome": "reached"})
    assert outcome.status_code == 404


def test_search_by_care_manager_is_accent_and_case_insensitive(client: TestClient) -> None:
    """Engström K. matches a plain-ASCII lowercase query. Rows carry no name."""
    data = client.get("/v1/members?care_manager=engstrom%20k.&limit=100", headers=READER).json()
    assert data["count"] > 0
    assert all(row["care_manager"] == "Engstr\u00f6m K." for row in data["items"])
    assert not {"first_name", "last_name", "phone", "birth_year"} & set(data["items"][0])
    assert {"contactable", "stale", "last_synced_at"} <= set(data) | set(data["items"][0])


def test_search_filters_and_validation(client: TestClient) -> None:
    """Risk and gap filters apply. Bad values are rejected without echo."""
    data = client.get("/v1/members?risk_level=Very%20High&gap=GSD&limit=100", headers=READER).json()
    assert all(r["risk_level"] == "Very High" and "GSD" in r["open_gaps"] for r in data["items"])
    bad = client.get("/v1/members?gap=SECRETCODE", headers=READER)
    assert bad.status_code == 422 and "SECRETCODE" not in body_text(bad)
    assert client.get("/v1/members?limit=1000", headers=READER).status_code == 422


def test_worklist_excludes_every_non_contactable_member_and_is_ordered(env: Env) -> None:
    """Server-side filter and priority order on the full real data set."""
    client, store, _ = env
    data = client.get("/v1/worklist?limit=100", headers=READER).json()
    assert data["count"] > 0 and data["stale"] is False
    members = {m["member_key"]: m for m in store.list_members("cascadia", limit=1000)}
    keys = [row["member_key"] for row in data["items"]]
    for row in data["items"]:
        detail = client.get(f"/v1/members/{row['member_key']}", headers=READER).json()
        assert detail["contactable"] is True and row["contactable"] is True
        assert not {"first_name", "last_name", "birth_year", "sex"} & set(row)
    assert keys == [m["member_key"] for m in sorted((members[k] for k in keys), key=priority_key)]
    assert DECEASED not in keys and PENDING not in keys
    assert [r["rank"] for r in data["items"]] == list(range(1, len(keys) + 1))


def test_worklist_filters(client: TestClient) -> None:
    """Gap and care-manager filters apply together."""
    data = client.get("/v1/worklist?gap=COL-E&care_manager=Gomez%20L.&limit=100", headers=READER).json()
    assert all("COL-E" in r["open_gaps"] and r["care_manager"] == "Gomez L." for r in data["items"])


def test_outcome_is_idempotent_and_updates_the_golden_record(env: Env) -> None:
    """201 then 200 on replay. One row stored. The golden last contact is updated."""
    client, store, _ = env
    stamp = to_iso(utc_now() - timedelta(minutes=1))
    path = f"/v1/members/{PAGE1_ONLY}/outcomes"
    first = client.post(path, headers=READER, json={"outcome": "reached", "contacted_at": stamp})
    again = client.post(path, headers=READER, json={"outcome": "reached", "contacted_at": stamp})
    assert (first.status_code, again.status_code) == (201, 200)
    assert store.count_outcomes("cascadia") == 1
    member = store.get_member("cascadia", PAGE1_ONLY)
    assert member["last_contact_at"] == stamp and member["last_contact_outcome"] == "reached"
    assert member["provenance"]["last_contact"]["source"] == "outcome_api"


def test_older_outcome_is_stored_but_does_not_overwrite_a_newer_contact(env: Env) -> None:
    """History keeps it, the golden record keeps the newest."""
    client, store, _ = env
    path = f"/v1/members/{PAGE1_ONLY}/outcomes"
    newer = to_iso(utc_now() - timedelta(minutes=1))
    client.post(path, headers=READER, json={"outcome": "reached", "contacted_at": newer})
    old = client.post(path, headers=READER, json={"outcome": "no_answer", "contacted_at": "2026-11-01T10:00:00Z"})
    assert old.status_code == 201
    assert store.count_outcomes("cascadia") == 2
    assert store.get_member("cascadia", PAGE1_ONLY)["last_contact_outcome"] == "reached"


def test_outcome_survives_a_restart(env: Env) -> None:
    """A new app instance on the same database file still has the outcome."""
    client, store, settings = env
    client.post(f"/v1/members/{PAGE1_ONLY}/outcomes", headers=READER, json={"outcome": "voicemail"})
    restarted = TestClient(create_app(settings, store=SqliteMemberStore(settings.db_path)))
    detail = restarted.get(f"/v1/members/{PAGE1_ONLY}", headers=READER).json()
    assert detail["last_contact_outcome"] == "voicemail"
    assert len(detail["recent_outcomes"]) == 1


def test_outcome_rules(client: TestClient) -> None:
    """409 for non-contactable, 404 unknown, 422 for bad input, none echo the input."""
    deceased = client.post(f"/v1/members/{DECEASED}/outcomes", headers=READER, json={"outcome": "reached"})
    assert deceased.status_code == 409 and deceased.json()["error_code"] == "member_not_contactable"
    assert client.post("/v1/members/SYN-M-999999/outcomes", headers=READER, json={"outcome": "reached"}).status_code == 404
    path = f"/v1/members/{PAGE1_ONLY}/outcomes"
    echo = client.post(path, headers=READER, json={"outcome": "SECRET-VALUE-123"})
    assert echo.status_code == 422 and "SECRET-VALUE-123" not in body_text(echo)
    assert client.post(path, headers=READER, json={"outcome": "reached", "note": "free text"}).status_code == 422
    future = to_iso(utc_now() + timedelta(days=2))
    assert client.post(path, headers=READER, json={"outcome": "reached", "contacted_at": future}).status_code == 422
    assert client.post(path, headers=READER, json={"outcome": "reached", "contacted_at": "garbage"}).status_code == 422


def test_audit_rows_are_written_without_values(env: Env) -> None:
    """Each access adds an audit row with actor, action and id, and no member data."""
    client, store, _ = env
    before = store.count_audit("cascadia")
    client.get(f"/v1/members/{PAGE1_ONLY}", headers=READER)
    client.get("/v1/worklist", headers=READER)
    client.get("/v1/members/SYN-M-999999", headers=READER)
    assert store.count_audit("cascadia") == before + 3
    rows = store.recent_audit("cascadia", 3)
    assert {r["action"] for r in rows} == {"member_lookup", "worklist"}
    assert {r["status"] for r in rows} == {200, 404}
    assert all(r["actor"] == "test-reader" for r in rows)
    member = store.get_member("cascadia", PAGE1_ONLY)
    assert member["last_name"] not in str(rows) and member["phone"] not in str(rows)
    assert store.count_audit("other") == 0


def test_admin_ingest_replay_changes_nothing(client: TestClient) -> None:
    """The admin reload reports identical counts and all rows unchanged."""
    data = client.post("/admin/ingest", headers=ADMIN).json()
    assert data["before"] == data["after"]
    assert data["pulls"][0]["counts"]["unchanged"] == 112 and data["pulls"][0]["counts"]["created"] == 0
    assert all(p["status"] == "complete" for p in data["pulls"])


def test_unhandled_error_returns_a_generic_body(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """A crash inside a handler does not leak its message."""
    client, store, _ = env

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Gomez-secret-name")

    monkeypatch.setattr(store, "get_member", boom)
    response = client.get(f"/v1/members/{PAGE1_ONLY}", headers=READER)
    assert response.status_code == 500
    assert response.json()["error_code"] == "internal_error"
    assert "Gomez" not in response.text and response.headers["x-request-id"]


def test_responses_are_not_cacheable(client: TestClient) -> None:
    """PHI responses carry no-store."""
    assert client.get(f"/v1/members/{PAGE1_ONLY}", headers=READER).headers["cache-control"] == "no-store"
