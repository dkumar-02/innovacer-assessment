# Assumptions

Each item has a fallback. Items marked "decision" were confirmed during planning.

| # | Assumption | Fallback if wrong |
|---|---|---|
| 1 | Single tenant `cascadia`. The data has no tenant field. | Configure `TENANT_ID`. |
| 2 | Tie-break source priority is `outcome_api` > `member_snapshot` > `claims_feed`. Set in config. | Change the table in `app/config.py`. |
| 3 | `snapshot_date` is the event time for snapshot fields, taken as 00:00 UTC. A date is not flagged `tz_assumed`. Provenance records date precision. | Use end of day. |
| 4 | `pending` members are not contactable. Only `active` is. | Allow `pending` by config. |
| 5 | A member with both `phone` and `sms` false is not contactable. No such rows exist. | Ignore channels. |
| 6 | Worklist order: risk level, then number of open gaps, then oldest last contact (never contacted first), then `member_key`. | Change the key in `app/domain/priority.py`. |
| 7 | A last outcome of `wrong_number` keeps the member on the worklist with `verify_phone=true`. | Demote or exclude. |
| 8 | Lookup and search return non-contactable members with `contactable=false` and no phone. The worklist excludes them. | Hide them from search too. |
| 9 | Accepted outcomes are `reached`, `voicemail`, `no_answer`, `wrong_number`. No free-text note, to avoid PHI. | Add values or a coded note. |
| 10 | Recording an outcome for a non-contactable member returns 409. | Accept and flag it. |
| 11 | A quarantined record still applies its safe values (`do_not_contact=true`, deceased). | Skip them. |
| 12 | Staleness threshold is 15 minutes (config). File data is stale 15 minutes after load. `POST /admin/ingest` reloads. | Raise the threshold. |
| 13 | Auth is two static bearer keys from environment variables, each bound to a tenant and a role. | Use an identity provider. |
| 14 | Care manager may appear in a query string (staff name). No search by member name. | Use a care manager id. |
| 15 | The lookup returns the full profile. The worklist returns the minimum and no name. | Strip names from lookup. |
| 16 | The bearer API has no sessions. The optional status page keeps the key in memory and clears it after 15 minutes idle. | Add server sessions. |
| 17 | An empty `open_gaps` list in a snapshot means "no gaps" and can overwrite if newer. Missing or null never overwrites. | Treat empty as blank. |
| 18 | A newer snapshot that still lists a gap reopens it after a claim closed it (newest event time wins). | Make claim closures permanent. |
| 19 | Claims with the same key and different content: newer `received_date` wins, then the greater hash. | Reject changes. |
| 20 | Claims for members not yet loaded are stored and counted as unmatched, not dead-lettered. | Dead-letter them. |
| 21 | Contacts dated after the snapshot date are kept and counted as an anomaly. | Reject them. |
| 22 | The safety reversal exists as a function and CLI with an approver and audit row. No endpoint. | Add an admin endpoint. |
| 23 | Absence tracking, the live API client, retries, scheduler and circuit breaker are cut. | See `ARCHITECTURE.md`. |
| 24 | Render's free disk is ephemeral. Data reloads from the bundled files on start, and outcomes written after deploy are lost on restart. | Postgres or a persistent volume. |
| 25 | `golden_member`, `claim_event` and `contact_outcome` are unchanged by a replay. `pull_run`, `pull_checkpoint` and `audit_log` are append-only logs and grow. | none |
| 27 | Search has no `contactable` filter (limit and offset would be wrong if filtered after the query). The worklist is the contactable view. | Add a SQL-side filter. |
| 28 | A pull with fewer pages than `total_pages` is `partial` and loaded pages stay. | Fail the pull. |
| 29 | Dead-letter rows are append-only per pull, so a replay of a bad file adds rows again. | De-duplicate by position and code. |
| 30 | A quarantined record is only applied for its safe values, and only if the member already exists. | Create a stub member. |
| 31 | Lookup latency was measured in-process at 20,000 synthetic records (p95 119 ms). Network time is not included. | Measure on the deployed host. |
| 32 | SMS export: only members with `contact_prefs.sms = true`, not `wrong_number`, with an open gap, a first name and a valid North American phone. Phones are written as E.164. | Change `exclusion_reason`. |
| 33 | SMS export: a phone number held by more than one member (any status) is left out for all of them. 26 of 38 candidates in the sample data. | Keep one member per number. |
| 34 | SMS export: tokens are `HMAC(secret, tenant, campaign, member_key)`. Stable inside a campaign, different between campaigns. The secret must not rotate mid-campaign. | Random tokens stored in `export_token`. |
| 35 | SMS export is served with a warning when data is stale, but refused when the latest member sync is failed, partial or running. | Always refuse when stale. |
| 36 | The campaign closes after `EXPORT_CAMPAIGN_ENDS_ON` (410). | Remove the end date. |
| 26 | Prototype data is synthetic. Real PHI stays blocked until the BAA and retention period are confirmed with Fatima. | none |
