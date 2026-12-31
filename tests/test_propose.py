"""Proposals for a made-up region and its neighbour."""

import json
import shutil

import numpy as np
import pytest
import shapely
from made_up import dnr, line, way

from trailgood import propose, surveys
from trailgood.build import nameless, network
from trailgood.geometry import miles, to_metres
from trailgood.propose import _across
from trailgood.sources import LAND, MOTOR


def square(x, y, size):
    return shapely.Polygon(line((x, y), (x + size, y), (x + size, y + size), (x, y + size)))


@pytest.fixture
def proposed(tmp_path):
    """The hikes and skipped names of the regions `west` and `east`, which meet at x = 9000."""

    def write(name, body):
        (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
        (tmp_path / name).write_text(json.dumps(body))

    def make(trails=(), osm=(), parks=(), motor=(), hikes=(), skipped=None, east=None, times=1, routes=(), land=(), marks=(), equestrian=(), grounds=()):
        for region, x in (("west", -9000), ("east", 9000)):
            write(f"regions/{region}.json", {"id": region, "name": region.title(), "bbox": [-84, 44, -83, 46]})
            county = {region.title(): square(x, -9000, 18000).wkt}
            body = {"trails": list(osm), "routes": list(routes), "counties": county, "parks": list(parks)}
            write(f".cache/{region}/osm.json", body)
        shutil.rmtree(tmp_path / "hikes", ignore_errors=True)
        (tmp_path / "hikes").mkdir()
        if hikes or skipped:
            write("hikes/west.json", {"hikes": list(hikes), "skipped": {"osm": skipped or {}, "dnr": {}, "usfs": {}}})
        if east:
            write("hikes/east.json", east)
        empty = ("dnr_partner", "dnr_hunter", "dnr_rail", "usfs_trails", "dnr_parks", "dnr_biking", *(f"dnr_{m}" for m in MOTOR))
        for name, features in {"dnr_hiking": trails, **dict.fromkeys(empty, ()), "dnr_orv_trails": motor, "dnr_equestrian": equestrian}.items():
            write(f".cache/{name}.json", {"retrieved": "2026-01-01", "features": list(features)})
        dnr_land, usgs_land = [[f for f in land if ("Unit_Nm" in f["properties"]) == usgs] for usgs in (False, True)]
        for name, features in zip(LAND, (dnr_land, usgs_land), strict=True):
            write(f".cache/{name}.json", {"features": features})
        write(".cache/landmarks.json", list(marks))
        write(".cache/grounds.json", [{"shape": g.wkt, "shared": False} if isinstance(g, shapely.Polygon) else g for g in grounds])
        tags = {"LocationTypeTags": "Trail", "Description2": "Nice.", "ActivitiesTags": "Hiking, Equestrian"}
        write(".cache/dnr_places.json", {"features": [{"properties": {"ID": "d", "Title": "Pine - Loop Trail", **tags}}]})
        for _ in range(times):
            propose.update_all(tmp_path)
        return {r: json.loads((tmp_path / f"hikes/{r}.json").read_text()) for r in ("west", "east")}

    return make


def ids(body):
    return [h["id"] for h in body["hikes"]]


def test_every_official_trail_is_a_hike_or_skipped(proposed):
    trails = [
        dnr("Pine Loop Trail", (0, 0), (2000, 0)),
        dnr("Tiny Trail", (0, 500), (100, 500)),
        dnr("LP 37", (0, 900), (3000, 900)),
    ]
    west = proposed(trails)["west"]
    assert west["hikes"] == [
        {"id": "pine-loop-trail", "name": "Pine Loop Trail", "place": "West County", "dnr": ["Pine Loop Trail"], "about": "d"}
    ]
    assert set(west["skipped"]["dnr"]) == {"Tiny Trail", "LP 37"}


def test_a_trail_for_riders_is_a_hike_where_its_page_lists_hiking(proposed):
    names = {"Hiking": "No", "HikingName": None, "RecreationSearchTrailID": "d"}
    lines = [
        dnr(None, (0, 0), (2000, 0), **names, EquestrianName="Pine Horse Trail"),
        dnr(None, (0, 900), (2000, 900), **names | {"RecreationSearchTrailID": "e"}, EquestrianName="Elm Horse Trail"),
    ]
    assert proposed(equestrian=lines)["west"]["hikes"] == [
        {"id": "pine-horse-trail", "name": "Pine Horse Trail", "place": "West County", "dnr": ["Pine Horse Trail"], "about": "d"}
    ]


def test_a_long_trail_has_a_part_in_each_region(proposed):
    found = proposed([dnr("Long Trail", (-8000, 0), (20000, 0))])
    assert ids(found["west"]) == ["long-trail-west"] and ids(found["east"]) == ["long-trail-east"]
    assert all(h["within_region"] for r in found.values() for h in r["hikes"])


def test_which_mapped_trails_become_hikes(proposed):
    osm = [
        way(1, (0, 0), (2000, 0), name="Heron Trail"),
        way(2, (0, 600), (300, 600), name="Short Trail"),
        way(3, (0, 1200), (2000, 1200), name="Pit ORV Trail"),
        way(4, (0, 1800), (2000, 1800), name="Mill Road"),
        way(5, (0, 2400), (2000, 2400), name="Deer Trail", access="private"),
        way(6, (0, 3005), (2000, 3005), name="Pine Loop"),  # the official trail beside it
        way(8, (0, 4200), (2000, 4200), name="Dune Trail", informal="yes"),
        way(9, (0, 4800), (2000, 4800), name="Cycle Trail East", highway="residential"),
        way(7, (0, 3600), (2000, 3600), name="Sand Trail"),  # on a route for motor vehicles
    ]
    west = proposed([dnr("Pine Loop Trail", (0, 3000), (2000, 3000))], osm, motor=[dnr(None, (0, 3600), (2000, 3600))])["west"]
    assert ids(west) == ["heron-trail", "pine-loop-trail"]
    assert west["hikes"][1]["osm"] == ["Pine Loop"]


@pytest.mark.parametrize(
    "name",
    [
        "Platt Road Greenway",
        "Pettis Avenue Non-Motorized Trail",
        "Lane Cove Trail",
        "St. Urho's Loop",
        "M-5 Metro Trail",
        "Vasa Single Track - Redline",
        "Keweenaw Point Trail (East Bluff - Camp Manitou Road)",
        "The Dragon Trail - Segment #7",
        "MTB Loop #1",
        "Heron Trail",
    ],
)
def test_a_trail_named_after_a_road_or_with_a_number_is_a_trail(proposed, name):
    assert [h["name"] for h in proposed(osm=[way(1, (0, 0), (2000, 0), name=name)])["west"]["hikes"]] == [name]


@pytest.mark.parametrize(
    "name",
    [
        "Mill Road",
        "Heron Trail Road",
        "Horse Track",
        "Old Two-Track Trail",
        "Forest Trail 123",
        "Forest Trail #123",
        "LP  37 Trail",
        "Pine Pass #9",
        "Sand Road - Trail",
        "Pine Trail #3 (winter only)",
        "ORV Trail #3",
        "LP 37",
        "UP 12 (East - West)",
        "123",
    ],
)
def test_a_road_or_a_number_is_no_trail(proposed, name):
    assert not proposed(osm=[way(1, (0, 0), (2000, 0), name=name)])["west"]["hikes"]


def test_a_trail_that_two_official_names_share_is_proposed_only_once(proposed):
    """A person put both into one hike. Each name alone is a short trail that does not leave the region."""
    trails = [dnr("Pine Long Trail", (0, 0), (3000, 0)), dnr("Oak Long Trail", (3000, 0), (6000, 0))]
    mine = {"id": "long", "name": "Long Trail", "place": "Here", "within_region": True, "dnr": ["Pine Long Trail", "Oak Long Trail"]}
    assert ids(proposed(trails, hikes=[mine])["west"]) == ["long"]
    # One goes on into the next region, where no hike has it.
    trails = [dnr("Pine Long Trail", (0, 0), (16000, 0)), dnr("Oak Long Trail", (-3000, 0), (0, 0))]
    found = proposed(trails, hikes=[mine], times=2)
    assert ids(found["west"]) == ["long"] and ids(found["east"]) == ["pine-long-trail-east"]
    assert found["east"]["hikes"][0]["within_region"]
    # A few steps over the border are no part, until the trail gets longer there.
    short = [dnr("Pine Long Trail", (0, 0), (9200, 0)), dnr("Oak Long Trail", (-3000, 0), (0, 0))]
    found = proposed(short, hikes=[mine], times=2)
    assert ids(found["west"]) == ["long"] and not found["east"]["hikes"]
    assert list(found["east"]["skipped"]["dnr"]) == ["Pine Long Trail"]
    crossing = found["east"]
    # The same when its line in the west is gone, or when almost all of it was gone for a while.
    moved = [dnr("Pine Long Trail", (9100, 0), (16000, 0))]
    almost = proposed([dnr("Pine Long Trail", (9100, 0), (9200, 0))], hikes=[mine], east=crossing)["east"]
    assert almost == crossing
    for later, before in ((trails, crossing), (moved, crossing), (trails, almost)):
        found = proposed(later, hikes=[mine], east=before, times=2)
        assert ids(found["west"]) == ["long"] and ids(found["east"]) == ["pine-long-trail-east"]
        assert found["east"]["hikes"][0]["within_region"] and not found["east"]["skipped"]["dnr"]


def test_a_skipped_name_is_not_proposed_again(proposed):
    osm = [way(1, (0, 0), (2000, 0), name="Heron Trail"), way(2, (0, 6000), (2000, 6000), name="Blue Trail")]
    assert ids(proposed(osm=osm, skipped={"Blue Trail": "Not open to visitors."})["west"]) == ["heron-trail"]


def test_a_stretch_that_two_trails_share_is_no_hike(proposed):
    osm = [way(1, (0, 0), (2000, 0), name="Red Trail"), way(2, (2000, 0), (4000, 0), name="Red / Blue Trail")]
    assert ids(proposed(osm=osm)["west"]) == ["red-trail"]
    assert ids(proposed(osm=osm[1:])["west"]) == ["red-blue-trail"]  # nothing else says where either goes


def test_two_trails_of_one_name_are_two_hikes(proposed):
    osm = [way(1, (0, 0), (2000, 0), name="Blue Trail"), way(2, (0, 6000), (2000, 6000), name="Blue Trail")]
    assert ids(proposed(osm=osm)["west"]) == ["blue-trail", "blue-trail-west-county"]


@pytest.mark.parametrize("length", [980, 998, 1000, 1010, 1100])
def test_the_circle_of_a_trail_reaches_every_part_of_it(proposed, length):
    ends = [0, 200, length - 200, length]
    osm = [way(n, (a, 0), (b, 0), name="Heron Trail") for n, (a, b) in enumerate(zip(ends, ends[1:], strict=False), 1)]
    [hike] = proposed(osm=osm)["west"]["hikes"]
    lon, lat, km = hike["near"]
    furthest = max(to_metres(shapely.LineString(w["line"])).distance(to_metres(shapely.Point(lon, lat))) for w in osm)
    assert furthest < km * 1000 < furthest + 120


def test_a_park_with_enough_paths_of_its_own(proposed):
    parks = [
        {"id": f"way/{n}", "tags": {"name": name}, "area": square(0, y, 1000).wkt}
        for n, name, y in ((1, "Oak Park", 0), (2, "Maze Park", 3000), (3, "Heron Park", 6000))
    ]
    osm = [way(1, (50, 50), (950, 50), (950, 950), (50, 950))]
    # A labyrinth: two miles of path on a spot a hundred metres wide.
    osm += [way(10 + n, (100, 3100 + 3 * n), (200, 3100 + 3 * n)) for n in range(33)]
    osm += [way(9, (50, 6050), (950, 6050), (950, 6950), (50, 6950), name="Heron Trail")]
    assert ids(proposed(osm=osm, parks=parks)["west"]) == ["heron-trail", "oak-park-trails"]


def test_running_again_changes_nothing_and_keeps_what_a_person_wrote(proposed):
    parks = [{"id": "way/3", "tags": {"name": "Heron Park"}, "area": square(0, 6000, 1000).wkt}]
    osm = [
        way(9, (50, 6050), (950, 6050), (950, 6950), (50, 6950), name="Heron Trail"),
        way(1, (0, -3000), (2000, -3000), name="Deer Trail"),
    ]
    trails = [dnr("Pine Loop Trail", (0, 3000), (2000, 3000)), dnr("Long Trail", (-8000, 0), (20000, 0))]
    mine = {"id": "my-name", "name": "The Pines", "place": "Here", "dnr": ["Pine Loop Trail"]}
    once, again = (proposed(trails, osm, parks, hikes=[mine], times=n) for n in (1, 2))
    assert ids(once["west"]) == ["deer-trail", "heron-trail", "long-trail-west", "my-name"] and mine in once["west"]["hikes"]
    assert again == once


def test_a_hike_that_would_not_be_proposed_today_still_covers_its_ground(proposed):
    parks = [{"id": "way/3", "tags": {"name": "Heron Park"}, "area": square(0, 6000, 1000).wkt}]
    osm = [way(9, (50, 6050), (950, 6050), (950, 6950), (50, 6950), name="Heron Trail")]
    osm += [way(10, (50, 6950), (50, 11000), name="Heron Trail", highway="track")]
    mine = {"id": "heron", "name": "Heron Trail", "place": "Here", "osm": ["Heron Trail"], "near": [-83.43, 45.12, 9.0]}
    assert ids(proposed(osm=osm, parks=parks)["west"]) == ["heron-park-trails"]
    assert ids(proposed(osm=osm, parks=parks, hikes=[mine])["west"]) == ["heron"]


def test_a_trail_in_a_private_park_is_not_proposed(proposed):
    osm = [way(1, (0, 100), (2000, 100), name="Club Trail"), way(2, (0, 200), (2000, 200), name="Town Trail", foot="yes")]
    # The park leaves out a speck at one end of both.
    parks = [{"id": "way/9", "tags": {"name": "Club", "access": "private"}, "area": square(0.03, 0, 3000).wkt}]
    assert ids(proposed(osm=osm, parks=parks)["west"]) == ["town-trail"]
    parks[0]["tags"]["access"] = "yes"
    assert ids(proposed(osm=osm, parks=parks)["west"]) == ["club-trail", "town-trail"]


# Paths without a name


def land(x, y, size, owner=None, access="OA"):
    """A square of public land, of the state or, with an `owner`, from the USGS."""
    return {"properties": {"Unit_Nm": owner, "Pub_Access": access} if owner else {}, "geometry": shapely.geometry.mapping(square(x, y, size))}


def mark(name, x, y, kind="hamlet", size=300):
    shape = square(x, y, size) if kind in ("lake", "island") else shapely.Point(line((x, y), (x, y))[0])
    return {"name": name, "kind": kind, "shape": shape.wkt}


def ring(number, x, y, size=600, **tags):
    """A path around a square, a mile and a half long."""
    return way(number, (x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y), **tags)


def names(body):
    return [(h["name"], h["place"]) for h in body["hikes"]]


def public(body):
    return [h for h in body["hikes"] if "may_be_private" not in h]


def test_paths_without_a_name_on_public_land(proposed):
    osm = [
        ring(1, 0, 0),
        ring(2, 3000, 0, access="no"),
        ring(3, 6000, 0, size=300),  # short
        ring(4, 0, 3000, name="Deer Drive"),  # a road with a name
        ring(5, 3000, 3000),  # in a route with a name
        ring(6, 6000, 3000, snowmobile="designated"),
        ring(7, 0, 6000, informal="yes"),
        ring(8, 3000, 6000, highway="track"),
        ring(9, 6000, 6000, highway="footway", footway="sidewalk"),
        ring(10, 0, -3000, access="private"),
        ring(11, 3000, -3000),  # the DNR has a trail there
        ring(12, 6000, -3000),  # for motor vehicles
        ring(13, 6500, -8000),  # on a golf course
    ]
    routes = [{"id": 1, "name": "Horse Track", "ways": [5]}, {"id": 2, "name": None, "ways": [1]}]
    around = [(0, 0), (600, 0), (600, 600), (0, 600), (0, 0)]
    trail, motor = (dnr(n, *((x + a, b - 3000) for a, b in around)) for n, x in (("Pine Trail", 3000), ("ORV Trail", 6000)))
    owned = [land(x, y, 1000) for x in (0, 3000, 6000) for y in (-3000, 0, 3000, 6000) if (x, y) != (3000, 0)]
    owned += [land(6400, -8100, 1000, "Heron Golf Course")]
    marks = [mark("Dale", 1000, 1000), mark("Mud Lake", 700, 0, "lake"), mark("Puddle", 610, 0, "lake", 50)]
    found = proposed([trail], osm, motor=[motor], routes=routes, land=owned, marks=marks, times=2)
    assert names(found["west"]) == [("Paths near Mud Lake", "West County"), ("Pine Trail", "West County")]
    assert not found["east"]["hikes"]
    owned[-1]["properties"]["Unit_Nm"] = "Heron Forest"
    assert len(proposed([trail], osm, motor=[motor], routes=routes, land=owned, marks=marks)["west"]["hikes"]) == 3
    # Whoever does not want them says so once.
    found = proposed([trail], osm, motor=[motor], routes=routes, land=owned[:-1], marks=marks, skipped={"Paths near Mud Lake": "No."})
    assert [h["id"] for h in public(found["west"])] == ["pine-trail"]
    assert "Paths near Mud Lake" not in {h["name"] for h in found["west"]["hikes"]}


def test_trails_on_land_with_no_known_owner_may_be_private(proposed):
    foot = {"highway": "footway"}
    osm = [
        ring(1, 0, 0),
        ring(2, 3000, 0),
        ring(3, 6000, 0, **foot),  # a walk around homes
        ring(4, 0, 3000, surface="asphalt"),
        ring(5, 3000, 3000, access="private"),
        ring(6, 6000, 3000),  # on a golf course
        ring(7, 0, 6000, highway="bridleway"),
        ring(8, 3000, 6000),  # a trail with walks around it, which are the smaller part
        way(9, (3600, 6000), (4600, 6000), (4600, 6600), **foot),
        way(10, (6000, 6000), (6900, 6000)),  # and here the greater part
        way(11, (6900, 6000), (6900, 8100), **foot),
        ring(12, 0, -3000),  # in a camp
        ring(13, 3000, -3000, size=900),  # the camp is in the middle of it
        ring(14, 6000, -3000),  # on closed land
        ring(15, 0, -6000, surface="chipseal"),
        way(16, (3000, -6000), (5400, -6000)),  # a trail that goes on as a walk, with a school where they meet
        way(17, (5400, -6000), (5400, -8300), **foot),
    ]
    around = [land(-200, -200, 1000), land(5800, 2800, 1000, "Heron Golf Course"), land(5800, -3200, 1000, "Mill Range", "XA")]
    camps = [square(-200, -3200, 1000), square(3200, -2800, 500), square(5200, -6200, 400)]
    found = proposed(osm=osm, land=around, grounds=camps, times=2)["west"]
    assert len(public(found)) == 1 and shapely.from_wkt(public(found)[0]["paths"]).covers(shapely.Point(line((0, 0), (1, 1))[0]))
    marked = [h for h in found["hikes"] if "may_be_private" in h]
    assert {h["may_be_private"] for h in marked} == {propose.OWNER_UNKNOWN}
    corners = {n: shapely.Point(line((x, y), (x, y))[0]) for n, (x, y) in {2: (3000, 0), 7: (0, 6000), 8: (3000, 6000), 13: (3000, -3000), 16: (3000, -6000)}.items()}
    assert len(marked) == 5 and all(any(shapely.from_wkt(h["paths"]).covers(p) for h in marked) for p in corners.values())


def reached(body, area, *ways):
    """How many metres of the hikes, as the build finds them, are in this area."""
    lines = shapely.STRtree([to_metres(shapely.LineString(w["line"])) for w in ways])
    return sum(shapely.intersection(p, to_metres(area)).length for h in body["hikes"] for p in network(h["paths"], lines))


@pytest.mark.parametrize("owned", [[], [land(-2000, -2000, 9000, "Heron Park")]])
def test_no_trail_reaches_into_closed_land(proposed, owned):
    """Also not along its edge, where the outline of open land may be off, and not where another record calls it a park."""
    camp = square(0, 0, 3000)
    osm = [
        way(1, (-1000, -3), (1000, -3), (1200, 10), (2500, 10), (2600, -3), (5000, -3)),
        way(2, (-1500, 3000), (3500, 3000)),  # right on the edge
        ring(3, 500, 500),
    ]
    for closed in ({"grounds": [camp], "land": owned}, {"land": [*owned, land(0, 0, 3000, "Mill Range", "XA")]}):
        found = proposed(osm=osm, **closed)["west"]
        assert reached(found, camp, *osm) < 1
        assert len(found["hikes"]) == 2  # to the west and to the east of where the first path goes in
        # Not so far as it runs three metres beside it, but for the last bit before it goes in at a flat angle.
        into, out = 1000 + 200 * 3 / 13, 2600 - 100 * 3 / 13
        assert reached(found, square(-1500, -1500, 7000), *osm) == pytest.approx(1000 + into + 5000 - out, abs=50)


@pytest.mark.parametrize("wide", [0.5, 5, 12])
def test_no_trail_leads_across_a_strip_of_closed_land(proposed, wide):
    strip = shapely.Polygon(line((1000, -500), (1000 + wide, -500), (1000 + wide, 500), (1000, 500)))
    for owned in ([], [land(-2000, -2000, 9000)]):  # each part is shorter than a mile
        assert not proposed(osm=[way(1, (0, 0), (2000, 0))], grounds=[strip], land=owned)["west"]["hikes"]


def test_the_land_of_the_state_goes_before_what_the_usgs_calls_closed(proposed):
    osm, owned, base = [ring(1, 0, 0), ring(2, 3000, 0)], land(-500, -500, 2000), square(-2000, -2000, 9000)
    usgs = land(-2000, -2000, 9000, "Heron Combined Training Center", "XA")
    for more in ({"land": [owned, usgs]}, {"land": [owned], "grounds": [{"shape": base.wkt, "shared": True}]}):
        found = proposed(osm=osm, **more)["west"]
        assert len(found["hikes"]) == 1 and public(found) and reached(found, square(-100, -100, 1000), osm[0]) > 2300
    # But not before a school, whose ground may reach a bit into what the DNR has.
    assert not proposed(osm=osm, land=[owned], grounds=[base])["west"]["hikes"]


def test_ways_side_by_side_are_not_all_trails(proposed):
    beside = [way(n, (0, y), (2100, y), surface="asphalt") for n, y in ((2, 0.25), (3, -0.25))]
    assert not proposed(osm=[way(1, (0, 0), (2100, 0)), *beside])["west"]["hikes"]
    assert proposed(osm=[way(1, (0, 0), (2100, 0)), beside[0]])["west"]["hikes"]
    # The first stretch is mapped twice, but a hike has it once.
    twice = [way(1, (0, 0), (900, 0)), way(2, (0, 0), (900, 0), highway="bridleway"), way(3, (900, 0), (2100, 0), surface="asphalt")]
    assert not proposed(osm=twice)["west"]["hikes"]


def test_what_the_build_finds_in_the_outline_of_unnamed_paths(proposed):
    osm = [
        ring(1, 0, 0),
        way(2, (600, 300), (3000, 300)),  # leaves the public land at 1000
        way(3, (0, 1500), (600, 1500)),  # another path on the same land
        way(4, (605, 600), (900, 600)),  # five metres from the ring
    ]
    (hike,) = proposed(osm=osm, land=[land(-1000, -1000, 2000), land(-1000, 1000, 1000)])["west"]["hikes"]
    lines = to_metres(np.array([shapely.LineString(w["line"]) for w in osm], dtype=object))
    found = network(hike["paths"], shapely.STRtree(lines[nameless(osm, set())]))
    assert miles(shapely.multilinestrings(found)) == pytest.approx((2400 + 400 + 295) / 1609.344, abs=0.03)
    assert len(hike["paths"]) < 500 and set(hike) == {"id", "name", "place", "paths"}


def test_paths_around_others(proposed):
    osm = [ring(1, 0, 0, size=2000), way(2, *((100 + 60 * (n // 2), 100 + 1700 * ((n + 1) // 2 % 2)) for n in range(60)))]
    found = proposed(osm=osm, land=[land(-1000, -1000, 4000)], marks=[mark("Dale", 1000, -500), mark("Mill", 1000, 2500)])["west"]
    assert len(found["hikes"]) == 2
    lines = shapely.STRtree(to_metres(np.array([shapely.LineString(w["line"]) for w in osm], dtype=object)))
    lengths = [miles(shapely.multilinestrings(network(h["paths"], lines))) for h in found["hikes"]]
    assert sorted(lengths) == pytest.approx([8000 / 1609.344, lines.geometries[1].length / 1609.344], rel=0.01)
    # To skip the one says nothing about the other.
    skipped = proposed(osm=osm, land=[land(-1000, -1000, 4000)], marks=[mark("Dale", 1000, -500)], skipped={"Paths near Dale": "No."})
    assert len(skipped["west"]["hikes"]) == 1


def drawn(body, osm):
    """The miles of each hike that the build draws, by name."""
    lines = to_metres(np.array([shapely.LineString(w["line"]) for w in osm], dtype=object))
    tree = shapely.STRtree(lines[nameless(osm, set())])
    return {h["name"]: miles(shapely.multilinestrings(network(h["paths"], tree))) for h in body["hikes"]}


def test_unnamed_paths_along_a_route_for_motor_vehicles(proposed):
    osm = [ring(1, 0, 0, size=1000), way(2, (0, 500), (1000, 500)), way(3, (1000, 1000), (1000, 1700))]
    # It takes one side of the ring, crosses the path in the middle, and has no tags for it on the map.
    motor = dnr("ORV Trail", (1000, -500), (1000, 1000), (500, 1400), (500, -500))
    found = proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]
    (length,) = drawn(found, osm).values()
    assert length == pytest.approx((3000 + 1000 + 700) / 1609.344, abs=0.03)
    # Nor may a path come back that lies just outside the land.
    osm = [way(1, (0, 5), (2200, 5)), way(2, (0, -5), (2000, -5))]
    found = proposed(osm=osm, motor=[dnr("ORV Trail", (0, -25), (2000, -25))], land=[land(-1000, 0, 5000)])["west"]
    assert list(drawn(found, osm).values()) == [pytest.approx(2200 / 1609.344, abs=0.01)]
    # A path that crosses the route stays whole, also where another follows it.
    osm = [way(1, (0, -1000), (0, 0), (0, 1000)), way(2, (-200, 0), (0, 0), (200, 0))]
    found = proposed(osm=osm, motor=[dnr("ORV Trail", (-200, 0), (200, 0))], land=[land(-3000, -3000, 9000)])["west"]
    assert list(drawn(found, osm).values()) == [pytest.approx(2000 / 1609.344, abs=0.02)]
    # So does one that crosses it at a small angle.
    osm = [way(1, (-1000, -300), (0, 0), (1000, 300)), way(2, (-200, 0), (0, 0), (200, 0))]
    motor = dnr("ORV Trail", (-1000, 0), (1000, 0))
    found = proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]
    assert list(drawn(found, osm).values()) == [pytest.approx(2088 / 1609.344, abs=0.02)]
    # And a path that turns off there does not make it part of the stretch.
    osm.append(way(3, (40, 12), (40, 100)))
    found = proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]
    assert list(drawn(found, osm).values()) == [pytest.approx((2088 + 88) / 1609.344, abs=0.02)]
    # A route that winds makes a stretch beside it no shorter.
    osm = [way(1, (0, 1700), (0, 0), (240, 0), (240, 1700))]
    winding = dnr("ORV Trail", *((20 * n, -23 if n % 2 else -5) for n in range(-10, 23)))
    found = proposed(osm=osm, motor=[winding], land=[land(-3000, -3000, 9000)])["west"]
    assert len(drawn(found, osm)) == 2
    # Two paths make one stretch when they come close to each other where they leave the route.
    osm = [way(1, (0, 1700), (0, 0), (130, 0), (130, 45)), way(2, (137, 45), (137, 0), (267, 0), (267, 1700))]
    found = proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]
    assert list(drawn(found, osm).values()) == pytest.approx([1.056, 1.056], abs=0.02)
    # Or they part there, and the way from one to the other is the one by the fork.
    osm = [way(1, (200, 0), (210, 23), (330, 23), (331, 45), (0, 1800)), way(2, (200, 0), (337, 0), (338, 45), (700, 1800))]
    found = proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]
    assert list(drawn(found, osm).values()) == [pytest.approx(2.247, abs=0.01)]  # without the 300 m by the route
    # Forks in a stretch along the route do not make it shorter.
    osm = [way(1, (-30, 50), (0, 0), (15, 0), (200, 0), (215, 0), (245, 50))]
    osm += [way(2, (15, 0), (15, -1700)), way(3, (200, 0), (200, -1800))]
    found = proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]
    ends = 15 + 58  # m: from the fork to where the path leaves the route, and on
    assert sorted(drawn(found, osm).values()) == pytest.approx([(1700 + ends) / 1609.344, (1800 + ends) / 1609.344], abs=0.01)
    # What is left is too short.
    osm = [way(1, (0, 0), (0, 1200)), way(2, (0, 0), (900, 0))]
    motor = dnr("ORV Trail", (5, 0), (5, 1200))
    assert not proposed(osm=osm, motor=[motor], land=[land(-3000, -3000, 9000)])["west"]["hikes"]


