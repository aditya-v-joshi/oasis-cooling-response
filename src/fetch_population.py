"""Get B01003 (total population) for Philadelphia tracts without an API key.

    python src/fetch_population.py

Uses the Census Bureau's 2015-2019 ACS 5-year summary files. Column positions
come from the official lookup and template files; they are never typed in here.
"""
import csv
import io
import json
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

import certifi

DATA = Path(__file__).resolve().parent.parent / "data"
BASE = "https://www2.census.gov/programs-surveys/acs/summary_file/2019/"
STATE = BASE + "data/5_year_seq_by_state/Pennsylvania/"
LOOKUP = BASE + "documentation/user_tools/ACS_5yr_Seq_Table_Number_Lookup.txt"
TEMPLATES = BASE + "data/2019_5yr_Summary_FileTemplates.zip"
GEOGRAPHY = STATE + "Tracts_Block_Groups_Only/g20195pa.csv"
TABLE, COUNTY = "B01003", "42101"


def download(url):
    trusted = ssl.create_default_context(cafile=certifi.where())
    with urllib.request.urlopen(url, timeout=120, context=trusted) as response:
        return response.read()


def read_xlsx(content):
    """First worksheet as rows of text (enough for the simple Census templates)."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    book = zipfile.ZipFile(io.BytesIO(content))
    shared = []
    if "xl/sharedStrings.xml" in book.namelist():
        shared = ["".join(t.text or "" for t in item.iter(ns + "t"))
                  for item in ET.fromstring(book.read("xl/sharedStrings.xml"))]
    rows = []
    for row in ET.fromstring(book.read("xl/worksheets/sheet1.xml")).iter(ns + "row"):
        cells = {}
        for cell in row.iter(ns + "c"):
            column = 0
            for letter in re.match(r"[A-Z]+", cell.get("r")).group(0):
                column = column * 26 + ord(letter) - 64
            value = cell.find(ns + "v")
            text = value.text if value is not None else "".join(
                t.text or "" for t in cell.iter(ns + "t"))
            cells[column - 1] = shared[int(text)] if cell.get("t") == "s" else text
        rows.append([cells.get(i, "") for i in range(max(cells, default=-1) + 1)])
    return rows


def main():
    # 1. Where is the table? Ask the official lookup.
    lookup = csv.DictReader(io.StringIO(download(LOOKUP).decode("latin-1")))
    entry = next(r for r in lookup if r["Table ID"] == TABLE and r["Start Position"].strip())
    sequence, column = int(entry["Sequence Number"]), int(entry["Start Position"]) - 1

    # 2. Confirm it against the official template, and get the geography columns.
    templates = zipfile.ZipFile(io.BytesIO(download(TEMPLATES)))
    named = {Path(n).name.lower(): n for n in templates.namelist()}
    layout = read_xlsx(templates.read(named[f"seq{sequence}.xlsx"]))
    if not layout[0][column].startswith(TABLE):
        raise ValueError(f"Lookup and template disagree: {layout[0][column]!r}")
    geo_columns = [c.strip().upper() for c in
                   read_xlsx(templates.read(named["2019_sfgeofiletemplate.xlsx"]))[0]]
    print(f"{TABLE}: sequence {sequence}, column {column + 1}, template header "
          f"{layout[0][column]!r} / {layout[1][column]!r}")

    # 3. Which records are Philadelphia? 140 = census tract, 050 = county.
    places = {}
    for row in csv.reader(io.StringIO(download(GEOGRAPHY).decode("latin-1"))):
        place = dict(zip(geo_columns, row))
        if place["GEOID"].startswith((f"14000US{COUNTY}", f"05000US{COUNTY}")):
            places[place["LOGRECNO"]] = place

    # 4. Read the estimates (e) and margins of error (m) for those records.
    values, sources = {}, [LOOKUP, TEMPLATES, GEOGRAPHY]
    for folder in ("Tracts_Block_Groups_Only", "All_Geographies_Not_Tracts_Block_Groups"):
        name = f"20195pa{sequence:04d}000"
        sources.append(f"{STATE}{folder}/{name}.zip")
        files = zipfile.ZipFile(io.BytesIO(download(sources[-1])))
        for kind in "em":
            text = files.read(f"{kind}{name}.txt").decode("latin-1")
            for row in csv.reader(io.StringIO(text)):
                record = dict(zip(layout[0], row))
                if record["LOGRECNO"] in places:
                    values[record["LOGRECNO"], kind] = row[column].strip()

    county = [n for n, p in places.items() if p["GEOID"].startswith("05000US")]
    tracts = sorted((p["GEOID"], n) for n, p in places.items() if p["GEOID"].startswith("14000US"))
    geoids = [g.removeprefix("14000US") for g, _ in tracts]
    assert len(county) == 1, county
    assert all(re.fullmatch(r"42101\d{6}", g) for g in geoids)
    assert len(set(geoids)) == len(geoids)

    # 5. Save in the same layout as a data.census.gov export.
    with (DATA / "population_B01003.csv").open("w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["GEO_ID", "NAME", f"{TABLE}_001E", f"{TABLE}_001M"])
        for geoid, (_, n) in zip(geoids, tracts):
            out.writerow([f"1400000US{geoid}", places[n]["NAME"], values[n, "e"], values[n, "m"]])
    official = int(values[county[0], "e"])
    (DATA / "population_source.json").write_text(json.dumps({
        "dataset": "2015-2019 ACS 5-year estimates, summary file",
        "table": f"{TABLE} (total population), sequence {sequence}, position {column + 1}",
        "downloaded": date.today().isoformat(),
        "official_county_total": official,
        "sources": sources}, indent=1))
    total = sum(int(values[n, "e"]) for _, n in tracts)
    print(f"Tracts: {len(tracts)}   sum of tracts: {total:,}   official county total: "
          f"{official:,}   difference: {total - official:,}")


if __name__ == "__main__":
    main()
