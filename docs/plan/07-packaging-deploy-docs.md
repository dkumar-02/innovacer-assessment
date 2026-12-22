# Stage 7: Packaging, deploy and hand-in (25 min)

## Packaging

- `Dockerfile`: `python:3.11-slim`, non-root user, install `requirements.txt`, copy `app/` and `data/`,
  `ENV DB_PATH=/app/state/service.db`, `CMD uvicorn app.main:create_app --factory --host 0.0.0.0
  --port ${PORT:-8000} --workers 1 --no-access-log`. `HEALTHCHECK` on `/healthz`. No secrets in the
  image. Docker is not installed locally, so the first build happens on Render. Keep the file simple
  and avoid anything that cannot be verified without Docker.
- `.dockerignore`: `.git`, `tests`, `*.db`, `docs`, `context`.
- `render.yaml`: web service, `runtime: docker`, health check path `/healthz`, env vars
  `ADMIN_API_KEY` and `READER_API_KEY` (`generateValue: true`), `SEED_ON_START=true`,
  `TENANT_ID=cascadia`, `STALE_AFTER_MINUTES=15`.
- Optional `k8s/` manifest (cuttable): Deployment (1 replica, `readinessProbe /readyz`,
  `livenessProbe /healthz`), Service, Secret reference, PVC for the DB path.

## Deploy

1. Push to GitHub, create the Render web service from the repo (blueprint or manual).
2. Read the generated keys from the Render dashboard. Hand them over privately (Q12), not in the repo.
3. Smoke test against the URL: `/healthz`, `/readyz`, lookup, search by care manager, worklist,
   outcome, `POST /admin/ingest` twice and compare counts, `/admin/status`.
4. Note the cold start. Mention an uptime pinger on `/healthz` in the README.

## Optional latency script (cuttable)

`scripts/bench_lookup.py`: generate 20,000 synthetic members into a temporary DB, hit lookup 2,000
times in-process, print p50, p95, p99. Put the p95 number in the README. The 5M load estimate is
written in the architecture note: about 10 GB per tenant at 2 KB per record, a point lookup stays on
a primary key index, and the 50,000-call full pull (about 3.5 hours at 4 requests per second) is the
real constraint.

## Documents

- `README.md`: what it is, run locally (venv, env vars, `uvicorn`, `pytest`), run in Docker, deploy to
  Render, endpoint table with `curl` examples, assumptions (link to `ASSUMPTIONS.md`), what was cut
  and why, data oddities found, persistence limitation on the free host.
- Data oddities to list: 3 deceased with DNC false, 4 pending, 9 DNC members with channel flags still
  true, 23 offset timestamps and 19 null contacts, 2 contacts dated after the snapshot, 4 closing
  claims dated after the snapshot, non-ASCII care manager name, 29 shared phone numbers, 4 duplicate
  name pairs on different keys (not merged, brief rules out cross-key matching), name and sex
  mismatches, no tenant field, claims with no event-time field.
- `ARCHITECTURE.md` (300 words max): scaling to 5M records per tenant with a queue and
  backpressure. Per-tenant job queue of page fetches, a worker pool behind one shared token bucket
  per source, bounded queue so slow database writes stop new fetches, 429 slows the whole pool,
  batched idempotent upserts (about 1,000 rows), Postgres partitioned by tenant with read replicas,
  tiered pull frequency or a source change feed because 5M records is 3.5 hours per pull. Then what
  SQLite gives up: one writer, no replicas, no partitions, and on Render's free tier the file does not
  survive a restart.
- `AI_USAGE.md` (150 words max): written by you (Q19). I will give you the list of AI outputs I
  corrected during the build. It needs: tools used and for what, one AI output rejected or fixed, and
  what you did yourself.
- Word counts checked with a command before commit.

## Final verification (against the handout, one by one)

Run the full test suite. Replay check on the deployed URL. Restart check locally. Grep logs. Then
write the report: what was built, which acceptance criteria were verified and how, and which were
not (for example Docker build, k8s, p95 at 20k if the script was cut).
