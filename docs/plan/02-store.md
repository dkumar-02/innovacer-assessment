# Stage 2: Store layer (15 min)

Goal: durable storage behind an interface. No SQLite-specific code outside `app/store/sqlite.py`.
SQL is portable to Postgres (no `INSERT OR REPLACE`; use `INSERT ... ON CONFLICT`, which both support).

## Interface (`app/store/base.py`, a `typing.Protocol`)

All methods take `tenant_id` first. No method runs without it.

- Members: `get_member`, `list_members(filters, limit, offset)`, `upsert_member_if_newer` (applies a
  merge result inside a transaction), `count_members`.
- Claims: `upsert_claim`, `claims_for_member`.
- Outcomes: `add_outcome` (returns created or already-existing), `outcomes_for_member`.
- Pulls: `start_pull`, `finish_pull(status, counts, reason_code)`, `get_checkpoint`,
  `set_checkpoint`, `last_complete_pull`, `pull_stats`.
- Dead letter: `add_dead_letter`, `dead_letter_count`.
- Audit: `add_audit`, `recent_audit`.
- Safety reversal: `reverse_safety_flag` (audited, never called from ingest). Exposed only through a
  CLI/admin function with an approver id. No public endpoint is required by the handout. Decide at
  stage 5 whether to expose it (see ambiguity A1 in `05-api-security.md`).
- `transaction()` context manager, and `ping()` for `/readyz`.

## Schema (`schema.sql`, applied idempotently on startup, version in `schema_version`)

- `golden_member`: PK `(tenant_id, member_key)`. Typed columns for each field, `snapshot_gaps` JSON,
  `open_gaps` JSON, `do_not_contact` (nullable int, null = unknown), `deceased` int,
  `care_manager_search` text, `provenance` JSON, `record_version` int, `created_at`, `updated_at`.
- `claim_event`: PK `(tenant_id, member_key, code, service_date)`. No foreign key to
  `golden_member`, so claims can load before members (order independence).
- `contact_outcome`: PK `(tenant_id, member_key, contacted_at, outcome)` (the idempotency key), plus
  `recorded_at`, `recorded_by`.
- `pull_run`: `pull_id`, `tenant_id`, `source`, `status` (`running`, `complete`, `partial`, `failed`),
  counts (`read`, `applied`, `unchanged`, `quarantined`), `reason_code`, timestamps.
- `pull_checkpoint`: PK `(pull_id, page)`, committed in the same transaction as the page.
- `dead_letter`: `tenant_id`, `pull_id`, `source`, `position`, `error_code`, `created_at`. No content.
- `audit_log`: `tenant_id`, `actor`, `action`, `record_id` (nullable), `detail` (counts and codes
  only), `at`. Append only.
- Indexes: `(tenant_id, care_manager_search)`, `(tenant_id, risk_level)`, `(tenant_id, deceased)`.
- Every query has `WHERE tenant_id = ?`, parameterized only.

## SQLite settings

`journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`. One connection per
request or per ingest run, closed in `finally`. Writes use `BEGIN IMMEDIATE`. Run a single uvicorn
worker. `DB_PATH` from env, default `data/service.db`. `:memory:` only in tests that do not test
persistence.

## Tests (only what is needed)

- Restart persistence: write an outcome, open a new store on the same file, read it back.
- Tenant predicate: rows for tenant `a` are invisible to tenant `b` through every read method.

## Exit checks

- Schema creates twice without error. Persistence and tenant tests pass.
- `grep` shows `sqlite3` imported only in `app/store/sqlite.py`.
