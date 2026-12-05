# Backend

No server yet — the frontend is static and reads its data from `frontend/data/map-data.json` (also embedded in `frontend/index.html`).

This folder holds the same 155-place dataset in relational form, ready for a future API:
- `db/schema.sql` — tables (PostgreSQL; also loads in SQLite)
- `db/data.sql` — data (re-runnable: clears and reloads)
- `csv/` — the same tables as CSV

Load locally: `sqlite3 places.db < db/schema.sql && sqlite3 places.db < db/data.sql`

See `../docs/DATA.md` for the schema and the counts to verify.

## Bilt Neighborhood Dining check — `scripts/bilt_verify.py`

Looks places up in Bilt's public merchant search (`https://api.biltrewards.com/public/merchants`, the endpoint bilt.com/rewards/dining uses). No login or API key. Python 3 standard library only.

```bash
python3 backend/scripts/bilt_verify.py check "Fushimi"
python3 backend/scripts/bilt_verify.py check "Sushi of Gari" --lat 40.7605 --lon -73.9897 --json
python3 backend/scripts/bilt_verify.py audit            # every place in frontend/data/map-data.json
```

`audit` writes `reports/bilt_audit.json` with one result per place:

| status | meaning |
|---|---|
| `enrolled` | Bilt lists it and `eligibleForRewards` is true; includes the Bilt id and daily points multiplier |
| `listed_not_eligible` | Bilt lists it but marks it not eligible |
| `possible_match` | a similar name nearby — check by hand |
| `not_found` | nothing in Bilt's search that matches |
| `error` | the request failed |

To put the results on the site, run `python3 backend/scripts/bilt_verify.py apply` (add `--dry-run` to preview). Eligibility is Bilt-only: each `enrolled` place becomes Verified (Bilt), with Bilt's listing name, address and points rate in its note. Every other place gets empty eligibility fields (no label) and is assumed not to be in the network. Earlier evidence from other sources is replaced. It updates `frontend/data/map-data.json`, the copy embedded in `frontend/index.html`, `csv/places.csv` and `db/data.sql`, and refuses to run if any place is missing from the report or failed to check. Update the summary counts in `index.html` by hand.

A match needs a close name **and** either the same street address or a pin within about 0.25 mi (0.08 mi for looser names). Without coordinates only a near-exact name in the same state counts. Bilt's `city_id` filter doesn't limit results, so candidates outside the expected state are dropped.

Caveats: the endpoint is undocumented, so Bilt can change or block it without notice. The site can't call it from the browser (Bilt's CORS rejects other origins), so run this script and publish the results. Keep the default 0.5 s delay between requests.
