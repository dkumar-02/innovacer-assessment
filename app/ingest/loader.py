"""Load the exported member pages and claims into the store.

A load is two pulls: ``member_snapshot`` (one page per file) and ``claims_feed``. Each
page commits in its own transaction together with its checkpoint. Replays change nothing.
"""

from __future__ import annotations

import glob
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.clock import utc_now
from app.config import Settings
from app.domain.normalize import parse_date
from app.domain.records import extract_safe_values, parse_claim, parse_member_record
from app.domain.types import IncomingRecord, RecordError, TimestampError
from app.ingest.apply import apply_claim, apply_incoming
from app.obs import alert, log_event
from app.store.base import MemberStore, StoreError

SOURCE_MEMBERS = "member_snapshot"
SOURCE_CLAIMS = "claims_feed"
CLAIMS_FILE = "recent_claims.json"
MEMBER_GLOB = "members_page_*.json"


class LoadError(Exception):
    """A pull cannot run. Carries a fixed code and never any file content."""

    def __init__(self, code: str) -> None:
        """Create the error with a fixed code."""
        super().__init__(code)
        self.code = code


@dataclass
class PullResult:
    """Summary of one pull."""

    pull_id: str
    source: str
    status: str
    reason_code: Optional[str]
    counts: Dict[str, int] = field(default_factory=dict)


@dataclass
class ParsedRow:
    """One validated source row."""

    position: str
    incoming: Optional[IncomingRecord] = None
    error: Optional[str] = None
    safe_only: Optional[IncomingRecord] = None