def test_forks_close_to_a_route_for_motor_vehicles(proposed):
    owned = [land(-7000, -7000, 14000)]
    # Where a stretch is cut out, specks are left. They do not weigh as much as the miles of path on either side.
    osm = [way(1, (-155, -35), (-116, -17)), way(2, (-116, -17), (-1925, -597)), way(3, (-155, -35), (-166, -18))]
    osm += [way(4, (-155, -35), (-1486, -1390)), way(5, (-155, -35), (128, 249))]
    motor = dnr("ORV Trail", *((20 + 40 * n, -41 if n % 2 else -51) for n in range(-50, 10)))
    found = proposed(osm=osm, motor=[motor], land=owned)["west"]
    assert len(drawn(found, osm)) == 2
    # But a stretch hangs together where only a speck joins its parts. Here 160 m of it are cut out.
    osm = [way(1, (-188, -84), (-68, -135), (-43, -66), (77, -108)), way(2, (77, -108), (417, -317))]
    osm += [way(3, (-188, -84), (-170, -92)), way(4, (-188, -84), (121, -338)), way(5, (66, -1408), (77, -108), (87, 1192))]
    motor = dnr("ORV Trail", (-520, -126), (-89, -111), (2, -111), (523, -89), (754, -13))
    found = proposed(osm=osm, motor=[motor], land=owned)["west"]
    assert list(drawn(found, osm).values()) == [pytest.approx(3588 / 1609.344, abs=0.02)]


