"""Request dependencies: store access and bearer authentication."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from fastapi import Depends, Header, Request

from app.api.errors import ApiError
from app.config import Settings
from app.store.base import MemberStore


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. The tenant comes only from the key, never the request."""

    tenant_id: str
    role: str
    actor: str


def get_store(request: Request) -> MemberStore:
    """Return the application store."""
    return request.app.state.store


def get_settings(request: Request) -> Settings:
    """Return the application settings."""
    return request.app.state.settings


def now_utc(request: Request) -> datetime:
    """Return the current time from the application clock (injectable in tests)."""
    return request.app.state.clock()


def get_principal(
    request: Request, authorization: Optional[str] = Header(default=None)
) -> Principal:
    """Authenticate a bearer token.

    Raises:
        ApiError: 401 when the header is missing or the key is unknown.
    """
    if not authorization:
        raise ApiError(401, "unauthorized")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "unauthorized")
    presented = token.strip().encode("utf-8")
    match = None
    for key, info in request.app.state.settings.api_keys.items():
        if hmac.compare_digest(presented, key.encode("utf-8")):
            match = info
    if match is None:
        raise ApiError(401, "unauthorized")
    principal = Principal(match.tenant_id, match.role, match.actor)
    request.state.principal = principal
    return principal


def require_reader(principal: Principal = Depends(get_principal)) -> Principal:
    """Allow ``reader`` and ``admin``. The export-only role is refused.

    Raises:
        ApiError: 403 for any other role.
    """
    if principal.role not in ("reader", "admin"):
        raise ApiError(403, "forbidden")
    return principal


def require_exporter(principal: Principal = Depends(get_principal)) -> Principal:
    """Allow ``exporter`` and ``admin`` (the download-only vendor key and the operator).

    Raises:
        ApiError: 403 for any other role.
    """
    if principal.role not in ("exporter", "admin"):
        raise ApiError(403, "forbidden")
    return principal


def require_admin(principal: Principal = Depends(get_principal)) -> Principal:
    """Allow ``admin`` only.

    Raises:
        ApiError: 403 for any other role.
    """
    if principal.role != "admin":
        raise ApiError(403, "forbidden")
    return principal
