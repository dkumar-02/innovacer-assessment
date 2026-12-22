"""Shared fixtures: a seeded app with two tenants and three keys."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
from fastapi.testclient import TestClient

from app.clock import utc_now
from app.config import ApiKey, Settings
from app.ingest.loader import run_load, run_members_pull
from app.main import create_app
from app.store.sqlite import SqliteMemberStore

DATA = Path(__file__).resolve().parent.parent / "data"
ADMIN = {"Authorization": "Bearer admin-test-key"}
READER = {"Authorization": "Bearer reader-test-key"}
OTHER = {"Authorization": "Bearer other-test-key"}
EXPORTER = {"Authorization": "Bearer export-test-key"}


def make_settings(db_path: str) -> Settings:
    """Build settings with test keys for two tenants and the export-only key."""
    return Settings(
        db_path=db_path,
        data_dir=str(DATA),
        api_keys={
            "admin-test-key": ApiKey("cascadia", "admin", "test-admin"),
            "reader-test-key": ApiKey("cascadia", "reader", "test-reader"),
            "other-test-key": ApiKey("other", "reader", "other-reader"),
            "export-test-key": ApiKey("cascadia", "exporter", "test-exporter"),
        },
        export_token_secret="test-secret-value",
        export_ends_on="2099-12-31",
    )


@pytest.fixture()
def env(tmp_path: Path) -> Tuple[TestClient, SqliteMemberStore, Settings]:
    """Return a client, its store and settings, with both tenants loaded."""
    settings = make_settings(str(tmp_path / "api.db"))
    store = SqliteMemberStore(settings.db_path)
    store.init_schema()
    run_load(store, settings)
    page2 = json.loads((DATA / "members_page_2.json").read_text(encoding="utf-8"))
    page2["total_pages"] = 1
    run_members_pull(store, settings, "other", [page2], utc_now())
    client = TestClient(create_app(settings, store=store), raise_server_exceptions=False)
    return client, store, settings


@pytest.fixture()
def client(env: Tuple[TestClient, SqliteMemberStore, Settings]) -> TestClient:
    """Return just the client."""
    return env[0]


def first_key(store: SqliteMemberStore, **match: Any) -> str:
    """Return the key of the first cascadia member matching all given column values."""
    for member in store.list_members("cascadia", limit=1000):
        if all(member[k] == v for k, v in match.items()):
            return member["member_key"]
    raise AssertionError("no matching member")


def body_text(response: Any) -> str:
    """Return a response body as text."""
    return json.dumps(response.json())
