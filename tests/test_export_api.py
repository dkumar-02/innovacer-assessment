"""Export endpoint tests on the real data: eligibility, determinism, roles, failure modes."""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Set, Tuple

import pytest
from fastapi.testclient import TestClient

from app.clock import utc_now
from app.config import Settings
from app.domain.export import make_token
from app.domain.safety import is_contactable
from app.ingest.loader import run_members_pull
from app.main import create_app
from app.obs import JsonFormatter
from app.store.sqlite import SqliteMemberStore
from tests.conftest import ADMIN, DATA, EXPORTER, READER
from tests.test_observability import find_leaks

Env = Tuple[TestClient, SqliteMemberStore, Settings]
CAMPAIGN = "atlasyn-sms-2026-12"
URL = f"/v1/exports/sms/{CAMPAIGN}.csv"
SECRET = "test-secret-value"


def rows_of(response: Any) -> List[Dict[str, str]]:
    """Parse the CSV body into dictionaries."""
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8"))))


def tokens_of(response: Any) -> Set[str]:
    """Return the set of tokens in a response."""
    return {row["token"] for row in rows_of(response)}


def members_by_key(store: SqliteMemberStore) -> Dict[str, Dict[str, Any]]:
    """Return all cascadia members keyed by member_key."""
    return {m["member_key"]: m for m in store.list_members("cascadia", limit=1000)}


def token_for(key: str) -> str:
    """Return the export token of a member."""
    return make_token(SECRET, "cascadia", CAMPAIGN, key)


def test_download_has_the_right_shape_and_headers(env: Env) -> None:
    """CSV with five columns, a count, a hash that matches, and no stale warning."""
    client, _, _ = env
    response = client.get(URL, headers=EXPORTER)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == f'attachment; filename="{CAMPAIGN}.csv"'
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-sha256"] == hashlib.sha256(response.content).hexdigest()
    rows = rows_of(response)
    assert response.headers["x-row-count"] == str(len(rows)) == "12"
    assert list(rows[0]) == ["token", "first_name", "phone", "preferred_language", "gap_category"]
    assert response.headers["x-data-stale"] == "false" and "x-data-warning" not in response.headers


def test_every_row_is_a_member_who_may_be_texted(env: Env) -> None:
    """Each row maps to an active, consenting, not-opted-out member with the right category."""
    client, store, _ = env
    members = members_by_key(store)
    by_token = {token_for(key): m for key, m in members.items()}
    for row in rows_of(client.get(URL, headers=EXPORTER)):
        m = by_token[row["token"]]
        assert is_contactable(m) and m["contact_sms_ok"] is True
        assert m["deceased"] is False and m["do_not_contact"] is False
        assert m["last_contact_outcome"] != "wrong_number" and m["open_gaps"]
        assert row["first_name"] == m["first_name"]
        assert row["phone"] == "+1" + "".join(c for c in m["phone"] if c.isdigit())
        assert row["preferred_language"] == m["preferred_language"]
        assert row["gap_category"] == ("diabetes check" if "GSD" in m["open_gaps"]
                                       else "preventive screening")


def test_people_who_must_not_be_texted_are_absent(env: Env) -> None:
    """Deceased, opted-out, pending, no-SMS-consent, wrong-number and no-gap members are out."""
    client, store, _ = env
    exported = tokens_of(client.get(URL, headers=EXPORTER))
    for key, m in members_by_key(store).items():
        must_not = (
            m["deceased"] or m["do_not_contact"] is not False
            or m["enrollment_status"] != "active" or m["contact_sms_ok"] is not True
            or m["last_contact_outcome"] == "wrong_number" or not m["open_gaps"]
        )
        if must_not:
            assert token_for(key) not in exported
    assert token_for("SYN-M-581163") not in exported


def test_no_two_rows_share_a_phone_number(env: Env) -> None:
    """Shared lines are left out, so no number is texted twice."""
    client, _, _ = env
    phones = [row["phone"] for row in rows_of(client.get(URL, headers=EXPORTER))]
    assert len(phones) == len(set(phones))


def test_file_has_no_identifying_fields(env: Env) -> None:
    """No member key, last name, birth year or measure code anywhere in the file."""
    client, store, _ = env
    text = client.get(URL, headers=EXPORTER).content.decode("utf-8")
    for key, m in members_by_key(store).items():
        assert key not in text and str(m["last_name"]) not in text
    for code in ("GSD", "BCS-E", "COL-E", "SYN-M"):
        assert code not in text
    for row in csv.reader(io.StringIO(text)):
        assert not any(field.isdigit() and len(field) == 4 for field in row)


