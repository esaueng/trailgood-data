"""Hikes built from a few made-up trails."""

import json

import pytest
import shapely

from trailgood import build as module
from trailgood.build import Build, stands_for
from trailgood.geometry import to_degrees, to_metres

ORIGIN = to_metres(shapely.Point(-83.43, 45.06))


def line(*points):
    """Metres from the middle of the region, as longitude and latitude."""
    moved = shapely.LineString([(ORIGIN.x + x, ORIGIN.y + y) for x, y in points])
    return [list(p) for p in to_degrees(moved).coords]


def dnr(name, *points, use="Nonmotorized"):
    path = shapely.LineString([(x, y) for x, y in points])
    properties = {"OBJECTID": 1, "GlobalID": f"{{{name} {points[0]}}}", "Hiking": "Hiking", "HikingName": name}
    properties |= {"SegmentLengthMiles": path.length / 1609.344, "OpenClosedStatusNonmotor": "Open", "TrailUseCategory": use}
    return {"type": "Feature", "properties": properties, "geometry": {"type": "LineString", "coordinates": line(*points)}}


def way(number, *points, **tags):
    return {"id": number, "tags": {"highway": "path", **tags}, "line": line(*points)}


@pytest.fixture
def hike(tmp_path, monkeypatch):
    class Flat:
        def __init__(self, _):
            pass

        def along(self, _):
            return [200.0, 200.0]

    monkeypatch.setattr(module, "Terrain", Flat)

    def make(definition, trails=(), osm=(), crossings=(), motorized=()):
        def write(name, body):
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text(json.dumps(body))

        write("regions/r.json", {"id": "r", "counties": ["C"]})
        write("hikes/r.json", {"hikes": [{"id": "h", "name": "H", "place": "P", **definition}], "skipped": {"dnr": [], "usfs": []}})
        write("claims/r.json", {"claims": []})
        write("reviews/r.json", {"reviews": []})
        layers = {"dnr_hiking": trails, "dnr_motorized": motorized, "dnr_closures": (), "dnr_reroutes": (), "usfs_trails": ()}
        for name, features in layers.items():
            write(f".cache/{name}.json", {"retrieved": "2026-01-01", "features": list(features)})
        area = shapely.Polygon(line((-9000, -9000), (9000, -9000), (9000, 9000), (-9000, 9000)))
        parking = [{"id": "node/1", "lon": -83.43, "lat": 45.06, "name": None}]
        body = {"trails": list(osm), "crossings": list(crossings), "routes": [], "parking": parking, "counties": {"C": area.wkt}}
        write(".cache/osm.json", body)
        return Build(tmp_path, "r").run()[0]

    return make


def test_shared_stretches_belong_to_both_trails():
    names = {"High Loop", "High Loop And Mill Loop", "Hiking And Biking Trail", "East Spur And West Spur"}
    found = stands_for(names)
    assert found["High Loop And Mill Loop"] == {"High Loop", "Mill Loop"}
    assert found["Hiking And Biking Trail"] == {"Hiking And Biking Trail"}


def test_a_trail_includes_the_stretch_it_shares(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A And B", (1000, 0), (3000, 0)), dnr("B", (3000, 0), (3000, 900))]
    assert hike({"dnr": ["A"]}, trails)["trail_miles"] == pytest.approx(3000 / 1609.344, abs=0.01)


def test_a_gap_is_closed_along_a_mapped_path_only(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0))]
    alone = hike({"dnr": ["A"]}, trails, [way(1, (0, 400), (900, 400))])
    assert alone["shape"] == "disconnected" and alone["issues"] and not alone["links"]
    by_crossing = hike({"dnr": ["A"]}, trails, [way(1, (0, 400), (900, 400))], [line((998, 2), (1042, 2))])
    assert by_crossing["shape"] == "one_way" and not by_crossing["issues"]
    assert by_crossing["links"] == [{"source": "OpenStreetMap", "metres": pytest.approx(45, abs=6)}]
    private = hike({"dnr": ["A"]}, trails, [way(1, (998, 2), (1042, 2), access="private")])
    assert private["shape"] == "disconnected"


def test_another_agency_trail_closes_a_gap_first(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0)), dnr("B", (1000, 0), (1040, 0), (1040, 900))]
    found = hike({"dnr": ["A"]}, trails, [way(1, (1000, 0), (1040, 0))])
    assert [x["source"] for x in found["links"]] == ["agency"] and found["trail_miles"] == pytest.approx(1.24, abs=0.01)


def test_a_stray_line_can_be_left_out(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (5000, 0), (5100, 0))]
    osm = [way(1, (0, 0), (1000, 0))]
    assert hike({"dnr": ["A"]}, trails, osm)["issues"]
    kept = hike({"dnr": ["A"], "leave_out": [{"id": "{A (5000, 0)}", "why": "stray"}]}, trails, osm)
    assert not kept["issues"] and kept["confidence"] == "sources_agree"


def test_a_part_for_snowmobiles_only_is_left_out_and_said(hike):
    trails = [dnr("A", (0, 0), (3000, 0))]
    osm = [way(1, (0, 0), (5000, 0), name="A")]
    definition = {"dnr": ["A"], "osm": ["A"]}
    assert "OpenStreetMap shows 1.2 mi" in hike(definition, trails, osm)["issues"][0]
    known = hike(definition, trails, osm, motorized=[dnr(None, (3000, 0), (5000, 0), use="Motorized")])
    assert not known["issues"] and "1.2 mi more" in known["remarks"][0]
    assert known["trail_miles"] == pytest.approx(3000 / 1609.344, abs=0.01)


def test_openstreetmap_draws_a_trail_the_agency_has_only_in_part(hike):
    trails, osm = [dnr("A", (0, 0), (1000, 0))], [way(1, (0, 0), (4000, 0), name="A")]
    found = hike({"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}, trails, osm)
    assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01)
    assert found["sources"] == ["OpenStreetMap", "Michigan DNR"] and found["confidence"] == "unverified"
    assert found["other_source_shows"] == pytest.approx(0.25, abs=0.02)
    # The agency has a branch that OpenStreetMap lacks.
    found = hike({"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}, [*trails, dnr("A", (1000, 0), (1000, 900))], osm)
    assert any("The agency shows" in i for i in found["issues"])
