# Stage 6: Observability and admin (10 min)

Goal: structured logs that cannot carry PHI, a minimal status view, and `/metrics`.

## Structured logging

- JSON lines to stdout, built with the stdlib `logging` module. One formatter.
- Allowed keys only (allow-list): `ts`, `level`, `event`, `request_id`, `pull_id`, `tenant_id`,
  `route`, `method`, `status`, `latency_ms`, `actor`, `counts`, `error_code`, `alert`. Anything else
  is dropped by the formatter, so a future careless `extra=` cannot leak a field.
- Exceptions are logged as exception class name and `error_code`, never `str(exc)` or a traceback
  with local values.
- Request middleware logs one line per request using the route template, never the path or query
  string. A request id is generated per request and returned in `X-Request-ID`.
- Alerts are log lines with `alert` set: `pull_failed`, `bad_record_threshold`, `dead_letter_growth`,
  `data_stale`. Fields are counts and the pull id only.

## Admin status

- `GET /admin/status` (admin): per tenant: member count, claim count, outcome count, dead-letter
  count by `error_code`, last pulls (id, source, status, counts, times), `last_synced_at`, `stale`,
  counts of non-contactable members by reason (deceased, DNC, pending, unknown), and
  `safety_conflict_ignored`. Aggregates only.
- Optional `GET /admin` HTML page (cuttable): a static page with one input for the admin key. The key
  stays in a JS variable (not `localStorage`), a 15-minute idle timer clears it and the displayed
  data (Q16). It calls `/admin/status` and prints the JSON as a table.

## `/metrics` (stretch, cuttable)

Hand-rolled Prometheus text, no new dependency: request count and latency by route template and
status, ingest records by outcome, dead letters, outcome writes. Requires the admin key (the
deployed host is public). Labels never include member data.

## Tests

- No-PHI log test: run seed, lookup, search, worklist, outcome, a validation error and a forced 500
  with log capture on. Collect stdout, stderr and the response bodies of error cases. Assert that none
  contain any of the 112 first names, last names, phone numbers or `member_key` values from the data.
  (Audit rows in the database may contain IDs. Logs, URLs and error output may not.)
- Formatter drops a disallowed key.
- `/admin/status` requires the admin role.

## Exit checks

Tests pass. One real request produces a single JSON log line with route template and no member ID.
