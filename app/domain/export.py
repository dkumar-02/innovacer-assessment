"""Vendor SMS export rules. Pure: no I/O, no clock.

The file holds the minimum an SMS reminder needs and nothing that identifies a member to
the vendor beyond a per-campaign token.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.domain.normalize import is_blank
from app.domain.safety import effective_status, is_contactable

Member = Dict[str, Any]

CSV_COLUMNS = ("token", "first_name", "phone", "preferred_language", "gap_category")
CATEGORY_DIABETES = "diabetes check"
CATEGORY_SCREENING = "preventive screening"
_SCREENING_CODES = frozenset({"BCS-E", "COL-E"})
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class ExportSafetyError(Exception):
    """A row failed the final safety check. Never carries member data."""


@dataclass(frozen=True)
class ExportRow:
    """One line of the vendor file."""

    token: str
    first_name: str
    phone: str
    preferred_language: str
    gap_category: str


@dataclass
class ExportBuild:
    """Result of building an export: the rows and why others were left out."""

    rows: List[ExportRow] = field(default_factory=list)
    pairs: List[Tuple[str, str]] = field(default_factory=list)
    excluded: Dict[str, int] = field(default_factory=dict)


def gap_category(open_gaps: Iterable[str]) -> Optional[str]:
    """Return the generic category for a member's open gaps, or None if there is none.

    A diabetes gap wins, so a member with several gaps gets one category and one text.
    """
    codes = set(open_gaps)
    if "GSD" in codes:
        return CATEGORY_DIABETES
    if codes & _SCREENING_CODES:
        return CATEGORY_SCREENING
    return None


def to_e164(phone: Any) -> Optional[str]:
    """Convert a North American phone number to E.164, or None if it is not valid."""
    if not isinstance(phone, str):
        return None
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "23456789" and digits[3] in "23456789":
        return "+1" + digits
    return None


def make_token(secret: str, tenant_id: str, campaign_id: str, member_key: str) -> str:
    """Return the opaque token for a member in one campaign.

    The same member always gets the same token within a campaign, so daily re-pulls do not
    look like new people. A different campaign gives a different token. The token cannot be
    reversed without the secret and holds no part of the member key.
    """
    message = "\x1f".join(("sms-export-v1", tenant_id, campaign_id, member_key))
    digest = hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()
    return base64.b32encode(digest[:16]).decode("ascii").rstrip("=").lower()


def neutralize_cell(text: str) -> str:
    """Stop a spreadsheet from reading a text cell as a formula."""
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def exclusion_reason(member: Member) -> Optional[str]:
    """Return a fixed code for why a member must not be in the SMS file, or None.

    Every input must be known and permit texting. Anything missing excludes the member.
    """
    if effective_status(member) == "deceased" or member.get("deceased") is not False:
        return "deceased"
    if member.get("do_not_contact") is not False:
        return "do_not_contact"
    if not is_contactable(member):
        return "not_contactable"
    if member.get("contact_sms_ok") is not True:
        return "no_sms_consent"
    if member.get("last_contact_outcome") == "wrong_number":
        return "wrong_number"
    if gap_category(member.get("open_gaps") or []) is None:
        return "no_open_gap"
    if is_blank(member.get("first_name")):
        return "no_first_name"
    if to_e164(member.get("phone")) is None:
        return "no_valid_phone"
    return None


def _assert_row_is_safe(member: Member) -> None:
    """Second, independent safety check right before a row is written."""
    if (
        member.get("deceased") is not False
        or member.get("do_not_contact") is not False
        or member.get("contact_sms_ok") is not True
        or effective_status(member) != "active"
    ):
        raise ExportSafetyError("row failed final safety check")


def build_export(
    members: Iterable[Member], secret: str, tenant_id: str, campaign_id: str
) -> ExportBuild:
    """Build the export rows from every member of a tenant.

    A phone number held by more than one member (of any status) is treated as shared and
    left out, because a text could reach the wrong person in the household. Rows are sorted
    by token, so the same data always gives the same file.
    """
    everyone = list(members)
    holders = Counter(
        number for number in (to_e164(m.get("phone")) for m in everyone) if number
    )
    result = ExportBuild()
    excluded: Counter = Counter()
    for member in everyone:
        reason = exclusion_reason(member)
        if reason is None and holders[to_e164(member["phone"])] > 1:
            reason = "shared_phone"
        if reason is not None:
            excluded[reason] += 1
            continue
        _assert_row_is_safe(member)
        token = make_token(secret, tenant_id, campaign_id, member["member_key"])
        category = gap_category(member["open_gaps"])
        result.rows.append(
            ExportRow(
                token=token,
                first_name=neutralize_cell(str(member["first_name"]).strip()),
                phone=str(to_e164(member["phone"])),
                preferred_language=str(member.get("preferred_language") or ""),
                gap_category=str(category),
            )
        )
        result.pairs.append((token, member["member_key"]))
    result.rows.sort(key=lambda row: row.token)
    result.pairs.sort()
    result.excluded = dict(sorted(excluded.items()))
    return result


def render_csv(rows: Iterable[ExportRow]) -> bytes:
    """Return the CSV bytes: fixed header, CRLF line ends, UTF-8 with no byte-order mark."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [row.token, row.first_name, row.phone, row.preferred_language, row.gap_category]
        )
    return buffer.getvalue().encode("utf-8")


def content_sha256(data: bytes) -> str:
    """Return the SHA-256 of the file, used to show that two pulls are identical."""
    return hashlib.sha256(data).hexdigest()