@pytest.mark.parametrize(
    ("ends", "lengths", "far"),
    [
        ("ab", [5], 5),
        ("ab bc bd", [5, 3, 4], 9),
        ("aa", [10], 5),
        ("ab ab", [2, 8], 5),
        ("ab bb", [5, 6], 8),  # to the far side of the ring
    ],
)
def test_how_far_apart_places_in_a_network_are(ends, lengths, far):
    assert _across([tuple(pair) for pair in ends.split()], lengths) == far


def test_most_of_the_unnamed_paths_are_on_the_land(proposed):
    # Public land ends at y = 0. The path begins on it and goes on just outside.
    beside = way(1, (0, 5), (5, -5), (2400, -5))
    assert not public(proposed(osm=[beside], land=[land(-1000, 0, 5000)])["west"])
    along = way(1, (0, 5), (1300, 5), (1310, -5), (2400, -5))
    assert sum(drawn(proposed(osm=[along], land=[land(-1000, 0, 5000)])["west"], [along]).values()) > 1.4
    # One that lies outside comes with a path on the land that it meets.
    pair = [way(1, (0, 1), (1800, 1)), way(2, (0, -5), (1830, -5))]
    assert not public(proposed(osm=pair, land=[land(-1000, 0, 5000)])["west"])
    # Here an outline with few corners has nothing in it.
    for y in range(-24, -12):
        assert not public(proposed(osm=[way(1, (0, y), (2900, y))], land=[land(-1500, 0, 1500), land(10, 0, 4000)])["west"])


