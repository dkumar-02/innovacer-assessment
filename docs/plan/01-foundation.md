# Stage 1: Foundation and design docs (10 min)

Goal: a runnable empty project and the documents the brief requires before any logic is coded.

## Tasks

1. Repo hygiene
   - `git mv` the four JSON exports into `data/` (Q17). Keep `api_quickstart.md` where it is, or
     move it to `docs/source/`.
   - `.gitignore`: `__pycache__/`, `.venv/`, `*.db`, `*.db-wal`, `*.db-shm`, `.env`, `.pytest_cache/`.
   - Commit 1: "chore: move source exports to data/, add gitignore".
2. Scaffold (empty modules with docstrings only)
   ```
   app/__init__.py
   app/config.py            settings from env, dataclass, no globals read at import time
   app/main.py              create_app(settings) factory
   app/domain/              normalize.py merge.py safety.py gaps.py priority.py (stage 3)
   app/store/               base.py sqlite.py schema.sql (stage 2)
   app/ingest/              loader.py (stage 4)
   app/api/                 routers (stage 5)
   tests/
   data/
   docs/
   requirements.txt         fastapi, uvicorn, pydantic; requirements-dev.txt adds pytest, httpx
   ```
3. `docs/FIELD_TABLE.md`: name, type, nullable, PHI, event-time source, merge rule, for every field.
   Use the table below as the draft.
4. `docs/DESIGN.md` (short): confirms or corrects brief sections 4 to 7 against the real docs.
   Corrections to record:
   - Source is two JSON exports and a claims file, not a live API.
   - Page style is `page` with `total_pages` and `next_page`; there is a `snapshot_date`.
   - Claims have no event-time field, so `service_date` is the event time (assumption).
   - Metadata says 429 carries `Retry-After`; the brief assumes it may be absent. No client exists in
     the prototype, so this does not matter yet.
   - `POST /v1/outcomes` is not implemented upstream, so outcomes are stored locally.
   - IDs in URLs versus the "no IDs in URLs" acceptance test (Q13).
5. `ASSUMPTIONS.md`: every assumption with its fallback. Seed it from the open questions in
   `00-overview.md` and the data oddities. Update it at the end of each stage.
6. `GET /healthz` returning `{"status":"ok"}` as the first deployed slice target.

## Field table (draft)

| Field | Type | Nullable | PHI | Event time | Merge rule |
|---|---|---|---|---|---|
| member_key | string `SYN-M-######` | no | identifier | none | composite key with tenant, never merged |
| first_name, last_name | string | no | yes | snapshot_date | newest wins, null/blank never overwrites |
| sex | `M`/`F` | no | yes | snapshot_date | same |
| birth_year | int | no | yes | snapshot_date | same |
| preferred_language | string | no | yes | snapshot_date | same |
| phone | string | no | yes | snapshot_date | same, hidden unless contactable |
| care_manager | string (staff) | no | no | snapshot_date | same, also stored in a search-normalized column |
| risk_level | enum Low/Moderate/High/Very High | no | yes | snapshot_date | same |
| open_gaps | list of GSD/COL-E/BCS-E | no | yes | snapshot_date | snapshot list minus gaps closed by a claim with `service_date >= snapshot_date` |
| last_contact_at + last_contact_outcome | timestamp + enum | yes | yes | last_contact_at | merged as one pair, newest wins. Null pair never overwrites |
| contact_prefs.phone, .sms | bool | no | yes | snapshot_date | newest wins |
| contact_prefs.do_not_contact | bool | no | yes | n/a | sticky: true stays true. Only audited reversal clears |
| enrollment_status | active/pending/deceased | no | yes | snapshot_date | `deceased` is sticky via a separate flag. Only audited reversal clears |

Claims (`recent_claims.json`): `member_key`, `code`, `service_date`, `received_date`, `note`. Event time
`service_date`, ingest time `received_date`.

## Exit checks

- `pytest` runs (zero tests is fine), `uvicorn` starts, `/healthz` returns 200.
- The three documents exist and name every open question they depend on.
- Commits pushed (Q18).
