"""Storage interface for the golden record service.

Every method takes ``tenant_id`` first and must apply it to every query. Implementations
must not contain behavior that other implementations (for example Postgres) cannot match.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Dict, List, Optional, Protocol, Tuple

Member = Dict[str, Any]
Row = Dict[str, Any]

# Stored columns of a golden member (besides tenant, version and timestamps).
MEMBER_FIELDS: Tuple[str, ...] = (
    "member_key",
    "first_name",
    "last_name",
    "sex",
    "birth_year",
    "preferred_language",
    "phone",
    "care_manager",
    "care_manager_search",
    "risk_level",
    "snapshot_gaps",
    "open_gaps",
    "last_contact_at",
    "last_contact_outcome",
    "contact_phone_ok",
    "contact_sms_ok",
    "do_not_contact",
    "deceased",
    "enrollment_status",
    "provenance",
)
JSON_FIELDS = frozenset({"snapshot_gaps", "open_gaps", "provenance"})
BOOL_FIELDS = frozenset(
    {"contact_phone_ok", "contact_sms_ok", "do_not_contact", "deceased"}
)

PULL_STATUSES = frozenset({"running", "complete", "partial", "failed"})


class StoreError(Exception):
    """A storage operation failed. The message never contains record content."""

    def __init__(self, code: str) -> None:
        """Create the error with a short fixed code."""
        super().__init__(code)
        self.code = code


class MemberStore(Protocol):
    """Durable storage for members, claims, outcomes, pulls, dead letters and audit."""

    def init_schema(self) -> None:
        """Create tables if missing. Safe to call repeatedly."""

    def ping(self) -> bool:
        """Return True when the database answers and the schema is present."""

    def transaction(self) -> AbstractContextManager["MemberStore"]:
        """Run the enclosed calls in one transaction. Rolls back on any exception."""

    # Members
    def get_member(self, tenant_id: str, member_key: str) -> Optional[Member]:
        """Return the golden record or None."""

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
        """Return members ordered by ``member_key``.

        ``outreach_candidates`` pre-filters in SQL to rows that could be contactable. The
        caller must still apply ``is_contactable``.
        """

    def count_members(self, tenant_id: str) -> int:
        """Return the number of golden records."""

    def upsert_member_if_newer(
        self, tenant_id: str, member: Member, expected_version: Optional[int]
    ) -> bool:
        """Insert (``expected_version`` None) or update when the stored version matches.

        Returns False when another writer changed the row first.
        """

    def reverse_safety_flag(
        self,
        tenant_id: str,
        member_key: str,
        flag: str,
        approved_by: str,
        reason_code: str,
    ) -> bool:
        """Clear ``do_not_contact`` or ``deceased`` and write an audit row.

        This is the only code path that may clear a sticky safety flag.
        """

    # Claims
    def upsert_claim(self, tenant_id: str, claim: Row) -> bool:
        """Insert a claim, or replace it only if the incoming one wins. True if changed."""

    def claims_for_member(self, tenant_id: str, member_key: str) -> List[Row]:
        """Return all claims for a member."""

    def count_claims(self, tenant_id: str) -> int:
        """Return the number of claims."""

    def count_unmatched_claims(self, tenant_id: str) -> int:
        """Return claims whose member is not loaded."""

    # Outcomes
    def add_outcome(self, tenant_id: str, outcome: Row) -> bool:
        """Insert an outcome. Returns False when the same outcome already exists."""

    def outcomes_for_member(self, tenant_id: str, member_key: str) -> List[Row]:
        """Return a member's outcomes, newest first."""

    def count_outcomes(self, tenant_id: str) -> int:
        """Return the number of outcomes."""

    # Pulls and checkpoints
    def start_pull(self, tenant_id: str, source: str) -> str:
        """Create a pull in status ``running`` and return its id."""

    def finish_pull(
        self,
        pull_id: str,
        status: str,
        counts: Dict[str, int],
        reason_code: Optional[str] = None,
    ) -> None:
        """Set the final status and counts of a pull."""

    def set_checkpoint(self, pull_id: str, page: int) -> None:
        """Record that a page was committed."""

    def get_checkpoint(self, pull_id: str) -> Optional[int]:
        """Return the last committed page of a pull, or None."""

    def last_complete_pull_at(self, tenant_id: str, source: Optional[str] = None) -> Optional[str]:
        """Return the finish time (UTC ISO) of the latest complete pull.

        When ``source`` is given, only pulls from that source count.
        """

    def recent_pulls(self, tenant_id: str, limit: int = 10) -> List[Row]:
        """Return the latest pulls, newest first."""

    # Dead letter
    def add_dead_letter(
        self, tenant_id: str, pull_id: str, source: str, position: str, error_code: str
    ) -> None:
        """Store a quarantined record marker. Never stores record content."""

    def dead_letter_counts(self, tenant_id: str) -> Dict[str, int]:
        """Return dead-letter counts by error code."""

    # Export tokens
    def record_export_tokens(
        self, tenant_id: str, campaign_id: str, pairs: List[Tuple[str, str]]
    ) -> int:
        """Save ``(token, member_key)`` pairs. Existing pairs are left alone.

        Returns the number of newly saved pairs.
        """

    def member_for_token(
        self, tenant_id: str, campaign_id: str, token: str
    ) -> Optional[str]:
        """Return the member key a token was issued for, or None."""

    def count_export_tokens(self, tenant_id: str, campaign_id: str) -> int:
        """Return how many tokens were issued for a campaign."""

    # Audit
    def add_audit(
        self,
        tenant_id: str,
        actor: str,
        action: str,
        record_id: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
        status: Optional[int] = None,
    ) -> None:
        """Append an audit row. ``detail`` holds counts and codes only."""

    def recent_audit(self, tenant_id: str, limit: int = 50) -> List[Row]:
        """Return the latest audit rows, newest first."""

    def count_audit(self, tenant_id: str, action: Optional[str] = None) -> int:
        """Return the number of audit rows, optionally for one action."""