def test_two_unnamed_paths_side_by_side(proposed):
    osm = [way(1, (0, 0), (2500, 0)), way(2, (0, 12), (2400, 12))]
    assert list(drawn(proposed(osm=osm, land=[land(-1000, -1000, 5000)])["west"], osm).values()) == [pytest.approx(2500 / 1609.344, abs=0.01)]
    osm = [way(1, (0, 0), (2500, 0)), way(2, (0, 32), (2400, 32))]
    found = drawn(proposed(osm=osm, land=[land(-1000, -1000, 5000)])["west"], osm)
    assert sorted(found.values()) == pytest.approx([2400 / 1609.344, 2500 / 1609.344], abs=0.01)


def test_a_skipped_network_hides_no_other(proposed):
    osm = [way(1, (-1750, 0), (1250, 0)), way(2, (0, 16), (2700, 16)), way(3, (1150, 32), (3600, 32))]
    marks = [mark("Dale", -1700, 100), mark("Mill", 2650, -100), mark("Pine", 3650, 32)]
    owned = [land(-3000, -3000, 9000)]
    every = proposed(osm=osm, land=owned, marks=marks)["west"]["hikes"]
    assert len(every) == 2  # the one in the middle has less than a mile of its own
    osm[0]["tags"]["name"] = "Deer Trail"
    other = {h["name"] for h in proposed(osm=osm, land=owned, marks=marks)["west"]["hikes"]} - {"Deer Trail"}
    osm[0]["tags"].pop("name")
    for name in {h["name"] for h in every} | other:
        once, again = (proposed(osm=osm, land=owned, marks=marks, skipped={name: "No."}, times=n)["west"] for n in (1, 2))
        assert once == again


