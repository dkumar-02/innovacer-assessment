"""HTTP endpoints. Tenant scope always comes from the authenticated key."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.api.deps import (
    Principal,
    get_settings,
    get_store,
    now_utc,
    require_admin,
    require_reader,
)
from app.api.errors import ApiError
from app.api.views import freshness, member_detail, member_row
from app.clock import to_iso
from app.config import Settings
from app.domain.normalize import clean_str, fold_for_search, parse_timestamp
from app.domain.priority import build_worklist
from app.domain.records import validate_member_key
from app.domain.safety import is_contactable
from app.domain.types import LAST_CONTACT, Candidate, IncomingRecord, RecordError, TimestampError
from app.ingest.apply import apply_incoming
from app.ingest.loader import run_load, table_counts
from app.store.base import MemberStore

router = APIRouter()

OutcomeName = Literal["reached", "voicemail", "no_answer", "wrong_number"]
GapCode = Literal["GSD", "BCS-E", "COL-E"]
RiskName = Literal["Low", "Moderate", "High", "Very High"]
MAX_FUTURE_SKEW = timedelta(minutes=5)
OUTCOME_SOURCE = "outcome_api"


class OutcomeIn(BaseModel):
    """Body of a contact outcome. Free text is not accepted (PHI risk)."""

    model_config = ConfigDict(extra="forbid")

    outcome: OutcomeName
    contacted_at: Optional[str] = None


def _audit(
    store: MemberStore,
    principal: Principal,
    action: str,
    status: int,
    record_id: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    """Write one audit row (who, tenant, action, record id, time). No field values."""
    store.add_audit(principal.tenant_id, principal.actor, action, record_id, detail, status)


def _valid_key(
    raw: str, store: MemberStore, principal: Principal, action: str
) -> str:
    """Validate a path key. A malformed key is reported as not found."""
    try:
        return validate_member_key(raw)
    except RecordError:
        _audit(store, principal, action, 404)
        raise ApiError(404, "not_found") from None


@router.get("/healthz")
def healthz() -> Dict[str, str]:
    """Report that the process is alive. Returns no data."""
    return {"status": "ok"}


@router.get("/readyz")
def readyz(store: MemberStore = Depends(get_store)) -> JSONResponse:
    """Report whether the database answers and the schema is present."""
    if store.ping():
        return JSONResponse({"status": "ready"})
    return JSONResponse({"status": "not_ready"}, status_code=503)


@router.get("/v1/members/{member_key}")
def get_member(
    member_key: str,
    principal: Principal = Depends(require_reader),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Dict[str, Any]:
    """Look up one member by key within the caller's tenant."""
    key = _valid_key(member_key, store, principal, "member_lookup")
    member = store.get_member(principal.tenant_id, key)
    if member is None:
        _audit(store, principal, "member_lookup", 404, key)
        raise ApiError(404, "not_found")
    claims = store.claims_for_member(principal.tenant_id, key)
    outcomes = store.outcomes_for_member(principal.tenant_id, key)
    last, stale = freshness(store, principal.tenant_id, now, settings.stale_after_minutes)
    _audit(store, principal, "member_lookup", 200, key)
    return member_detail(member, claims, outcomes, last, stale)


