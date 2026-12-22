# Build plan: overview

Source of truth for requirements: `context/AGENT_BRIEF.md` (the brief) and the build-stage handout.
Where the two differ, the handout and the 140-minute limit win on scope, and the brief wins on
safety and data rules. Stage files: `01-` to `07-` in this folder.

## Decisions (already agreed)

- SQLite behind a `MemberStore` interface. Postgres is the documented scale target.
- Host: Render free web service (Docker). Its disk is ephemeral, so outcomes written after deploy
  are lost on restart or redeploy. This goes in the README and the architecture note.
- Tenant: single tenant `cascadia`. The data has no tenant field.
- `recent_claims.json` closes gaps (see `03-ingestion.md`).

## Stack

Python 3.11 (installed locally), FastAPI, uvicorn, stdlib `sqlite3` (no ORM, so SQL stays
Postgres-compatible), pytest, httpx. No Docker is installed locally, so the image is first built
by Render. Keep the Dockerfile simple.

## Stages and time budget (140 min)

| # | Stage | Min | Output |
|---|---|---|---|
| 1 | Foundation and design docs | 10 | scaffold, field table, design note, `ASSUMPTIONS.md` |
| 2 | Store layer | 15 | schema, `MemberStore`, `SqliteMemberStore` |
| 3 | Domain core | 25 | normalize, merge, safety, gaps, priority (pure functions) and tests |
| 4 | Ingestion | 20 | loaders, pull runs, checkpoints, dead letter, idempotency and tests |
| 5 | API and security | 25 | auth, tenant scope, lookup, search, worklist, outcomes, audit, health |
| 6 | Observability and admin | 10 | structured logs, status view, `/metrics` |
| 7 | Packaging, deploy, docs | 25 | Dockerfile, Render, README, architecture note, AI note |

Total 130 min, 10 min buffer. Cut order if time runs short (first cut first):
Kubernetes manifest, 20k latency script, HTML status page, `/metrics`, accent-folded search.
Never cut: safety rules, idempotency, merge by event time, tenant scope, no-PHI logs, tests on
merge, idempotency and priority.

Each stage ends with: tests for that stage green, one or more small commits, `git push`.
A stage does not start until the previous one passes its exit checks.

## Requirement trace (handout, then brief acceptance criteria)

| Requirement | Stage |
|---|---|
| Load exports into one golden record per member | 3, 4 |
| Loading the same files twice changes nothing | 3, 4 (test) |
| Conflicts merge by event time, not arrival order | 3 (test) |
| Look up a member | 5 |
| Search or filter, for example by care manager | 5 |
| Prioritised worklist | 3 (logic), 5 (endpoint) |
| Contact outcome saved, survives restart | 2, 5 (test) |
| Who may be shown or contacted (opt-out, deceased, unknown) | 3, 5 |
| Tenant-scoped records | 2, 5 (test) |
| `/healthz`, `/readyz` | 5 |
| Structured logs with no PHI | 6 (test) |
| Dockerfile | 7 |
| Minimal admin or status view | 6 |
| Tests on merge, idempotency, priority | 3, 4 |
| Deployed URL, public repo, small commits | 7, all |
| README (run, assumptions, cuts, data oddities) | 7 |
| Architecture note (300 words max) | 7 |
| AI-usage note (150 words max) | 7 |
| Stretch: `/metrics`, dead letter, audit trail | 6, 4, 5 |
| Brief: late older record never overwrites newer | 3 |
| Brief: null never erases populated | 3 |
| Brief: mixed UTC and offsets, offset-less flagged | 3 |
| Brief: newer record cannot clear DNC or deceased | 3 |
| Brief: unknown safety status gives `contactable=false` | 3, 5 |
| Brief: crash mid-pull keeps committed pages, correct status | 4 |
| Brief: more than 5% bad records, not applied, alert | 4 |
| Brief: tenant cannot read another tenant's data | 5 |
| Brief: no seeded names or IDs in logs, URLs, error output | 5, 6 |
| Brief: p95 lookup under 200 ms at 20k, load estimate for 5M | 7 (optional script, note) |

## Scope cut from the brief (to list in the README under "what I cut")

Live source-API client, rate limiter, retry and backoff, scheduler and leases, circuit breaker,
absence tracking (`possibly_inactive`), the `source_record` staging table, `match_candidates` hook
beyond an empty interface, Postgres implementation, row-level security, caching. The files stand in
for the source API, so the client-side items have nothing to talk to. They are described in the
architecture note.

## Open questions (each has a default; stages assume the default)

| # | Question | Default |
|---|---|---|
| Q1 | Source priority table for ties. | `outcome_api` > `member_snapshot` > `claims_feed`. Config. |
| Q2 | Event time for snapshot fields that have no own timestamp. | `snapshot_date` as 00:00 UTC. It is a date, so `tz_assumed=false`, and provenance records `precision=date`. |
| Q3 | Treat `pending` as not contactable. | Yes (fail closed). Only `active` is contactable. |
| Q4 | `contactable` when `phone` and `sms` are both false and no DNC. | Not contactable. No such rows exist today. |
| Q5 | Worklist priority formula. | risk rank (Very High, High, Moderate, Low), then number of open gaps, then oldest last contact first (never contacted first), then `member_key`. |
| Q6 | Members whose last outcome is `wrong_number` (13). | Stay on the worklist, with `verify_phone=true`. No rank change. |
| Q7 | Does the search endpoint return non-contactable members. | Lookup and search return them with `contactable=false` and no phone. Only the worklist excludes them. |
| Q8 | Accepted outcome values. | `reached`, `voicemail`, `no_answer`, `wrong_number`. No opt-out outcome and no free-text note (PHI risk). |
| Q9 | Outcome for a non-contactable member. | Reject with 409. |
| Q10 | Quarantined record that carries a safe value (DNC true or deceased). | Still apply the safe value, nothing else. The brief says safe wins on any conflict. |
| Q11 | Staleness. | Threshold from env, default 15 min per brief. File data goes stale 15 min after load, so `stale=true` is the honest answer. `POST /admin/ingest` reloads the bundled files. |
| Q12 | Auth. | Static bearer keys from env (`ADMIN_API_KEY`, `READER_API_KEY`), each bound to tenant and role. Reviewer key handed over privately in the submission. |
| Q13 | Brief says IDs belong in URL paths, and the acceptance test says no IDs in URLs or logs. | Keep `/members/{member_key}`. Never log paths, only route templates. Disable the uvicorn access log. |
| Q14 | Care manager as a query parameter. | Allowed. It is a staff name, not member PHI. No search by member name. |
| Q15 | Should names be returned. | Lookup returns the full profile for `reader` and `admin`. The worklist returns the minimum (no name). |
| Q16 | Session timeout. | Bearer API has no sessions. The optional HTML status page keeps the key in memory only and clears it after 15 min idle. |
| Q17 | Repo contents. | Move the JSON exports to `data/`. Decide whether `context/` (the brief) and `api_quickstart.md` go in the public repo. |
| Q18 | Push policy. | Push to `origin/main` after each stage. |
| Q19 | AI-usage note. | You write the final text. I keep a list of AI outputs I fixed for you to choose from. |
| Q20 | Absence tracking and retry client cut. | Cut, listed in the README. |
| Q21 | Empty `open_gaps` list in a snapshot. | Counts as an explicit "no gaps" and can overwrite if newer. Missing or null never overwrites. |
