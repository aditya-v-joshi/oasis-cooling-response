"""Milestone 1: build Oasis's data files and print an honest data report.

    python3 src/build_data.py             rebuild; looks up only new or changed addresses
    python3 src/build_data.py --geocode   look up every address again

Needs only the standard library plus certifi (trusted web certificates).
"""
import argparse
import csv
import html
import io
import json
import re
import ssl
import statistics
import urllib.request
import uuid
from collections import Counter, defaultdict
from pathlib import Path

import certifi

from blocks import BLOCKS, open_blocks

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
VULNERABILITY = DATA / "heat_vulnerability.geojson"
POPULATION = DATA / "population_B01003.csv"
CORRECTIONS = DATA / "corrections.json"
GEOCODES = DATA / "geocode_results.json"
OUT = DATA / "processed"
GEOCODER = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
PAGE_URL = "https://www.phila.gov/hhe"

# One entry per table on the city page, in page order: category, weekday hours,
# weekend hours, and the sentence they were read from. If the city rewords the
# page, the build stops rather than using stale hours. None = not listed as open.
# "row" = each row of the table has its own Hours column.
SECTIONS = [
    ("library", ("09:00", "19:00"), ("09:00", "19:00"),
     "from 9 a.m. to 7 p.m. every day of the Heat Health Emergency"),
    ("recreation_center", ("16:00", "21:00"), ("12:00", "17:00"),
     "from 4 p.m. to 9 p.m. and on Saturday and Sunday from 12 p.m. to 5 p.m."),
    ("older_adult_center", ("16:00", "19:00"), ("12:00", "17:00"),
     "from 4 p.m. to 7 p.m. and on Saturday and Sunday from 12 p.m. to 5 p.m."),
    ("pha_community_center", ("09:00", "17:00"), None,
     "weekdays during the Heat Health Emergency from 9 a.m. to 5 p.m."),
    ("community_partner", "row", "row",
     "open to the public according to the hours noted below"),
    ("wellness_center", ("00:00", "24:00"), ("00:00", "24:00"),
     "24 hours per day for the duration of the Heat Health Emergency"),
    ("hospitality_hub", ("10:00", "20:00"), ("10:00", "20:00"),
     "open from 10 a.m. to 8 p.m. daily"),
]


# ---------- cooling sites ----------

def to_text(fragment):
    text = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    return re.sub(r"\s+", " ", text).strip()


def parse_hours(text):
    """'11 a.m. – 7 p.m.' -> ('11:00', '19:00')"""
    found = re.findall(r"(\d{1,2})(?::(\d\d))?\s*([ap])\.?\s*m", text.lower())
    if len(found) != 2:
        raise ValueError(f"Cannot read hours: {text!r}")
    return tuple(f"{int(h) % 12 + (12 if ap == 'p' else 0):02d}:{m or '00'}"
                 for h, m, ap in found)


def geocoder_street(address):
    """Drop notes in brackets; for '2913 – 2915 X' use the first number."""
    street = re.sub(r"\s*\([^)]*\)", "", address)
    return re.sub(r"^(\d+)\s*[–-]\s*\d+\s+", r"\1 ", street).strip()


