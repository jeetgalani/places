#!/usr/bin/env python3
"""Check whether restaurants are in Bilt Neighborhood Dining.

Uses Bilt's public merchant search (the same endpoint bilt.com/rewards/dining
calls). It needs no login, but it is undocumented: Bilt can change or block it
at any time. It also rejects browser requests from other sites (CORS), so this
runs as a script, not from the static frontend.

Usage:
  python3 backend/scripts/bilt_verify.py check "Fushimi"
  python3 backend/scripts/bilt_verify.py check "Sushi of Gari" --lat 40.7605 --lon -73.9897
  python3 backend/scripts/bilt_verify.py audit                # every place in map-data.json
  python3 backend/scripts/bilt_verify.py audit --type Restaurant --out report.json

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

API_URL = "https://api.biltrewards.com/public/merchants"
NYC_CITY_ID = 1
# Bilt's city_id does not restrict results (a NYC search can return Texas), so we
# drop candidates outside the expected state(s) ourselves.
CITY_STATES = {NYC_CITY_ID: {"NY"}}
USER_AGENT = "Mozilla/5.0 (compatible; places-bilt-verify/1.0)"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA = ROOT / "frontend" / "data" / "map-data.json"
DEFAULT_REPORT = ROOT / "backend" / "reports" / "bilt_audit.json"

# Words that carry no identity in a restaurant name.
_NAME_STOPWORDS = {"the", "restaurant", "nyc", "new", "york", "bar", "and", "cafe", "kitchen"}
_STREET_ABBREV = {
    "street": "st", "avenue": "ave", "av": "ave", "place": "pl", "plaza": "plz", "plz": "plz",
    "boulevard": "blvd", "road": "rd", "west": "w", "east": "e", "north": "n", "south": "s",
}


@dataclass
class Candidate:
    bilt_id: str
    name: str
    address: str
    neighborhood: str | None
    eligible: bool
    multiplier: dict | None
    latitude: float | None
    longitude: float | None
    name_score: float
    distance_mi: float | None
    address_match: bool


@dataclass
class Result:
    query: str
    status: str  # "enrolled" | "listed_not_eligible" | "possible_match" | "not_found" | "error"
    match: Candidate | None = None
    candidates: list[Candidate] = field(default_factory=list)
    error: str | None = None
    checked_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))


# ---------- normalising and scoring ----------

def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("&", " and "))


def normalize_name(name: str) -> str:
    # Bilt often appends a branch: "Fushimi - Times Square".
    base = re.split(r"\s+[-–—|]\s+", name or "")[0]
    words = [w for w in _fold(base).split() if w not in _NAME_STOPWORDS]
    return " ".join(words) or _fold(base).strip()


def name_score(a: str, b: str) -> float:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    containment = len(ta & tb) / min(len(ta), len(tb))
    return round(max(ratio, 0.9 * containment), 3)


def street_key(address: str | None) -> str | None:
    """'311 W 43rd Street, New York' -> '311 w 43rd st'. None when no street number."""
    if not address:
        return None
    first = _fold(address.split(",")[0]).split()
    if not first or not first[0].isdigit():
        return None
    return " ".join(_STREET_ABBREV.get(w, w) for w in first)


def state_of(address: str | None) -> str | None:
    """Two-letter state from '…, New York, NY 10012' or '…, NY'."""
    m = re.search(r",\s*([A-Z]{2})(?:\s+\d{5}(?:-\d{4})?)?\s*$", (address or "").strip())
    return m.group(1) if m else None


def haversine_mi(lat1, lon1, lat2, lon2) -> float:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# ---------- API ----------

def search_bilt(query: str, lat: float | None = None, lon: float | None = None,
                city_id: int | None = NYC_CITY_ID, size: int = 10, retries: int = 2) -> list[dict]:
    params = {"query": query, "page": 0, "size": size, "party_size": 2}
    if city_id is not None:
        params["city_id"] = city_id
    if lat is not None and lon is not None:
        params["latitude"], params["longitude"] = lat, lon
    url = f"{API_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp).get("restaurants") or []
        except (urllib.error.URLError, TimeoutError) as exc:
            status = getattr(exc, "code", None)
            if attempt == retries or (status is not None and status < 500 and status != 429):
                raise
            time.sleep(2 * (attempt + 1))
    return []


def _to_candidate(raw: dict, query: str, lat, lon, address) -> Candidate:
    rlat, rlon = raw.get("latitude"), raw.get("longitude")
    dist = None
    if None not in (lat, lon, rlat, rlon):
        dist = round(haversine_mi(lat, lon, rlat, rlon), 3)
    want, got = street_key(address), street_key(raw.get("address"))
    return Candidate(
        bilt_id=raw.get("id"),
        name=raw.get("name"),
        address=raw.get("address"),
        neighborhood=raw.get("neighborhood"),
        eligible=bool(raw.get("eligibleForRewards")),
        multiplier=raw.get("multiplier"),
        latitude=rlat,
        longitude=rlon,
        name_score=name_score(query, raw.get("name") or ""),
        distance_mi=dist,
        address_match=bool(want and got and want == got),
    )


def _is_confident(c: Candidate, have_location: bool) -> bool:
    if c.address_match and c.name_score >= 0.5:
        return True
    if c.distance_mi is not None:
        return (c.name_score >= 0.85 and c.distance_mi <= 0.25) or (c.name_score >= 0.6 and c.distance_mi <= 0.08)
    # No coordinates on our side: only an exact-ish name counts.
    return not have_location and c.name_score >= 0.92


def verify(name: str, lat: float | None = None, lon: float | None = None,
           address: str | None = None, city_id: int | None = NYC_CITY_ID) -> Result:
    """Look up one restaurant and decide whether Bilt lists it."""
    try:
        raw = search_bilt(name, lat, lon, city_id)
    except Exception as exc:  # network / HTTP errors become a result, not a crash
        return Result(query=name, status="error", error=f"{type(exc).__name__}: {exc}")

    have_location = lat is not None and lon is not None
    cands = [_to_candidate(r, name, lat, lon, address) for r in raw]
    states = {state_of(address)} - {None} or CITY_STATES.get(city_id, set())
    if states:
        cands = [c for c in cands if state_of(c.address) in states]
    cands.sort(key=lambda c: (c.address_match, c.name_score, -(c.distance_mi or 0)), reverse=True)
    confident = [c for c in cands if _is_confident(c, have_location)]
    if confident:
        best = confident[0]
        return Result(query=name, status="enrolled" if best.eligible else "listed_not_eligible",
                      match=best, candidates=cands[:5])
    # Worth a manual look: a similar name, and not far away when we know where it is.
    plausible = [c for c in cands if c.name_score >= 0.7 and (c.distance_mi is None or c.distance_mi <= 1.0)]
    if plausible:
        return Result(query=name, status="possible_match", candidates=plausible[:5])
    return Result(query=name, status="not_found", candidates=cands[:3])


# ---------- CLI ----------

def _summary_line(label: str, r: Result) -> str:
    if r.match:
        m = r.match
        mult = (m.multiplier or {}).get("monday")
        where = f"{m.address}" + (f" ({m.distance_mi} mi)" if m.distance_mi is not None else "")
        return f"{r.status:<20} {label}  ->  {m.name} | {where}" + (f" | {mult}x" if mult else "")
    if r.status == "possible_match":
        names = "; ".join(f"{c.name} ({c.address})" for c in r.candidates[:2])
        return f"{r.status:<20} {label}  ?  {names}"
    if r.status == "error":
        return f"{r.status:<20} {label}  !  {r.error}"
    return f"{r.status:<20} {label}"


def cmd_check(args) -> int:
    r = verify(args.name, args.lat, args.lon, args.address, None if args.any_city else args.city_id)
    if args.json:
        print(json.dumps(asdict(r), indent=2))
    else:
        print(_summary_line(args.name, r))
    return 0 if r.status != "error" else 2


def cmd_audit(args) -> int:
    data = json.loads(Path(args.data).read_text())
    places = data["places"]
    if args.type:
        places = [p for p in places if p.get("type") in args.type]
    if args.limit:
        places = places[: args.limit]

    rows = []
    for i, p in enumerate(places, 1):
        r = verify(p["name"], p.get("lat"), p.get("lon"), p.get("address"), args.city_id)
        rows.append({"name": p["name"], "address": p.get("address"),
                     "current_tier": p.get("eligibility_tier"), **asdict(r)})
        print(f"[{i:>3}/{len(places)}] " + _summary_line(p["name"], r), flush=True)
        time.sleep(args.delay)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": API_URL, "data_file": str(Path(args.data).resolve().relative_to(ROOT)),
        "counts": counts, "results": rows,
    }, indent=2, ensure_ascii=False) + "\n")
    print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    print(f"Report written to {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0


# ---------- apply: write audit results into the site's data ----------

BILT_SOURCE = "https://www.bilt.com/rewards/dining"
HTML_FILE = ROOT / "frontend" / "index.html"
CSV_FILE = ROOT / "backend" / "csv" / "places.csv"
SQL_FILE = ROOT / "backend" / "db" / "data.sql"
_SQL_NUMERIC = {"lat", "lon", "distance_mi"}
# Eligibility is Bilt-only: a place confirmed in Bilt's merchant search is
# "Verified"; every other place has no eligibility fields and is assumed not to
# be in the network.
TIER_VERIFIED = "Verified"


def _multiplier_text(mult: dict | None) -> str:
    values = sorted(set((mult or {}).values()))
    if not values:
        return ""
    if len(values) == 1:
        return f"{values[0]}x points every day"
    return f"{values[0]}–{values[-1]}x points depending on the day"


def _enrolled_fields(row: dict, checked: str) -> dict:
    m = row["match"]
    rate = _multiplier_text(m.get("multiplier"))
    listed_as = f" as “{m['name']}”" if m["name"] != row["name"] else ""
    note = (f"Listed in Bilt Neighborhood Dining{listed_as} at {m['address']}"
            + (f", {rate}" if rate else "") + f". Checked in Bilt's merchant search on {checked}.")
    return {"eligibility_tier": TIER_VERIFIED, "eligibility_program": "Bilt",
            "eligibility_note": note, "eligibility_source": BILT_SOURCE}


def _not_listed_fields() -> dict:
    return {"eligibility_tier": "", "eligibility_program": "",
            "eligibility_note": "", "eligibility_source": ""}


def _sql_value(col: str, val: str) -> str:
    if val == "":
        return "NULL"
    if col in _SQL_NUMERIC:
        return val
    return "'" + val.replace("'", "''") + "'"


def _sql_places_insert(header: list[str], row: list[str]) -> str:
    cols = ",".join(header)
    vals = ",".join(_sql_value(c, v) for c, v in zip(header, row))
    return f"INSERT INTO places({cols}) VALUES ({vals});"


def cmd_apply(args) -> int:
    """Write the audit into every copy of the site data, Bilt-only.

    Each place becomes Verified (Bilt) when the audit found it enrolled; every
    other place gets empty eligibility fields (no label). Earlier evidence from
    other sources is replaced.
    Refuses to run if any place is missing from the report or failed to check.
    """
    import csv
    import io

    report = json.loads(Path(args.report).read_text())
    checked = datetime.fromisoformat(report["generated_at"]).strftime("%b %-d, %Y")
    results = {r["name"]: r for r in report["results"]}

    data_path = Path(args.data)
    data = json.loads(data_path.read_text())
    missing = [p["name"] for p in data["places"] if p["name"] not in results]
    failed = [n for n, r in results.items() if r["status"] == "error"]
    if missing or failed:
        raise SystemExit("Re-run the audit first. "
                         + (f"Not in report: {', '.join(missing)}. " if missing else "")
                         + (f"Lookup failed: {', '.join(failed)}." if failed else ""))
    changed = []
    for p in data["places"]:
        r = results[p["name"]]
        new = (_enrolled_fields(r, checked) if r["status"] == "enrolled"
               else _not_listed_fields())
        if any(p.get(k) != v for k, v in new.items()):
            changed.append((p["name"], p.get("eligibility_tier"), new["eligibility_tier"]))
            p.update(new)
    by_name = {p["name"]: p for p in data["places"]}

    # CSV and SQL share the slug ids; rows line up with map-data.json by name.
    with open(CSV_FILE, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    header = rows[0]
    for row in rows[1:]:
        p = by_name[row[header.index("name")]]
        for col in ("eligibility_tier", "eligibility_program", "eligibility_note", "eligibility_source"):
            row[header.index(col)] = p.get(col) or ""
    csv_buf = io.StringIO()
    csv.writer(csv_buf).writerows(rows)

    sql = SQL_FILE.read_text()
    new_inserts = {row[0]: _sql_places_insert(header, row) for row in rows[1:]}
    tiers = sorted({p["eligibility_tier"] for p in data["places"]} - {""})
    sql_lines, tiers_written = [], False
    for line in sql.split("\n"):
        if line.startswith("INSERT INTO eligibility_tiers("):
            # The lookup table lists exactly the tiers in use.
            if not tiers_written:
                sql_lines += [f"INSERT INTO eligibility_tiers(tier) VALUES ({_sql_value('tier', t)});" for t in tiers]
                tiers_written = True
            continue
        m = re.match(r"INSERT INTO places\(id,.*?\) VALUES \('((?:[^']|'')*)',", line)
        sql_lines.append(new_inserts[m.group(1)] if m else line)
    sql = "\n".join(sql_lines)

    html = HTML_FILE.read_text()
    embedded = "const DATA = " + json.dumps(data, ensure_ascii=False) + ";"
    html, n = re.subn(r"^const DATA = .*;$", lambda _: embedded, html, count=1, flags=re.M)
    if n != 1:
        raise SystemExit(f"could not find the 'const DATA = …;' line in {HTML_FILE}")

    for name, was, now in changed:
        if now != was:
            print(f"{now or '(no label)':<12} {name}  (was {was or '(no label)'})")
    verified = sum(p["eligibility_tier"] == TIER_VERIFIED for p in data["places"])
    print(f"{len(changed)} place(s) changed. Now: Verified (Bilt) {verified}, "
          f"no label {len(data['places']) - verified}")
    if args.dry_run:
        print("Dry run: nothing written.")
        return 0
    data_path.write_text(json.dumps(data, indent=2))
    with open(CSV_FILE, "w", newline="", encoding="utf-8") as fh:
        fh.write(csv_buf.getvalue())
    SQL_FILE.write_text(sql)
    HTML_FILE.write_text(html)
    print("Updated map-data.json, index.html (embedded data), places.csv and data.sql.")
    print("The summary text in index.html and the docs are not updated by this command.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="verify one restaurant")
    c.add_argument("name")
    c.add_argument("--lat", type=float)
    c.add_argument("--lon", type=float)
    c.add_argument("--address", help="street address; an exact street match counts as a match")
    c.add_argument("--city-id", type=int, default=NYC_CITY_ID, help="Bilt city id (1 = New York)")
    c.add_argument("--any-city", action="store_true", help="search without a city filter")
    c.add_argument("--json", action="store_true", help="print the full result as JSON")
    c.set_defaults(func=cmd_check)

    a = sub.add_parser("audit", help="verify every place in map-data.json and write a report")
    a.add_argument("--data", default=str(DEFAULT_DATA))
    a.add_argument("--out", default=str(DEFAULT_REPORT))
    a.add_argument("--type", action="append", help="only this place type (repeatable), e.g. Restaurant")
    a.add_argument("--limit", type=int, help="only the first N places")
    a.add_argument("--delay", type=float, default=0.5, help="seconds between requests (default 0.5)")
    a.add_argument("--city-id", type=int, default=NYC_CITY_ID)
    a.set_defaults(func=cmd_audit)

    p = sub.add_parser("apply", help="write the audit into the site data: Verified (Bilt), or no label")
    p.add_argument("--report", default=str(DEFAULT_REPORT))
    p.add_argument("--data", default=str(DEFAULT_DATA))
    p.add_argument("--dry-run", action="store_true", help="show what would change without writing")
    p.set_defaults(func=cmd_apply)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
