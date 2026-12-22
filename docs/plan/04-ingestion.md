# Stage 4: Ingestion (20 min)

Goal: load the three files into the store idempotently, with failure handling the brief demands.

## Flow

A load is one `pull_run` per source file (`member_snapshot` pages 1 and 2 are one pull with two
pages, `claims_feed` is a second pull). The file stands in for the source API page.

1. `start_pull` writes status `running`.
2. Read the file as UTF-8 (the data has `ö`). Validate every record first (cheap pass).
3. Bad-record threshold: more than 5% bad in a pull means do not apply anything. Status `failed`,
   `reason_code=bad_record_threshold`, an alert log line with counts and the pull id, and the dead
   letters for that pull are written. Previous golden records stay.
4. Otherwise apply page by page. Each page is one transaction: merge each good record, write the
   checkpoint row in the same transaction. Bad records go to `dead_letter` with `error_code`,
   `pull_id` and position (file, page, index). No content in the row or in logs.
5. Finish: `complete` if every page committed, `partial` if some page failed after retries, `failed`
   on a pull-level error.
6. Database error: roll back the page, stop the pull as `failed`, acknowledge nothing. Re-running the
   same load is safe, so there is no retry loop (cut, see the overview).

## Validation (what is bad)

- Missing or malformed `member_key`.
- `last_contact_at` present but unparseable. Quarantine, keep the previous golden record. Q10 still
  applies the safe values.
- Structurally wrong record (not an object, `contact_prefs` not an object is stored as unknown, not
  quarantined).
- Claim: missing `member_key`, unparseable `service_date` or `received_date`, missing `code`.
- Error codes are fixed strings, for example `MISSING_KEY`, `BAD_TIMESTAMP`, `BAD_STRUCTURE`.
- Claims for a member not yet loaded are not bad. They are stored and counted as `claims_unmatched`
  (this replaces the earlier idea of dead-lettering them, which would make the result depend on file
  order).

## Idempotency

- Member: per-field `wins` is false for equal event time and equal hash, so a replay changes no
  column and no provenance. `record_version` and `updated_at` change only when a field changes.
- Claim: unique key makes a replay a no-op. Outcome: unique key does the same.
- `last_synced_at` is tenant-level, read from the latest `complete` `pull_run`. It is not stored on
  the golden row, so a replay leaves `golden_member` byte-for-byte identical.
- `pull_run`, `pull_checkpoint`, `audit_log` are append-only logs. They grow on each load and are
  excluded from the "unchanged" check. This is stated in the README.

## Entry points

- `python -m app.ingest --data-dir data --tenant cascadia`, prints counts only.
- `POST /admin/ingest` (stage 5, admin role) runs the same function on the bundled files and returns
  counts before and after. Used by reviewers to see idempotency.
- Startup seed: if `SEED_ON_START=true` and the tenant has no members, run the load (Render restarts
  wipe the disk).

## Tests

- Replay: load all files twice, hash every row of `golden_member`, `claim_event`, `contact_outcome`.
  Hashes equal, counts equal (112 members, 8 claims).
- Order independence: claims first then members equals members first then claims. Page 2 before
  page 1 gives the same result.
- Late file: a second snapshot with older `snapshot_date` and different values changes nothing.
- Dead letter: a record with a bad timestamp is quarantined, the previous golden record stays, the
  row has no content.
- Threshold: 6 bad out of 100 gives status `failed`, nothing applied, alert emitted, counts only.
- Crash mid-pull: raise inside page 2. Page 1 stays committed, status is `failed` or `partial`, a
  rerun completes with the final counts equal to a clean run.
- Seeded data facts: 3 deceased members are not contactable after load, 4 pending are not, and the
  4 `closes_gap` claims remove those gaps.

## Exit checks

All tests pass. A CLI run on the real files prints 112 members, 8 claims, 0 or known dead letters,
and a second run prints zero applied.
