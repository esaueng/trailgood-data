"""Ways back to where a made-up trail starts. It goes 600 m north, 1000 m east and 600 m south, so its ends are 1000 m apart."""

from functools import partial

import pytest
import shapely
from made_up import ORIGIN

from trailgood.build import Build
from trailgood.geometry import METRES_PER_MILE, to_degrees, to_metres
from trailgood.ways_back import add

TRAIL = (0, 0), (0, 600), (1000, 600), (1000, 0)
ROAD = (1000, 0), (0, 0)
FOLLOWS = partial(Build._follows, None, careful=True)


class Flat:
    def along(self, _):
        return [200.0, 200.0]


def at(*points):
    return shapely.LineString([(ORIGIN.x + x, ORIGIN.y + y) for x, y in points])


def hike(*points, shape="one_way", source="OpenStreetMap", private=None, status="unknown", placed=None, closed=()):
    line = at(*points)
    found = {"id": "h", "shape": shape, "sources": [source, "x"], "may_be_private": private, "_g": shapely.MultiLineString([line]), "_walk": line}
    sections = [{"kind": "closed", "geometry": to_degrees(at(*x))} for x in closed]
    return found | {"access": {"status": status, "sections_placed": placed}, "_sections": sections}


def way(*points, highway="residential", **tags):
    return {"highway": highway, **tags}, at(*points)


def back(*ways, trail=TRAIL, others=(), parks=(), shut=(), **more):
    """The way back of the trail, which OpenStreetMap has too."""
    h, outlines = hike(*trail, **more), [shapely.Polygon(at(*p).coords) for p in parks]
    add([h, *others], [way(*trail, highway="path"), *ways], [at(*x) for x in shut], outlines, Flat(), FOLLOWS)
    return h["way_back"]


def metres(found, key="miles"):
    return round(found[key] * METRES_PER_MILE / 50) * 50


def test_a_road_makes_a_loop_of_a_trail():
    found = back(way(*ROAD, name="Oak Road"))
    assert [metres(found, k) for k in ("miles", "loop_miles", "road_miles", "main_road_miles")] == [1000, 3200, 1000, 0]
    (part,) = found["parts"]
    assert (part["kind"], part["name"], part["miles"]) == ("road", "Oak Road", found["miles"])
    line = to_metres(shapely.LineString(part["line"]))
    assert line.hausdorff_distance(at(*ROAD)) < 0.2 and shapely.Point(line.coords[0]).distance(at((1000, 0), (1000, 1))) < 0.2


@pytest.mark.parametrize("shape", ["loop", "lollipop", "network", "disconnected"])
def test_only_a_trail_that_ends_elsewhere_needs_one(shape):
    assert back(way(*ROAD), shape=shape) is None


def test_going_back_the_same_way_is_no_loop():
    assert back() is None


def test_a_way_back_is_never_longer_than_the_trail():
    assert back(way((1000, 0), (1000, -550), (0, -550), (0, 0)))  # 2100 m
    assert back(way((1000, 0), (1000, -650), (0, -650), (0, 0))) is None  # 2300 m


def test_a_way_back_of_more_than_5_miles_is_too_long():
    far = (0, 0), (0, 5000), (8100, 5000), (8100, 0)
    assert back(way((8100, 0), (0, 0)), trail=far) is None
    near = (0, 0), (0, 5000), (7900, 5000), (7900, 0)
    assert back(way((7900, 0), (0, 0)), trail=near)


def test_drives_are_not_for_the_public():
    drive = way(*ROAD, highway="service")
    assert back(drive) is None
    assert back(way(*ROAD, highway="service", name="Park Drive"))["parts"][0]["kind"] == "road"
    assert back(drive, parks=[((-50, -50), (1050, -50), (1050, 50), (-50, 50))])["parts"][0]["kind"] == "road"
    assert back(drive, parks=[((-50, -50), (500, -50), (500, 50), (-50, 50))]) is None


def test_a_path_leads_only_from_the_trail_to_the_road():
    def there(far):
        return back(way((1000, 0), (1000, -far), highway="path"), way((1000, -far), (0, -far), (0, 0)))

    assert [(p["kind"], metres(p)) for p in there(90)["parts"]] == [("path", 100), ("road", 1100)]
    assert there(110) is None


def test_a_road_only_near_the_trail_is_reached_when_the_trail_is_drawn_that_roughly():
    road = way((1000, -20), (0, -20))
    assert back(road) is None
    assert metres(back(road, source="Michigan DNR")) == 1050