def parse_sites(page, snapshot_name):
    """Return (sites, notes, number of table rows seen)."""
    tables = list(re.finditer(r"<table.*?</table>", page, re.S))
    if len(tables) != len(SECTIONS):
        raise ValueError(f"Expected {len(SECTIONS)} tables, found {len(tables)}")
    sites, notes, rows_seen, previous_end = [], [], 0, 0
    for table, (category, weekday, weekend, sentence) in zip(tables, SECTIONS):
        if sentence not in to_text(page[previous_end:table.start()]):
            raise ValueError(f"Hours text changed on the city page: {category}")
        previous_end = table.end()
        for row in re.findall(r"<tr>(.*?)</tr>", table.group(0), re.S):
            if "<td" not in row:
                continue
            rows_seen += 1
            cells = {k: to_text(v) for k, v in re.findall(
                r'<td data-label="([^"]+)">(.*?)</td>', row, re.S)}
            name = cells["Location"].rstrip(" *")
            zip_match = re.match(r"\d{5}", cells["ZIP code"])
            zip_code = zip_match.group(0) if zip_match else None
            if zip_code != cells["ZIP code"]:
                notes.append(f"{name}: ZIP cell reads {cells['ZIP code']!r}; used {zip_code}")
            street = geocoder_street(cells["Street address"])
            if street != cells["Street address"]:
                notes.append(f"{name}: looked up {street!r} for {cells['Street address']!r}")
            by_row = weekday == "row"
            sites.append({
                "id": re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
                "name": name,
                "address": cells["Street address"],
                "zip": zip_code,
                "category": category,
                "weekday_hours": parse_hours(cells["Hours"]) if by_row else weekday,
                "weekend_hours": parse_hours(cells["Hours"]) if by_row else weekend,
                "hours_source_text": cells["Hours"] if by_row else sentence,
                "source": PAGE_URL,
                "snapshot": snapshot_name,
            })
    repeated = [k for k, n in Counter(s["id"] for s in sites).items() if n > 1]
    if repeated:
        raise ValueError(f"Two sites share an id: {repeated}")
    return sites, notes, rows_seen


def apply_corrections(sites, corrections):
    """Swap in corrected addresses, keep the city's own, and mark exclusions."""
    by_id = {s["id"]: s for s in sites}
    for s in sites:
        s.update(city_address=s["address"], city_zip=s["zip"], correction_source=None,
                 excluded_reason=corrections["excluded_categories"].get(s["category"]))
    for c in corrections["address_corrections"]:
        s = by_id[c["site_id"]]
        if (s["address"], s["zip"]) != (c["city_address"], c["city_zip"]):
            raise ValueError(f"City page no longer matches the correction for {s['name']}")
        s.update(address=c["corrected_address"], zip=c["corrected_zip"],
                 correction_source=c["source"])


# ---------- geocoding ----------

def batch_geocode(sites, use_zip):
    """Send addresses to the Census batch geocoder. Returns {site id: result}."""
    rows = io.StringIO()
    csv.writer(rows).writerows(
        [s["id"], geocoder_street(s["address"]), "Philadelphia", "PA",
         (s["zip"] or "") if use_zip else ""] for s in sites)
    mark = uuid.uuid4().hex
    body = (
        f'--{mark}\r\nContent-Disposition: form-data; name="benchmark"\r\n\r\n'
        f'Public_AR_Current\r\n--{mark}\r\nContent-Disposition: form-data; '
        f'name="addressFile"; filename="addresses.csv"\r\nContent-Type: text/csv\r\n\r\n'
        f'{rows.getvalue()}\r\n--{mark}--\r\n').encode()
    request = urllib.request.Request(GEOCODER, data=body, headers={
        "Content-Type": f"multipart/form-data; boundary={mark}"})
    trusted = ssl.create_default_context(cafile=certifi.where())
    with urllib.request.urlopen(request, timeout=120, context=trusted) as response:
        reply = response.read().decode()
    return read_geocoder_reply(reply)


def read_geocoder_reply(reply):
    results = {}
    for row in csv.reader(io.StringIO(reply)):
        if len(row) < 3:
            continue
        result = {"status": row[2]}
        if row[2] == "Match":
            lon, lat = row[5].split(",")
            result.update(match_type=row[3], matched_address=row[4],
                          lat=float(lat), lon=float(lon))
        results[row[0]] = result
    return results


def same_place(address, matched):
    """False if the geocoder changed the house number or N/S/E/W direction."""
    def key(text):
        words = text.upper().replace(".", "").replace(",", " ").split()
        return words[0], words[1] if words[1] in ("N", "S", "E", "W") else ""
    return key(geocoder_street(address)) == key(matched)


def same_street(address, matched):
    """True if number, direction, street name and street type all agree."""
    def words(text):
        return text.upper().replace(".", "").split(",")[0].split()
    return words(geocoder_street(address)) == words(matched)


