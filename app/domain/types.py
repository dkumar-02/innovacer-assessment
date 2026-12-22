"""Shared domain types. Pure data, no I/O."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

# Member fields merged one by one (column name equals field name).
SIMPLE_FIELDS = (
    "first_name",
    "last_name",
    "sex",
    "birth_year",
    "preferred_language",
    "phone",
    "care_manager",
    "risk_level",
    "contact_phone_ok",
    "contact_sms_ok",
    "enrollment_status",
    "snapshot_gaps",
)
# Logical field that merges the two contact columns as one unit.
LAST_CONTACT = "last_contact"

MEASURE_CODES = frozenset({"GSD", "BCS-E", "COL-E"})


class RecordError(Exception):
    """A source record is unusable. Carries only a fixed error code, never content."""

    def __init__(self, code: str) -> None:
        """Create the error with a fixed code such as ``BAD_TIMESTAMP``."""
        super().__init__(code)
        self.code = code


class TimestampError(ValueError):
    """A timestamp could not be parsed. The message never includes the value."""


@dataclass(frozen=True)
class Candidate:
    """One incoming value for a field, with the time it describes."""

    value: Any
    event_time: datetime
    source: str
    tz_assumed: bool = False
    precision: str = "datetime"


@dataclass
class IncomingRecord:
    """A normalized source record ready to merge."""

    member_key: str
    source: str
    ingest_time: datetime
    event_time: datetime
    fields: Dict[str, Candidate] = field(default_factory=dict)
    do_not_contact: Optional[bool] = None
    deceased_seen: bool = False
    status: Optional[str] = None


@dataclass
class MergeResult:
    """Outcome of merging an incoming record into a stored one."""

    member: Dict[str, Any]
    created: bool
    changed: List[str]
    safety_conflicts: int = 0

    @property
    def is_noop(self) -> bool:
        """True when the merge changed nothing (a replay)."""
        return not self.created and not self.changed