@router.get("/v1/members")
def search_members(
    care_manager: Optional[str] = Query(default=None, max_length=100),
    risk_level: Optional[RiskName] = None,
    gap: Optional[GapCode] = None,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(require_reader),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Dict[str, Any]:
    """Filter members by care manager, risk level or open gap. Returns lean rows."""
    search = fold_for_search(clean_str(care_manager)) if care_manager else None
    members = store.list_members(
        principal.tenant_id,
        care_manager_search=search,
        risk_level=risk_level,
        gap=gap,
        limit=limit,
        offset=offset,
    )
    last, stale = freshness(store, principal.tenant_id, now, settings.stale_after_minutes)
    _audit(store, principal, "member_search", 200, detail={"count": len(members)})
    return {
        "count": len(members),
        "limit": limit,
        "offset": offset,
        "last_synced_at": last,
        "stale": stale,
        "items": [member_row(m) for m in members],
    }


@router.get("/v1/worklist")
def worklist(
    care_manager: Optional[str] = Query(default=None, max_length=100),
    gap: Optional[GapCode] = None,
    limit: int = Query(default=25, ge=1, le=100),
    principal: Principal = Depends(require_reader),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Dict[str, Any]:
    """Return the prioritised outreach list. Non-contactable members are never included."""
    search = fold_for_search(clean_str(care_manager)) if care_manager else None
    candidates = store.list_members(
        principal.tenant_id,
        care_manager_search=search,
        gap=gap,
        outreach_candidates=True,
        limit=1_000_000,
    )
    rows = build_worklist(candidates, gap=gap, limit=limit)
    last, stale = freshness(store, principal.tenant_id, now, settings.stale_after_minutes)
    _audit(store, principal, "worklist", 200, detail={"count": len(rows)})
    return {"count": len(rows), "last_synced_at": last, "stale": stale, "items": rows}


def _contact_time(raw: Optional[str], now) -> Any:
    """Return the parsed contact time. Defaults to now and rejects far-future values."""
    if raw is None:
        return parse_timestamp(to_iso(now))
    try:
        parsed = parse_timestamp(raw)
    except TimestampError:
        raise ApiError(422, "invalid_contacted_at") from None
    if parsed.utc > now + MAX_FUTURE_SKEW:
        raise ApiError(422, "contacted_at_in_future")
    return parsed


@router.post("/v1/members/{member_key}/outcomes")
def record_outcome(
    member_key: str,
    body: OutcomeIn,
    response: Response,
    principal: Principal = Depends(require_reader),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Dict[str, Any]:
    """Record a contact outcome. Safe to repeat: an identical outcome is stored once."""
    key = _valid_key(member_key, store, principal, "outcome_record")
    member = store.get_member(principal.tenant_id, key)
    if member is None:
        _audit(store, principal, "outcome_record", 404, key)
        raise ApiError(404, "not_found")
    if not is_contactable(member):
        _audit(store, principal, "outcome_record", 409, key)
        raise ApiError(409, "member_not_contactable")
    contact = _contact_time(body.contacted_at, now)
    stamp = to_iso(contact.utc)
    incoming = IncomingRecord(
        member_key=key,
        source=OUTCOME_SOURCE,
        ingest_time=now,
        event_time=contact.utc,
        fields={
            LAST_CONTACT: Candidate(
                (stamp, body.outcome), contact.utc, OUTCOME_SOURCE, contact.tz_assumed
            )
        },
    )
    with store.transaction():
        created = store.add_outcome(
            principal.tenant_id,
            {
                "member_key": key,
                "contacted_at": stamp,
                "outcome": body.outcome,
                "tz_assumed": contact.tz_assumed,
                "recorded_at": to_iso(now),
                "recorded_by": principal.actor,
            },
        )
        apply_incoming(store, principal.tenant_id, incoming, settings.source_priority)
        _audit(store, principal, "outcome_record", 201 if created else 200, key,
               {"created": created})
    response.status_code = 201 if created else 200
    return {
        "member_key": key,
        "outcome": body.outcome,
        "contacted_at": stamp,
        "tz_assumed": contact.tz_assumed,
        "created": created,
    }


@router.post("/admin/ingest")
def admin_ingest(
    request: Request,
    principal: Principal = Depends(require_admin),
    store: MemberStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    now=Depends(now_utc),
) -> Dict[str, Any]:
    """Reload the bundled files. Used to show that a replay changes nothing."""
    lock = request.app.state.ingest_lock
    if not lock.acquire(blocking=False):
        raise ApiError(409, "ingest_in_progress")
    try:
        before = table_counts(store, principal.tenant_id)
        results = run_load(store, settings, tenant_id=principal.tenant_id, ingest_time=now)
        after = table_counts(store, principal.tenant_id)
    finally:
        lock.release()
    _audit(store, principal, "admin_ingest", 200, detail={"pulls": len(results)})
    return {
        "before": before,
        "after": after,
        "pulls": [
            {"source": r.source, "status": r.status, "reason_code": r.reason_code,
             "counts": r.counts}
            for r in results
        ],
    }