def test_the_outline_is_checked_as_it_is_written(proposed):
    # What the land leaves of the path is a mile, or a few metres less.
    osm = [way(1, (-3000, 0.3), (3000, 0.7))]
    tree = shapely.STRtree(to_metres(shapely.linestrings([osm[0]["line"]])))
    found = [public(proposed(osm=osm, land=[land(x, -800, 1570)])["west"]) for x in range(-8, 8)]
    assert any(found)
    for (hike,) in filter(None, found):
        assert shapely.from_wkt(hike["paths"]).is_valid
        assert sum(p.length for p in network(hike["paths"], tree)) > 1609.3


def test_unnamed_paths_that_a_hike_has_already(proposed, tmp_path):
    osm, owned = [ring(1, 8000, 0, size=900), ring(2, 0, 0, size=900)], [land(-1000, -1000, 12000)]
    # The park is a hike of the east, and most of its paths are in the west.
    parks = [{"id": "way/3", "tags": {"name": "Heron Park"}, "area": square(7900, -100, 2300).wkt}]
    drawn = {"type": "LineString", "coordinates": ring(2, 0, 0, size=900)["line"]}
    (tmp_path / "maps").mkdir()
    body = {"features": [{"type": "Feature", "properties": {}, "geometry": drawn}]}
    (tmp_path / "maps" / "p.geojson").write_text(json.dumps(body))
    middle = [round(x, 4) for x in line((450, 450), (450, 450))[0]]
    printed = {"id": "printed", "name": "Printed", "place": "Here", "sheet": "p", "near": [*middle, 1]}
    found = proposed(osm=osm, parks=parks, land=owned, hikes=[printed])
    assert ids(found["west"]) == ["printed"] and ids(found["east"]) == ["heron-park-trails"]
    found = proposed(osm=osm, land=owned)
    assert len(found["west"]["hikes"]) == 2 and not found["east"]["hikes"]


