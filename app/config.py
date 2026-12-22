"""Runtime settings, read from environment variables.

Nothing here is read at import time, so tests can build ``Settings`` directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, Tuple

# Source priority used to break ties on equal event time (higher wins). Documented in
# ASSUMPTIONS.md (Q1).
DEFAULT_SOURCE_PRIORITY: Dict[str, int] = {
    "outcome_api": 3,
    "member_snapshot": 2,
    "claims_feed": 1,
}


@dataclass(frozen=True)
class ApiKey:
    """One bearer key bound to a tenant and a role."""

    tenant_id: str
    role: str
    actor: str


@dataclass(frozen=True)
class Settings:
    """Service configuration."""

    db_path: str = "state/service.db"
    data_dir: str = "data"
    tenant_id: str = "cascadia"
    seed_on_start: bool = False
    stale_after_minutes: int = 15
    bad_record_threshold: float = 0.05
    source_priority: Dict[str, int] = field(
        default_factory=lambda: dict(DEFAULT_SOURCE_PRIORITY)
    )
    api_keys: Dict[str, ApiKey] = field(default_factory=dict)
    export_token_secret: str = ""
    export_campaign_id: str = "atlasyn-sms-2026-12"
    export_ends_on: str = "2027-01-04"


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean environment variable."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _keys_from_env(tenant_id: str) -> Dict[str, ApiKey]:
    """Build the key table from ``ADMIN_API_KEY`` and ``READER_API_KEY``."""
    pairs: Tuple[Tuple[str, str, str], ...] = (
        ("ADMIN_API_KEY", "admin", "svc-admin"),
        ("READER_API_KEY", "reader", "svc-reader"),
        ("EXPORT_API_KEY", "exporter", "atlasyn-export"),
    )
    keys: Dict[str, ApiKey] = {}
    for env_name, role, actor in pairs:
        value = os.environ.get(env_name, "").strip()
        if value:
            keys[value] = ApiKey(tenant_id=tenant_id, role=role, actor=actor)
    return keys


def load_settings() -> Settings:
    """Create ``Settings`` from the process environment."""
    tenant_id = os.environ.get("TENANT_ID", "cascadia")
    return Settings(
        db_path=os.environ.get("DB_PATH", "state/service.db"),
        data_dir=os.environ.get("DATA_DIR", "data"),
        tenant_id=tenant_id,
        seed_on_start=_env_bool("SEED_ON_START", False),
        stale_after_minutes=int(os.environ.get("STALE_AFTER_MINUTES", "15")),
        bad_record_threshold=float(os.environ.get("BAD_RECORD_THRESHOLD", "0.05")),
        api_keys=_keys_from_env(tenant_id),
        export_token_secret=os.environ.get("EXPORT_TOKEN_SECRET", "").strip(),
        export_campaign_id=os.environ.get("EXPORT_CAMPAIGN_ID", "atlasyn-sms-2026-12").strip(),
        export_ends_on=os.environ.get("EXPORT_CAMPAIGN_ENDS_ON", "2027-01-04").strip(),
    )
