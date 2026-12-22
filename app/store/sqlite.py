"""SQLite implementation of ``MemberStore``.

This is the only module that imports ``sqlite3``. All SQL is parameterized and every query
carries a tenant predicate.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from app.clock import utc_now, utc_now_iso
from app.store.base import (
    BOOL_FIELDS,
    JSON_FIELDS,
    MEMBER_FIELDS,
    PULL_STATUSES,
    Member,
    Row,
    StoreError,
)

SCHEMA_VERSION = 1
_SCHEMA_PATH = Path(__file__).with_name("schema.sql")
_SAFETY_FLAGS = {"do_not_contact", "deceased"}
_MEMBER_COLUMNS = ", ".join(MEMBER_FIELDS)


def _to_db(field: str, value: Any) -> Any:
    """Convert a member value to its stored form."""
    if field in JSON_FIELDS:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    if field in BOOL_FIELDS:
        return None if value is None else int(bool(value))
    return value


def _from_db(field: str, value: Any) -> Any:
    """Convert a stored value back to its Python form."""
    if field in JSON_FIELDS:
        return json.loads(value) if value is not None else None
    if field in BOOL_FIELDS:
        return None if value is None else bool(value)
    return value


def _member_from_row(row: sqlite3.Row) -> Member:
    """Build a member dict from a database row."""
    member = {name: _from_db(name, row[name]) for name in MEMBER_FIELDS}
    member["record_version"] = row["record_version"]
    member["created_at"] = row["created_at"]
    member["updated_at"] = row["updated_at"]
    return member


class SqliteMemberStore:
    """``MemberStore`` backed by a single SQLite file."""

    def __init__(self, db_path: str) -> None:
        """Remember the database path. Call ``init_schema`` before use."""
        self._path = db_path
        self._local = threading.local()
        parent = os.path.dirname(os.path.abspath(db_path))
        os.makedirs(parent, exist_ok=True)

    # ------------------------------------------------------------------ plumbing
    def _open(self) -> sqlite3.Connection:
        """Open a configured connection."""
        try:
            conn = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            raise StoreError("db_open_failed") from None
        return conn

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """Yield the transaction connection, or a short-lived one."""
        current = getattr(self._local, "conn", None)
        if current is not None:
            yield current
            return
        conn = self._open()
        try:
            yield conn
        finally:
            conn.close()

    def _exec(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a write statement and return the affected row count."""
        with self._conn() as conn:
            try:
                return conn.execute(sql, params).rowcount
            except sqlite3.Error:
                raise StoreError("db_write_failed") from None

    def _all(self, sql: str, params: Sequence[Any] = ()) -> List[sqlite3.Row]:
        """Run a read statement and return all rows."""
        with self._conn() as conn:
            try:
                return conn.execute(sql, params).fetchall()
            except sqlite3.Error:
                raise StoreError("db_read_failed") from None

    def _one(self, sql: str, params: Sequence[Any] = ()) -> Optional[sqlite3.Row]:
        """Run a read statement and return the first row or None."""
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def _count(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a ``COUNT`` query."""
        row = self._one(sql, params)
        return int(row[0]) if row else 0

    @contextmanager
    def transaction(self) -> Iterator["SqliteMemberStore"]:
        """Run the enclosed calls in one ``BEGIN IMMEDIATE`` transaction."""
        if getattr(self._local, "conn", None) is not None:
            yield self
            return
        conn = self._open()
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error:
            conn.close()
            raise StoreError("db_begin_failed") from None
        self._local.conn = conn
        try:
            yield self
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            self._local.conn = None
            conn.close()

    # ------------------------------------------------------------------ schema
    def init_schema(self) -> None:
        """Create tables if missing and set WAL mode."""
        script = _SCHEMA_PATH.read_text(encoding="utf-8")
        conn = self._open()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(script)
            row = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()
            if row[0] == 0:
                conn.execute(
                    "INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,)
                )
        except sqlite3.Error:
            raise StoreError("schema_init_failed") from None
        finally:
            conn.close()

    def ping(self) -> bool:
        """Return True when the schema version row can be read."""
        try:
            row = self._one("SELECT version FROM schema_version")
        except StoreError:
            return False
        return row is not None and int(row[0]) == SCHEMA_VERSION

    # ------------------------------------------------------------------ members
    def get_member(self, tenant_id: str, member_key: str) -> Optional[Member]:
        """Return the golden record or None."""
        row = self._one(
            f"SELECT {_MEMBER_COLUMNS}, record_version, created_at, updated_at "
            "FROM golden_member WHERE tenant_id = ? AND member_key = ?",
            (tenant_id, member_key),
        )
        return _member_from_row(row) if row else None

    def list_members(
        self,
        tenant_id: str,
        *,
        care_manager_search: Optional[str] = None,
        risk_level: Optional[str] = None,
        gap: Optional[str] = None,
        outreach_candidates: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> List[Member]:
        """Return members ordered by ``member_key`` (filters are ANDed)."""
        clauses = ["tenant_id = ?"]
        params: List[Any] = [tenant_id]
        if care_manager_search is not None:
            clauses.append("care_manager_search = ?")
            params.append(care_manager_search)
        if risk_level is not None:
            clauses.append("risk_level = ?")
            params.append(risk_level)
        if gap is not None:
            clauses.append("open_gaps LIKE ?")
            params.append('%"' + gap.replace("%", "").replace("_", "") + '"%')
        if outreach_candidates:
            clauses.append(
                "deceased = 0 AND do_not_contact = 0 AND enrollment_status = 'active'"
            )
        sql = (
            f"SELECT {_MEMBER_COLUMNS}, record_version, created_at, updated_at "
            f"FROM golden_member WHERE {' AND '.join(clauses)} "
            "ORDER BY member_key LIMIT ? OFFSET ?"
        )
        rows = self._all(sql, (*params, int(limit), int(offset)))
        return [_member_from_row(row) for row in rows]

    def count_members(self, tenant_id: str) -> int:
        """Return the number of golden records."""
        return self._count(
            "SELECT COUNT(*) FROM golden_member WHERE tenant_id = ?", (tenant_id,)
        )

    def upsert_member_if_newer(
        self, tenant_id: str, member: Member, expected_version: Optional[int]
    ) -> bool:
        """Insert or update with optimistic version check. False on a lost race."""
        now = utc_now_iso()
        values = [_to_db(name, member.get(name)) for name in MEMBER_FIELDS]
        if expected_version is None:
            placeholders = ", ".join("?" for _ in MEMBER_FIELDS)
            sql = (
                f"INSERT INTO golden_member (tenant_id, {_MEMBER_COLUMNS}, "
                "record_version, created_at, updated_at) "
                f"VALUES (?, {placeholders}, 1, ?, ?) "
                "ON CONFLICT (tenant_id, member_key) DO NOTHING"
            )
            return self._exec(sql, (tenant_id, *values, now, now)) == 1
        assignments = ", ".join(f"{name} = ?" for name in MEMBER_FIELDS)
        sql = (
            f"UPDATE golden_member SET {assignments}, record_version = record_version + 1, "
            "updated_at = ? WHERE tenant_id = ? AND member_key = ? AND record_version = ?"
        )
        params = (*values, now, tenant_id, member["member_key"], expected_version)
        return self._exec(sql, params) == 1

    def reverse_safety_flag(
        self,
        tenant_id: str,
        member_key: str,
        flag: str,
        approved_by: str,
        reason_code: str,
    ) -> bool:
        """Clear a sticky safety flag and write an audit row in one transaction."""
        if flag not in _SAFETY_FLAGS:
            raise StoreError("invalid_flag")
        if not approved_by.strip() or not reason_code.strip():
            raise StoreError("approval_required")
        with self.transaction():
            sql = (
                f"UPDATE golden_member SET {flag} = 0, "
                "record_version = record_version + 1, updated_at = ? "
                "WHERE tenant_id = ? AND member_key = ?"
            )
            changed = self._exec(sql, (utc_now_iso(), tenant_id, member_key)) == 1
            if changed:
                self.add_audit(
                    tenant_id,
                    approved_by,
                    "safety_reversal",
                    member_key,
                    {"flag": flag, "reason_code": reason_code},
                )
            return changed

    # ------------------------------------------------------------------ claims
    def upsert_claim(self, tenant_id: str, claim: Row) -> bool:
        """Insert a claim, or replace it when the incoming one has a newer receipt."""
        sql = (
            "INSERT INTO claim_event (tenant_id, member_key, code, service_date, "
            "received_date, note, content_hash) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (tenant_id, member_key, code, service_date) DO UPDATE SET "
            "received_date = excluded.received_date, note = excluded.note, "
            "content_hash = excluded.content_hash "
            "WHERE excluded.received_date > claim_event.received_date "
            "OR (excluded.received_date = claim_event.received_date "
            "AND excluded.content_hash > claim_event.content_hash)"
        )
        params = (
            tenant_id,
            claim["member_key"],
            claim["code"],
            claim["service_date"],
            claim["received_date"],
            claim["note"],
            claim["content_hash"],
        )
        return self._exec(sql, params) > 0

    def claims_for_member(self, tenant_id: str, member_key: str) -> List[Row]:
        """Return all claims for a member, oldest service first."""
        rows = self._all(
            "SELECT member_key, code, service_date, received_date, note, content_hash "
            "FROM claim_event WHERE tenant_id = ? AND member_key = ? "
            "ORDER BY service_date, code",
            (tenant_id, member_key),
        )
        return [dict(row) for row in rows]

    def count_claims(self, tenant_id: str) -> int:
        """Return the number of claims."""
        return self._count(
            "SELECT COUNT(*) FROM claim_event WHERE tenant_id = ?", (tenant_id,)
        )

    def count_unmatched_claims(self, tenant_id: str) -> int:
        """Return claims whose member is not loaded."""
        return self._count(
            "SELECT COUNT(*) FROM claim_event c WHERE c.tenant_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM golden_member g WHERE g.tenant_id = c.tenant_id "
            "AND g.member_key = c.member_key)",
            (tenant_id,),
        )

    # ------------------------------------------------------------------ outcomes
    def add_outcome(self, tenant_id: str, outcome: Row) -> bool:
        """Insert an outcome. False when an identical one already exists."""
        sql = (
            "INSERT INTO contact_outcome (tenant_id, member_key, contacted_at, outcome, "
            "tz_assumed, recorded_at, recorded_by) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (tenant_id, member_key, contacted_at, outcome) DO NOTHING"
        )
        params = (
            tenant_id,
            outcome["member_key"],
            outcome["contacted_at"],
            outcome["outcome"],
            int(bool(outcome.get("tz_assumed", False))),
            outcome.get("recorded_at") or utc_now_iso(),
            outcome["recorded_by"],
        )
        return self._exec(sql, params) == 1

    def outcomes_for_member(self, tenant_id: str, member_key: str) -> List[Row]:
        """Return a member's outcomes, newest first."""
        rows = self._all(
            "SELECT member_key, contacted_at, outcome, tz_assumed, recorded_at, recorded_by "
            "FROM contact_outcome WHERE tenant_id = ? AND member_key = ? "
            "ORDER BY contacted_at DESC",
            (tenant_id, member_key),
        )
        return [dict(row) for row in rows]

    def count_outcomes(self, tenant_id: str) -> int:
        """Return the number of outcomes."""
        return self._count(
            "SELECT COUNT(*) FROM contact_outcome WHERE tenant_id = ?", (tenant_id,)
        )

    # ------------------------------------------------------------------ pulls
    def start_pull(self, tenant_id: str, source: str) -> str:
        """Create a pull in status ``running``."""
        pull_id = uuid.uuid4().hex
        started = utc_now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self._exec(
            "INSERT INTO pull_run (pull_id, tenant_id, source, status, started_at) "
            "VALUES (?, ?, ?, 'running', ?)",
            (pull_id, tenant_id, source, started),
        )
        return pull_id

    def finish_pull(
        self,
        pull_id: str,
        status: str,
        counts: Dict[str, int],
        reason_code: Optional[str] = None,
    ) -> None:
        """Set the final status, counts and finish time of a pull."""
        if status not in PULL_STATUSES:
            raise StoreError("invalid_status")
        self._exec(
            "UPDATE pull_run SET status = ?, counts = ?, reason_code = ?, finished_at = ? "
            "WHERE pull_id = ?",
            (status, json.dumps(counts, sort_keys=True), reason_code, utc_now_iso(), pull_id),
        )

    def set_checkpoint(self, pull_id: str, page: int) -> None:
        """Record that a page was committed (idempotent)."""
        self._exec(
            "INSERT INTO pull_checkpoint (pull_id, page, committed_at) VALUES (?, ?, ?) "
            "ON CONFLICT (pull_id, page) DO NOTHING",
            (pull_id, page, utc_now_iso()),
        )

    def get_checkpoint(self, pull_id: str) -> Optional[int]:
        """Return the highest committed page of a pull, or None."""
        row = self._one("SELECT MAX(page) FROM pull_checkpoint WHERE pull_id = ?", (pull_id,))
        return int(row[0]) if row and row[0] is not None else None

    def last_complete_pull_at(self, tenant_id: str, source: Optional[str] = None) -> Optional[str]:
        """Return the finish time of the latest complete pull (optionally for one source)."""
        sql = "SELECT MAX(finished_at) FROM pull_run WHERE tenant_id = ? AND status = 'complete'"
        params: List[Any] = [tenant_id]
        if source is not None:
            sql += " AND source = ?"
            params.append(source)
        row = self._one(sql, params)
        return row[0] if row and row[0] else None

    def recent_pulls(self, tenant_id: str, limit: int = 10) -> List[Row]:
        """Return the latest pulls, newest first."""
        rows = self._all(
            "SELECT pull_id, source, status, counts, reason_code, started_at, finished_at "
            "FROM pull_run WHERE tenant_id = ? ORDER BY started_at DESC, pull_id DESC LIMIT ?",
            (tenant_id, int(limit)),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["counts"] = json.loads(item["counts"])
            result.append(item)
        return result

    # ------------------------------------------------------------------ dead letter
    def add_dead_letter(
        self, tenant_id: str, pull_id: str, source: str, position: str, error_code: str
    ) -> None:
        """Store a quarantine marker (no record content)."""
        self._exec(
            "INSERT INTO dead_letter (tenant_id, pull_id, source, position, error_code, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (tenant_id, pull_id, source, position, error_code, utc_now_iso()),
        )

    def dead_letter_counts(self, tenant_id: str) -> Dict[str, int]:
        """Return dead-letter counts by error code."""
        rows = self._all(
            "SELECT error_code, COUNT(*) AS n FROM dead_letter WHERE tenant_id = ? "
            "GROUP BY error_code ORDER BY error_code",
            (tenant_id,),
        )
        return {row["error_code"]: int(row["n"]) for row in rows}

    # ------------------------------------------------------------------ export tokens
    def record_export_tokens(
        self, tenant_id: str, campaign_id: str, pairs: List[Tuple[str, str]]
    ) -> int:
        """Save token pairs, ignoring ones that already exist. Returns the new count."""
        saved = 0
        now = utc_now_iso()
        with self.transaction():
            for token, member_key in pairs:
                saved += self._exec(
                    "INSERT INTO export_token (tenant_id, campaign_id, token, member_key, "
                    "first_issued_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (tenant_id, campaign_id, token, member_key, now),
                )
        return saved

    def member_for_token(
        self, tenant_id: str, campaign_id: str, token: str
    ) -> Optional[str]:
        """Return the member key a token was issued for, or None."""
        row = self._one(
            "SELECT member_key FROM export_token "
            "WHERE tenant_id = ? AND campaign_id = ? AND token = ?",
            (tenant_id, campaign_id, token),
        )
        return row[0] if row else None

    def count_export_tokens(self, tenant_id: str, campaign_id: str) -> int:
        """Return how many tokens were issued for a campaign."""
        return self._count(
            "SELECT COUNT(*) FROM export_token WHERE tenant_id = ? AND campaign_id = ?",
            (tenant_id, campaign_id),
        )

    # ------------------------------------------------------------------ audit
    def add_audit(
        self,
        tenant_id: str,
        actor: str,
        action: str,
        record_id: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
        status: Optional[int] = None,
    ) -> None:
        """Append an audit row (counts and codes only in ``detail``)."""
        self._exec(
            "INSERT INTO audit_log (tenant_id, actor, action, record_id, detail, status, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                tenant_id,
                actor,
                action,
                record_id,
                json.dumps(detail or {}, sort_keys=True),
                status,
                utc_now_iso(),
            ),
        )

    def recent_audit(self, tenant_id: str, limit: int = 50) -> List[Row]:
        """Return the latest audit rows, newest first."""
        rows = self._all(
            "SELECT actor, action, record_id, detail, status, at FROM audit_log "
            "WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
            (tenant_id, int(limit)),
        )
        result = []
        for row in rows:
            item = dict(row)
            item["detail"] = json.loads(item["detail"])
            result.append(item)
        return result

    def count_audit(self, tenant_id: str, action: Optional[str] = None) -> int:
        """Return the number of audit rows, optionally for one action."""
        if action is None:
            return self._count(
                "SELECT COUNT(*) FROM audit_log WHERE tenant_id = ?", (tenant_id,)
            )
        return self._count(
            "SELECT COUNT(*) FROM audit_log WHERE tenant_id = ? AND action = ?",
            (tenant_id, action),
        )
