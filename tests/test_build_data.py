import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import build_data as b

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
