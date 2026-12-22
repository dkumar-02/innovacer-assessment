# Change note: Atlasyn bulk SMS export

Requested by Elena Tanaka. Campaign approved by Fatima Holloway. Campaign `atlasyn-sms-2026-12`,
open from 2026-12-22 to 2027-01-04 (14 daily pulls), then the endpoint returns `410`.

## What was added

- `GET /v1/exports/sms/{campaign_id}.csv`: a CSV download for Atlasyn. Nothing identifying is in the URL.
- A download-only key (`EXPORT_API_KEY`, role `exporter`). It is refused on every other endpoint.
  Admin can also call the export. Readers cannot.
- `GET /admin/exports/{campaign_id}/tokens/{token}` (admin only): turns a vendor row back into a member.
- A new `export_token` table. Nothing else in the existing tables changed, and no existing
  endpoint behaves differently. The 83 existing tests pass unchanged.

## The file

Five columns, in this order: `token, first_name, phone, preferred_language, gap_category`.
UTF-8, CRLF line ends, header row, sorted by token. No member key, last name, birth year, measure
code, or timestamp.

- `phone` is E.164 (`+15855550109`), which Atlasyn confirmed they want.
- `gap_category` is `diabetes check` for a GSD gap, otherwise `preventive screening`
  (BCS-E or COL-E). A member with several gaps gets one row and one text, labelled `diabetes check`
  if any gap is a diabetes gap.
- Response headers carry the row count and a SHA-256 of the file. They carry no member data.

## Who is left out

Eligibility is recomputed from the current golden records on every pull. A member is excluded if any
of these is true, and an unknown value always excludes:

1. deceased, 2. do-not-contact is true or unknown, 3. not `active` (pending, unknown),
4. SMS not allowed (`contact_prefs.sms` is not `true`), 5. last outcome was `wrong_number`,
6. no open gap left after claims, 7. no first name or no valid phone,
8. the phone number is held by more than one member (see "Shared phone numbers").

Each row is also checked a second time just before it is written. A row that fails stops the export.

On the 112 loaded members: 12 rows exported. Left out (first reason found): 3 deceased, 16 opted out,
4 pending, 46 without SMS consent, 5 wrong number, 26 on shared phone numbers.

## The token: stable in a campaign, different between campaigns

`token = HMAC-SHA256(secret, tenant | campaign | member_key)`, first 128 bits, base32, 26 characters.

- **Within the campaign** a member always gets the same token. Atlasyn's daily re-pulls therefore
  show the same people with the same tokens, so Atlasyn can match them and never text anyone twice.
  Members whose gap closed, who opted out, died or lost SMS consent simply disappear from the next
  file. Newly eligible members appear with new tokens.
- **Across campaigns** the token changes, and it contains nothing of the member key and cannot be
  reversed without the secret. Atlasyn cannot build a lasting profile.
- The token needs no stored state, so it survives a restart of the free host. Cascadia also keeps
  the token-to-member mapping in `export_token` and can look a vendor row up through the admin endpoint.
- The same input always produces a byte-identical file (checked by test, including a pull "a day later"
  and a pull from a database rebuilt from scratch).

**What we cannot guarantee.** We guarantee one row per member and a stable token. Whether Atlasyn
skips tokens it has already texted is on their side. Rotating `EXPORT_TOKEN_SECRET` during the
campaign would change every token and cause double texts. Do not rotate it until the campaign ends.

## Decisions and their risks

**Shared phone numbers (my choice).** Elena worried that two health texts to one phone could reveal
something to a household member. A number held by more than one member (in any status) is left out
for all of them. Cost: 26 of the 38 otherwise eligible members get no text, and they stay reachable
through the call worklist. Risk that remains: a text can still be read by someone else with access to
the phone, so the wording should stay generic (the file only carries a generic category). To reach
more people, change `build_export` to keep one member per number. That was not done because the
member kept would be arbitrary.

**SMS consent.** The service requires `contact_prefs.sms = true`. 46 members who allow calls but not
texts are excluded. Consent risk: the flag in the source data is the only evidence of consent. We
cannot see how or when it was given, so Compliance should confirm that the flag means consent to
marketing-style reminder texts, not just a channel preference.

**Wrong numbers.** Anyone whose last outcome was `wrong_number` is left out. Older wrong-number
information that never reached the outcome field cannot be seen.

**Stale data.** Elena accepted serving with a warning. Old data is served with `X-Data-Stale: true`
and a warning header. Deceased and opt-out status are never cached: they are read from the current
golden record on every pull, and opt-out and deceased can only be set, never cleared, by a load. The
export is refused (`503 member_data_unverified`) if the most recent member sync failed, is partial or
is still running, because those flags might then be behind. In this prototype a "sync" is a reload of
the bundled files, so "current" means current as of the last load. A real source feed would need the
same check against the real feed.

## Limits and open items

- Phone numbers are assumed to be North American. Others are excluded as invalid.
- The token mapping lives in the same SQLite file. On Render's free tier a restart empties it. Tokens
  stay the same, and the next pull rebuilds the mapping for everyone then eligible. Members who dropped
  out before the restart are not rebuilt.
- The export reads all of a tenant's members in one query. That is fine at 20,000 and would need a
  database-side query at millions of rows.

## To run it

On Render add `EXPORT_API_KEY` (give only this to Atlasyn) and `EXPORT_TOKEN_SECRET` (keep private,
never rotate during the campaign). `EXPORT_CAMPAIGN_ID` and `EXPORT_CAMPAIGN_ENDS_ON` default to the
values above.

```bash
curl -H "Authorization: Bearer $EXPORT_API_KEY" -o atlasyn.csv \
  https://member-golden-record.onrender.com/v1/exports/sms/atlasyn-sms-2026-12.csv
```
