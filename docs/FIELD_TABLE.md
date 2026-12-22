# Field table

Every member field is treated as PHI unless the metadata says otherwise. The metadata does not
classify any field as non-PHI, so only `care_manager` (a staff name) is treated as non-PHI (assumption).

| Field | Type | Nullable | PHI | Event time used for conflicts | Merge rule |
|---|---|---|---|---|---|
| member_key | string `SYN-M-######` | no | identifier | none | Composite key with tenant. Never merged. |
| first_name, last_name | string | no | yes | `snapshot_date` | Newest wins. Null or blank never overwrites. |
| sex | `M` or `F` | no | yes | `snapshot_date` | Same. |
| birth_year | int | no | yes | `snapshot_date` | Same. |
| preferred_language | string | no | yes | `snapshot_date` | Same. |
| phone | string | no | yes | `snapshot_date` | Same. Returned only for contactable members. |
| care_manager | string (staff) | no | no | `snapshot_date` | Same. A search-normalized copy is also stored. |
| risk_level | Low, Moderate, High, Very High | no | yes | `snapshot_date` | Same. |
| open_gaps | list of GSD, COL-E, BCS-E | no | yes | `snapshot_date` | Snapshot list minus gaps closed by a `closes_gap` claim with `service_date >= snapshot_date`. |
| last_contact_at + last_contact_outcome | timestamp + enum | yes | yes | `last_contact_at` | Merged as one pair. Newest wins. A null pair never overwrites. |
| contact_prefs.phone, contact_prefs.sms | bool | no | yes | `snapshot_date` | Newest wins. `false` is a real value. |
| contact_prefs.do_not_contact | bool | no | yes | none | Sticky. Once `true` it stays `true`. Only the audited reversal clears it. Missing or unparseable is unknown and means not contactable. |
| enrollment_status | active, pending, deceased | no | yes | `snapshot_date` | `deceased` is sticky through a separate flag. Only the audited reversal clears it. |

## Claims (`recent_claims.json`)

| Field | Type | Role |
|---|---|---|
| member_key | string | Join key. Claims may arrive before the member. |
| code | string | Measure codes `GSD`, `BCS-E`, `COL-E` can close a gap. Others are informational. |
| service_date | date | Event time. |
| received_date | date | Ingest time. Records the claim lag. |
| note | `closes_gap` or `informational` | Only `closes_gap` on a measure code changes `open_gaps`. |

## Outcomes (written by this service)

`member_key`, `outcome` (`reached`, `voicemail`, `no_answer`, `wrong_number`), `contacted_at` (UTC),
`recorded_at`, `recorded_by`. The idempotency key is tenant, member, `contacted_at` and outcome.

## Provenance (per field, in `golden_member.provenance`)

`source`, `event_time` (UTC), `ingest_time`, `tz_assumed`, `content_hash`. No values beyond the field itself.
