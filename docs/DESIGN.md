# Design note

Checks the kickoff brief (sections 4 to 7) against the real source documents and the build-stage handout.

## What the documents confirm

- Pagination is by `page` with `total_pages`, `next_page` and a `snapshot_date`. Page size is 100.
  The export has 100 members on page 1 and 12 on page 2.
- `member_key` identifies a member. `last_contact_at` and `contact_prefs.do_not_contact` are on the
  member record. `enrollment_status` is `active`, `pending` or `deceased`.
- The source has no delta support and no tombstones. Change detection is by content hash.

## Corrections and differences from the brief

1. **Source.** The prototype reads three exported files. There is no live API, so the rate limiter,
   retry client, scheduler and circuit breaker have nothing to act on. They are described in
   `ARCHITECTURE.md` and not built.
2. **Event time.** Member records carry no per-record update time. `snapshot_date` is the event time
   for most fields, and `last_contact_at` for the contact pair. Claims use `service_date`.
3. **Claims.** Claims close care gaps. They can arrive before the member record, so they are stored
   without a foreign key and joined when the golden record is built.
4. **Outcomes.** `POST /v1/outcomes` is not implemented upstream. Outcomes are stored locally and merged
   through the same event-time rules (source `outcome_api`).
5. **`last_synced_at`.** It is tenant-level, taken from the latest complete pull. Putting it on each
   member row would make every replay change the database.
6. **IDs in URLs.** The brief wants IDs in paths and also wants no IDs in URLs or logs. Paths keep
   `/members/{member_key}`. Logs record only the route template.
7. **Quarantine and safety.** A record quarantined for another reason still applies its safe
   values (`do_not_contact=true`, deceased). Safe wins on any conflict.
8. **Absence tracking.** Cut. Two fixed files cannot show a member vanishing across pulls.
9. **Retry-After.** The metadata says a 429 carries `Retry-After`. The brief assumed it might not.
   It matters only for a future live client.

## Merge

Per field, newest event time wins. Ties go to source priority, then to the greater content hash. A
blank value never overwrites a populated one. A replay (same event time, same hash) changes nothing.
Arrival order never decides. Provenance is written only for fields that change.

## Safety (enforced twice)

- In the merge: `do_not_contact=true` and `deceased` are sticky. Ingest cannot clear them. Only
  `reverse_safety_flag`, with an approver and an audit row, can.
- In serving: `contactable` is recomputed on every read. It is false unless the member is `active`,
  not deceased, `do_not_contact` is known and false, and at least one channel is allowed. The
  worklist filters on it server-side.

## Serving

Lookup, filtered search and a prioritised worklist. Every member response carries `last_synced_at`,
`stale` and `contactable`. Every authenticated call writes an audit row with no field values.