def test_quiet_roads_go_first_when_they_are_not_twice_as_long():
    main = way(*ROAD, highway="secondary", name="M-1")
    assert metres(back(main), "main_road_miles") == metres(back(main), "road_miles") == 1000
    around = way((1000, 0), (1000, -300), (0, -300), (0, 0), name="Oak Road")
    assert [p["name"] for p in back(main, around)["parts"]] == ["Oak Road"]
    further = way((1000, 0), (1000, -520), (0, -520), (0, 0), name="Oak Road")
    assert [p["name"] for p in back(main, further)["parts"]] == ["M-1"]


def test_a_main_road_is_better_than_none_when_the_quiet_way_is_too_long():
    # The quiet way is less than twice as long as the main road, and longer than the trail.
    trail = (0, 0), (0, 100), (1000, 100), (1000, 0)
    main = way((1000, 0), (1000, -20), (0, -20), (0, 0), highway="primary")
    quiet = way((1000, 0), (1000, -300), (0, -300), (0, 0))
    assert back(main, quiet, trail=trail)["parts"][0]["kind"] == "main road"


def test_another_trail_leads_back_but_not_one_that_may_be_private_or_is_closed():
    path = way(*ROAD, highway="path", name="Elm Trail")
    assert back(path) is None  # nobody knows whether it is for all
    found = back(path, others=[hike(*ROAD)])
    assert [(p["kind"], p["name"]) for p in found["parts"]] == [("trail", "Elm Trail")] and found["road_miles"] == 0
    for reason in ({"private": "No owner is known"}, {"status": "closed", "placed": True}, {"status": "partly_closed", "placed": False}):
        assert back(path, others=[hike(*ROAD, **reason)]) is None, reason


def test_a_way_back_does_not_follow_a_closed_stretch():
    path, road = way(*ROAD, highway="path"), way((1000, 0), (1000, -300), (0, -300), (0, 0), name="Oak Road")
    elm = {"status": "partly_closed", "placed": True}
    crossed = hike(*ROAD, **elm, closed=[((500, -400), (500, 400))])
    assert metres(back(path, road, others=[crossed])) == 1000
    along = hike(*ROAD, **elm, closed=[((500, 0), (600, 0))])
    assert metres(back(path, road, others=[along])) == 1600
    assert back(path, others=[along]) is None


@pytest.mark.parametrize("off", [0, 20])
def test_a_road_that_is_listed_as_closed_is_no_way_back(off):
    around = way((1000, 0), (1000, -300), (0, -300), (0, 0), name="Oak Road")
    long, short = ((400, off), (600, off)), ((500, off), (508, off))
    assert back(way(*ROAD), shut=[long]) is None is back(way(*ROAD), shut=[short])
    assert metres(back(way(*ROAD), around, shut=[long])) == 1600
    assert metres(back(way(*ROAD), around, shut=[((500, -100), (500, 100))])) == 1000  # it only crosses the road


@pytest.mark.parametrize("highway", ["trunk", "motorway_link", "construction"])
def test_no_way_back_along_what_a_route_has_besides_roads_and_paths(highway):
    fast = way(*ROAD, highway=highway, foot="yes", name="US 2")
    assert back(fast) is None is back(fast, parks=[((-50, -50), (1050, -50), (1050, 50), (-50, 50))])
    assert back(fast, others=[hike(*ROAD)]) is None


def test_a_trail_that_may_be_private_does_not_lead_to_the_road_either():
    link, road = ((1000, 0), (1000, -90)), way((1000, -90), (0, -90), (0, 0))
    assert back(way(*link, highway="path"), road)
    assert back(way(*link, highway="path"), road, others=[hike(*link, private="No owner is known")]) is None
    assert back(way(*link), road, others=[hike(*link, private="No owner is known")])  # a public road is for all


@pytest.mark.parametrize(("source", "good", "bad"), [("OpenStreetMap", 20, 40), ("Michigan DNR", 40, 60)])
def test_a_way_back_does_not_start_with_the_trail_itself(source, good, bad):
    def there(far):
        first, rest = ((1000, 0), (1000, far)), ((1000, far), (500, far), (500, 0), (0, 0))
        return back(way(*first, *rest[1:]), source=source), back(way(*first), way(*rest), source=source)

    assert there(good)[0]
    assert there(bad) == (None, None)


