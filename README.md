# Member Golden Record Service

Loads the Cascadia member exports and claims, keeps **one golden record per member**, and serves
lookup, search and a prioritised outreach worklist. Contact outcomes are saved and survive a
restart. All data is synthetic.

- **Deployed URL:** https://member-golden-record.onrender.com  (free Render host: the first request after
  idle can take about a minute while it wakes up)
- **Reviewer keys:** handed over with the submission, not stored in this repo. See
  [Using the API](#using-the-api-and-the-keys).
- **Stack:** Python 3.11, FastAPI, SQLite (stdlib `sqlite3`), pytest. Why SQLite: see below.

## Run it

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
$env:ADMIN_API_KEY="choose-a-long-random-value"
$env:READER_API_KEY="choose-another-long-random-value"
$env:SEED_ON_START="true"
.\.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000 --no-access-log
```

On Linux or macOS use `export` and `.venv/bin/python`. On first start with an empty database the
service loads `data/` (112 members, 8 claims).

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_API_KEY`, `READER_API_KEY` | none | Bearer keys. A role is set only for keys that are present. |
| `EXPORT_API_KEY` | none | Download-only key for the vendor SMS export. |
| `EXPORT_TOKEN_SECRET` | none | Secret for export tokens. Without it the export returns 503. Never rotate it during a campaign. |
| `EXPORT_CAMPAIGN_ID`, `EXPORT_CAMPAIGN_ENDS_ON` | `atlasyn-sms-2026-12`, `2027-01-04` | The one campaign the export serves, and its last day. |
| `TENANT_ID` | `cascadia` | Tenant the keys belong to. |
| `DB_PATH` | `state/service.db` | SQLite file. |
| `DATA_DIR` | `data` | Folder with the exports. |
| `SEED_ON_START` | `false` | Load the exports at start when the tenant has no members. |
| `STALE_AFTER_MINUTES` | `15` | Age after which `stale` is true. |
| `BAD_RECORD_THRESHOLD` | `0.05` | Share of bad rows above which a pull is not applied. |

Other ways to run: `python -m app.ingest` loads the files from the command line and prints counts.
`docker build -t member-golden-record . && docker run -p 8000:8000 -e ADMIN_API_KEY=... -e READER_API_KEY=... member-golden-record`
(the Dockerfile has not been built on the author's machine, which has no Docker. Render builds it).
`python -m pytest` runs the tests. `python -m scripts.bench_lookup` measures lookup latency.

## Using the API and the keys

The service has no user accounts. Callers authenticate with a **bearer key** that the operator sets
as an environment variable. Send it in the `Authorization` header on every request, written as
`Bearer <key>`. A key also fixes the tenant (`cascadia`), so a caller cannot choose a tenant.

| Key (environment variable) | Role | Can use |
|---|---|---|
| `READER_API_KEY` | reader | lookup, search, worklist, record an outcome |
| `ADMIN_API_KEY` | admin | everything a reader can, plus `/admin/ingest`, `/admin/status`, `/admin` and `/metrics` |
| `EXPORT_API_KEY` | exporter | only the vendor SMS export download (see below). Refused everywhere else. |

`/healthz`, `/readyz` and the `/admin` page shell need no key. Anything else without a valid key
returns `401`. A reader key on an admin endpoint returns `403`. Keys go in the header only, never in
the URL. Reviewers receive both keys with the submission.

Try it against the deployed service (replace the two key values):

```powershell
$u = "https://member-golden-record.onrender.com"
$reader = @{ Authorization = "Bearer <READER_API_KEY>" }
$admin  = @{ Authorization = "Bearer <ADMIN_API_KEY>" }

Invoke-RestMethod "$u/readyz"                                           # no key needed
Invoke-RestMethod "$u/v1/worklist?limit=5" -Headers $reader             # prioritised worklist
Invoke-RestMethod "$u/v1/members/SYN-M-060892" -Headers $reader         # one member
Invoke-RestMethod "$u/v1/members?care_manager=engstrom%20k." -Headers $reader
Invoke-RestMethod "$u/v1/members/SYN-M-060892/outcomes" -Method Post -Headers $reader `
  -ContentType "application/json" -Body '{"outcome":"reached"}'          # record an outcome
Invoke-RestMethod "$u/admin/ingest" -Method Post -Headers $admin         # replay: nothing changes
Invoke-RestMethod "$u/admin/status" -Headers $admin                      # ingest statistics
```

The same calls with curl:

```bash
URL=https://member-golden-record.onrender.com
curl -H "Authorization: Bearer $READER_API_KEY" "$URL/v1/worklist?limit=5"
curl -H "Authorization: Bearer $READER_API_KEY" "$URL/v1/members/SYN-M-060892"
curl -X POST -H "Authorization: Bearer $READER_API_KEY" -H "Content-Type: application/json" \
     -d '{"outcome":"reached"}' "$URL/v1/members/SYN-M-060892/outcomes"
curl -X POST -H "Authorization: Bearer $ADMIN_API_KEY" "$URL/admin/ingest"
```

Things worth trying: look up a deceased member (`SYN-M-581163`) and see `contactable=false` with no
phone. Record an outcome for that member and get `409`. Run `/admin/ingest` and compare the counts
before and after. The `/admin` page in a browser asks for the admin key and shows the same status;
it keeps the key in memory and clears it after 15 minutes without activity.

To run your own copy, choose any long random strings for the two keys (for example 40 random
characters) and set them as `ADMIN_API_KEY` and `READER_API_KEY` (see "Run it" above). If neither
variable is set, every protected call returns `401`.

## Endpoints

All except the probes need the `Authorization: Bearer <key>` header described above.
The tenant comes from the key.

| Method and path | Role | Purpose |
|---|---|---|
| `GET /healthz`, `GET /readyz` | none | Liveness, and database plus schema check. |
| `GET /v1/members/{member_key}` | reader | Full lookup with `contactable`, `stale`, `last_synced_at`, claims and recent outcomes. |
| `GET /v1/members?care_manager=&risk_level=&gap=&limit=&offset=` | reader | Search. Lean rows, no names. |
| `GET /v1/worklist?care_manager=&gap=&limit=` | reader | Prioritised list of contactable members with open gaps. |
| `POST /v1/members/{member_key}/outcomes` | reader | Body `{"outcome": "reached\|voicemail\|no_answer\|wrong_number", "contacted_at": "<optional ISO time>"}`. |
| `POST /admin/ingest` | admin | Reload the bundled files. Shows that a replay changes nothing. |
| `GET /admin/status`, `GET /admin` | admin | Ingest statistics (counts only). `/admin` is a small page that asks for the key. |
| `GET /metrics` | admin | Prometheus text. |
| `GET /v1/exports/sms/{campaign_id}.csv` | exporter, admin | Atlasyn bulk SMS file (CSV). See [`docs/CHANGE_NOTE_sms_export.md`](docs/CHANGE_NOTE_sms_export.md). |
| `GET /admin/exports/{campaign_id}/tokens/{token}` | admin | Look up which member a vendor token belongs to. |

## How it behaves

- **Merge:** per field, the newest event time wins. Ties go to source priority (`outcome_api` >
  `member_snapshot` > `claims_feed`), then to the greater content hash. A null or blank never
  overwrites a value. Arrival order never matters. Each field keeps provenance (source, event time,
  ingest time, `tz_assumed`, hash). `last_contact_at` and its outcome merge as one pair.
- **Event time:** snapshot fields use `snapshot_date`. The contact pair uses `last_contact_at`. Claims
  use `service_date`. Timestamps are converted to UTC. One without an offset is read as UTC and flagged.
- **Idempotency:** loading the same files again changes no row (checked by hashing the tables).
  `pull_run`, `pull_checkpoint` and `audit_log` are append-only logs and do grow.
- **Claims** close care gaps. A `closes_gap` claim for a measure code dated on or after the snapshot
  removes that gap from `open_gaps`, whichever file loads first.
- **Who may be contacted:** only `active` members who have not opted out, are not deceased and allow
  at least one channel. Anything missing or unknown counts as not contactable. `do_not_contact` and
  deceased are sticky: ingest can never clear them. Only an audited reversal can
  (`reverse_safety_flag`, needs an approver and a reason code; no endpoint). The check runs in the
  merge and again on every read. The worklist drops non-contactable members on the server.
- **Failures:** each page commits with its checkpoint. A crash keeps committed pages and marks the pull
  `partial` or `failed`. Bad rows go to `dead_letter` with a code and position and no content. If
  more than 5% of a pull is bad, nothing is applied and an alert line is logged.
- **No PHI in logs:** log fields are allow-listed. Logs show route templates, never real paths, and
  error bodies never echo input. Audit rows hold actor, action and record ID, never field values.

## Why SQLite and Render

SQLite is simple, free and durable on a real disk, and 20,000 records is far inside what it handles.
All access goes through `MemberStore`, and the SQL avoids SQLite-only features, so Postgres is a driver
swap. **Limitation:** Render's free web service has an ephemeral disk. A restart or redeploy wipes
the file. The service rebuilds members from the bundled files at start, but outcomes recorded after
deploy are lost. This is a hosting limit and not a design choice. A persistent volume or managed
Postgres fixes it. Persistence across restarts is proven by a test that reopens the same database file.

## Assumptions

Listed in [`ASSUMPTIONS.md`](ASSUMPTIONS.md) with a fallback for each. Field list in
[`docs/FIELD_TABLE.md`](docs/FIELD_TABLE.md), design checks in [`docs/DESIGN.md`](docs/DESIGN.md),
scaling in [`ARCHITECTURE.md`](ARCHITECTURE.md).

## What I cut

- The live source client: rate limiter, retry and backoff, scheduler, leases and circuit breaker.
  The input is files, so there is nothing to call. The architecture note covers them.
- Absence tracking (`possibly_inactive`), the raw `source_record` staging table, row-level security,
  caching, and a Postgres implementation. `match_candidates` (cross-key matching) is not built.
- Search by member name (names are PHI and would sit in URLs) and a `contactable` search filter.
- An endpoint for the audited safety reversal. It exists as a function only.
- Docker was not built locally.

## Odd things found in the data

- 3 members are `deceased` but have `do_not_contact=false` and open gaps. 4 are `pending`.
- 9 of 16 opted-out members still have `phone` or `sms` set to true. Opt-out wins.
- `last_contact_at` mixes `Z` (70), `-05:00` or `-06:00` (23) and null (19). Null always comes with a null outcome.
- Two contacts (SYN-M-722481, SYN-M-909744) are dated after the snapshot date of 2026-12-10.
- The 4 `closes_gap` claims are dated 12-11 to 12-14, after the snapshot, so the snapshot still lists those gaps as open.
- Claims have no event-time field, so `service_date` is used. Three claim codes (`A1C-LAB`, `FLU`, `AWV`) are not measures.
- One care manager name has a non-ASCII letter (`Engström K.`). Search ignores case and accents.
- 29 phone numbers are shared across members, and 4 name pairs repeat under different keys. They are not merged (cross-key matching is out of scope).
- 13 members' last outcome is `wrong_number`. They stay on the worklist with `verify_phone=true`.
- Names do not match `sex` in some rows (synthetic data). The data has no tenant field, so everything loads under `cascadia`.

## Performance

`python -m scripts.bench_lookup` loads 20,000 synthetic members (11.8 s) and times 2,000 random
lookups in-process on the author's Windows laptop. Each lookup includes authentication, the query and
the audit-row write:

| p50 | p95 | p99 |
|---|---|---|
| 42.8 ms | 119.1 ms | 172.8 ms |

This is under the 200 ms target, measured in-process without network time. Treat it as an estimate
and rerun it on the deployed host.

At 5M records a point lookup is still one primary-key read. The table is about 10 GB per tenant, so
the work is in ingestion (see `ARCHITECTURE.md`).
