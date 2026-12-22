"""Export rules: eligibility, minimum fields, tokens, file format."""

from __future__ import annotations

import csv
import io
import re
from typing import Any, Dict, List

from app.domain.export import (
    CSV_COLUMNS,
    build_export,
    exclusion_reason,
    gap_category,
    make_token,
    neutralize_cell,
    render_csv,
    to_e164,
)
from tests.helpers import merge_raw, raw_member

SECRET = "unit-test-secret"
SMS_OK = {"phone": True, "sms": True, "do_not_contact": False}


def member(n: int, **over: Any) -> Dict[str, Any]:
    """Build an eligible member, with a unique phone, then apply overrides."""
    defaults: Dict[str, Any] = {
        "phone": f"(585) 555-01{n:02d}",
        "contact_prefs": SMS_OK,
        "first_name": f"Name{n}",
    }
    defaults.update(over)
    return merge_raw(None, raw_member(f"SYN-M-{n:06d}", **defaults)).member


def build(members: List[Dict[str, Any]]):  # type: ignore[no-untyped-def]
    """Build an export for the test tenant and campaign."""
    return build_export(members, SECRET, "t1", "camp-1")


def test_category_rule_gives_one_category_per_member() -> None:
    """A diabetes gap wins. Screenings share one generic label. Nothing else qualifies."""
    assert gap_category(["GSD"]) == "diabetes check"
    assert gap_category(["BCS-E", "COL-E", "GSD"]) == "diabetes check"
    assert gap_category(["COL-E", "BCS-E"]) == "preventive screening"
    assert gap_category([]) is None and gap_category(["FLU"]) is None


def test_phone_is_converted_to_e164_or_rejected() -> None:
    """Valid North American numbers convert. Anything else is rejected."""
    assert to_e164("(585) 555-0109") == "+15855550109"
    assert to_e164("1-585-555-0109") == "+15855550109"
    assert to_e164("585.555.0109") == "+15855550109"
    for bad in (None, "", "555-0109", "(085) 555-0109", "12345678901234", 5855550109):
        assert to_e164(bad) is None


def test_token_is_stable_per_campaign_and_not_derived_from_the_key() -> None:
    """Same inputs give one token. A new campaign or secret changes it."""
    token = make_token(SECRET, "t1", "camp-1", "SYN-M-000001")
    assert token == make_token(SECRET, "t1", "camp-1", "SYN-M-000001")
    assert token != make_token(SECRET, "t1", "camp-2", "SYN-M-000001")
    assert token != make_token("other-secret", "t1", "camp-1", "SYN-M-000001")
    assert token != make_token(SECRET, "t1", "camp-1", "SYN-M-000002")
    assert re.fullmatch(r"[a-z2-7]{26}", token)
    assert "000001" not in token and "syn" not in token


def test_only_eligible_members_are_exported_with_reasons() -> None:
    """Each exclusion rule removes the member and is counted by code, not by person."""
    members = [
        member(1),
        member(2, contact_prefs={"phone": True, "sms": False, "do_not_contact": False}),
        member(3, contact_prefs={"phone": True, "sms": True, "do_not_contact": True}),
        member(4, enrollment_status="deceased"),
        member(5, enrollment_status="pending"),
        member(6, last_contact_outcome="wrong_number"),
        member(7, open_gaps=[]),
        member(8, phone=None),
        member(9, first_name="  "),
        member(10, contact_prefs=None),
        member(11, phone="12345"),
    ]
    result = build(members)
    assert [pair[1] for pair in result.pairs] == ["SYN-M-000001"]
    assert result.excluded == {
        "deceased": 1, "do_not_contact": 2, "no_first_name": 1, "no_open_gap": 1,
        "no_sms_consent": 1, "no_valid_phone": 2, "not_contactable": 1, "wrong_number": 1,
    }


def test_members_sharing_a_phone_number_are_all_left_out() -> None:
    """A shared number is excluded for everyone, even if the other holder is ineligible."""
    shared = "(585) 555-0199"
    both_eligible = [member(1, phone=shared), member(2, phone=shared), member(3)]
    assert [p[1] for p in build(both_eligible).pairs] == ["SYN-M-000003"]
    other_opted_out = [
        member(1, phone=shared),
        member(2, phone=shared, contact_prefs={"phone": True, "sms": True, "do_not_contact": True}),
    ]
    result = build(other_opted_out)
    assert result.pairs == [] and result.excluded["shared_phone"] == 1
    reformatted = [member(1, phone="(585) 555-0199"), member(2, phone="585-555-0199")]
    assert build(reformatted).pairs == []


def test_several_gaps_give_one_row_and_one_category() -> None:
    """One member is one row, whatever the number of gaps."""
    result = build([member(1, open_gaps=["GSD", "BCS-E", "COL-E"])])
    assert len(result.rows) == 1 and result.rows[0].gap_category == "diabetes check"


def test_file_has_exactly_the_five_columns_and_nothing_identifying() -> None:
    """Header, order, CRLF, sorted by token, and no key, last name, birth year or code."""
    members = [member(n) for n in range(1, 8)]
    data = render_csv(build(members).rows)
    text = data.decode("utf-8")
    assert text.startswith("token,first_name,phone,preferred_language,gap_category\r\n")
    parsed = list(csv.reader(io.StringIO(text)))
    assert tuple(parsed[0]) == CSV_COLUMNS and all(len(row) == 5 for row in parsed)
    tokens = [row[0] for row in parsed[1:]]
    assert tokens == sorted(tokens) and len(set(tokens)) == len(tokens) == 7
    for banned in ("SYN-M", "Test", "1950", "GSD", "BCS-E", "COL-E"):
        assert banned not in text
    assert not data.startswith(b"\xef\xbb\xbf")


def test_csv_quotes_commas_and_blocks_formula_cells() -> None:
    """Names with commas are quoted. Leading formula characters are neutralised."""
    result = build([member(1, first_name='Smith, "Jr"'), member(2, first_name="=HYPERLINK(1)")])
    parsed = list(csv.reader(io.StringIO(render_csv(result.rows).decode("utf-8"))))
    names = sorted(row[1] for row in parsed[1:])
    assert names == ["'=HYPERLINK(1)", 'Smith, "Jr"']
    assert neutralize_cell("Ana") == "Ana" and neutralize_cell("@x") == "'@x"


def test_same_data_gives_identical_bytes_regardless_of_input_order() -> None:
    """Determinism: shuffling the input does not change the file."""
    members = [member(n) for n in range(1, 10)]
    first = render_csv(build(members).rows)
    assert render_csv(build(list(reversed(members))).rows) == first


def test_exclusion_reason_fails_closed_on_missing_safety_data() -> None:
    """Unknown opt-out or deceased status is never exported."""
    unknown = merge_raw(None, raw_member(contact_prefs={"phone": True, "sms": True})).member
    assert exclusion_reason(unknown) == "do_not_contact"
    stripped = member(1)
    stripped["deceased"] = None
    assert exclusion_reason(stripped) == "deceased"
