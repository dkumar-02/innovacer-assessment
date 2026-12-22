"""Normalization helpers: timestamps, strings and content hashes."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from app.domain.types import TimestampError

_MIN_YEAR = 1990
_MAX_YEAR = 2100
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ParsedTime:
    """A parsed timestamp in UTC and whether the offset had to be assumed."""

    utc: datetime
    tz_assumed: bool


def _check_range(value: datetime) -> datetime:
    """Reject implausible years so garbage does not win a comparison."""
    if not _MIN_YEAR <= value.year <= _MAX_YEAR:
        raise TimestampError("timestamp out of range")
    return value


def parse_timestamp(value: Any) -> ParsedTime:
    """Parse an ISO-8601 timestamp and convert it to UTC.

    A timestamp with no offset is treated as UTC and flagged ``tz_assumed``.

    Raises:
        TimestampError: If the value is not a parseable timestamp.
    """
    if not isinstance(value, str) or not value.strip():
        raise TimestampError("invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise TimestampError("invalid timestamp") from None
    assumed = parsed.tzinfo is None or parsed.utcoffset() is None
    if assumed:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return ParsedTime(_check_range(parsed.astimezone(timezone.utc)), assumed)


def parse_date(value: Any) -> datetime:
    """Parse a ``YYYY-MM-DD`` date as 00:00 UTC (not flagged as assumed).

    Raises:
        TimestampError: If the value is not a valid date.
    """
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise TimestampError("invalid date")
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError:
        raise TimestampError("invalid date") from None
    return _check_range(parsed.replace(tzinfo=timezone.utc))


def is_blank(value: Any) -> bool:
    """Return True for None or a string that is empty after trimming.

    ``False``, ``0`` and ``[]`` are real values, not blanks.
    """
    return value is None or (isinstance(value, str) and not value.strip())


def clean_str(value: Any) -> Optional[str]:
    """Canonicalize a string: NFC, trimmed, inner whitespace collapsed.

    Returns None for blank input. Non-string input is returned unchanged.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    text = _SPACE_RE.sub(" ", unicodedata.normalize("NFC", value)).strip()
    return text or None


def fold_for_search(value: Optional[str]) -> Optional[str]:
    """Return a case- and accent-insensitive form used for search columns."""
    if value is None:
        return None
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SPACE_RE.sub(" ", stripped.casefold()).strip()


def content_hash(field_name: str, value: Any) -> str:
    """Return a deterministic sha256 of a field name and value."""
    payload = json.dumps(
        {"f": field_name, "v": value},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
