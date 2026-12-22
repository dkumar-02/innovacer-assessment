"""Vendor SMS export endpoint and the internal token lookup."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Response

from app.api.deps import (
    Principal,
    get_settings,
    get_store,
    now_utc,
    require_admin,
    require_exporter,
)
from app.api.errors import ApiError
from app.api.views import freshness
from app.config import Settings
from app.domain.export import build_export, content_sha256, render_csv
from app.store.base import MemberStore

router = APIRouter()

MEMBER_SOURCE = "member_snapshot"


def _check_campaign(campaign_id: str, settings: Settings, now: Any) -> None:
    """Reject an unknown campaign, a missing secret, or a campaign past its end date."""
    if campaign_id != settings.export_campaign_id:
        raise ApiError(404, "not_found")
    if not settings.export_token_secret:
        raise ApiError(503, "export_not_configured")
    if now.date().isoformat() > settings.export_ends_on:
        raise ApiError(410, "campaign_closed")


def _require_verified_member_data(store: MemberStore, tenant_id: str) -> None:
    """Refuse to export unless the latest member sync finished completely.

    Opt-out and deceased status come from that sync. If the latest one failed, is partial or
    still running, those flags may be missing updates, so the export fails closed.
    """
    latest = next(
        (p for p in store.recent_pulls(tenant_id, 50) if p["source"] == MEMBER_SOURCE), None
    )
    if latest is None or latest["status"] != "complete":
        raise ApiError(503, "member_data_unverified")


@router.get("/v1/exports/sms/{campaign_id}.csv")
def export_sms(
    campaign_id: str,
    principal: Principal = Depends(require_exporter),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Response:
    """Return the Atlasyn bulk SMS file as CSV.

    Eligibility is recomputed from the current golden records on every pull, so a member
    who opted out, died, or lost an open gap since yesterday is gone from today's file.
    """
    _check_campaign(campaign_id, settings, now)
    tenant = principal.tenant_id
    _require_verified_member_data(store, tenant)
    members = store.list_members(tenant, limit=1_000_000)
    built = build_export(members, settings.export_token_secret, tenant, campaign_id)
    body = render_csv(built.rows)
    digest = content_sha256(body)
    store.record_export_tokens(tenant, campaign_id, built.pairs)
    last, stale = freshness(store, tenant, now, settings.stale_after_minutes)
    store.add_audit(
        tenant,
        principal.actor,
        "export_sms",
        None,
        {
            "campaign": campaign_id,
            "rows": len(built.rows),
            "excluded": built.excluded,
            "stale": stale,
            "sha256": digest,
        },
        200,
    )
    headers = {
        "Content-Disposition": f'attachment; filename="{campaign_id}.csv"',
        "X-Row-Count": str(len(built.rows)),
        "X-Content-SHA256": digest,
        "X-Data-Last-Synced-At": last or "",
        "X-Data-Stale": "true" if stale else "false",
    }
    if stale:
        headers["X-Data-Warning"] = "member data is older than the freshness threshold"
    return Response(content=body, media_type="text/csv; charset=utf-8", headers=headers)


@router.get("/admin/exports/{campaign_id}/tokens/{token}")
def resolve_token(
    campaign_id: str,
    token: str,
    principal: Principal = Depends(require_admin),
    store: MemberStore = Depends(get_store),
) -> Dict[str, Any]:
    """Link a vendor row back to a member. Internal use only: the vendor never sees this."""
    member_key = store.member_for_token(principal.tenant_id, campaign_id, token)
    if member_key is None:
        store.add_audit(principal.tenant_id, principal.actor, "export_token_lookup", None,
                        {"found": False}, 404)
        raise ApiError(404, "not_found")
    store.add_audit(principal.tenant_id, principal.actor, "export_token_lookup", member_key,
                    {"found": True}, 200)
    return {"campaign_id": campaign_id, "token": token, "member_key": member_key}