def _read_json(path: str) -> Dict[str, Any]:
    """Read a UTF-8 JSON object from disk."""
    try:
        with open(path, "rb") as handle:
            payload = json.loads(handle.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        raise LoadError("FILE_ERROR") from None
    except ValueError:
        raise LoadError("BAD_JSON") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise LoadError("BAD_PAGE")
    return payload


def _error_code(exc: BaseException) -> str:
    """Return a PHI-free code for an unexpected exception."""
    if isinstance(exc, (StoreError, LoadError)):
        return str(exc.code).upper()
    return "UNEXPECTED_ERROR"


def _new_counts() -> Dict[str, int]:
    """Return zeroed pull counters."""
    return {
        "read": 0,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "quarantined": 0,
        "safety_conflicts_ignored": 0,
        "pages_committed": 0,
    }


def _parse_member_pages(
    payloads: List[Dict[str, Any]], ingest_time: datetime
) -> List[Tuple[int, List[ParsedRow]]]:
    """Validate every member row of every page without touching the store."""
    pages: List[Tuple[int, List[ParsedRow]]] = []
    for order, payload in enumerate(payloads, start=1):
        try:
            snapshot = parse_date(payload.get("snapshot_date"))
        except TimestampError:
            raise LoadError("BAD_SNAPSHOT_DATE") from None
        page_no = payload.get("page") if isinstance(payload.get("page"), int) else order
        rows: List[ParsedRow] = []
        for index, raw in enumerate(payload["data"]):
            position = f"p{page_no}:r{index}"
            try:
                incoming = parse_member_record(
                    raw, source=SOURCE_MEMBERS, snapshot_time=snapshot, ingest_time=ingest_time
                )
                rows.append(ParsedRow(position, incoming=incoming))
            except RecordError as exc:
                safe = extract_safe_values(
                    raw, source=SOURCE_MEMBERS, snapshot_time=snapshot, ingest_time=ingest_time
                )
                rows.append(ParsedRow(position, error=exc.code, safe_only=safe))
        pages.append((page_no, rows))
    return pages


def _is_suspect(bad: int, total: int, threshold: float) -> bool:
    """Return True when the share of bad rows exceeds the threshold."""
    return total > 0 and (bad / total) > threshold


def _finish(
    store: MemberStore, pull_id: str, source: str, tenant_id: str, status: str,
    counts: Dict[str, int], reason: Optional[str],
) -> PullResult:
    """Write the final pull status, log it, and alert on non-complete outcomes."""
    store.finish_pull(pull_id, status, counts, reason)
    log_event(logging.INFO, "pull_finished", pull_id=pull_id, tenant_id=tenant_id,
              source=source, status=status, counts=counts, reason_code=reason)
    if status in ("failed", "partial"):
        alert("pull_failed", pull_id=pull_id, tenant_id=tenant_id, source=source,
              reason_code=reason, counts=counts)
    return PullResult(pull_id, source, status, reason, counts)


def _write_dead_letters(
    store: MemberStore, tenant_id: str, pull_id: str, source: str, rows: List[ParsedRow]
) -> int:
    """Store a marker for each bad row. Returns how many were written."""
    written = 0
    for row in rows:
        if row.error:
            store.add_dead_letter(tenant_id, pull_id, source, row.position, row.error)
            written += 1
    return written


def run_members_pull(
    store: MemberStore, settings: Settings, tenant_id: str,
    payloads: List[Dict[str, Any]], ingest_time: datetime,
) -> PullResult:
    """Run the member snapshot pull over already-read pages."""
    pull_id = store.start_pull(tenant_id, SOURCE_MEMBERS)
    counts = _new_counts()
    try:
        pages = _parse_member_pages(payloads, ingest_time)
        all_rows = [row for _, rows in pages for row in rows]
        bad = sum(1 for row in all_rows if row.error)
        counts["read"] = len(all_rows)
        if _is_suspect(bad, len(all_rows), settings.bad_record_threshold):
            counts["quarantined"] = _write_dead_letters(
                store, tenant_id, pull_id, SOURCE_MEMBERS, all_rows)
            alert("bad_record_threshold", pull_id=pull_id, tenant_id=tenant_id,
                  counts={"read": len(all_rows), "bad": bad})
            return _finish(store, pull_id, SOURCE_MEMBERS, tenant_id, "failed", counts,
                           "BAD_RECORD_THRESHOLD")
        for page_no, rows in pages:
            _apply_member_page(store, settings, tenant_id, pull_id, page_no, rows, counts)
            counts["pages_committed"] += 1
        expected = payloads[0].get("total_pages") if payloads else None
        if isinstance(expected, int) and len(payloads) < expected:
            return _finish(store, pull_id, SOURCE_MEMBERS, tenant_id, "partial", counts,
                           "PAGES_MISSING")
        return _finish(store, pull_id, SOURCE_MEMBERS, tenant_id, "complete", counts, None)
    except Exception as exc:  # noqa: BLE001 - reported by code only, never by message
        status = "partial" if counts["pages_committed"] else "failed"
        return _finish(store, pull_id, SOURCE_MEMBERS, tenant_id, status, counts,
                       _error_code(exc))


def _apply_member_page(
    store: MemberStore, settings: Settings, tenant_id: str, pull_id: str,
    page_no: int, rows: List[ParsedRow], counts: Dict[str, int],
) -> None:
    """Apply one page and its checkpoint in a single transaction."""
    page_counts = {"created": 0, "updated": 0, "unchanged": 0, "quarantined": 0,
                   "safety_conflicts_ignored": 0}
    with store.transaction():
        for row in rows:
            if row.incoming is not None:
                result = apply_incoming(store, tenant_id, row.incoming, settings.source_priority)
                page_counts["safety_conflicts_ignored"] += result.safety_conflicts
                if result.is_noop:
                    page_counts["unchanged"] += 1
                else:
                    page_counts["created" if result.created else "updated"] += 1
                continue
            store.add_dead_letter(tenant_id, pull_id, SOURCE_MEMBERS, row.position,
                                  row.error or "BAD_STRUCTURE")
            page_counts["quarantined"] += 1
            if row.safe_only is not None and store.get_member(tenant_id, row.safe_only.member_key):
                safe = apply_incoming(store, tenant_id, row.safe_only, settings.source_priority)
                page_counts["safety_conflicts_ignored"] += safe.safety_conflicts
        store.set_checkpoint(pull_id, page_no)
    for name, value in page_counts.items():
        counts[name] += value


def run_claims_pull(
    store: MemberStore, settings: Settings, tenant_id: str, payload: Dict[str, Any],
) -> PullResult:
    """Run the claims pull over an already-read file."""
    pull_id = store.start_pull(tenant_id, SOURCE_CLAIMS)
    counts = {"read": 0, "applied": 0, "unchanged": 0, "quarantined": 0, "member_updated": 0,
              "unmatched": 0, "pages_committed": 0}
    try:
        parsed: List[Tuple[str, Optional[Dict[str, Any]], Optional[str]]] = []
        for index, raw in enumerate(payload["data"]):
            try:
                parsed.append((f"p1:r{index}", parse_claim(raw), None))
            except RecordError as exc:
                parsed.append((f"p1:r{index}", None, exc.code))
        bad = sum(1 for _, _, err in parsed if err)
        counts["read"] = len(parsed)
        if _is_suspect(bad, len(parsed), settings.bad_record_threshold):
            for position, _, err in parsed:
                if err:
                    store.add_dead_letter(tenant_id, pull_id, SOURCE_CLAIMS, position, err)
            counts["quarantined"] = bad
            alert("bad_record_threshold", pull_id=pull_id, tenant_id=tenant_id,
                  counts={"read": len(parsed), "bad": bad})
            return _finish(store, pull_id, SOURCE_CLAIMS, tenant_id, "failed", counts,
                           "BAD_RECORD_THRESHOLD")
        with store.transaction():
            for position, claim, err in parsed:
                if claim is None:
                    store.add_dead_letter(tenant_id, pull_id, SOURCE_CLAIMS, position,
                                          err or "BAD_STRUCTURE")
                    counts["quarantined"] += 1
                    continue
                changed, member_changed = apply_claim(store, tenant_id, claim)
                counts["applied" if changed else "unchanged"] += 1
                counts["member_updated"] += int(member_changed)
            store.set_checkpoint(pull_id, 1)
            counts["pages_committed"] = 1
        counts["unmatched"] = store.count_unmatched_claims(tenant_id)
        return _finish(store, pull_id, SOURCE_CLAIMS, tenant_id, "complete", counts, None)
    except Exception as exc:  # noqa: BLE001 - reported by code only, never by message
        return _finish(store, pull_id, SOURCE_CLAIMS, tenant_id, "failed", counts,
                       _error_code(exc))


def _failed_pull(store: MemberStore, tenant_id: str, source: str, code: str) -> PullResult:
    """Record a pull that could not start (for example a missing file)."""
    pull_id = store.start_pull(tenant_id, source)
    return _finish(store, pull_id, source, tenant_id, "failed", {}, code)


def run_load(
    store: MemberStore,
    settings: Settings,
    *,
    data_dir: Optional[str] = None,
    tenant_id: Optional[str] = None,
    ingest_time: Optional[datetime] = None,
) -> List[PullResult]:
    """Load all member pages, then the claims file. Returns one result per pull."""
    directory = data_dir or settings.data_dir
    tenant = tenant_id or settings.tenant_id
    now = ingest_time or utc_now()
    results: List[PullResult] = []

    try:
        files = sorted(glob.glob(os.path.join(directory, MEMBER_GLOB)))
        if not files:
            raise LoadError("NO_INPUT")
        payloads = [_read_json(path) for path in files]
        payloads.sort(key=lambda p: p.get("page") if isinstance(p.get("page"), int) else 0)
        results.append(run_members_pull(store, settings, tenant, payloads, now))
    except LoadError as exc:
        results.append(_failed_pull(store, tenant, SOURCE_MEMBERS, exc.code))

    try:
        claims = _read_json(os.path.join(directory, CLAIMS_FILE))
        results.append(run_claims_pull(store, settings, tenant, claims))
    except LoadError as exc:
        results.append(_failed_pull(store, tenant, SOURCE_CLAIMS, exc.code))
    return results


def seed_if_empty(store: MemberStore, settings: Settings) -> Optional[List[PullResult]]:
    """Load the bundled files when the tenant has no members. Returns None when skipped."""
    if store.count_members(settings.tenant_id) > 0:
        return None
    return run_load(store, settings)


def table_counts(store: MemberStore, tenant_id: str) -> Dict[str, int]:
    """Return row counts used to show that a replay changed nothing."""
    return {
        "members": store.count_members(tenant_id),
        "claims": store.count_claims(tenant_id),
        "outcomes": store.count_outcomes(tenant_id),
        "unmatched_claims": store.count_unmatched_claims(tenant_id),
    }