def test_names_for_paths_without_one(proposed):
    osm = [ring(n, x, y) for n, (x, y) in enumerate(((0, 0), (0, 2000), (0, 4000), (4000, 0), (4000, 4000), (-8000, -8000)))]
    osm.append(way(9, (600, 0), (700, 0)))  # so that the first is the longest
    osm.append(ring(10, 6500, -6000))
    parks = [{"id": "way/3", "tags": {"name": "Heron Park"}, "area": square(3900, -100, 700).wkt}]
    marks = [
        mark("Long Lake", 300, 700, "lake", 1200),
        mark("Oak Island", 3500, 3500, "island", 2000),
        mark("Dale", 0, 8000),
        mark("Dale Township", 0, 6000),
        mark("Half of Michigan", -20000, -20000, "island", 40000),
        mark("Pine", -8000, -4000, "peak"),
        mark("Mill", -8000, 0),
        mark("Mud Lake", 6700, -5800, "lake"),
        mark("Deer Island", 6000, -6500, "island", 2000),
    ]
    found = proposed(osm=osm, parks=parks, land=[land(-9000, -9000, 18000)], marks=marks)["west"]
    # The park has less than its own entry takes, and more than a network does.
    assert dict(names(found)) == {
        "Heron Park trails": "West County",
        "Paths near Long Lake": "West County",
        "Paths northwest of Long Lake": "West County",
        "Paths 2 miles south of Dale": "West County",
        "Paths on Oak Island": "West County",
        "Paths near Mud Lake": "Deer Island, West County",
        "Paths 5 miles south of Mill": "West County",
    }


