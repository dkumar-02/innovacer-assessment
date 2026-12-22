# Stage 3: Domain core (25 min)

Goal: all business rules as pure functions with no I/O, so they are fast to test. This stage holds
the three things the handout says to test: merge, idempotency (rules), priority.

## `normalize.py`

- `parse_timestamp(value) -> ParsedTime(utc, tz_assumed)`. Accepts `Z`, `+hh:mm`, `-hh:mm`. No
  offset means UTC with `tz_assumed=True`. Unparseable raises `TimestampError` (specific exception,
  message has no value in it).
- Dates (`snapshot_date`, `service_date`) parse to 00:00 UTC with `tz_assumed=False` (Q2).
- `clean_str`: Unicode NFC, trim, collapse inner whitespace. `fold_for_search`: casefold plus accent
  strip, used for `care_manager_search` (`Engström K.` matches `engstrom k.`).
- Blank means `None`, or a string that is empty after trimming. `false`, `0` and `[]` are not blank.
- `content_hash(field, value)`: sha256 of canonical JSON (sorted keys, no spaces).

## `merge.py` (the core)

Candidate = `(field, value, event_time, source, content_hash, tz_assumed, ingest_time)`.

`wins(incoming, stored) -> bool`:
1. Blank incoming never wins over a populated stored value. Blank over blank: no change.
2. Newer `event_time` wins.
3. Equal event time: higher source priority (config, Q1) wins.
4. Still equal: if hashes are equal, no change (this is the replay case). Otherwise the greater hash
   wins (deterministic).

`merge_record(stored_golden | None, incoming_fields) -> MergeResult(golden, changed_fields, notes)`:
- Per field, apply `wins`. Update provenance only for fields that changed:
  `{source, event_time, ingest_time, tz_assumed, content_hash}`. No extra PHI in provenance.
- `last_contact_at` and `last_contact_outcome` merge as one pair keyed on `last_contact_at`, so a
  timestamp never pairs with another source's outcome. Null pair never overwrites.
- No explicit clear marker exists in the data. Not implemented, documented (brief 4.2).
- Result is independent of the order of inputs. Test with all permutations of 3 candidates.

## `safety.py`

- `do_not_contact`: tri-state `True / False / None (unknown)`. Incoming `True` always sets `True`.
  Incoming `False` or unknown never clears a stored `True`. If stored is `None`, a `False` can set
  `False` (normal merge by time). Unparseable value is stored as unknown.
- `deceased`: set to true when `enrollment_status == "deceased"` arrives. Never cleared by ingest.
- `effective_status`: `deceased` if the flag is set, else the merged `enrollment_status`.
- Conflict handling: a newer record that tries to clear either flag is ignored and counted
  (`safety_conflict_ignored`) and written to the audit log (counts only).
- `reverse_safety_flag(...)`: separate function, needs `approved_by` and `reason_code`, writes an
  audit row. Ingest code cannot import it (checked by a test that greps imports).
- `is_contactable(member) -> bool`, fail closed. True only when: status is `active` (Q3), not
  deceased, `do_not_contact is False` (known), and at least one of `phone` or `sms` is true (Q4).
  Anything missing or unknown gives False.
- Q10: when a record is quarantined for another reason but carries `do_not_contact=true` or
  `deceased`, `extract_safe_values(raw)` pulls only those two safe values so they can still be
  applied.

## `gaps.py`

- `open_gaps(snapshot_gaps, snapshot_date, claims) -> list`: a gap in the snapshot list is open
  unless a claim with `note == "closes_gap"` and the same code has `service_date >= snapshot_date`.
  Only measure codes (`GSD`, `BCS-E`, `COL-E`) count. Informational claims never affect gaps.
- Result does not depend on whether claims or members loaded first. A newer snapshot that still
  lists the gap reopens it (its event time is newer). This is recorded in `ASSUMPTIONS.md`.
- Conflicting claim rows with the same key but different content: newer `received_date` wins, then
  hash.

## `priority.py`

- `priority_key(member) -> tuple` per Q5: `(-risk_rank, -len(open_gaps), last_contact_sort,
  member_key)` where never contacted sorts first, then oldest contact first. Unknown risk ranks 0.
- `build_worklist(members, filters, limit)`: drops anything where `is_contactable` is False or
  `open_gaps` is empty, sorts by key, adds `verify_phone` when the last outcome is `wrong_number`
  (Q6). Returns only the minimum fields (Q15).
- No use of the current time, so results are deterministic and testable.

## Tests (`tests/test_merge.py`, `test_safety.py`, `test_gaps.py`, `test_priority.py`)

- Late older record does not overwrite a newer value.
- Null and blank never erase. `False` and `[]` are real values.
- Mixed `Z`, `-05:00`, `-06:00` pick the right winner. Offset-less is flagged `tz_assumed`.
- Tie: source priority, then hash. Permutations give one answer.
- Same input twice returns `changed_fields == []`.
- Sticky DNC and deceased: newer `False` and `active` do not clear. Unknown gives `contactable=False`.
  Pending gives `False`. Deceased with DNC false gives `False` (the 3 real cases).
- Claims close a gap in either load order. Informational claim does nothing.
- Priority: risk beats gap count, gap count beats recency, ties are stable, non-contactable never
  appears, `wrong_number` flagged.

## Exit checks

All stage tests pass. No function in `app/domain/` imports the store, FastAPI, or `datetime.now`.
