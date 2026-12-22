"""Apply merged records and claims to the store. Shared by ingest and the outcome API."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

from app.domain.merge import merge_record, refresh_derived
from app.domain.types import IncomingRecord, MergeResult
from app.store.base import MemberStore, StoreError


def apply_incoming(
    store: MemberStore, tenant_id: str, incoming: IncomingRecord, priority: Mapping[str, int]
) -> MergeResult:
    """Merge an incoming record into the stored golden record and write it if it changed.

    Call inside ``store.transaction()`` so the read and the write are atomic.

    Raises:
        StoreError: ``concurrent_update`` when another writer changed the row first.
    """
    stored = store.get_member(tenant_id, incoming.member_key)
    claims = store.claims_for_member(tenant_id, incoming.member_key)
    result = merge_record(stored, incoming, claims, priority)
    if result.is_noop:
        return result
    expected = stored["record_version"] if stored else None
    if not store.upsert_member_if_newer(tenant_id, result.member, expected):
        raise StoreError("concurrent_update")
    return result


def apply_claim(store: MemberStore, tenant_id: str, claim: Dict[str, Any]) -> Tuple[bool, bool]:
    """Store a claim and refresh the member's open gaps if the member exists.

    Returns:
        ``(claim_changed, member_changed)``.
    """
    claim_changed = store.upsert_claim(tenant_id, claim)
    if not claim_changed:
        return False, False
    member = store.get_member(tenant_id, claim["member_key"])
    if member is None:
        return True, False
    claims = store.claims_for_member(tenant_id, claim["member_key"])
    if not refresh_derived(member, claims):
        return True, False
    if not store.upsert_member_if_newer(tenant_id, member, member["record_version"]):
        raise StoreError("concurrent_update")
    return True, True