def test_repeated_and_next_day_pulls_are_byte_identical(env: Env) -> None:
    """The same data gives the same bytes, today and a day later, so nobody looks new."""
    client, store, settings = env
    first = client.get(URL, headers=EXPORTER)
    again = client.get(URL, headers=EXPORTER)
    assert first.content == again.content
    tomorrow = create_app(settings, store=store, clock=lambda: utc_now() + timedelta(days=1))
    next_day = TestClient(tomorrow).get(URL, headers=EXPORTER)
    assert next_day.content == first.content
    assert next_day.headers["x-content-sha256"] == first.headers["x-content-sha256"]


def test_tokens_survive_a_restart_with_no_stored_state(env: Env, tmp_path: Any) -> None:
    """A fresh database loaded from the same files gives the same file, so tokens are stable."""
    client, _, settings = env
    first = client.get(URL, headers=EXPORTER).content
    fresh_settings = replace(settings, db_path=str(tmp_path / "fresh.db"))
    fresh = SqliteMemberStore(fresh_settings.db_path)
    fresh.init_schema()
    from app.ingest.loader import run_load
    run_load(fresh, fresh_settings)
    assert TestClient(create_app(fresh_settings, store=fresh)).get(URL, headers=EXPORTER).content == first


def change_member(store: SqliteMemberStore, settings: Settings, key: str, **prefs: Any) -> str:
    """Re-pull the snapshot with one member's contact preferences changed."""
    pages = [json.loads((DATA / n).read_text(encoding="utf-8"))
             for n in ("members_page_1.json", "members_page_2.json")]
    for page in pages:
        page["snapshot_date"] = "2026-12-21"
        for row in page["data"]:
            if row["member_key"] == key:
                row["contact_prefs"].update(prefs)
    return run_members_pull(store, settings, "cascadia", copy.deepcopy(pages), utc_now()).status


def test_a_member_who_opts_out_is_gone_the_next_day_and_nobody_else_changes(env: Env) -> None:
    """Opt-out is picked up on the next pull. Everyone else keeps the same token."""
    client, store, settings = env
    day1 = tokens_of(client.get(URL, headers=EXPORTER))
    victim = next(k for k, m in members_by_key(store).items() if token_for(k) in day1)
    assert change_member(store, settings, victim, do_not_contact=True) == "complete"
    day2 = tokens_of(client.get(URL, headers=EXPORTER))
    assert day1 - day2 == {token_for(victim)} and day2 <= day1
    assert change_member(store, settings, victim, do_not_contact=False) == "complete"
    assert token_for(victim) not in tokens_of(client.get(URL, headers=EXPORTER))


def test_losing_sms_consent_removes_the_member(env: Env) -> None:
    """A member who turns off SMS is no longer exported."""
    client, store, settings = env
    day1 = tokens_of(client.get(URL, headers=EXPORTER))
    key = next(k for k in members_by_key(store) if token_for(k) in day1)
    change_member(store, settings, key, sms=False)
    assert token_for(key) not in tokens_of(client.get(URL, headers=EXPORTER))


def test_tokens_are_saved_and_resolve_for_admins_only(env: Env) -> None:
    """Cascadia keeps the mapping. The vendor key and readers cannot read it."""
    client, store, _ = env
    exported = tokens_of(client.get(URL, headers=EXPORTER))
    assert store.count_export_tokens("cascadia", CAMPAIGN) == len(exported) == 12
    client.get(URL, headers=EXPORTER)
    assert store.count_export_tokens("cascadia", CAMPAIGN) == 12
    token = sorted(exported)[0]
    path = f"/admin/exports/{CAMPAIGN}/tokens/{token}"
    found = client.get(path, headers=ADMIN)
    assert found.status_code == 200 and token_for(found.json()["member_key"]) == token
    assert client.get(path, headers=EXPORTER).status_code == 403
    assert client.get(path, headers=READER).status_code == 403
    assert client.get(f"/admin/exports/{CAMPAIGN}/tokens/nope", headers=ADMIN).status_code == 404


def test_export_key_can_only_download_the_export(client: TestClient) -> None:
    """The vendor key is refused everywhere else, and other keys cannot download."""
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=READER).status_code == 403
    assert client.get(URL, headers=ADMIN).status_code == 200
    for method, path in (("get", "/v1/members/SYN-M-060892"), ("get", "/v1/members"),
                         ("get", "/v1/worklist"), ("get", "/admin/status"),
                         ("get", "/metrics"), ("post", "/admin/ingest"),
                         ("post", "/v1/members/SYN-M-060892/outcomes")):
        kwargs = {"json": {"outcome": "reached"}} if method == "post" and "outcomes" in path else {}
        assert getattr(client, method)(path, headers=EXPORTER, **kwargs).status_code == 403


