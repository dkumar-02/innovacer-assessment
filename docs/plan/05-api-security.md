# Stage 5: API and security (25 min)

Goal: the endpoints the handout lists, with tenant scope, auth, audit and fail-closed serving.

## Auth and tenancy

- `Authorization: Bearer <key>`. Keys come from env (Q12): `ADMIN_API_KEY`, `READER_API_KEY`, each
  mapped to `{tenant: cascadia, role, actor}`. Compare with `hmac.compare_digest`. Missing or wrong
  key gives 401. A role that is too low gives 403.
- The tenant comes only from the key. No request field can change it. A FastAPI dependency returns
  `Principal(tenant_id, role, actor)` and every store call receives `principal.tenant_id`.
- Roles: `reader` (lookup, search, worklist, record outcome), `admin` (everything, plus ingest and
  status).
- A key for tenant `b` asking for a tenant-`a` member gets 404 (not 403, so existence is not leaked).

## Endpoints

| Method and path | Role | Notes |
|---|---|---|
| `GET /healthz` | none | process alive. No data |
| `GET /readyz` | none | `store.ping()` and schema version. 503 otherwise. No data |
| `GET /v1/members/{member_key}` | reader | golden record, `last_synced_at`, `stale`, `contactable`, provenance summary (no raw values), claim history. Phone omitted when not contactable (Q7) |
| `GET /v1/members` | reader | filters: `care_manager`, `risk_level`, `gap`, `contactable`, `limit` (max 100, default 25), `offset`. Returns lean rows. No name filter (Q14) |
| `GET /v1/worklist` | reader | contactable members with open gaps, sorted by `priority_key`. Filters `care_manager`, `gap`, `limit`. Minimum fields (Q15) |
| `POST /v1/members/{member_key}/outcomes` | reader | body `{outcome, contacted_at?}`. Q8, Q9 |
| `POST /admin/ingest` | admin | reload bundled files. Returns counts |
| `GET /admin/status` | admin | stage 6 |

Every response that describes a member carries `last_synced_at`, `stale`, `contactable`.
`stale` is `now - last_synced_at > STALE_AFTER_MINUTES` or no complete pull yet (Q11).

## Outcome endpoint

- `outcome` must be one of the four values. `contacted_at` defaults to now (UTC), must carry an
  offset (offset-less is accepted as UTC and flagged `tz_assumed`), and may not be more than 5
  minutes in the future.
- Idempotency key `(tenant, member_key, contacted_at, outcome)`. First write returns 201, an
  identical replay returns 200 with the same body.
- It also goes through the same `merge_record` with source `outcome_api`, so an older outcome is
  stored in history but does not overwrite a newer `last_contact_at`.
- Non-contactable member gives 409 `member_not_contactable` (Q9). Unknown member gives 404.
- Written in one transaction with its audit row. Survives restart (stage 2 test).

## Fail-closed serving (second enforcement, the first is in the merge)

- `contactable` is recomputed from stored safety fields on every read through
  `safety.is_contactable`. It is never read from a cached flag.
- The worklist and any list the outreach agents call filter in SQL and again in Python. A unit test
  asserts that a member with DNC true, deceased, pending, or unknown status never appears.

## Audit (every authenticated access)

One `audit_log` row per call: actor, tenant, action (route template), record id for single-record
calls, result count for list calls, status code, time. No field values. List calls log counts, not
the id of each row.

## Errors and PHI

- Custom handlers for validation errors, HTTP errors and unhandled exceptions. Body is
  `{error_code, request_id}`. Validation errors list field names but never echo input values
  (FastAPI's default does echo them).
- Logs use the route template (`/v1/members/{member_key}`), never the real path (Q13). Uvicorn's
  access log is disabled.

## Tests

- 401, 403, 404 behavior. Tenant isolation through every endpoint with a second tenant seeded.
- Lookup of each of the 3 deceased and 4 pending members returns `contactable=false`, no phone.
- Worklist: never contains a non-contactable member. Order matches `priority_key`.
- Outcome: 201 then 200 on replay, 409 for a deceased member, older outcome does not overwrite.
- Restart: create the app on the same DB file twice, outcome still present.
- Validation error response contains no echoed input.

## Ambiguity to resolve (A1)

Should the audited safety reversal be exposed as an admin endpoint, or only as a Python function and
CLI? The handout does not ask for it. Default: function and CLI only, plus a test proving ingest
cannot clear the flags.

## Exit checks

All stage tests pass. Manual run with `curl` of lookup, search by care manager, worklist, outcome
and restart. Every response has the three safety-and-freshness fields.
