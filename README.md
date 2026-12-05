# places — NYC Dining Map (Bilt Dining)

An interactive map of 155 NYC restaurants, bars/rooftops and cafés from a saved Instagram collection, checked against Bilt Neighborhood Dining.

**Live site:** https://jeetgalani.github.io/places/

## Monorepo layout
| Folder | What's in it |
|---|---|
| `frontend/` | The static site (`index.html`, Leaflet + OpenStreetMap, data embedded) and `data/map-data.json`. Deployed to GitHub Pages on every push to `main`. |
| `backend/` | The dataset as SQL (`db/`) and CSV (`csv/`), ready for a future API. No server yet. |
| `docs/` | `DATA.md` (schema), `DESIGN-SPEC.md` (design tokens), `research/` (the original Nov 13 eligibility research, superseded by the Bilt check), and the original build prompt. |
| `.github/workflows/pages.yml` | Deploys `frontend/` to GitHub Pages. |

## Data
155 places: 66 restaurants, 73 bars & rooftops, 16 cafés. 111 have map pins; 44 are list-only ("Location TBD"). The site asks the browser for your current location and computes straight-line miles from there; if location is denied or unavailable it falls back to Hell's Kitchen (40.764195, -73.987652), which is also the reference point for the precomputed `distance_mi` in the backend data.

Eligibility is Bilt-only: 18 places are Verified (Bilt), checked Dec 5, 2026 with `backend/scripts/bilt_verify.py` (see `backend/README.md`). A place is Verified only when Bilt's own merchant search lists it. The other 137 have no label and are assumed not to be in the network.

## Run locally
`cd frontend && python3 -m http.server 8000` → open http://localhost:8000