def test_other_tenant_key_does_not_get_cascadia_rows(env: Env) -> None:
    """The export is scoped to the key's tenant."""
    client, store, settings = env
    other = replace(settings, api_keys={**settings.api_keys})
    from app.config import ApiKey
    other.api_keys["other-export"] = ApiKey("other", "exporter", "other-vendor")
    other_client = TestClient(create_app(other, store=store))
    rows = rows_of(other_client.get(URL, headers={"Authorization": "Bearer other-export"}))
    mine = tokens_of(client.get(URL, headers=EXPORTER))
    assert {r["token"] for r in rows}.isdisjoint(mine)


def test_unknown_campaign_missing_secret_and_closed_campaign(env: Env) -> None:
    """404, 503 and 410, each with a code and no data."""
    client, store, settings = env
    assert client.get("/v1/exports/sms/another-campaign.csv", headers=EXPORTER).status_code == 404
    no_secret = replace(settings, export_token_secret="")
    response = TestClient(create_app(no_secret, store=store)).get(URL, headers=EXPORTER)
    assert response.status_code == 503 and response.json()["error_code"] == "export_not_configured"
    closed = create_app(settings, store=store, clock=lambda: datetime(2100, 1, 1, tzinfo=timezone.utc))
    response = TestClient(closed).get(URL, headers=EXPORTER)
    assert response.status_code == 410 and response.json()["error_code"] == "campaign_closed"


def test_export_refuses_when_the_latest_member_sync_did_not_finish(env: Env) -> None:
    """A failed sync means opt-out and deceased status may be behind, so fail closed."""
    client, store, _ = env
    pull = store.start_pull("cascadia", "member_snapshot")
    store.finish_pull(pull, "failed", {}, "SIMULATED")
    response = client.get(URL, headers=EXPORTER)
    assert response.status_code == 503 and response.json()["error_code"] == "member_data_unverified"
    pull = store.start_pull("cascadia", "member_snapshot")
    store.finish_pull(pull, "partial", {}, "SIMULATED")
    assert client.get(URL, headers=EXPORTER).status_code == 503
    fresh = store.start_pull("cascadia", "member_snapshot")
    store.finish_pull(fresh, "complete", {})
    assert client.get(URL, headers=EXPORTER).status_code == 200


def test_stale_data_is_served_with_a_warning_and_the_same_safety_filter(env: Env) -> None:
    """Old data is flagged in headers. Who is included does not loosen."""
    client, store, settings = env
    normal = client.get(URL, headers=EXPORTER)
    late = create_app(settings, store=store, clock=lambda: utc_now() + timedelta(minutes=30))
    stale = TestClient(late).get(URL, headers=EXPORTER)
    assert stale.status_code == 200 and stale.headers["x-data-stale"] == "true"
    assert "x-data-warning" in stale.headers and stale.content == normal.content


def test_each_export_is_audited_without_member_data(env: Env) -> None:
    """The audit row has actor, counts and the file hash only."""
    client, store, _ = env
    response = client.get(URL, headers=EXPORTER)
    row = next(r for r in store.recent_audit("cascadia", 5) if r["action"] == "export_sms")
    assert row["actor"] == "test-exporter" and row["record_id"] is None
    assert row["detail"]["rows"] == 12 and row["detail"]["sha256"] == response.headers["x-content-sha256"]
    assert set(row["detail"]["excluded"]) <= {
        "deceased", "do_not_contact", "no_first_name", "no_open_gap", "no_sms_consent",
        "no_valid_phone", "not_contactable", "shared_phone", "wrong_number"}
    assert find_leaks(json.dumps(row)) == []


def test_export_writes_nothing_identifying_to_logs(
    env: Env, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """Logs from an export carry no names, phones, keys or tokens."""
    client, _, _ = env
    caplog.set_level(logging.DEBUG, logger="app")
    response = client.get(URL, headers=EXPORTER)
    lines = [JsonFormatter().format(r) for r in caplog.records if r.name == "app"]
    captured = capsys.readouterr()
    everything = "\n".join(lines + [captured.out, captured.err])
    assert find_leaks(everything) == []
    for token in tokens_of(response):
        assert token not in everything
    assert any("/v1/exports/sms/{campaign_id}.csv" in line for line in lines)