def geocode_all(sites):
    """Try each address with its ZIP; retry only the misses without the ZIP."""
    results = batch_geocode(sites, use_zip=True)
    missed = [s for s in sites if results.get(s["id"], {}).get("status") != "Match"]
    retry = batch_geocode(missed, use_zip=False) if missed else {}
    for s in sites:
        result = results.get(s["id"], {"status": "No reply"})
        result["lookup"] = "with ZIP"
        if s in missed and retry.get(s["id"], {}).get("status") == "Match":
            result = {**retry[s["id"]], "lookup": "without ZIP"}
        result["looked_up"] = f"{s['address']} {s['zip']}"
        results[s["id"]] = result
    return results


# ---------- tracts ----------

def polygons(geometry):
    c = geometry["coordinates"]
    return [c] if geometry["type"] == "Polygon" else c


def ring_area_centroid(ring):
    x0, y0 = ring[0][:2]  # work relative to one corner to keep precision
    area = cx = cy = 0.0
    for a, b in zip(ring, ring[1:]):
        ax, ay, bx, by = a[0] - x0, a[1] - y0, b[0] - x0, b[1] - y0
        cross = ax * by - bx * ay
        area += cross / 2
        cx += (ax + bx) * cross / 6
        cy += (ay + by) * cross / 6
    return abs(area), x0 + cx / area, y0 + cy / area


def centroid(geometry):
    """Area-weighted centre as (lat, lon), subtracting any holes."""
    total = x = y = 0.0
    for polygon in polygons(geometry):
        for i, ring in enumerate(polygon):
            area, rx, ry = ring_area_centroid(ring)
            area = area if i == 0 else -area
            total, x, y = total + area, x + rx * area, y + ry * area
    return y / total, x / total


def contains(geometry, lat, lon):
    inside = False
    for polygon in polygons(geometry):
        for ring in polygon:
            for a, b in zip(ring, ring[1:]):
                if (a[1] > lat) != (b[1] > lat) and lon < (
                        (b[0] - a[0]) * (lat - a[1]) / (b[1] - a[1]) + a[0]):
                    inside = not inside
    return inside


def read_population(lines):
    """Read a data.census.gov B01003 '-Data.csv'. Returns (values, duplicates)."""
    values, seen = {}, Counter()
    for row in csv.DictReader(lines):
        match = re.fullmatch(r"1400000US(42101\d{6})", row["GEO_ID"])
        if not match:
            continue  # the label row, or an area that is not a Philadelphia tract
        geoid = match.group(1)
        seen[geoid] += 1
        number = row["B01003_001E"].replace(",", "")
        values[geoid] = int(number) if number.isdigit() else None
    return values, [g for g, n in seen.items() if n > 1]


def add_weights(tracts):
    """Weight = 1 + score scaled 0 to 1. Missing scores are never guessed."""
    scores = [t["hvi_score"] for t in tracts if t["hvi_score"] is not None]
    low, high = min(scores), max(scores)
    for t in tracts:
        if t["hvi_score"] is not None:
            t["weight"] = 1 + (t["hvi_score"] - low) / (high - low)
            t["weight_note"] = "from score"
    median = statistics.median(t["weight"] for t in tracts if "weight" in t)
    for t in tracts:
        if t["hvi_score"] is None:
            if t["population"] is None:
                t["weight"], t["weight_note"] = None, "waiting for population"
            elif t["population"] > 0:
                t["weight"], t["weight_note"] = median, "ASSUMPTION: median weight"
            else:
                t["weight"], t["weight_note"] = None, "no residents, no weight needed"


# ---------- build and report ----------

def listing(items):
    return ", ".join(items) if items else "none"


