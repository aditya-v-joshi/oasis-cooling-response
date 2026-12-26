import json
from pathlib import Path

import pytest

import build_data as b
from blocks import open_blocks

SQUARE = {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]]}


def test_hours_as_the_city_writes_them():
    assert b.parse_hours("11 a. m – 7 p.m.") == ("11:00", "19:00")
    assert b.parse_hours("12 p.m. to 5 p.m.") == ("12:00", "17:00")
    with pytest.raises(ValueError):
        b.parse_hours("call ahead")


def test_address_cleanup_for_lookup():
    assert b.geocoder_street("2913 – 2915 Kensington Ave.") == "2913 Kensington Ave."
    assert b.geocoder_street("265 E. Lehigh Ave (Entrance on B St.)") == "265 E. Lehigh Ave"
    assert b.geocoder_street("400 N. 50th St.") == "400 N. 50th St."


def test_square_centre_and_inside_check():
    assert b.centroid(SQUARE) == pytest.approx((1, 1))
    assert b.contains(SQUARE, 1, 1)
    assert not b.contains(SQUARE, 3, 1)


def test_population_keeps_geoid_text_and_reports_problems():
    values, duplicates = b.read_population([
        "GEO_ID,NAME,B01003_001E,B01003_001M",
        "Geography,Geographic Area Name,Estimate!!Total,Margin of Error!!Total",
        '1400000US42101000100,Tract 1,"4,000",100',
        "1400000US42101000200,Tract 2,-,100",
        "1400000US42101000200,Tract 2,-,100",
        "1400000US42091200100,Other county,9,1"])
    assert values == {"42101000100": 4000, "42101000200": None}
    assert duplicates == ["42101000200"]


def test_geocoder_reply_never_invents_a_coordinate():
    r = b.read_geocoder_reply(
        '"a","x","Match","Exact","X, 19134","-75.1,40.0","1","L"\n"b","y","No_Match"\n"c","z","Tie"\n')
    assert (r["a"]["lat"], r["a"]["lon"]) == (40.0, -75.1)
    assert "lat" not in r["b"] and "lat" not in r["c"]


def test_match_on_the_wrong_side_of_town_is_rejected():
    assert not b.same_place("200 N. 19th St.", "200 S 19TH ST, PHILADELPHIA, PA, 19103")
    assert not b.same_place("200 N. 19th St.", "210 N 19TH ST, PHILADELPHIA, PA, 19103")
    assert b.same_place("1251 E. Sedgeley Ave.", "1251 E SEDGLEY AVE, PHILADELPHIA, PA, 19134")


def test_real_snapshot_loses_no_rows():
    snapshot = max((b.DATA / "snapshots").glob("hhe_*.html"))
    sites, _, rows = b.parse_sites(snapshot.read_text(encoding="utf-8"), snapshot.name)
    assert rows == len(sites) > 0
    assert all(s["zip"] and s["address"] for s in sites)


def test_corrections_keep_the_city_values_and_exclude_only_hubs():
    snapshot = max((b.DATA / "snapshots").glob("hhe_*.html"))
    sites, _, _ = b.parse_sites(snapshot.read_text(encoding="utf-8"), snapshot.name)
    b.apply_corrections(sites, json.loads(b.CORRECTIONS.read_text()))
    house = next(s for s in sites if s["id"] == "germantown-house")
    assert (house["address"], house["city_address"]) == ("5457 Wayne Ave.", "467 Wayne Ave.")
    assert {s["category"] for s in sites if s["excluded_reason"]} == {"hospitality_hub"}


def test_missing_score_gets_median_weight_only_if_people_live_there():
    tracts = [{"hvi_score": h, "population": p} for h, p in
              [(-1, 5), (0, 5), (3, 5), (None, 10), (None, 0), (None, None)]]
    b.add_weights(tracts)
    assert [t["weight"] for t in tracts] == [1, 1.25, 2, 1.25, None, None]
    assert tracts[3]["hvi_score"] is None


def test_partly_open_blocks_count_as_closed():
    assert open_blocks(("11:00", "19:00")) == ["12-4", "4-7"]
    assert open_blocks(("16:00", "21:00")) == ["4-7", "7-9"]
    assert open_blocks(None) == []


def test_share_of_residents_far_from_every_candidate_site():
    """The "about 32%" in the README and app: people in tracts whose center is over a mile from any candidate."""
    from optimizer import miles
    data = Path(__file__).resolve().parent.parent / "data"
    tracts = json.loads((data / "processed/tracts.json").read_text())
    sites = json.loads((data / "processed/sites.json").read_text())
    limit = json.loads((data / "assumptions.json").read_text())["distance_limit_miles"]["value"]
    far = [t for t in tracts if t["population"] and min(
        miles(t["centroid_lat"], t["centroid_lon"], s["lat"], s["lon"]) for s in sites) > limit]
    people_far, everyone = sum(t["population"] for t in far), sum(t["population"] for t in tracts)
    assert limit == 1 and len(far) == 120
    assert (people_far, everyone) == (506_018, 1_579_075)
    assert people_far / everyone == pytest.approx(0.3205, abs=0.0001)
