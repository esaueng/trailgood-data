"""Hikes built from a few made-up trails."""

import json

import pytest
import shapely

from trailgood import build as module
from trailgood.build import Build, stands_for
from trailgood.geometry import to_degrees, to_metres
from trailgood.osm import FORMAT, walkable

ORIGIN = to_metres(shapely.Point(-83.43, 45.06))


def line(*points):
    """Metres from the middle of the region, as longitude and latitude."""
    moved = shapely.LineString([(ORIGIN.x + x, ORIGIN.y + y) for x, y in points])
    return [list(p) for p in to_degrees(moved).coords]


def dnr(name, *points, use="Nonmotorized", number=1, **more):
    path = shapely.LineString([(x, y) for x, y in points])
    properties = {"OBJECTID": number, "GlobalID": f"{{{name} {points[0]}}}", "Hiking": "Hiking", "HikingName": name}
    properties |= {"SegmentLengthMiles": path.length / 1609.344, "OpenClosedStatusNonmotor": "Open", "TrailUseCategory": use, **more}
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

    def make(definition, trails=(), osm=(), crossings=(), motorized=(), closures=(), form=FORMAT):
        def write(name, body):
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text(json.dumps(body))

        write("regions/r.json", {"id": "r", "counties": ["C"]})
        write("hikes/r.json", {"hikes": [{"id": "h", "name": "H", "place": "P", **definition}], "skipped": {"dnr": [], "usfs": []}})
        write("claims/r.json", {"claims": []})
        write("reviews/r.json", {"reviews": []})
        layers = {"dnr_hiking": trails, "dnr_motorized": motorized, "dnr_closures": closures, "dnr_reroutes": (), "usfs_trails": ()}
        for name, features in layers.items():
            write(f".cache/{name}.json", {"retrieved": "2026-01-01", "features": list(features)})
        area = shapely.Polygon(line((-9000, -9000), (9000, -9000), (9000, 9000), (-9000, 9000)))
        parking = [{"id": "node/1", "lon": -83.43, "lat": 45.06, "name": None}]
        body = {"format": form, "trails": list(osm), "crossings": list(crossings), "routes": [], "parking": parking}
        write(".cache/osm.json", body | {"counties": {"C": area.wkt}})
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
    by_crossing = hike({"dnr": ["A"]}, trails, [way(1, (0, 400), (900, 400))], [way(2, (998, 2), (1042, 2))])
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
    known = hike(definition, trails, osm, motorized=[dnr(None, (3000, 0), (5000, 0), Hiking=None, Snowmobile="Snowmobile")])
    assert not known["issues"] and "1.2 mi more" in known["remarks"][0]
    assert known["trail_miles"] == pytest.approx(3000 / 1609.344, abs=0.01)


def test_motorized_does_not_mean_snowmobile(hike):
    trails, osm = [dnr("A", (0, 0), (3000, 0))], [way(1, (0, 0), (5000, 0), name="A")]
    other = [dnr(None, (3000, 0), (5000, 0), Hiking=None, Snowmobile="No")]
    found = hike({"dnr": ["A"], "osm": ["A"]}, trails, osm, motorized=other)
    assert found["issues"] and not found["remarks"]


CLOSED = {"OpenClosedStatusNonmotor": "Temporarily Closed", "PublicComments": "Bridge out"}


@pytest.mark.parametrize("listed", ["trail layer", "closure layer", "without a line"])
def test_a_gap_closed_along_a_closed_trail_is_closed(hike, listed):
    osm = [way(1, (0, 0), (2000, 0))]
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0), number=2)]
    other = [(1000, 0), (1040, 0), (1040, 900)]
    b = dnr("B", *other, number=3, **(CLOSED if listed == "trail layer" else {}))
    closures = [] if listed == "trail layer" else [dnr("B", *other, number=3, **CLOSED)]
    if listed == "without a line":
        closures[0]["geometry"] = None
    found = hike({"dnr": ["A"]}, [*trails, b], osm, closures=closures)
    assert found["links"] and found["access"]["status"] == "partly_closed"
    assert found["access"]["sections_placed"] is False and found["access"]["notes"] == ["Bridge out"]


def test_a_short_closure_on_a_link_counts(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1090, 0), (2000, 0), number=2), dnr("B", (1000, 0), (1090, 0), number=3)]
    closed = dnr("B", (1000, 0), (1012, 0), number=4, **CLOSED)
    assert hike({"dnr": ["A"]}, trails, closures=[closed])["access"]["status"] == "partly_closed"
    assert hike({"dnr": ["A"]}, [*trails, closed])["access"]["status"] == "partly_closed"