@pytest.mark.parametrize("x, y, wind", [(0, 1, "north"), (1, 1, "northeast"), (1, 0, "east"), (0, -1, "south"), (-1, 0.1, "west")])
def test_which_way(x, y, wind):
    start, end = (to_metres(shapely.Point(line((a, b), (a, b))[0])) for a, b in ((0, 0), (900 * x, 900 * y)))
    assert propose.direction(start, end) == wind


def test_a_line_that_hikers_helped_to_draw_is_compared_with_the_records_of_land(proposed, tmp_path):
    """As strictly as paths of OpenStreetMap without a name. Only a person can write what a hike says about it."""
    coordinates = [[round(v, 5) for v in p] for p in line((100, 100), (900, 100))]
    feature = {"type": "Feature", "properties": {"name": "Lake side"}, "geometry": {"type": "LineString", "coordinates": coordinates}}
    body = {**surveys.SAME, "dated": "2026", "accuracy": 15, "also_shown": None, "corrects": None, "features": [feature]}
    (tmp_path / "surveys").mkdir()
    (tmp_path / "surveys/pine-lake.geojson").write_text(json.dumps(body))
    mine = {"id": "lake", "name": "Lake", "place": "Here", "through": line((100, 100), (900, 100)), "miles": 0.5, "drawn": "pine-lake"}
    public = {**mine, "public_land": {"url": "https://example.org", "quote": "Forest Resources Division"}}

    def said(hike, *owned, **more):
        assert proposed(hikes=[hike], land=owned, **more)["west"]["hikes"] == [json.loads(json.dumps(hike))]
        return [x for x in propose.update_all(tmp_path) if x.startswith("lake: ")]

    assert said(public, land(0, 0, 1000)) == []
    assert said(public, land(0, 0, 1000, "Pine Forest")) == []
    fault = "lake: no record that we use shows {} mi of surveys/pine-lake.geojson as public. Say `may_be_private` instead of `public_land`"
    assert said(public) == [fault.format("0.50")]
    assert said(public, land(0, 0, 500)) == [fault.format("0.24")]  # the outline can be 20 m off
    assert said(public, land(0, 0, 1000, "Pine Forest", access="XA")) == [fault.format("0.50")]
    assert said(public, land(0, 0, 1000, "Pine Forest"), grounds=[square(0, 0, 1000)]) == [fault.format("0.50")]
    assert said({**mine, "may_be_private": "Nobody knows"}) == []