def test_a_junction_in_the_middle_of_a_closure_does_not_open_it():
    around, shut = way((1000, 0), (1000, -300), (0, -300), (0, 0), name="Oak Road"), [((492, 0), (508, 0))]
    side = way((500, 0), (500, 200))
    halves = way((1000, 0), (500, 0)), way((500, 0), (0, 0))
    for roads in ((way((1000, 0), (500, 0), (0, 0)), side), (*halves, side), halves):
        assert metres(back(*roads)) == 1000
        assert back(*roads, shut=shut) is None
        assert metres(back(*roads, around, shut=shut)) == 1600


def test_the_step_from_the_trail_to_the_road_is_not_closed_either():
    # An agency's line can end some metres from the road.
    road = way((1000, -24), (1000, -324), (0, -324), (0, -24))
    assert metres(back(road, source="Michigan DNR")) == 1650
    for x in (0, 1000):
        for shut in ([(x, -4), (x, -20)], [(x, -8), (x, -14)], [(x, -18), (x, -30)]):
            assert back(road, source="Michigan DNR", shut=[shut]) is None
        assert back(road, source="Michigan DNR", shut=[[(x - 300, -10), (x + 300, -10)]])  # it only crosses the step


def test_a_junction_in_the_middle_of_a_private_stretch_does_not_open_it():
    link, side = way((1000, 0), (1000, -48), (1000, -90), highway="path"), way((1000, -48), (1200, -48), highway="path")
    road, private = way((1000, -90), (0, -90), (0, 0)), hike((1000, -40), (1000, -56), private="No owner is known")
    assert back(link, side, road)
    assert back(link, road, others=[private]) is None is back(link, side, road, others=[private])


def test_a_bad_way_back_does_not_hide_a_good_one():
    around = way((1000, 0), (1000, -300), (0, -300), (0, 0), name="Oak Road")
    along = way((1000, 0), (1000, 40)), way((1000, 40), (1000, 80), (500, 80), (500, 0), (0, 0))
    assert back(*along, source="Michigan DNR") is None
    assert back(*along, around, source="Michigan DNR") == back(around, source="Michigan DNR")
    # The trail can also be left after its first 40 m.
    leaves = way((1000, 40), (900, 40), (900, -100), (0, -100), (0, 0), name="Elm Road")
    assert back(*along, leaves, around, source="Michigan DNR")["parts"][-1]["name"] == "Elm Road"
    straight = (0, 0), (1000, 0), (1000, 30), (1100, 30), (1100, 0), (2000, 0)
    beside, other = way((2000, 0), (2000, -15), (0, -15), (0, 0)), way((2000, 0), (2000, -28), (0, -28), (0, 0))
    assert back(beside, trail=straight, source="Michigan DNR") is None
    assert metres(back(beside, other, trail=straight, source="Michigan DNR")) == 2050


def test_roads_meet_only_where_they_share_a_point():
    over = way((1000, 0), (500, 0), (500, -300), bridge="yes"), way((400, -100), (600, -100), (600, -400), (0, -400), (0, 0))
    assert back(*over) is None
    joined = way((1000, 0), (500, 0), (500, -100), (500, -300)), way((400, -100), (500, -100), (600, -100), (600, -400), (0, -400), (0, 0))
    assert back(*joined)


def test_nobody_steps_onto_a_bridge_in_the_middle():
    assert back(way((1100, 0), (0, 0)))
    assert back(way((1100, 0), (0, 0), bridge="yes")) is None
    assert back(way(*ROAD, bridge="yes"))


def test_a_way_back_beside_the_trail_is_none():
    trail = (0, 0), (1000, 0), (1000, 30), (1100, 30), (1100, 0), (2000, 0)
    assert back(way((2000, 0), (2000, -15), (0, -15), (0, 0)), trail=trail, source="Michigan DNR") is None


def test_parts_go_on_from_each_other():
    first, second = way((1000, 0), (1000, -200), name="Oak Road"), way((1000, -200), (0, -200), highway="tertiary", name="Elm Road")
    more = way((0, -200), (0, -100), name="Ash Road"), way((0, -100), (0, 0), name="Ash Road")
    parts = back(first, second, *more)["parts"]
    assert [(p["name"], metres(p)) for p in parts] == [("Oak Road", 200), ("Elm Road", 1000), ("Ash Road", 200)]
    assert all(a["line"][-1] == b["line"][0] for a, b in zip(parts, parts[1:], strict=False))