def test_a_link_does_not_cross_the_trail_it_joins(hike):
    # The way passes over the trail before it comes down to the other piece.
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (985, -30), (985, -900))]
    osm = [way(1, (960, 5), (960, 12)), way(2, (960, 12), (975, 12), (975, -30), bridge="yes"), way(3, (975, -30), (985, -30))]
    assert not hike({"dnr": ["A"]}, trails, osm)["links"]


def test_a_link_does_not_cross_the_trail_beside_its_end(hike):
    # It starts 5 m from the trail, and passes over it 4 m further on.
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (964, -30), (964, -900))]
    osm = [way(1, (960, 12), (960, 5)), way(2, (960, 5), (964, 5), (964, -30), bridge="yes")]
    osm.append(way(3, (964, -30), (970, -30)))
    assert not hike({"dnr": ["A"]}, trails, osm)["links"]


def test_a_bridge_that_leaves_beside_the_trail_and_crosses_it_is_no_link(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (965, -30), (965, -900))]
    osm = [way(1, (960, 0), (960, 0.4)), way(2, (960, 0.4), (964, 0.4), (965, -30), bridge="yes")]
    osm.append(way(3, (965, -30), (970, -30)))
    assert not hike({"dnr": ["A"]}, trails, osm)["links"]


def test_a_bridge_between_two_paths_may_close_a_gap(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0))]
    osm = [way(1, (990, 5), (1000, 0)), way(2, (1000, 0), (1040, 0), bridge="yes"), way(3, (1040, 0), (1050, 5))]
    assert hike({"dnr": ["A"]}, trails, osm)["shape"] == "one_way"


def test_a_link_may_share_the_trail_before_it_leaves(hike):
    # The same ground, drawn a few centimetres to either side.
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0))]
    path = way(1, *((984 + 2 * i, 0.05 * (-1) ** i) for i in range(9)), (1020, 5), (1040, 0))
    assert hike({"dnr": ["A"]}, trails, [path])["shape"] == "one_way"


def test_where_a_link_may_meet_the_trail():
    trail = shapely.LineString([(0, 0), (1000, 0)])
    assert module._meets_only_at_ends(shapely.LineString([(995, 0), (1000, 0), (1020, 5), (1040, 0)]), trail)
    assert not module._meets_only_at_ends(shapely.LineString([(960, 0), (960, 5), (964, 5), (964, -30)]), trail)


def test_an_extract_from_another_version_is_refused(hike):
    with pytest.raises(RuntimeError, match="trailgood fetch"):
        hike({"dnr": ["A"]}, [dnr("A", (0, 0), (1000, 0))], [way(1, (0, 0), (1000, 0))], form=None)


@pytest.mark.parametrize("tags", [{"foot": "no"}, {"access": "customers"}, {"access": "no"}])
def test_a_gap_is_not_closed_where_walking_is_not_allowed(hike, tags):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0))]
    path = way(1, (1000, 0), (1040, 0), **tags)
    assert hike({"dnr": ["A"]}, trails, [path])["shape"] == "disconnected"
    assert hike({"dnr": ["A"]}, trails, [way(2, (0, 400), (900, 400))], [path])["shape"] == "disconnected"


def test_a_crossing_on_a_bridge_is_not_entered_from_below(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (500, 60), (500, 900))]
    away = [way(1, (0, 400), (300, 400))]
    points = (500, -30), (500, 60)
    assert hike({"dnr": ["A"]}, trails, away, [way(2, *points)])["links"]
    assert not hike({"dnr": ["A"]}, trails, away, [way(2, *points, bridge="yes")])["links"]


def test_a_left_out_line_does_not_come_back_as_a_link(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1000, 0), (1040, 0)), dnr("A", (1040, 0), (2000, 0))]
    osm = [way(1, (0, 0), (1000, 0))]
    found = hike({"dnr": ["A"], "leave_out": [{"id": "{A (1000, 0)}", "why": "not a trail"}]}, trails, osm)
    assert found["shape"] == "disconnected" and not found["links"]


def test_openstreetmap_draws_a_trail_the_agency_has_only_in_part(hike):
    trails, osm = [dnr("A", (0, 0), (1000, 0))], [way(1, (0, 0), (4000, 0), name="A")]
    found = hike({"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}, trails, osm)
    assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01)
    assert found["sources"] == ["OpenStreetMap", "Michigan DNR"] and found["confidence"] == "unverified"
    assert found["other_source_shows"] == pytest.approx(0.25, abs=0.02)
    # The agency has a branch that OpenStreetMap lacks.
    found = hike({"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}, [*trails, dnr("A", (1000, 0), (1000, 900))], osm)
    assert any("The agency shows" in i for i in found["issues"])


def test_who_may_walk_a_way():
    assert walkable({}) and walkable({"access": "private", "foot": "yes"})
    assert not walkable({"access": "private"}) and not walkable({"foot": "no"})