def main():
    options = argparse.ArgumentParser()
    options.add_argument("--geocode", action="store_true")
    options = options.parse_args()

    snapshot = max((DATA / "snapshots").glob("hhe_*.html"))
    sites, notes, rows_seen = parse_sites(
        snapshot.read_text(encoding="utf-8"), snapshot.name)
    corrections = json.loads(CORRECTIONS.read_text())
    apply_corrections(sites, corrections)
    geocodes = json.loads(GEOCODES.read_text()) if GEOCODES.exists() else {}
    stale = [s for s in sites if options.geocode or
             geocodes.get(s["id"], {}).get("looked_up") != f"{s['address']} {s['zip']}"]
    if stale:
        geocodes.update(geocode_all(stale))
        GEOCODES.write_text(json.dumps(geocodes, indent=1))

    features = json.loads(VULNERABILITY.read_text())["features"]
    population, population_duplicates = None, []
    if POPULATION.exists():
        with POPULATION.open(encoding="utf-8-sig", newline="") as f:
            population, population_duplicates = read_population(f)

    tracts = []
    for f in features:
        p = f["properties"]
        lat, lon = centroid(f["geometry"])
        tracts.append({"geoid": p["geoid10"], "name": p["name10"],
                       "hvi_score": p["hvi_score"],
                       "population": (population or {}).get(p["geoid10"]),
                       "centroid_lat": lat, "centroid_lon": lon})

    add_weights(tracts)

    raw_sites = sites
    excluded = [s for s in sites if s["excluded_reason"]]
    failures, zip_conflicts, outside, non_exact, no_zip = [], [], [], [], []
    for s in raw_sites:
        s["open_blocks"] = open_blocks(s["weekday_hours"])
        g = geocodes.get(s["id"], {"status": "Not looked up"})
        if g["status"] == "Match" and not same_place(s["address"], g["matched_address"]):
            g = {"status": f"Rejected: geocoder offered {g['matched_address']}"}
        s.update(lat=g.get("lat"), lon=g.get("lon"), geocode_status=g["status"],
                 geocode_match_type=g.get("match_type"), tract=None,
                 geocode_matched_address=g.get("matched_address"))
        if g["status"] != "Match":
            if not s["excluded_reason"]:
                failures.append(f"{s['name']} | {s['address']} {s['zip']} | {g['status']}")
            continue
        line = f"{s['name']} | {s['address']} {s['zip']} -> {g['matched_address']}"
        s["tract"] = next((f["properties"]["geoid10"] for f in features
                           if contains(f["geometry"], s["lat"], s["lon"])), None)
        if s["excluded_reason"]:
            continue
        if not same_street(s["address"], g["matched_address"]):
            non_exact.append(line)
        if g["lookup"] == "without ZIP":
            no_zip.append(line)
        if g["matched_address"][-5:] != s["zip"]:
            zip_conflicts.append(
                f"{s['name']}: city ZIP {s['zip']}, geocoder ZIP {g['matched_address'][-5:]}\n"
                f"         city street '{geocoder_street(s['address'])}' vs matched "
                f"'{g['matched_address'].split(',')[0]}': street "
                f"{'MATCHES' if same_street(s['address'], g['matched_address']) else 'DIFFERS'}")
        if s["tract"] is None:
            outside.append(line)

    sites = [s for s in raw_sites if not s["excluded_reason"]]
    by_address = defaultdict(list)
    for s in sites:
        by_address[s["address"], s["zip"]].append(s["name"])
    shared = [f"{a} {z}: {' AND '.join(n)}" for (a, z), n in by_address.items() if len(n) > 1]

    OUT.mkdir(exist_ok=True)
    (OUT / "tracts.json").write_text(json.dumps(tracts, indent=1))
    for name, rows in (("sites_raw.json", raw_sites), ("sites.json", sites)):
        (OUT / name).write_text(json.dumps(rows, indent=1, ensure_ascii=False))

    geoids = [t["geoid"] for t in tracts]
    missing = [t["geoid"] for t in tracts if t["hvi_score"] is None]
    scores = [t["hvi_score"] for t in tracts if t["hvi_score"] is not None]
    report = ["OASIS DATA REPORT", "=" * 60, "",
              "1. HEAT VULNERABILITY (historical: covers 2017-2019)",
              f"   Tracts in file:            {len(tracts)}",
              f"   Bad GEOIDs:                "
              f"{listing([str(g) for g in geoids if not re.fullmatch(r'42101[0-9]{6}', str(g))])}",
              f"   Duplicate tracts:          {listing([g for g, n in Counter(geoids).items() if n > 1])}",
              f"   Score range (hvi_score):   {min(scores):.2f} to {max(scores):.2f}",
              f"   Missing scores:            {len(missing)}"]
    for t in tracts:
        if t["hvi_score"] is None:
            people = "unknown" if t["population"] is None else f"{t['population']:,}"
            report.append(f"     - {t['geoid']}  population {people}  ({t['weight_note']})")

    report += ["", "2. POPULATION (2015-2019 ACS 5-year, table B01003)"]
    if population is None:
        report += ["   NOT AVAILABLE YET: data/population_B01003.csv is missing.",
                   "   Matched / unmatched tracts: cannot be checked yet.",
                   "   Every population is recorded as unknown (null)."]
    else:
        known = set(geoids)
        source = json.loads((DATA / "population_source.json").read_text())
        report += [f"   Tracts in file:            {len(population)}",
                   f"   Official county total:     {source['official_county_total']:,}",
                   f"   Total population:          {sum(v or 0 for v in population.values()):,}",
                   f"   Matched to vulnerability:  {len(known & set(population))}",
                   f"   Only in vulnerability:     {listing(sorted(known - set(population)))}",
                   f"   Only in population:        {listing(sorted(set(population) - known))}",
                   f"   Duplicate tracts:          {listing(population_duplicates)}",
                   f"   Unreadable values:         {listing([g for g, v in population.items() if v is None])}",
                   f"   Zero population:           {listing([g for g, v in population.items() if v == 0])}",
                   "   People in tracts with no score: "
                   f"{sum(population.get(g) or 0 for g in missing):,}"]

    report += ["", f"3. COOLING SITES (city page, snapshot {snapshot.name})",
               f"   Rows on page / raw sites:  {rows_seen} / {len(raw_sites)}",
               f"   Excluded:                  {len(excluded)}"]
    report += [f"     - {s['name']}: {s['excluded_reason']}" for s in excluded]
    report.append(f"   Candidate sites:           {len(sites)}")
    for category, n in Counter(s["category"] for s in sites).items():
        one = next(s for s in sites if s["category"] == category)
        hours = ("varies by site" if category == "community_partner" else
                 f"weekday {'-'.join(one['weekday_hours'])}, weekend "
                 f"{'-'.join(one['weekend_hours']) if one['weekend_hours'] else 'not listed'}")
        report.append(f"     {category:<22}{n:>3}   {hours}")
    report.append(f"   Located by geocoder:       {len(sites) - len(failures)} of {len(sites)}")
    report.append("   Weekday sites open per block: " + ", ".join(
        f"{b}: {sum(b in s['open_blocks'] for s in sites)}" for b in BLOCKS))
    corrected = [f"{s['name']}: city page '{s['city_address']} {s['city_zip']}' -> "
                 f"'{s['address']} {s['zip']}' (source: {s['correction_source']})\n"
                 f"         geocoder: {s['geocode_matched_address'] or s['geocode_status']}"
                 for s in sites if s["correction_source"]]
    for title, items in [
            ("Addresses corrected (see corrections.json)", corrected),
            ("GEOCODING FAILURES (no coordinate recorded)", failures),
            ("Found only after dropping the ZIP", no_zip),
            ("Geocoder ZIP differs from the city page", zip_conflicts),
            ("Matched with a small spelling or street-type difference", non_exact),
            ("Located outside every Philadelphia tract", outside),
            ("Different sites sharing one address", shared),
            ("Clean-up applied to page text", notes)]:
        report += ["", f"   {title}: {len(items)}"] + [f"     - {i}" for i in items]
    report += ["", "   Capacity and staffing are not on the city page. They are unknown here."]
    text = "\n".join(report)
    (OUT / "data_report.txt").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
