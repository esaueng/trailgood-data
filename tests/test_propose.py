"""Proposals for a made-up region and its neighbour."""

import json
import shutil

import pytest
import shapely
from made_up import dnr, line, way

from trailgood import propose
from trailgood.sources import MOTOR


def square(x, y, size):
    return shapely.Polygon(line((x, y), (x + size, y), (x + size, y + size), (x, y + size)))


@pytest.fixture
def proposed(tmp_path):
    """The hikes and skipped names of the regions `west` and `east`, which meet at x = 9000."""

    def write(name, body):
        (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
        (tmp_path / name).write_text(json.dumps(body))

    def make(trails=(), osm=(), parks=(), motor=(), hikes=(), skipped=None, east=None, times=1):
        for region, x in (("west", -9000), ("east", 9000)):
            write(f"regions/{region}.json", {"id": region, "name": region.title(), "bbox": [-84, 44, -83, 46]})
            county = {region.title(): square(x, -9000, 18000).wkt}
            body = {"trails": list(osm), "routes": [], "counties": county, "parks": list(parks)}
            write(f".cache/{region}/osm.json", body)
        shutil.rmtree(tmp_path / "hikes", ignore_errors=True)
        (tmp_path / "hikes").mkdir()
        if hikes or skipped:
            write("hikes/west.json", {"hikes": list(hikes), "skipped": {"osm": skipped or {}, "dnr": {}, "usfs": {}}})
        if east:
            write("hikes/east.json", east)
        empty = ("dnr_partner", "dnr_hunter", "dnr_rail", "usfs_trails", "dnr_parks", *(f"dnr_{m}" for m in MOTOR))
        for name, features in {"dnr_hiking": trails, **dict.fromkeys(empty, ()), "dnr_orv_trails": motor}.items():
            write(f".cache/{name}.json", {"retrieved": "2026-01-01", "features": list(features)})
        tags = {"LocationTypeTags": "Trail", "Description2": "Nice."}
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
