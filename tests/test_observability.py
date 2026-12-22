"""Status view, metrics and the no-PHI log checks."""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, List, Set, Tuple

import pytest
from fastapi.testclient import TestClient

from app.clock import to_iso, utc_now
from app.config import Settings
from app.ingest.loader import run_members_pull
from app.obs import JsonFormatter, log_event
from app.store.sqlite import SqliteMemberStore
from tests.conftest import ADMIN, DATA, READER

Env = Tuple[TestClient, SqliteMemberStore, Settings]
PAGE1_ONLY = "SYN-M-060892"


def seeded_terms() -> Set[str]:
    """Return every name, phone number and member key in the bundled member exports."""
    terms: Set[str] = set()
    for name in ("members_page_1.json", "members_page_2.json"):
        for row in json.loads((DATA / name).read_text(encoding="utf-8"))["data"]:
            terms.update({row["first_name"], row["last_name"], row["phone"], row["member_key"]})
    return terms


def find_leaks(text: str) -> List[str]:
    """Return seeded terms that appear as whole words in ``text``."""
    leaks = []
    for term in seeded_terms():
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.I):
            leaks.append("<term>")
    return leaks


def test_status_requires_admin_and_returns_aggregates_only(env: Env) -> None:
    """Counts and reasons are shown, no member value is."""
    client, _, _ = env
    assert client.get("/admin/status").status_code == 401
    assert client.get("/admin/status", headers=READER).status_code == 403
    response = client.get("/admin/status", headers=ADMIN)
    data = response.json()
    assert data["counts"]["members"] == 112 and data["counts"]["claims"] == 8
    assert data["not_contactable_by_reason"]["deceased"] == 3
    assert data["not_contactable_by_reason"]["pending_enrollment"] == 4
    assert data["not_contactable_by_reason"]["do_not_contact"] == 16
    assert data["recent_pulls"][0]["status"] == "complete"
    assert find_leaks(response.text) == []


def test_admin_page_loads_without_data_and_has_a_csp(client: TestClient) -> None:
    """The HTML shell needs no key and holds no member data."""
    response = client.get("/admin")
    assert response.status_code == 200 and "Content-Security-Policy" in response.headers
    assert "localStorage" not in response.text and "innerHTML" not in response.text
    assert "15 * 60 * 1000" in response.text
    assert find_leaks(response.text) == []


def test_metrics_need_admin_and_use_route_templates(client: TestClient) -> None:
    """Labels hold the route template, never a member key."""
    client.get(f"/v1/members/{PAGE1_ONLY}", headers=READER)
    assert client.get("/metrics", headers=READER).status_code == 403
    text = client.get("/metrics", headers=ADMIN).text
    assert 'route="/v1/members/{member_key}"' in text
    assert PAGE1_ONLY not in text and "members_total 112" in text


def test_formatter_drops_fields_that_are_not_allow_listed() -> None:
    """A careless extra field never reaches the log line."""
    logger = logging.getLogger("app")
    seen: List[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(JsonFormatter().format(record))

    handler = Capture()
    logger.addHandler(handler)
    previous = logger.level
    logger.setLevel(logging.INFO)
    try:
        log_event(logging.INFO, "probe", first_name="Zelda", member_key="SYN-M-1",
                  counts={"read": 3}, route="/x", error_code=["not", "scalar"])
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)
    line = json.loads(seen[0])
    assert "first_name" not in line and "member_key" not in line
    assert line["counts"] == {"read": 3} and line["route"] == "/x"
    assert line["error_code"] == "[dropped]"


def test_no_seeded_names_or_ids_in_logs_or_error_output(
    env: Env, tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run every flow, including failures, then search all log and error output."""
    client, store, settings = env
    caplog.set_level(logging.DEBUG, logger="app")
    bodies: List[str] = []

    def keep(response: Any) -> Any:
        if response.status_code >= 400:
            bodies.append(response.text)
        return response

    path = f"/v1/members/{PAGE1_ONLY}"
    keep(client.get(path, headers=READER))
    keep(client.get("/v1/members?care_manager=Gomez%20L.&limit=50", headers=READER))
    keep(client.get("/v1/worklist?limit=50", headers=READER))
    stamp = to_iso(utc_now() - timedelta(minutes=1))
    keep(client.post(f"{path}/outcomes", headers=READER, json={"outcome": "reached", "contacted_at": stamp}))
    keep(client.post(f"{path}/outcomes", headers=READER, json={"outcome": "Lucia"}))
    keep(client.post(f"{path}/outcomes", headers=READER, json={"outcome": "reached", "note": "Cordova"}))
    keep(client.get("/v1/members/SYN-M-581163", headers=READER))
    keep(client.post("/v1/members/SYN-M-581163/outcomes", headers=READER, json={"outcome": "reached"}))
    keep(client.get("/v1/members/SYN-M-000000", headers=READER))
    keep(client.get("/v1/members/Lucia%20Cordova", headers=READER))
    keep(client.get("/v1/members?gap=Cordova", headers=READER))
    keep(client.get(path, headers={"Authorization": "Bearer Cordova"}))
    keep(client.post("/admin/ingest", headers=ADMIN))
    keep(client.get("/admin/status", headers=ADMIN))

    page = json.loads((DATA / "members_page_1.json").read_text(encoding="utf-8"))
    page["total_pages"] = 1
    page["data"][0]["last_contact_at"] = "Cordova-garbage"
    run_members_pull(store, settings, "cascadia", [page], utc_now())
    for row in page["data"][:10]:
        row["last_contact_at"] = "garbage"
    run_members_pull(store, settings, "other", [page], utc_now())

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("Cordova Lucia 060892")

    monkeypatch.setattr(store, "get_member", boom)
    keep(client.get(path, headers=READER))

    formatter = JsonFormatter()
    lines = [formatter.format(r) for r in caplog.records if r.name == "app"]
    assert len(lines) > 20
    assert len(bodies) >= 8
    assert any('"alert":"bad_record_threshold"' in line for line in lines)
    assert any('"route":"/v1/members/{member_key}"' in line for line in lines)
    captured = capsys.readouterr()
    everything = "\n".join(lines + bodies + [captured.out, captured.err])
    assert find_leaks(everything) == []
    assert "Cordova" not in everything and "garbage" not in "\n".join(lines)
