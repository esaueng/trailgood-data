"""Hikes built from a few made-up trails."""

import json
import math
from itertools import pairwise, permutations, product

import pytest
import shapely
import shapely.affinity
from made_up import ORIGIN, dnr, line, way

from trailgood import build as module
from trailgood import parks as nps
from trailgood.build import Build, official_lines, shared_by, stands_for
from trailgood.geometry import to_metres
from trailgood.osm import FORMAT, walkable
from trailgood.output import report


@pytest.fixture
def hike(tmp_path, monkeypatch):
    class Flat:
        def __init__(self, _):
            pass

        def along(self, _):
            return [200.0, 200.0]

    monkeypatch.setattr(module, "Terrain", Flat)

    def make(definition, trails=(), osm=(), crossings=(), beside=(), streets=(), asked=(), motorized=(), closures=(), parks=(), partner=(), hunter=(), oakland=(), usfws=(), biking=(), equestrian=(), claims=(), belle=(), sheet=None, picture=(), reroutes=(), left_out=(), form=FORMAT, notch=(), text="Flat &amp; <b>sandy</b>.<br>", tags="Hiking", alerts=None, read="2025-12-30"):
        def write(name, body):
            (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
            (tmp_path / name).write_text(json.dumps(body))

        write("regions/r.json", {"id": "r", "counties": ["C"], "bbox": [-84, 44, -83, 46]})
        write("hikes/r.json", {"hikes": [{"id": "h", "name": "H", "place": "P", **definition}], "skipped": {}})
        write("claims/r.json", {"claims": list(claims), "left_out": list(left_out)})
        write("reviews/r.json", {"reviews": []})
        layers = {"dnr_hiking": trails, "dnr_rail": motorized, "dnr_closures": closures, "dnr_reroutes": reroutes, "usfs_trails": ()}
        layers |= {"dnr_biking": biking, "dnr_equestrian": equestrian}
        layers |= {"dnr_partner": partner, "dnr_hunter": hunter, "also_oakland": oakland, "also_ottawa": (), "also_usfws": usfws, "dnr_iron_belle": belle}
        for name, features in layers.items():
            if features is not None:
                write(f".cache/{name}.json", {"retrieved": "2026-01-01", "features": list(features)})
        (tmp_path / "maps").mkdir(exist_ok=True)
        for old in (tmp_path / "maps").iterdir():
            old.unlink()
        if sheet:
            features = [{"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": sheet}}]
            write("maps/p.geojson", {"owner": "Park Service", "scale": 100000, "features": features})
        drawn = [
            {"type": "Feature", "properties": {"name": name, **more}, "geometry": {"type": "LineString", "coordinates": points}}
            for name, points, *page in picture
            for more in (page or [{}])
        ]
        about = {"owner": "Michigan DNR", "title": "Park", "dated": "August 2002", "accuracy": 30, "source": "https://example.org/map"}
        write("pictures/p.geojson", about | {"features": drawn})
        area = shapely.Polygon(line((-9000, -9000), (9000, -9000), *notch, (9000, 9000), (-9000, 9000)))
        parking = [{"id": "node/1", "lon": -83.43, "lat": 45.06, "name": None}]
        body = {"format": form, "trails": list(osm), "crossings": list(crossings), "beside": list(beside), "streets": list(streets), "asked": list(asked), "routes": [], "parking": parking}
        write(".cache/r/osm.json", body | {"counties": {"C": area.wkt}, "parks": list(parks)})
        places = [{"properties": {"ID": "d", "Title": "P - H", "Description2": text, "ActivitiesTags": tags}}]
        write(".cache/dnr_places.json", {"retrieved": "2025-12-31", "features": places})
        (tmp_path / ".cache/nps_alerts.json").unlink(missing_ok=True)
        if alerts is not None:
            write(".cache/nps_alerts.json", {"parks": {"slbe": {"retrieved": read, "alerts": alerts}} if alerts else {}})
        build = Build(tmp_path, "r")
        hikes = build.run()
        assert build.faults(hikes) == []
        return hikes[0]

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
    assert alone["shape"] == "disconnected" and not alone["links"]
    assert alone["remarks"] == ["The trail is in 2 separate parts. Between them: 40 m without a known open way"]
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


def ridden(*points, **more):
    """A line in the layer for bikes or the one for horses, which have no field for walkers."""
    found = dnr(None, *points, **more)
    del found["properties"]["Hiking"], found["properties"]["HikingName"]
    return found


@pytest.mark.parametrize("kind", ["biking", "equestrian"])
def test_a_part_for_riders_only_is_left_out_and_said(hike, kind):
    trails, definition = [dnr("A", (0, 0), (3000, 0))], {"dnr": ["A"], "osm": ["A"]}
    name = {"biking": "BikingName", "equestrian": "EquestrianName"}[kind]
    said = ["The DNR lists 1.2 mi more of this trail for bikes or horses only. It is left out"]
    # By the name it has there, or by the name that OpenStreetMap gives it.
    named = hike(definition, trails, [way(1, (0, 0), (3000, 0))], **{kind: [ridden((3000, 0), (5000, 0), **{name: "A"})]})
    assert named["remarks"] == said and named["confidence"] == "sources_agree"
    mapped = hike(definition, trails, [way(1, (0, 0), (5000, 0), name="A")], **{kind: [ridden((3000, 0), (5000, 0))]})
    assert mapped["remarks"] == said and not mapped["issues"]
    # The layer also has what is for walkers too, under the same number.
    both = hike(definition, trails, [way(1, (0, 0), (3000, 0))], **{kind: [ridden((0, 0), (3000, 0), GlobalID=trails[0]["properties"]["GlobalID"], **{name: "A"})]})
    assert not both["remarks"] and both["trail_miles"] == pytest.approx(3000 / 1609.344, abs=0.01)


SHARED = {"RecreationSearchTrailID": "d", "SpecialRestrictionType": "-1"}  # on the DNR's page that lists hiking


@pytest.mark.parametrize("layers", ["biking", "equestrian", "both"])
def test_a_line_for_riders_counts_where_its_page_lists_hiking(hike, tmp_path, layers):
    names = {"biking": "BikingName", "equestrian": "EquestrianName"}
    lines = {k: [ridden((1000, 0), (3000, 0), **SHARED, **{n: "A"})] for k, n in names.items() if layers in (k, "both")}
    said = {"biking": "bikes", "equestrian": "horses", "both": "bikes or horses"}[layers]
    for trails, length in (([dnr("A", (0, 0), (1000, 0))], 3000), ([], 2000)):  # the rest of a trail, or all of it
        found = hike({"dnr": ["A"]}, trails, [way(1, (0, 0), (3000, 0))], **lines, tags="Equestrian, Hiking")
        assert found["trail_miles"] == pytest.approx(length / 1609.344, abs=0.01) and found["confidence"] == "sources_agree"
        assert found["remarks"] == [f"The DNR's map has 1.2 mi of this trail for {said} only. Its page about the trail lists hiking too"]
        assert found["access"]["status"] == "no_closure_listed"
    assert len(official_lines(tmp_path / ".cache")) == len(lines)  # the paths around them are kept too
    # The layers for riders have most lines for walkers too, under the same number.
    walked = dnr("A", (1000, 0), (3000, 0), **SHARED)
    same = {k: [ridden((1000, 0), (3000, 0), **{names[k]: "A"}, **SHARED, GlobalID=walked["properties"]["GlobalID"])] for k in lines}
    assert not hike({"dnr": ["A"]}, [walked], **same)["remarks"]


@pytest.mark.parametrize(
    ("page", "line"),
    [
        ({"tags": "Equestrian, Snowshoeing"}, {}),
        ({"tags": None}, {}),
        ({"text": "A trail for all.<br>Hiking is not allowed here in May."}, {}),
        ({"text": "It is closed to hikers."}, {}),
        ({"text": "A loop. This trail is open to mountain bikes only."}, {}),
        ({}, {"RecreationSearchTrailID": "Unspecified"}),
        ({}, {"TrailUseCategory": "Multi Use Motorized Nonmotorized"}),
        ({}, {"SpecialRestrictionType": "Single track mountain bike in summer. No winter biking."}),
    ],
)
def test_a_line_for_riders_stays_out_without_a_word_about_hiking(hike, tmp_path, page, line):
    more = [ridden((1000, 0), (3000, 0), **SHARED | {"EquestrianName": "A"} | line)]
    found = hike({"dnr": ["A"]}, [dnr("A", (0, 0), (1000, 0))], equestrian=more, **page)
    assert found["trail_miles"] == pytest.approx(1000 / 1609.344, abs=0.01)
    assert found["remarks"] == ["The DNR lists 1.2 mi more of this trail for bikes or horses only. It is left out"]
    assert len(official_lines(tmp_path / ".cache")) == 1


@pytest.mark.parametrize(
    ("sentence", "out"),
    [
        ("No hikers, please.", True),
        ("Foot traffic is prohibited.", True),
        ("For equestrian use only.", True),
        ("This bike-only loop is steep, so take care.", True),
        ("Bikes only!", True),
        ("The loop is only open to horseback riders.", True),
        ("Only mountain bikes are allowed here.", True),
        ("The trail is reserved for equestrians.", True),
        ("It is used exclusively for biking.", True),
        ("This loop is restricted to experienced mountain bikers.", True),
        ("The hilly loop is reserved for the use of advanced and expert mountain bike riders", True),
        ("This loop is reserved for equestrians as posted at the trailhead.", True),
        ("The loop is reserved for equestrian trail use.", True),
        ("Bikers only ride clockwise.", False),
        ("Horses are only permitted on designated equestrian trails.", False),  # the DNR's page about Ionia
        ("Horses are restricted to designated equestrian trails.", False),
        ("Horseback riding is limited to the equestrian trails.", False),
        ("This trail is open to mountain bikes only; hikers should use the adjacent trail.", True),
        ("Mountain bikes only, so hikers beware.", True),
        ("Hikers are asked to use another trail.", True),
        ("Hiking on the loop is discouraged.", True),
        ("Hikers should go against the bikes and use caution.", False),
        ("Mountain biking is open on the first loop only.", False),
        ("The trail is open to hikers and bikers only.", False),
        ("Foot traffic travels the opposite direction.", False),
    ],
)
def test_which_sentences_keep_walkers_out(sentence, out):
    assert module.keeps_walkers_out(sentence) is out


def test_no_word_against_hiking_is_found_where_there_is_none(hike):
    text = "Hiking is also permitted, so hikers should go against the bikes. No fee. Not flat. Closed at night! Foot traffic goes left."
    found = hike({"dnr": ["A"]}, equestrian=[ridden((0, 0), (2000, 0), EquestrianName="A", **SHARED)], text=text)
    assert found["trail_miles"] == pytest.approx(2000 / 1609.344, abs=0.01)


@pytest.mark.parametrize(("tags", "counts"), [("Hiking", True), ("Equestrian", False)])
@pytest.mark.parametrize("line", [True, False])
@pytest.mark.parametrize("layer", ["closures", "equestrian"])
def test_a_closure_of_a_line_for_riders_counts_where_its_page_lists_hiking(hike, tags, counts, layer, line):
    """The DNR lists it with neither hiking nor a name for walkers."""
    names, osm = SHARED | {"EquestrianName": "A"}, [way(1, (0, 0), (3000, 0), name="A")]
    closed = dnr("A", (1000, 0), (3000, 0), number=2, **CLOSED | names | {"Hiking": "No", "HikingName": "-1"})
    if layer == "equestrian":
        closed = ridden((1000, 0), (3000, 0), **names | CLOSED)
    if not line:
        closed["geometry"] = None
    found = hike({"osm": ["A"], "dnr": ["A"], "draw": "OpenStreetMap"}, [dnr("A", (0, 0), (1000, 0))], osm, tags=tags, **{layer: [closed]})
    assert found["access"]["status"] == ("partly_closed" if counts else "no_closure_listed")
    if counts and line:
        assert found["access"]["closed_miles"] == pytest.approx(2000 / 1609.344, abs=0.05)


def test_a_closure_that_one_of_two_layers_for_riders_has(hike):
    """Both have the line, and one says that it is closed. It counts, and counts once, whatever number the DNR gives it where."""
    names, osm = SHARED | {"GlobalID": "{x}", "BikingName": "A", "EquestrianName": "A"}, [way(1, (0, 0), (3000, 0), name="A")]
    points, trails = [(1000, 0), (3000, 0)], [dnr("A", (0, 0), (1000, 0))]
    is_open, shut = ridden(*points, **names, number=2), ridden(*points, **names | CLOSED, number=3)
    listed = dnr("A", *points, number=4, **CLOSED | names | {"Hiking": "No", "HikingName": "-1"})
    both = [{"biking": [is_open], "equestrian": [shut]}, {"biking": [shut], "equestrian": [is_open]}]
    for layers in (*both, {"equestrian": [shut], "closures": [listed]}, both[0] | {"closures": [listed]}):
        for definition in ({"dnr": ["A"]}, {"osm": ["A"]}):
            found = hike(definition, trails, osm, **layers)
            assert found["access"]["status"] == "partly_closed" and len(found["_sections"]) == 1
            assert found["access"]["closed_miles"] == pytest.approx(2000 / 1609.344, abs=0.05)


@pytest.mark.parametrize("differs", ["GlobalID", "OBJECTID", "both", "line"])
def test_one_closure_in_two_layers(hike, differs):
    """The same line with either number alike is one. Otherwise there are two."""
    p, points = {"GlobalID": "{x}", "OBJECTID": 2} | CLOSED, [(1000, 0), (3000, 0)]
    other = p | {k: v for k, v in {"GlobalID": "{y}", "OBJECTID": 3}.items() if differs in (k, "both")}
    moved = [(1000, 0), (2900, 0)] if differs == "line" else points
    found = hike({"dnr": ["A"]}, [dnr("A", (0, 0), (1000, 0)), dnr("A", *points, **p)], closures=[dnr("A", *moved, **other)])
    assert len(found["_sections"]) == (2 if differs in ("both", "line") else 1)


def test_a_line_that_people_and_riders_share_is_still_no_part_of_another_trail(hike):
    """OpenStreetMap's name goes on along it. The DNR knows the line, under another name."""
    osm, trails = [way(1, (0, 0), (5000, 0), name="Oak")], [dnr("A", (0, 0), (3000, 0))]
    shared = [ridden((3000, 0), (5000, 0), EquestrianName="B", **SHARED)]
    found = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm, equestrian=shared)
    assert not found["issues"] and "1.2 mi more" in found["remarks"][0]
    # Where both maps draw the trail, it goes along that line, as it is open to walkers.
    assert hike(BOTH, trails, osm, equestrian=shared)["trail_miles"] == pytest.approx(5000 / 1609.344, abs=0.03)


def test_a_partner_trail_keeps_its_own_name(hike):
    line = dnr(None, (0, 0), (2000, 0), Hiking="Hiking Permissible", TrailNamePrimary="A", BikingName="A Bike Route")
    assert hike({"dnr": ["A"]}, partner=[line])["trail_miles"] == pytest.approx(2000 / 1609.344, abs=0.01)


def test_a_published_length_can_count_what_only_riders_may_use(hike):
    about = {"RecreationSearchTrailID": "d"}
    trails, claim = [dnr("A", (0, 0), (3000, 0), **about)], {"hikes": ["h"], "miles": 5, "measures": "total", "record": "d", "quote": "5 miles"}
    rest = [(3000, 0), (8000, 0)]
    found = hike({"dnr": ["A"]}, trails, equestrian=[ridden(*rest, EquestrianName="A", **about)], claims=[claim], tags="Equestrian")
    assert found["published"][0]["agrees"] and not found["issues"] and "3.1 mi more" in found["remarks"][0]
    # Not when the DNR describes them elsewhere, and not when they are another trail.
    elsewhere = {"EquestrianName": "A", "RecreationSearchTrailID": "e"}, {"EquestrianName": "B", **about}
    for more in (*({"equestrian": [ridden(*rest, **x)]} for x in elsewhere), {"trails": [*trails, dnr("B", *rest, **about)]}):
        found = hike({"dnr": ["A"]}, **({"trails": trails, "claims": [claim], "tags": "Equestrian"} | more))
        assert found["issues"] == ["Published length is 5 mi but we measure 1.9 mi (the DNR's own description)"]


def test_two_maps_outvote_the_length_in_a_description(hike):
    trails, osm = [dnr("A", (0, 0), (3000, 0))], [way(1, (0, 0), (3000, 0))]
    claim = {"hikes": ["h"], "miles": 3, "measures": "total", "record": "d", "quote": "3 miles"}
    found = hike({"dnr": ["A"]}, trails, osm, claims=[claim])
    assert found["confidence"] == "sources_agree" and not found["issues"] and not found["published"][0]["agrees"]
    assert found["remarks"] == ["The DNR's description says 3 mi. Two maps agree on 1.9 mi"]
    issue = "Published length is 3 mi but we measure 1.9 mi (the DNR's own description)"
    # Not when the second map shows too little of it, or when the maps differ about the rest.
    assert hike({"dnr": ["A"]}, trails, [way(1, (0, 0), (2500, 0))], claims=[claim])["issues"] == [issue]
    longer = hike({"dnr": ["A"], "osm": ["A"]}, trails, [way(1, (0, 0), (4500, 0), name="A")], claims=[claim])
    assert issue in longer["issues"] and len(longer["issues"]) == 2 and not longer["remarks"]
    # Not for a length that someone else publishes, or for a loop that we do not find.
    page = {k: v for k, v in claim.items() if k != "record"} | {"url": "https://example.org"}
    for other in (page, claim | {"measures": "longest_loop"}):
        found = hike({"dnr": ["A"]}, trails, osm, claims=[other])
        assert found["confidence"] == "needs_review" and not found["remarks"]


@pytest.mark.parametrize(("miles", "label"), [(4.3, "sources_agree"), (4.5, "needs_review"), (13, "needs_review")])
def test_two_maps_of_a_scrap_do_not_outvote_a_description(hike, miles, label):
    claim = {"hikes": ["h"], "miles": miles, "measures": "total", "record": "d", "quote": ""}
    # 1.86 mi, or 3.73 mi there and back
    assert hike({"dnr": ["A"]}, [dnr("A", (0, 0), (3000, 0))], [way(1, (0, 0), (3000, 0))], claims=[claim])["confidence"] == label


def belle(state, kind, *points):
    return dnr(None, *points, IBTStatus=state, IBTType=f"{state} {kind}")


def test_the_map_of_an_unfinished_trail_tells_what_is_between_its_parts(hike):
    trails = [dnr("A", (0, 0), (2000, 0)), dnr("A", (7000, 0), (8000, 0))]
    route = [
        belle("Existing", "Biking", (0, 8), (3000, 8)),
        belle("Proposed", "Biking", (3000, 8), (8000, 8)),
        belle("Existing", "Hiking", (2000, 8), (2000, 5000)),
        belle("Existing", "Hiking And Biking", (2000, 5000), (2000, 12000)),  # leaves the region at 9000
    ]
    definition = {"dnr": ["A"], "whole_route": "dnr_iron_belle"}
    assert hike(definition, trails, belle=None)["confidence"] == "needs_review"  # it could not be downloaded
    found = hike(definition, trails, belle=route)
    assert found["shape"] == "disconnected" and found["confidence"] == "unverified" and not found["issues"]
    assert found["remarks"] == [
        "The trail is in 2 separate parts here, up to 5.0 km apart. The DNR's map of the whole route joins them. It also has "
        + "6 mi of hiking route, 1 mi of bike route and 2 mi that are only proposed here"
    ]
    assert found["trail_miles"] == pytest.approx(3000 / 1609.344, abs=0.01)
    # Only for a trail that says so, and only when the map does join all of its parts.
    issue = ["The lines form 2 separate pieces, up to 5000 m apart"]
    assert hike({"dnr": ["A"]}, trails, belle=route)["issues"] == issue
    assert hike(definition, trails, belle=route[:1])["issues"] == issue
    close = [trails[0], dnr("A", (2020, 0), (3000, 0))]
    same = [belle("Existing", "Hiking", (0, 0), (2000, 0)), belle("Existing", "Hiking", (2020, 0), (3000, 0))]
    for shown in ([], same):  # nothing, or the same gap
        assert hike(definition, close, belle=shown)["remarks"] == ["The trail is in 2 separate parts. Between them: 20 m without a known open way"]
    away = belle("Proposed", "Biking", (3000, 30), (8000, 30))
    assert hike(definition, trails, belle=[route[0], away])["issues"] == issue


def test_a_finished_map_of_a_whole_route_has_nothing_to_add(hike):
    trails = [dnr("A", (0, 0), (2000, 0)), dnr("A", (7000, 0), (8000, 0))]
    ferry = belle("Connector", "Hiking", (2000, 0), (7000, 0))
    unsaid = [dnr(None, (2000, 0), (7000, 0), **x) for x in ({"IBTStatus": None}, {"IBTStatus": "Existing", "IBTType": None})]
    for route in ([ferry], *([x] for x in unsaid)):
        found = hike({"dnr": ["A"], "whole_route": "dnr_iron_belle"}, trails, belle=route)
        assert found["remarks"] == ["The trail is in 2 separate parts here, up to 5.0 km apart. The DNR's map of the whole route joins them"]


BOTH = {"dnr": ["A"], "osm": ["Oak"], "draw": "both"}


def test_the_rest_of_a_trail_comes_from_openstreetmap(hike):
    # The agency lacks 2 km in the east, and OpenStreetMap 1 km in the west.
    trails, osm = [dnr("A", (0, 0), (4000, 0))], [way(1, (1000, 5), (6000, 5), name="Oak")]
    assert hike(BOTH | {"draw": None}, trails, osm)["issues"]
    found = hike(BOTH, trails, osm)
    assert found["shape"] == "one_way" and found["trail_miles"] == pytest.approx(6000 / 1609.344, abs=0.03)
    assert found["sources"] == ["Michigan DNR", "OpenStreetMap"] and not found["issues"]
    assert found["remarks"] == ["Only OpenStreetMap shows 1.2 mi of this trail. The agency leaves that part out"]
    # Both show half of it.
    assert found["other_source_shows"] == pytest.approx(3000 / 6000, abs=0.01) and found["confidence"] == "unverified"


def test_a_filled_hole_is_part_of_the_rest_too(hike):
    # Two holes of 450 m in the agency's line, and 1 km beyond its end.
    trails = [dnr("A", (1000 * n, 0), (1000 * n + 550, 0), number=n + 1) for n in range(3)]
    osm = [way(1, (0, 0), (3550, 0), name="Oak")]
    found = hike(BOTH, trails, osm)
    assert found["shape"] == "one_way" and found["trail_miles"] == pytest.approx(3550 / 1609.344, abs=0.03)
    assert found["remarks"] == ["Only OpenStreetMap shows 1.2 mi of this trail. The agency leaves that part out"] and not found["issues"]
    # Without the rest, or unless a person says that each has a part of the trail, the holes are a difference.
    assert "OpenStreetMap shows 0.6 mi" in hike(BOTH, trails, [way(1, (0, 0), (2550, 0), name="Oak")])["issues"][0]
    assert hike(BOTH | {"draw": None}, trails, osm)["issues"]


def test_only_what_joins_the_trail_is_added(hike):
    trails = [dnr("A", (0, 0), (4000, 0))]
    apart = hike(BOTH, trails, [way(1, (0, 0), (4000, 0)), way(2, (4500, 0), (5500, 0), name="Oak")])
    assert apart["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01) and "OpenStreetMap shows 0.6 mi" in apart["issues"][0]
    # It may do so by way of another stretch, or across a small gap along another path.
    osm = [way(1, (0, 0), (4500, 0), name="Oak"), way(2, (4500, 0), (4560, 0)), way(3, (4560, 0), (5500, 0), name="Oak")]
    joined = hike(BOTH, trails, osm)
    assert joined["trail_miles"] == pytest.approx(5500 / 1609.344, abs=0.03) and not joined["issues"] and joined["shape"] == "one_way"


def test_a_stretch_that_both_draw_is_not_added_twice(hike):
    # Halfway, OpenStreetMap has the trail 80 m further north, and only there.
    osm = [way(1, (0, 0), (1500, 0), (1500, 80), (2500, 80), (2500, 0), (4000, 0), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], osm)
    assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01) and found["shape"] == "one_way"
    assert "OpenStreetMap shows 0.7 mi" in found["issues"][0] and not found["remarks"]
    # With the agency's stretch on OpenStreetMap too, under any name, there are two paths.
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], [*osm, way(2, (1500, 0), (2500, 0))])
    assert found["shape"] == "network" and not found["issues"] and "0.7 mi" in found["remarks"][0]


def test_what_the_agency_lists_for_others_is_not_added(hike):
    trails, osm = [dnr("A", (0, 0), (4000, 0))], [way(1, (0, 0), (6000, 0), name="Oak")]
    rest = [(4000, 0), (6000, 0)]
    for layer in ({"biking": [ridden(*rest)]}, {"motorized": [dnr(None, *rest, Hiking=None, Snowmobile="Snowmobile")]}):
        found = hike(BOTH, trails, osm, **layer)
        assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01) and not found["issues"]
        assert len(found["remarks"]) == 1 and found["remarks"][0].endswith("only. It is left out")


def test_nothing_is_added_beyond_a_stretch_for_riders(hike):
    # The way itself goes on through that stretch, and 1 km further.
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], [way(1, (0, 0), (5500, 0), name="Oak")], biking=[ridden((4000, 0), (4500, 0))])
    assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01) and not found["links"]
    assert "OpenStreetMap shows 0.6 mi" in found["issues"][0] and "0.3 mi more" in found["remarks"][0]
    # However far it is.
    osm = [way(1, (0, 0), (4000, 0), name="Oak"), way(2, (4000, 0), (7000, 0), name="Oak"), way(3, (7000, 0), (8500, 0), name="Oak")]
    assert "OpenStreetMap shows 0.9 mi" in hike(BOTH, [dnr("A", (0, 0), (4000, 0))], osm, biking=[ridden((4000, 0), (7000, 0))])["issues"][0]


def test_a_trail_may_cross_one_for_riders(hike):
    osm, across = [way(1, (0, 0), (6000, 0), name="Oak")], ridden((5000, -900), (5000, 900))
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], osm, equestrian=[across])
    assert found["trail_miles"] == pytest.approx(6000 / 1609.344, abs=0.03) and found["shape"] == "one_way" and not found["issues"]


def test_a_bridge_partly_for_riders_ends_the_trail(hike):
    osm = [way(1, (0, 0), (4300, 0), name="Oak"), way(2, (4300, 0), (4700, 0), name="Oak", bridge="yes"), way(3, (4700, 0), (5200, 0), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], osm, biking=[ridden((4430, 0), (4570, 0))])
    assert found["trail_miles"] == pytest.approx(4300 / 1609.344, abs=0.01) and "OpenStreetMap shows" in found["issues"][0]


@pytest.mark.parametrize("end", [4340, 4700])
def test_a_bridge_to_a_stretch_for_riders_stays(hike, end):
    osm = [way(1, (0, 0), (4300, 0), name="Oak"), way(2, (4300, 0), (end, 0), name="Oak", bridge="yes"), way(3, (end, 0), (5200, 0), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], osm, biking=[ridden((end, 0), (5200, 0))])
    assert found["trail_miles"] == pytest.approx(end / 1609.344, abs=0.01) and not found["issues"]


def test_a_bridge_where_the_agency_ends_is_added_whole(hike):
    osm = [way(1, (0, 0), (4300, 0), name="Oak"), way(2, (4300, 0), (4340, 0), name="Oak", bridge="yes"), way(3, (4340, 0), (5200, 0), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (4300, 0))], osm, biking=[ridden((4340, 0), (5200, 0))])
    assert found["trail_miles"] == pytest.approx(4340 / 1609.344, abs=0.01) and found["shape"] == "one_way"
    assert not any("0.0 mi" in x for x in found["remarks"])


@pytest.mark.parametrize("east", [4340, 4360])
def test_a_link_enters_an_added_bridge_at_its_end(hike, east):
    # Another agency trail goes on below the deck.
    trails = [dnr("A", (0, 0), (4280, 0)), dnr("B", (4280, 0), (4309, 0), number=2)]
    osm = [way(1, (0, 0), (4300, 0), name="Oak"), way(2, (4300, 0), (4300, 4), (east, 4), name="Oak", bridge="yes"), way(3, (east, 4), (5200, 4), name="Oak")]
    found = hike(BOTH, trails, osm)
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [20]


@pytest.mark.parametrize("tags", [{}, {"bridge": "yes"}])
@pytest.mark.parametrize("drawn", ["both", "OpenStreetMap"])
def test_no_link_steps_onto_a_bridge_from_below(hike, drawn, tags):
    trails = [dnr("A", (0, 0), (4240, 0)), dnr("B", (4240, 0), (4400, 0), number=2)]
    osm = [way(1, (4300, 60), (4300, -300), name="Oak", **tags), way(2, (4300, -300), (4300, -900), name="Oak")]
    osm += [way(3, (0, 0), (4240, 0), name="Oak")] if drawn == "OpenStreetMap" else []
    found = hike(BOTH | {"draw": drawn}, trails, osm)
    assert len(found["links"]) == (0 if tags else 1)


@pytest.mark.parametrize(("south", "north"), [(-80, 80), (-0.6, 25.9), (-10, 200)])
def test_a_bridge_over_the_agency_trail_is_no_junction(hike, south, north):
    osm = [way(1, (1000, -800), (1000, south), name="Oak"), way(2, (1000, south), (1000, north), name="Oak", bridge="yes"), way(3, (1000, north), (1000, 800), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (2000, 0))], osm)
    assert found["shape"] == "one_way" and "OpenStreetMap shows 1.0 mi" in found["issues"][0]


def test_a_trail_beside_the_line_of_its_bridge_is_on_it(hike):
    # The agency's line is up to 0.8 m off, and exact only at the end of the bridge and in the middle, where it ends.
    trails = [dnr("A", (0, 0.8), (949, 0.8), (950, 0), (951, 0.8), (996, 0.8), (997, 0), (1000, 0)), dnr("A", (1000, 60), (1000, 1000), number=2)]
    osm, below = [way(1, (950, 0), (1050, 0), highway="residential", bridge="yes")], [way(2, (1000, -60), (1000, 60))]
    assert not hike({"dnr": ["A"]}, trails, below, beside=osm)["links"]


def test_a_trail_that_is_drawn_only_at_the_ends_of_its_bridge_is_on_it(hike):
    trails = [dnr("A", (0, 0), (954, 0)), dnr("A", (976, 0), (980, 0), (1000, 30), (1000, 1000), number=2)]
    below = [way(2, (954, -30), (954, 30), (1000, 30))]
    links = [hike({"dnr": ["A"]}, trails, below, beside=[way(1, (950, 0), (980, 0), highway="residential", **tags)])["links"] for tags in ({}, {"bridge": "yes"})]
    assert [len(x) for x in links] == [1, 0]


@pytest.mark.parametrize("off", [0, 3, 8])
@pytest.mark.parametrize("tags", [{}, {"bridge": "yes"}])
def test_a_trail_drawn_beside_its_bridge_is_on_it(hike, tags, off):
    # A path crosses below the middle, and leads to the other part.
    trails = [dnr("A", (0, off), (2000, off)), dnr("A", (1000, 60), (1000, 1000), number=2)]
    osm = [way(1, (0, 0), (950, 0)), way(2, (950, 0), (1050, 0), **tags), way(3, (1050, 0), (2000, 0)), way(4, (1000, -60), (1000, 60))]
    assert len(hike({"dnr": ["A"]}, trails, osm)["links"]) == (0 if tags else 1)


def test_a_trail_drawn_beside_its_bridge_is_left_at_the_end(hike):
    trails = [dnr("A", (0, 8), (2000, 8)), dnr("A", (950, 60), (950, 1000), number=2)]
    osm = [way(1, (0, 0), (950, 0)), way(2, (950, 0), (1050, 0), bridge="yes"), way(3, (1050, 0), (2000, 0)), way(4, (950, 0), (950, 60))]
    assert [x["metres"] for x in hike({"dnr": ["A"]}, trails, osm)["links"]] == [52]


@pytest.mark.parametrize(("path", "metres"), [([(957, -60), (957, 60)], []), ([(950, 0), (957, 8), (957, 60)], [52])])
def test_a_trail_drawn_beside_its_bridge_is_left_only_by_a_path_that_meets_the_bridge(hike, path, metres):
    # Both cross the agency's line 7 m from the end of the bridge. The first one is below it.
    trails = [dnr("A", (0, 8), (2000, 8)), dnr("A", (957, 60), (957, 1000), number=2)]
    osm = [way(1, (0, 0), (950, 0)), way(2, (950, 0), (1050, 0), bridge="yes"), way(3, (1050, 0), (2000, 0)), way(4, *path)]
    assert [x["metres"] for x in hike({"dnr": ["A"]}, trails, osm)["links"]] == metres


@pytest.mark.parametrize(("back", "links"), [(-4, 0), (None, 1)])
def test_a_path_that_meets_another_leg_of_a_bridge_is_no_way_off_it(hike, back, links):
    # The path meets the first leg, and passes below the way back, which is closer to the trail.
    trails = [dnr("A", (950, -9), (1050, -9)), dnr("A", (1000, -60), (1000, -1000), number=2)]
    legs = [(950, 0), (1000, 0), (1050, 0), *([(1050, back), (950, back)] if back else [])]
    osm = [way(1, *legs, bridge="yes"), way(2, (1000, 0), (1000, -60))]
    assert len(hike({"dnr": ["A"]}, trails, osm)["links"]) == links


@pytest.mark.parametrize("east", [940, 965, 975])
def test_a_path_beside_one_end_of_a_bridge_does_not_matter(hike, east):
    # The agency's line begins beside the bridge, where the path is, and goes on along the bridge.
    trails = [dnr("A", (930, 5), (960, 5), (963, 0), (990, 0)), dnr("A", (980, 60), (980, 1000), number=2)]
    osm, road = [way(1, (930, 5), (east, 5)), way(2, (980, -60), (980, 60))], way(3, (930, 0), (1050, 0), highway="residential", bridge="yes")
    assert not hike({"dnr": ["A"]}, trails, osm, beside=[road])["links"]


def test_a_bridge_beside_the_bridge_of_a_trail_does_not_matter(hike):
    # Its middle is beside the end of the other one.
    osm = [way(1, (800, 0), (1000, 0), name="Oak", bridge="yes"), way(2, (1000, 60), (1000, 1000), name="Oak"), way(3, (1000, 0), (1000, 60))]
    assert [x["metres"] for x in hike({"osm": ["Oak"]}, osm=[*osm, way(4, (800, 8), (1050, 8), bridge="yes")])["links"]] == [60]


@pytest.mark.parametrize(("middle", "tags", "links"), [([], {"tunnel": "yes"}, 0), ([], {"bridge": "yes"}, 0), ([(1000, 0)], {"bridge": "yes"}, 1)])
def test_a_trail_that_ends_on_a_bridge_goes_on_only_along_what_meets_the_bridge(hike, middle, tags, links):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1000, 60), (1000, 1000), number=2)]
    osm = [way(1, (0, 0), (950, 0)), way(2, (950, 0), *middle, (1050, 0), bridge="yes"), way(3, (1000, 0), (1000, 60), **tags)]
    assert len(hike({"dnr": ["A"]}, trails, osm)["links"]) == links


def test_a_trail_on_a_path_beside_a_bridge_is_on_the_ground(hike):
    trails = [dnr("A", (0, 2), (2000, 2)), dnr("A", (1000, 60), (1000, 1000), number=2)]
    osm, road = [way(1, (0, 0), (2000, 0)), way(2, (1000, 0), (1000, 60))], way(3, (950, 8), (1050, 8), highway="residential", bridge="yes")
    assert [x["metres"] for x in hike({"dnr": ["A"]}, trails, osm, beside=[road])["links"]] == [58]


@pytest.mark.parametrize("tags", [{}, {"bridge": "yes"}])
@pytest.mark.parametrize("split", [False, True])
def test_a_bridge_is_not_left_where_another_begins(hike, tags, split):
    # A path passes just where a boardwalk forks, and shares no point with it. It is below, unless the fork is on the ground.
    deck = [[(950, 0), (1000, 0)], [(1000, 0), (1050, 0)]] if split else [[(950, 0), (1000, 0), (1050, 0)]]
    osm = [way(1, (0, 0), (950, 0), name="Oak"), way(2, (1050, 0), (2000, 0), name="Oak"), way(3, (1000, 60), (1000, 1000), name="Oak")]
    osm += [way(4 + n, *points, name="Oak", bridge="yes") for n, points in enumerate(deck)]
    osm += [way(6, (1000, 0), (1000, -40), **tags), way(7, (970, -40), (1030, 40), (1000, 60))]
    assert len(hike({"osm": ["Oak"]}, osm=osm)["links"]) == (0 if tags else 1)


def test_a_link_leaves_at_the_mouth_of_a_tunnel(hike):
    # A road passes over the mouth and begins at the other part, but the trail is not on it. It is on the bridge further west.
    trails = [dnr("A", (-500, 0), (500, 0)), dnr("A", (500, 76), (500, 80), (-500, 80), number=2)]
    tunnel = way(1, (496, 0), (500, 0), (500, 80), highway="residential", tunnel="yes")
    over = way(2, (448, 80), (520, -40), highway="residential", bridge="yes")
    west = way(3, (375, -2), (395, 0), (450, 0), (465, -2), highway="residential", bridge="yes")
    mouth, below = way(4, (496, 0), (475, 25), (475, 80)), way(5, (420, 5), (445, 40), (420, 80))
    links = [hike({"dnr": ["A"]}, trails, paths, beside=[over, tunnel, west])["links"] for paths in ([mouth, below], [below])]
    assert [[x["metres"] for x in found] for found in links] == [[88], []]


@pytest.mark.parametrize("tags", [{}, {"bridge": "yes"}])
def test_a_hole_is_not_filled_from_the_middle_of_a_bridge(hike, tags):
    # The agency's line ends on the deck, and the path of that name is below it.
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1200, 0), (2000, 0), number=2)]
    osm = [way(1, (900, 0), (1100, 0), **tags), way(2, (1000, 0), (1200, 0), name="Oak")]
    assert len(hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["links"]) == (0 if tags else 1)


@pytest.mark.parametrize("highway", ["path", "residential"])
def test_a_link_leaves_a_bridge_of_the_trail_at_its_end(hike, highway):
    # The trail is on another bridge further back.
    osm = [way(1, (0, 0), (950, 0), name="Oak"), way(2, (950, 0), (1000, 0), name="Oak", bridge="boardwalk"), way(3, (1060, 0), (2000, 0), name="Oak")]
    osm += [way(5, (-20, 0), (0, 0), name="Oak", bridge="yes")]
    found = hike({"osm": ["Oak"]}, osm=osm, beside=[way(4, (1003, 0), (1060, 0), highway=highway)])
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [60]


@pytest.mark.parametrize("above", [[(950, -1), (1050, 1)], [(998, -0.08), (1050, 2)]])
def test_a_road_over_the_end_of_a_trail_at_a_small_angle_does_not_matter(hike, above):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1160, 0), (4000, 0), number=2)]
    osm = [way(1, (0, 0), (1160, 0), name="Oak")]
    found = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm, beside=[way(2, *above, highway="residential", bridge="yes")])
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [160]


@pytest.mark.parametrize("approach", [{}, {"bridge": "yes"}])
def test_a_loop_of_boardwalk_is_not_entered_from_below(hike, approach):
    loop = [(0, 0), (100, 0), (100, 100), (0, 100), (0, 0)]
    osm = [way(1, (-200, 0), (-30, 0), name="Oak"), way(2, (-30, 0), (0, 0), name="Oak", **approach), way(3, *loop, name="Oak", bridge="boardwalk")]
    osm += [way(4, (160, 50), (600, 50), name="Oak")]
    assert not hike({"osm": ["Oak"]}, [dnr("B", (80, 50), (160, 50))], osm)["links"]


def test_a_bridge_over_a_filled_hole_is_no_junction(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1160, 0), (4000, 0), number=2)]
    osm = [way(1, (0, 0), (4000, 0), name="Oak"), way(2, (1080, -800), (1080, -10), name="Oak"), way(3, (1080, -10), (1080, 200), name="Oak", bridge="yes")]
    found = hike(BOTH, trails, osm)
    assert found["shape"] == "one_way" and "OpenStreetMap shows" in found["issues"][0]


@pytest.mark.parametrize("metres", [22, 30])
def test_a_short_bridge_is_not_entered_in_the_middle(hike, metres):
    # Below the middle of it another trail passes, more than SNAP from either end.
    osm = [way(1, (0, -40), (0, 0), name="Oak"), way(2, (0, 0), (0, metres), name="Oak", bridge="yes"), way(3, (60, metres / 2), (600, metres / 2), name="Oak")]
    assert not hike({"osm": ["Oak"]}, [dnr("B", (-20, metres / 2), (60, metres / 2))], osm)["links"]


@pytest.mark.parametrize("drawn", [None, "OpenStreetMap"])
def test_a_bridge_over_the_end_of_a_trail_does_not_matter(hike, drawn):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1095, 0), (2000, 0), number=2), dnr("B", (1000, 0), (1095, 0), number=3)]
    osm = [way(1, (1000, -50), (1000, 50), bridge="yes"), way(2, (0, 0), (1000, 0), name="Oak"), way(3, (1095, 0), (2000, 0), name="Oak")]
    found = hike({"dnr": ["A"], "osm": ["Oak"], "draw": drawn}, trails, osm)
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [95]


def test_a_short_rest_of_a_trail_is_added(hike):
    # Longer than STUB, from where it is NEAR the agency's end.
    found = hike(BOTH, [dnr("A", (0, 0), (1000, 0))], [way(1, (0, 0), (1055.3, 0), name="Oak")])
    assert found["trail_miles"] == pytest.approx(0.66)


def test_a_filled_hole_is_not_left_out(hike):
    # The DNR lists the hole for bikes, and OpenStreetMap has the trail there for everyone.
    trails = [dnr("A", (0, 0), (4000, 0)), dnr("A", (4500, 0), (9000, 0), number=2)]
    found = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, [way(1, (0, 0), (9000, 0), name="Oak")], biking=[ridden((4000, 0), (4500, 0), BikingName="A")])
    assert found["shape"] == "one_way" and not found["remarks"] and not found["issues"]


def test_a_fork_does_not_hide_that_both_draw_a_stretch(hike):
    # As above, with a path of the same name that leaves OpenStreetMap's version halfway.
    osm = [way(1, (0, 0), (1500, 0), (1500, 80), (2000, 80), (2500, 80), (2500, 0), (4000, 0), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (4000, 0))], [*osm, way(2, (2000, 80), (2000, 500), name="Oak")])
    assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01) and found["shape"] == "one_way" and found["issues"]


def test_only_what_both_show_counts_as_shown(hike):
    # Each lacks 900 m at another end. Neither lacks a tenth of the trail.
    found = hike(BOTH, [dnr("A", (0, 0), (8900, 0))], [way(1, (850, 0), (9800, 0), name="Oak")])
    assert found["other_source_shows"] == pytest.approx(8050 / 9800, abs=0.01) and found["confidence"] == "unverified"


def test_a_filled_hole_is_not_shown_by_both(hike):
    # 300 m of 1.5 km are too little for an issue.
    trails, osm = [dnr("A", (0, 0), (600, 0)), dnr("A", (900, 0), (1500, 0), number=2)], [way(1, (0, 0), (1500, 0), name="Oak")]
    found = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)
    assert not found["issues"] and found["other_source_shows"] == pytest.approx(0.8) and found["confidence"] == "unverified"


def test_a_link_is_not_shown_by_both(hike):
    osm = [way(1, (0, 0), (800, 0), name="Oak"), way(2, (800, 0), (880, 0)), way(3, (880, 0), (960, 0), name="Oak")]
    found = hike(BOTH, [dnr("A", (0, 0), (800, 0))], osm)
    assert [x["metres"] for x in found["links"]] == [80]
    assert found["other_source_shows"] == pytest.approx(800 / 960, abs=0.01) and found["confidence"] == "unverified"


@pytest.mark.parametrize("end", [380, 300])
def test_a_link_along_another_trail_can_be_shown_by_both(hike, end):
    trails = [dnr("A", (0, 0), (300, 0)), dnr("A", (380, 0), (680, 0), number=2), dnr("B", (300, 0), (380, 0), number=3)]
    osm, crossing = [way(1, (0, 0), (300, 0)), way(2, (380, 0), (680, 0))], [way(3, (300, 0), (380, 0), footway="crossing")]
    found = hike({"dnr": ["A"]}, trails, osm, crossing if end == 380 else [])
    assert [x["source"] for x in found["links"]] == ["agency"]
    # OpenStreetMap's paths reach NEAR beyond their ends.
    assert found["other_source_shows"] == pytest.approx(1 if end == 380 else 650 / 680, abs=0.01)


def test_a_source_that_shows_only_the_links_is_named(hike):
    trails = [dnr("A", (0, 0), (40, 0)), dnr("A", (138, 0), (178, 0), number=2), dnr("B", (40, 0), (138, 0), number=3)]
    found = hike({"dnr": ["A"]}, trails, [way(1, (66, 0), (112, 0))])
    assert found["other_source_shows"] > 0.5 and found["sources"] == ["Michigan DNR", "OpenStreetMap"]


def test_the_step_onto_a_path_may_cross_the_edge_of_the_region(hike):
    # The edge has a notch of 8 m between the end of the trail and the path that leads on.
    notch = [(9000, 1000.5), (8970, 1000.5), (8970, 1008.5), (9000, 1008.5)]
    osm = [way(1, (8980, 1009), (8980, 1030)), way(2, (8980, 1000), (8954, 1000), (8954, 1030), (8980, 1030))]
    trails = [dnr("A", (8980, 0), (8980, 1000)), dnr("A", (8980, 1030), (8980, 3000), number=2)]
    found = hike({"dnr": ["A"], "within_region": True}, trails, osm, notch=notch)
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [30]


def test_a_longer_link_inside_the_region_is_found(hike):
    osm = [way(1, (8980, 0), (8980, 1000)), way(2, (8980, 1030), (8980, 3000))]
    osm += [way(3, (8980, 1000), (9002, 1000), (9002, 1030), (8980, 1030)), way(4, (8980, 1000), (8954, 1000), (8954, 1030), (8980, 1030))]
    trails = [dnr("A", (8980, 0), (8980, 1000)), dnr("A", (8980, 1030), (8980, 3000), number=2)]
    links = [hike({"dnr": ["A"], **part}, trails, osm)["links"] for part in ({}, {"within_region": True})]
    assert [[x["metres"] for x in found] for found in links] == [[74], [82]]


@pytest.mark.parametrize("whole", [False, True])
def test_no_link_leaves_the_region(hike, whole):
    # The region ends at 9 km, and the path between the two parts goes 10 m beyond.
    osm = [way(1, (8980, 0), (8980, 1000), name="Oak"), way(2, (8980, 1040), (8980, 3000), name="Oak")]
    osm.append(way(3, (8980, 1000), (9010, 1000), (9010, 1040), (8980, 1040)))
    trails = [dnr("A", (8980, 0), (8980, 1000)), dnr("A", (8980, 1040), (8980, 3000), number=2)]
    found = hike(BOTH | {"within_region": True}, trails if whole else trails[:1], osm)
    assert not found["links"] and found["trail_miles"] == pytest.approx((2960 if whole else 1000) / 1609.344, abs=0.01)


@pytest.mark.parametrize("filled", [False, True])
def test_a_closure_on_an_added_stretch_counts_all_its_miles(hike, filled):
    # The DNR lists it for another trail, 10 m from where OpenStreetMap has the path.
    trails, osm = [dnr("A", (0, 0), (4000, 0))], [way(1, (0, 0), (9000, 0), name="Oak")]
    if filled:
        trails.append(dnr("A", (5000, 0), (9000, 0), number=2))
    for draw in ("both", None) if filled else ("both",):
        access = hike(BOTH | {"draw": draw}, trails, osm, closures=[dnr("B", (4300, 10), (4700, 10), number=3, **CLOSED)])["access"]
        assert access["status"] == "partly_closed" and access["closed_miles"] == pytest.approx(400 / 1609.344, abs=0.02)


@pytest.mark.parametrize("hole", [False, True])
def test_a_closure_shown_on_the_route_counts_its_miles(hike, hole):
    # It is drawn 20 m beside the trail, and all of it is placed there.
    trails = [dnr("A", (0, 0), (2000, 0)), dnr("A", (2300 if hole else 2000, 0), (3000, 0), number=2)]
    osm = [way(1, (0, 0), (3000, 0), name="Oak")]
    found = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm, closures=[dnr("A", (500, 20), (1500, 20), number=3, **CLOSED)])
    assert [s["on_route"] for s in found["_sections"]] == [True]
    assert found["access"]["closed_miles"] == pytest.approx(found["_sections"][0]["miles"]) == pytest.approx(0.62)


@pytest.mark.parametrize(("source", "miles"), [("agency", 0.0), ("OpenStreetMap", 0.05)])
def test_only_a_link_of_openstreetmap_is_matched_loosely_to_a_closure(hike, source, miles):
    # The closure runs 20 m beside the link and goes on elsewhere, so it is not placed.
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1080, 0), (2000, 0), number=2)]
    paths = {"agency": [dnr("B", (1000, 0), (1080, 0), number=3)], "OpenStreetMap": []}[source]
    closures = [dnr("A", (1000, 20), (1080, 20), (1080, 900), number=4, **CLOSED)]
    found = hike({"dnr": ["A"]}, trails + paths, [way(1, (1000, 0), (1080, 0))], closures=closures)
    assert [x["source"] for x in found["links"]] == [source] and found["access"]["sections_placed"] is False
    assert found["access"]["closed_miles"] == pytest.approx(miles, abs=0.011)


def test_a_filled_hole_does_not_close_the_path_beside_a_closure(hike):
    # Two legs of the trail are 20 m apart. A closure follows 1 km of one and goes on elsewhere. The hole is far away.
    legs = [dnr("A", (0, 0), (2000, 0), (2000, 20), (0, 20)), dnr("A", (2300, 0), (3000, 0), number=2)]
    osm = [way(1, (0, 0), (3000, 0), name="Oak"), way(2, (2000, 0), (2000, 20), (0, 20))]
    closures = [dnr("A", (1000, 0), (0, 0), (0, -500), number=3, **CLOSED)]
    access = hike({"dnr": ["A"], "osm": ["Oak"]}, legs, osm, closures=closures)["access"]
    assert access["sections_placed"] is False and access["closed_miles"] == pytest.approx(1000 / 1609.344, abs=0.02)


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


def test_a_link_is_found_wherever_two_pieces_are_close(hike):
    # They are closest at the left, and the only path between them is at the right.
    osm = [way(1, (0, 0), (1000, 0), name="A"), way(2, (0, 30), (1000, 60), name="A"), way(3, (1000, 0), (1000, 60))]
    assert hike({"osm": ["A"]}, osm=osm)["links"] == [{"source": "OpenStreetMap", "metres": 60}]


def test_a_trail_goes_on_down_the_road(hike):
    osm = [way(1, (0, 0), (1000, 0), name="A"), way(2, (1060, 0), (2000, 0), name="A")]

    def found(*lines, **tags):
        return hike({"osm": ["A"]}, osm=osm, beside=[way(9 + n, *points, **{"highway": "residential", **tags}) for n, points in enumerate(lines)])

    straight = [(1000, -300), (1000, 0), (1060, 0), (1060, 300)]
    down = found(straight)
    assert down["shape"] == "one_way" and down["links"] == [{"source": "OpenStreetMap", "metres": 60, "road": True}]
    assert 0 < down["road_miles"] <= 0.06
    walk = found(straight, highway="footway")  # the sidewalk
    assert walk["links"] and walk["road_miles"] == 0
    assert found(straight, access="private")["shape"] == "disconnected"
    assert found([(1000, 0), (1000, 30), (1060, 30), (1060, 0)])["shape"] == "disconnected"  # 120 m


@pytest.mark.parametrize("part", [{}, {"within_region": True}])
def test_a_hole_in_an_agency_line_is_filled_with_the_trail_itself(hike, part):
    def built(end, *top, **tags):
        trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (end, 0), (5000, 0))]
        whole = way(1, (0, 4), (1000, 4), *top, (end, 4), (5000, 4), name="Oak", **tags)
        return hike({"dnr": ["A"], "osm": names, **part}, trails, [whole])

    names = ["Oak"]
    filled = built(1200, (1100, 60))
    assert filled["shape"] == "one_way" and not filled["issues"] and filled["confidence"] == "sources_agree"
    (link,) = filled["links"]
    assert link["own"] and link["source"] == "OpenStreetMap" and 225 < link["metres"] < 240
    assert filled["trail_miles"] == pytest.approx((4800 + link["metres"]) / 1609.344, abs=0.01)
    assert built(1200, (1100, 60), access="private")["shape"] == "disconnected"
    # Much that the agency does not draw is still for a person to look at.
    (issue,) = built(1800, (1400, 60))["issues"]
    assert "OpenStreetMap shows 0.5 mi of this trail where the agency does not" in issue
    names = []  # another trail
    assert built(1200, (1100, 60))["shape"] == "disconnected"


def test_a_hole_is_not_filled_over_a_closed_stretch(hike):
    trails = [dnr("A", (0, 0), (3000, 0)), dnr("A", (3400, 0), (9000, 0))]
    closed = way(1, (3000, 0), (3008, 0), name="Oak", foot="no")
    osm = [closed, way(2, (3008, 0), (3400, 0), name="Oak")]
    assert hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["shape"] == "disconnected"
    del closed["tags"]["foot"]
    assert hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["shape"] == "one_way"


def test_a_hole_is_not_filled_from_a_bridge_onto_the_path_below(hike):
    trails = [dnr("A", (0, 0), (3000, 0)), dnr("A", (3150, 120), (3150, 6000))]
    below, over = [(3000, 0), (3150, 0), (3300, 0)], [(3150, -100), (3150, 120)]
    osm = [way(1, *below, name="Oak"), way(2, *over, name="Oak", bridge="yes")]
    assert hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["shape"] == "disconnected"
    osm = [way(1, *below, name="Oak"), way(2, over[0], below[1], over[1], name="Oak")]  # they meet
    assert hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["shape"] == "one_way"


@pytest.mark.parametrize("tags", [{"bridge": "yes"}, {"tunnel": "yes"}])
def test_a_long_bridge_of_the_trail_itself_fills_a_hole(hike, tags):
    trails = [dnr("A", (0, 0), (3000, 0)), dnr("A", (3400, 0), (9000, 0))]
    osm = [way(1, (0, 0), (3000, 0), name="Oak"), way(2, (3000, 0), (3400, 0), name="Oak", **tags)]
    (link,) = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["links"]
    assert link == {"source": "OpenStreetMap", "metres": 400, "own": True}


@pytest.mark.parametrize("tags", [{"bridge": "yes"}, {"tunnel": "yes"}])
def test_a_bridge_has_no_end_where_the_region_ends(hike, tags):
    def shape(end, *points):
        trails = [dnr("A", (0, 0), (end, 0)), dnr("A", (0, 720), (end, 720), number=2)]
        return hike({"dnr": ["A"], "osm": ["Oak"], "within_region": True}, trails, [way(1, *points, name="Oak", **tags)])["shape"]

    # The region ends at 9 km. The bridge passes over both ends of the trail there, and comes down outside.
    assert shape(9100, (9300, 200), (9000, 0), (8700, 360), (9000, 720), (9300, 500)) == "disconnected"
    assert shape(8900, (8900, 0), (9100, 360), (8900, 720)) == "disconnected"  # leaves the region and comes back
    assert shape(8900, (8900, 0), (8700, 360), (8900, 720)) == "one_way"


@pytest.mark.parametrize("tags", [{"bridge": "yes"}, {"tunnel": "yes"}])
def test_a_bridge_that_touches_the_edge_of_the_region_is_not_split_there(hike, tags):
    # One piece of the trail ends below the bridge, just where both reach the corner of the region.
    trails = [dnr("A", (0, 0), (9100, 9100)), dnr("A", (8900, 8600), (8900, 0), number=2)]
    osm = [way(1, (8600, 8900), (9000, 9000), (8900, 8600), name="Oak", **tags)]
    assert hike({"dnr": ["A"], "osm": ["Oak"], "within_region": True}, trails, osm)["shape"] == "disconnected"


def test_a_difference_must_be_long_and_a_good_part_of_the_trail(hike):
    # OpenStreetMap has little of the trail: 330 m in a hole of 5.5 km are a sixth of that, but not of the hike.
    trails = [dnr("A", (0, 0), (3000, 0)), dnr("A", (3330, 0), (5500, 0), number=2)]
    osm = [way(1, (2350, 0), (3680, 0), name="Oak")]
    found = hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)
    assert [x["metres"] for x in found["links"]] == [330] and not found["issues"]


@pytest.mark.parametrize("part", [{}, {"within_region": True}])
def test_all_of_a_filled_hole_counts_as_a_difference(hike, part):
    # Eight holes of 150 m. The first and last 25 m of each are near the agency's line.
    trails = [dnr("A", (1100 * n, 0), (1100 * n + 950, 0), number=n + 1) for n in range(9)]
    found = hike({"dnr": ["A"], "osm": ["Oak"], **part}, trails, [way(1, (0, 0), (9750, 0), name="Oak")])
    assert [x["metres"] for x in found["links"]] == [150] * 8 and found["shape"] == "one_way"
    assert found["issues"] == ["OpenStreetMap shows 0.7 mi of this trail where the agency does not"]


def test_a_way_that_comes_near_only_outside_the_region_is_not_compared(hike):
    # The region ends at 9 km. The way comes back into it 6 km to the north.
    oak = way(1, (9500, 0), (9500, 6000), (0, 6000), name="Oak")
    assert not hike({"dnr": ["A"], "osm": ["Oak"], "within_region": True}, [dnr("A", (0, 0), (9400, 0))], [oak])["issues"]


def test_a_trail_whose_parts_another_trail_or_a_road_joins(hike):
    def found(*between, beside=()):
        osm = [way(1, (0, 0), (1000, 0), name="Oak"), way(2, (1400, 0), (2400, 0), name="Oak")]
        return hike({"osm": ["Oak"]}, osm=[*osm, *between], beside=beside)

    elm, road = [(1000, 0), (1400, 0)], [(1000, 0), (1000, 200), (1400, 200), (1400, 0)]
    parts = found(way(3, *elm, name="Elm"))
    assert parts["remarks"] == ["The trail is in 2 separate parts. Between them: 400 m along Elm"] and not parts["issues"]
    # It still cannot be walked from one start without leaving the trail, and none of what lies between is part of it.
    assert parts["shape"] == "disconnected" and not parts["links"] and parts["confidence"] == "unverified"
    assert parts["trail_miles"] == pytest.approx(2000 / 1609.344, abs=0.01)
    closed = way(3, *elm, name="Elm", foot="no")
    parts = found(closed, beside=[way(4, *road, highway="residential", name="Main Street")])
    assert parts["remarks"] == ["The trail is in 2 separate parts. Between them: 800 m along roads"]
    assert "2 separate pieces" in found(closed)["issues"][0] and not found(closed)["remarks"]
    third = [way(3, (1000, 450), (1400, 450), name="Oak"), *(way(k, (x, 0), (x, 450), name="Elm") for k, x in ((4, 1000), (5, 1400)))]
    assert found(*third)["remarks"] == ["The trail is in 3 separate parts. Between them: 450 m along Elm; 450 m along Elm"]
    away = way(3, (1000, 0), (1000, 1400), (1400, 1400), (1400, 0), name="Elm")  # 3.2 km
    assert "2 separate pieces" in found(away)["issues"][0]


@pytest.mark.parametrize("listed", ["with a line", "without a line"])
def test_no_way_between_parts_follows_a_closure(hike, listed):
    osm = [way(1, (0, 0), (1000, 0), name="Oak"), way(2, (1400, 0), (2400, 0), name="Oak"), way(3, (1000, 0), (1400, 0), name="Elm")]
    elm = dnr("Elm", (1000, 9), (1400, 9))
    closed = dnr("Elm", (1000, 9), (1400, 9), number=2, **CLOSED)
    if listed == "without a line":
        closed["geometry"] = None
    assert not hike({"osm": ["Oak"]}, [elm], osm)["issues"]
    assert "2 separate pieces" in hike({"osm": ["Oak"]}, [elm], osm, closures=[closed])["issues"][0]
    road = way(4, (1000, 0), (1000, 200), (1400, 200), (1400, 0), highway="residential")
    round_it = hike({"osm": ["Oak"]}, [elm], osm, beside=[road], closures=[closed])["remarks"]
    assert round_it == ["The trail is in 2 separate parts. Between them: 800 m along roads"]


@pytest.mark.parametrize(("name", "counts"), [("A", True), ("Elm", True), ("-1", False), (None, False)])
@pytest.mark.parametrize("line", [True, False])
def test_a_closure_listed_for_nobody_counts_where_it_names_a_trail_for_walkers(hike, name, counts, line):
    """While a trail is closed, the DNR can say "No" for every use of it, and leave it out of the trails for walkers."""
    trails, osm = [dnr("A", (0, 0), (1000, 0)), dnr("Elm", (0, 900), (900, 900), number=3)], [way(1, (0, 0), (3000, 0), name="A")]
    closed = dnr("A", (1000, 0), (3000, 0), number=2, **CLOSED | {"Hiking": "No", "Biking": "No", "HikingName": name})
    if not line:
        closed["geometry"] = None
        counts = name == "A"  # Elm does not come near, and without a line nobody knows where on Elm it is
    found = hike({"osm": ["A"], "dnr": ["A"], "draw": "OpenStreetMap"}, trails, osm, closures=[closed])
    assert found["access"]["status"] == ("partly_closed" if counts else "no_closure_listed")
    if counts and line:
        assert found["access"]["closed_miles"] == pytest.approx(2000 / 1609.344, abs=0.05) and found["access"]["sections_placed"]


@pytest.mark.parametrize(("name", "counts"), [("A", True), ("-1", False)])
def test_a_closure_listed_for_nobody_counts_in_any_layer(hike, name, counts):
    closed = dnr("A", (1000, 0), (3000, 0), number=2, **CLOSED | {"Hiking": "No", "HikingName": name})
    access = hike({"dnr": ["A"]}, [dnr("A", (0, 0), (3000, 0))], motorized=[closed])["access"]
    assert access["status"] == ("partly_closed" if counts else "no_closure_listed")
    assert access["closed_miles"] == pytest.approx(2000 / 1609.344 if counts else 0, abs=0.05)


@pytest.mark.parametrize("other", [{}, CLOSED])
@pytest.mark.parametrize("listed", [{}, {"dnr": ["A"], "draw": "OpenStreetMap"}])
def test_two_layers_can_tell_different_things_about_a_line(hike, listed, other):
    """One layer has it for walkers, and one for nobody. The closure counts, and counts once."""
    osm, start = [way(1, (0, 0), (3000, 0), name="A")], dnr("A", (0, 0), (1000, 0))
    closed = dnr("A", (1000, 0), (3000, 0), number=2, **CLOSED)
    nobody = dnr("A", (1000, 0), (3000, 0), number=3, **other | {"Hiking": "No"})
    for first, second in ((nobody, closed), (closed, nobody)):
        found = hike({"osm": ["A"], **listed}, [start, first], osm, motorized=[second])
        assert found["access"]["status"] == "partly_closed" and len(found["_sections"]) == 1
        assert found["access"]["closed_miles"] == pytest.approx(2000 / 1609.344, abs=0.05)


def test_a_closure_listed_for_nobody_does_not_divide_a_name(hike):
    nobody = CLOSED | {"Hiking": "No"}
    out = dnr("Oak And Elm", (0, 0), (9, 0), number=2, **CLOSED | {"ClosureReason": "Bridge out"})
    out["geometry"] = None
    osm = [way(1, (0, 0), (3000, 0), name="Oak And Elm")]
    trails = [dnr("Oak And Elm", (0, 0), (3000, 0))]
    for far in ([], [dnr("Oak", (0, 6000), (900, 6000), number=3, **nobody)]):
        found = hike({"osm": ["Oak And Elm"], "dnr": ["Oak And Elm"]}, trails, osm, closures=[out, *far])
        assert found["access"]["status"] == "partly_closed"
    # A closure of a stretch that two trails share is one of both, though it is listed for nobody.
    both = dnr("A And B", (1000, 0), (3000, 0), number=2, **nobody)
    both["geometry"] = None
    assert hike({"dnr": ["A"]}, [dnr("A", (0, 0), (3000, 0))], closures=[both])["access"]["status"] == "partly_closed"


@pytest.mark.parametrize("shut", [((1200, 0), (1209, 0)), ((1000, 0), (1009, 0)), ((1200, 0), (1204, 2), (1208, 0)), ((1200, -2), (1207, 2))])
def test_a_short_closure_between_parts_counts(hike, shut):
    osm = [way(1, (0, 0), (1000, 0), name="Oak"), way(2, (1400, 0), (2400, 0), name="Oak"), way(3, (1009, 0), (1400, 0), name="Elm")]
    assert not hike({"osm": ["Oak"]}, osm=osm)["issues"]
    assert "2 separate pieces" in hike({"osm": ["Oak"]}, osm=osm, closures=[dnr("Elm", *shut, **CLOSED)])["issues"][0]


def test_a_closure_further_on_does_not_count(hike):
    osm = [way(1, (0, 0), (1000, 0), name="Oak"), way(2, (1400, 0), (1400, 900), name="Oak"), way(3, (1000, 0), (1400, 0), (1900, 0), name="Elm")]
    found = hike({"osm": ["Oak"]}, osm=osm, closures=[dnr("Elm", (1500, 0), (1509, 0), **CLOSED)])
    assert found["remarks"] == ["The trail is in 2 separate parts. Between them: 400 m along Elm"]


@pytest.mark.parametrize(
    ("bridge", "shape"),
    [
        ([(1026, 0), (1034, 0)], "disconnected"),
        ([(1026.5, -2), (1033.5, 2)], "one_way"),
        ([(1026, -1), (1030, 2.5), (1034, 1)], "one_way"),
    ],
)
def test_a_link_may_cross_a_short_closed_bridge_but_not_follow_it(hike, bridge, shape):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1060, 0), (2000, 0), number=2), dnr("B", (1000, 0), (1060, 0), number=3)]
    assert hike({"dnr": ["A"]}, trails, [way(1, *bridge, foot="no", bridge="yes")])["shape"] == shape


def test_a_closed_bridge_still_has_no_way_down(hike):
    osm = [way(1, (0, 0), (1000, 0), name="Oak", bridge="yes"), way(2, (0, 400), (1000, 400), name="Oak"), way(3, (500, 0), (500, 400), name="Elm")]
    assert "2 separate pieces" in hike({"osm": ["Oak"]}, osm=osm)["issues"][0]
    closed = dnr("Oak", (0, 0), (100, 0), **CLOSED)
    assert "2 separate pieces" in hike({"osm": ["Oak"]}, osm=osm, closures=[closed])["issues"][0]


@pytest.mark.parametrize("end", [1300, 4500])
def test_a_path_beside_a_part_counts_only_between_parts(hike, end):
    oak = [((0, 0), (1000, 0)), ((1101, 0), (end, 0)), ((end + 101, 0), (end + 1000, 0))]
    osm = [*(way(k, *p, name="Oak") for k, p in enumerate(oak)), way(3, (1000, 0), (end + 101, 0), name="Elm")]
    found = hike({"osm": ["Oak"]}, osm=osm)["remarks"]
    assert found == ["The trail is in 3 separate parts. Between them: 101 m along Elm; 101 m along Elm"]


def test_a_way_between_parts_on_or_under_a_bridge(hike):
    osm = [way(1, (0, 0), (1000, 0), name="Oak"), way(2, (1400, 0), (2400, 0), name="Oak")]
    bridge = way(3, (1000, 0), (1400, 0), name="Elm", bridge="yes")
    assert hike({"osm": ["Oak"]}, osm=[*osm, bridge])["remarks"][0].endswith("Between them: 400 m along Elm")
    below = way(4, (1101, 0), (1299, 0), name="Oak")  # nothing leads to it
    assert "3 separate pieces" in hike({"osm": ["Oak"]}, osm=[*osm, bridge, below])["issues"][0]
    elm, over = way(3, (1000, 0), (1400, 0), name="Elm"), way(4, (1100, 0), (1300, 0), name="Overpass", bridge="yes")
    assert hike({"osm": ["Oak"]}, osm=[*osm, elm, over])["remarks"][0].endswith("Between them: 400 m along Elm")


@pytest.mark.parametrize("tags", [{}, {"bridge": "yes"}])
def test_a_way_between_parts_does_not_begin_below_the_bridge_of_one(hike, tags):
    trails = [dnr("A", (0, 8), (2000, 8)), dnr("A", (1000, 400), (1000, 3000), number=2)]
    osm = [way(1, (0, 0), (950, 0)), way(2, (950, 0), (1050, 0), **tags), way(3, (1050, 0), (2000, 0)), way(4, (1000, -60), (1000, 400), name="Elm")]
    found = hike({"dnr": ["A"]}, trails, osm)
    assert any("Between them: 392 m along Elm" in x for x in found["remarks"]) == (not tags)


def test_a_way_between_parts_may_start_anywhere(hike):
    osm = [way(1, (0, 0), (2000, 0), name="Oak"), way(2, (0, 400), (2000, 900), name="Oak")]
    elm = way(3, (1500, 0), (1500, 775), name="Elm")
    assert hike({"osm": ["Oak"]}, osm=[*osm, elm])["remarks"][0].endswith("Between them: 775 m along Elm")


@pytest.mark.parametrize(("metres", "told"), [(99, True), (101, False)])
def test_a_short_gap_without_a_way_is_only_told(hike, metres, told):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1000 + metres, 0), (2000, 0), number=2)]
    found = hike({"dnr": ["A"]}, trails)
    said = [f"The trail is in 2 separate parts. Between them: {metres} m without a known open way"]
    assert (found["remarks"] == said and not found["issues"]) == told
    # Nothing is drawn across it.
    assert found["shape"] == "disconnected" and not found["links"] and found["_g"].length == pytest.approx(2000 - metres, abs=2)
    for shut in (dnr("A", (1010, 0), (1090, 0), **CLOSED), dnr("Elm", (1050, -300), (1050, 300), **CLOSED)):
        assert "2 separate pieces" in hike({"dnr": ["A"]}, trails, closures=[shut])["issues"][0]


def test_every_gap_has_to_be_explained(hike):
    osm = [way(1, (0, 0), (1000, 0), name="Oak"), way(2, (1400, 0), (2400, 0), name="Oak"), way(3, (1000, 0), (1400, 0), name="Elm")]
    near, far = way(4, (2460, 0), (3000, 0), name="Oak"), way(5, (3500, 0), (4000, 0), name="Oak")
    assert hike({"osm": ["Oak"]}, osm=[*osm, near])["remarks"] == ["The trail is in 3 separate parts. Between them: 400 m along Elm; 60 m without a known open way"]
    found = hike({"osm": ["Oak"]}, osm=[*osm, near, far])
    assert "4 separate pieces" in found["issues"][0] and not found["remarks"]


def test_a_gap_that_both_maps_have_is_only_told(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1600, 0), (2600, 0), number=2)]
    osm = [way(1, (0, 5), (1000, 5), name="Oak"), way(2, (1600, 5), (2600, 5), name="Oak")]
    named = {"dnr": ["A"], "osm": ["Oak"]}
    for draw in ("agency", "both", "OpenStreetMap"):
        found = hike(named | {"draw": draw}, trails, osm)
        assert found["remarks"] == ["The trail is in 2 separate parts. Between them: 600 m, a gap in both maps"]
        assert (found["confidence"], found["shape"], found["links"]) == ("sources_agree", "disconnected", [])
    unsure = {
        "not under its own name": hike({"dnr": ["A"]}, trails, osm),
        "only one part in the other map": hike(named, trails, osm[:1]),
        "one map only": hike({"osm": ["Oak"]}, osm=osm),
        "closed there": hike(named, trails, osm, closures=[dnr("A", (1000, 0), (1600, 0), **CLOSED)]),
    }
    # A stretch for others between the parts cannot be the way, but it is no gap either.
    private = [*osm, way(3, (1000, 5), (1600, 5), name="Oak", access="private")]
    unsure |= {
        "private in OpenStreetMap": hike(named, trails, private),
        "private in what is drawn": hike(named | {"draw": "OpenStreetMap"}, trails, private),
        "for snowmobiles": hike(named, trails, osm, motorized=[dnr(None, (1000, 0), (1600, 0), Hiking=None, Snowmobile="Snowmobile")]),
        "for riders": hike(named, trails, osm, biking=[ridden((1000, 0), (1600, 0), BikingName="A")]),
        "left out by us": hike(named | {"leave_out": [{"id": "{A (1000, 0)}", "why": "W"}]}, [dnr("A", (0, 0), (999, 0)), trails[1], dnr("A", (1000, 0), (1600, 0))], osm),
    }
    for why, found in unsure.items():
        assert any("2 separate pieces" in x for x in found["issues"]), why


def test_a_gap_that_one_map_joins_is_an_issue(hike):
    """Only the agency's line goes on where OpenStreetMap has a gap."""
    osm, named = [way(1, (0, 5), (4000, 5), name="Oak"), way(2, (4300, 5), (8000, 5), name="Oak")], {"dnr": ["A"], "osm": ["Oak"], "draw": "OpenStreetMap"}
    apart = [dnr("A", (0, 0), (4000, 0)), dnr("A", (4300, 0), (8000, 0), number=2)]
    assert hike(named, apart, osm)["remarks"][0].endswith("300 m, a gap in both maps")
    detour = [(4000, 0), (4000, 1600), (4300, 1600), (4300, 0)]  # 3.5 km, more than a way between two parts may be
    found = hike(named, [*apart, dnr("A", *detour, number=3)], osm)
    assert any("2 separate pieces" in x for x in found["issues"]) and "both maps" not in str(found["remarks"])


def test_a_gap_is_not_told_by_way_of_a_third_part(hike):
    """Neither map joins the middle part to the others, but one of them joins those by a way around it."""
    parts = [((0, 0), (3000, 0)), ((3600, 0), (6000, 0)), ((6600, 0), (8900, 0))]
    osm = [way(k, *p, name="Oak") for k, p in enumerate(parts)]
    trails = [dnr("A", *p, number=k) for k, p in enumerate(parts)]
    named = {"dnr": ["A"], "osm": ["Oak"], "draw": "OpenStreetMap"}
    gap = "600 m, a gap in both maps"
    assert hike(named, trails, osm)["remarks"] == [f"The trail is in 3 separate parts. Between them: {gap}; {gap}"]
    around = dnr("A", (3000, 0), (3000, 500), (6600, 500), (6600, 0), number=9)
    assert any("3 separate pieces" in x for x in hike(named, [*trails, around], osm)["issues"])


def test_a_closed_gap_is_not_passed_by_over_a_third_part(hike):
    """Two parts are 80 m apart, where another trail is closed, and a third one is 500 m from both, far from there."""
    parts = [((0, 0), (3000, 0)), ((3080, 0), (6000, 0)), ((1000, 500), (1000, 1500), (5000, 1500), (5000, 500))]
    trails, osm = [dnr("A", *p, number=k) for k, p in enumerate(parts)], [way(k, *p, name="Oak") for k, p in enumerate(parts)]
    named = {"dnr": ["A"], "osm": ["Oak"]}
    assert hike(named, trails, osm)["remarks"][0].endswith("80 m without a known open way; 500 m, a gap in both maps")
    found = hike(named, trails, osm, closures=[dnr("Elm", (3040, -300), (3040, 300), **CLOSED)])
    assert "3 separate pieces" in found["issues"][0] and found["confidence"] == "needs_review"


@pytest.mark.parametrize("by", ["OpenStreetMap", "the DNR", "nobody"])
@pytest.mark.parametrize("reach", [55, 400, 1300])
def test_a_closed_way_round_a_gap_counts(hike, reach, by):
    """A path leads around the gap, and only its middle, far from the gap, is closed. Nobody but the DNR may have it on a map."""
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1100, 0), (2000, 0), number=2)]
    around = [(900, 0), (900, reach), (1200, reach), (1200, 0)]
    osm = [way(1, *around, name="Elm")] if by == "OpenStreetMap" else []
    elm = [dnr("Elm", *around)] if by == "the DNR" else []
    closed = dnr("Elm", *around[1:3], number=2, **CLOSED)
    assert not hike({"dnr": ["A"]}, [*trails, *elm], osm)["issues"]
    found = hike({"dnr": ["A"]}, [*trails, *elm], osm, closures=[closed])
    assert "2 separate pieces" in found["issues"][0] and not found["remarks"]
    # Another way is open.
    road = way(2, (1000, 0), (1000, -200), (1100, -200), (1100, 0), highway="residential", name="Main Street")
    assert hike({"dnr": ["A"]}, [*trails, *elm], osm, beside=[road], closures=[closed])["remarks"][0].endswith("500 m along roads")


@pytest.mark.parametrize(("off", "told"), [(1520, False), (1530, True)])
def test_a_closure_too_far_for_any_way_does_not_matter(hike, off, told):
    """A way between two parts is 3 km at most, and a closed path up to 25 m beside it."""
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1100, 0), (2000, 0), number=2)]
    found = hike({"dnr": ["A"]}, trails, closures=[dnr("Elm", (1000, off), (1100, off), **CLOSED)])
    assert bool(found["remarks"]) is told and bool(found["issues"]) is not told


@pytest.mark.parametrize(("off", "told"), [(3400, False), (3500, True)])
def test_a_way_round_a_long_gap_can_be_longer(hike, off, told):
    """Twice as long as the gap of 4 km. The closed path is halfway between the parts, so 3464 m from the gap is as far as that is."""
    trails = [dnr("A", (0, 0), (2000, 0)), dnr("A", (6000, 0), (8000, 0), number=2)]
    osm = [way(1, (0, 0), (2000, 0), name="Oak"), way(2, (6000, 0), (8000, 0), name="Oak")]
    closed = dnr("Elm", (4000, off), (4000, off + 100), **CLOSED)
    assert bool(hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm, closures=[closed])["remarks"]) is told


@pytest.mark.parametrize(("metres", "told"), [(5, False), (9, True)])
def test_a_short_part_has_to_be_shown_as_well(hike, metres, told):
    """OpenStreetMap has only the first metres of a part of 36 m. It counts for 25 m more."""
    trails = [dnr("A", (0, 0), (4000, 0)), dnr("A", (4600, 0), (4636, 0), number=2)]
    osm = [way(1, (0, 0), (4000, 0), name="Oak"), way(2, (4600, 0), (4600 + metres, 0), name="Oak")]
    assert bool(hike({"dnr": ["A"], "osm": ["Oak"]}, trails, osm)["issues"]) is not told


def test_both_maps_have_to_show_every_part(hike):
    """OpenStreetMap leaves out a short part. All in all it still shows more than 90%."""
    trails = [dnr("A", (0, 0), (4000, 0)), dnr("A", (4600, 0), (4800, 0), number=2)]
    osm = [way(1, (0, 0), (4000, 0), name="Oak"), way(2, (4600, 0), (4800, 0), name="Oak")]
    named = {"dnr": ["A"], "osm": ["Oak"]}
    assert not hike(named, trails, osm)["issues"]
    for less in (osm[:1], [osm[0], way(2, (4600, 0), (4800, 0))]):
        assert "2 separate pieces" in hike(named, trails, less)["issues"][0]


@pytest.mark.parametrize("part", [{}, {"within_region": True}])
def test_more_of_a_trail_in_openstreetmap_is_an_issue(hike, part):
    found = hike({"dnr": ["A"], "osm": ["Oak"], **part}, [dnr("A", (0, 0), (2000, 0))], [way(1, (0, 0), (3000, 0), name="Oak")])
    assert found["issues"] == ["OpenStreetMap shows 0.6 mi of this trail where the agency does not"]


def test_a_path_named_after_several_trails_belongs_to_each(hike):
    names = shared_by("Sycamore Trail / Lansing River Trail"), shared_by("Red/Green Trail"), shared_by("Oak Trails (A/B Loops)")
    assert names[0] == {"Sycamore Trail", "Lansing River Trail"} and {"Red Trail", "Green Trail"} <= names[1]
    assert {"Oak Trails (A Loop)", "Oak Trails (B Loop)"} <= names[2] and shared_by("Oak Trail") == shared_by(None) == set()
    osm = [way(1, (0, 0), (1000, 0), name="Red Trail"), way(3, (1300, 0), (2000, 0), name="Red Trail")]
    shared = way(2, (1000, 0), (1300, 0), name="Red / Green Trail")
    found = hike({"osm": ["Red Trail"]}, osm=[*osm, shared])
    assert found["shape"] == "one_way" and not found["links"]
    far = way(4, (5000, 0), (6000, 0), name="Red / Blue Trail")  # of another Red Trail
    assert hike({"osm": ["Red Trail"]}, osm=[*osm, shared, far])["trail_miles"] == found["trail_miles"]


def test_a_path_is_taken_before_a_road(hike):
    osm = [way(1, (0, 0), (1000, 0), name="A"), way(2, (1060, 0), (2000, 0), name="A"), way(3, (1000, 0), (1030, 20), (1060, 0))]
    links = hike({"osm": ["A"]}, osm=osm, beside=[way(9, (1000, 0), (1060, 0), highway="residential")])["links"]
    assert links == [{"source": "OpenStreetMap", "metres": 72}]


def test_a_path_further_on_is_taken_before_a_road_here(hike):
    osm = [way(1, (0, 0), (1000, 0), name="A"), way(2, (0, 30), (1000, 60), name="A"), way(3, (1000, 0), (1000, 60))]
    found = hike({"osm": ["A"]}, osm=osm, beside=[way(4, (0, 0), (0, 30), highway="residential")])
    assert found["links"] == [{"source": "OpenStreetMap", "metres": 60}] and found["road_miles"] == 0


def test_an_agency_line_along_a_private_road_is_no_link(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1060, 0), (2000, 0)), dnr("B", (1000, 0), (1060, 0), (1060, 900))]
    lane = way(9, (1000, 3), (1060, 3), highway="service")
    assert hike({"dnr": ["A"]}, trails, [way(1, (0, 400), (900, 400))], beside=[lane])["links"]
    lane["tags"]["access"] = "private"
    assert not hike({"dnr": ["A"]}, trails, [way(1, (0, 400), (900, 400))], beside=[lane])["links"]


def test_a_left_out_line_does_not_come_back_as_a_link(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1000, 0), (1040, 0)), dnr("A", (1040, 0), (2000, 0))]
    osm = [way(1, (0, 0), (1000, 0))]
    found = hike({"dnr": ["A"], "leave_out": [{"id": "{A (1000, 0)}", "why": "not a trail"}]}, trails, osm)
    assert found["shape"] == "disconnected" and not found["links"]


def test_a_closure_of_a_line_with_the_wrong_name_is_on_its_own_trail_only(hike):
    """A side trail carries the name of this one. The DNR lists the same line, or a new one, as closed."""
    main, side = [dnr("A", (0, 0), (2000, 0), number=1)], ((1000, 0), (1000, 900))
    ours = {"dnr": ["A"], "leave_out": [{"id": "{A (1000, 0)}", "of": "Side Trail", "why": "The map names it"}]}
    shut = {"OpenClosedStatusNonmotor": "Temporarily Closed"}

    def access(points=side, definition=ours):
        found = hike(definition, [*main, dnr("A", *side, number=2)], closures=[dnr("A", *points, number=2, **shut)])["access"]
        return found["status"], found["closed_miles"], found["sections_placed"]

    assert access() == ("no_closure_listed", 0, None)
    # Also where the trail layer has it closed, and the closure layer does not know it.
    assert hike(ours, [*main, dnr("A", *side, number=2, **shut)])["access"]["status"] == "no_closure_listed"
    # A line that was drawn anew, or that nobody gave to another trail, can be on this one.
    assert access(((1000, 0), (1000, 800))) == ("partly_closed", 0, False)
    assert access(definition=ours | {"leave_out": [{"id": "{A (1000, 0)}", "why": "far off"}]})[0] == "partly_closed"


@pytest.mark.parametrize(
    ("away", "closed", "counts"),
    [
        (4000, ((4000, 0), (4000, 500)), False),  # a part of their line, under a new number
        (4000, ((4000, 0), (4000, 1000), (4000, 1500)), True),  # it goes on where nobody has looked
        (4000, ((4000, 0), (4000, 1040)), True),
        (4000, ((4008, 500), (4041, 500)), True),  # only the first half of 33 m is along their line
        (2000, ((2000, 0), (2000, 500)), True),  # near enough to be on a way to this one
    ],
)
def test_a_new_closure_of_a_trail_far_away_with_the_same_name(hike, away, closed, counts):
    """This trail is 1 km long, and the other begins `away` metres from where this one begins."""
    trails = [dnr("A", (0, 0), (0, 1000), number=1), dnr("A", (away, 0), (away, 1000), number=2)]
    shut = [dnr("A", *closed, number=9, OpenClosedStatusNonmotor="Closed")]
    ours, theirs = ({"dnr": ["A"], "leave_out": [{"id": trails[k]["properties"]["GlobalID"], "of": "B", "why": "Not here"}]} for k in (1, 0))
    assert (hike(ours, trails, closures=shut)["access"]["status"] == "no_closure_listed") != counts
    assert hike(theirs, trails, closures=shut)["access"]["status"] != "no_closure_listed"


@pytest.mark.parametrize(("shared", "off", "counts"), [(500, 0, True), (100, 0, True), (12, 0, True), (100, 20, True), (8, 0, False), (100, 30, False)])
def test_a_closed_line_of_another_trail_counts_where_this_one_follows_it(hike, shared, off, counts):
    """The other trail is 1 km long, and this one goes along with it for a bit before it turns off."""
    theirs = ((1000 + off, 0), (1000 + off, 1000))
    trails = [dnr("A", (0, 0), (1000, 0), (1000, shared), (100, shared), number=1), dnr("A", *theirs, number=2)]
    ours = {"dnr": ["A"], "leave_out": [{"id": trails[1]["properties"]["GlobalID"], "of": "B", "why": "The map names it"}]}
    found = hike(ours, trails, closures=[dnr("A", *theirs, number=2, OpenClosedStatusNonmotor="Closed")])["access"]
    assert found["status"] == ("partly_closed" if counts else "no_closure_listed")
    assert found["closed_miles"] == (pytest.approx(shared / 1609.344, abs=0.01) if counts and not off else 0)


@pytest.mark.parametrize("theirs", [((50, 0), (50, 1000)), ((3050, 0), (3050, 1000)), ((500, 0), (509, 4))])
def test_a_closed_line_of_another_trail_counts_beside_each_part_of_this_one(hike, theirs):
    """Also a short one that leaves at a slant."""
    shapes = [((-900, 0), (50, 0), (50, 100), (900, 100)), ((2100, 0), (3050, 0), (3050, 100), (3900, 100)), ((-900, 0), (900, 0))]
    ours = shapes[:2] if theirs[-1][1] == 1000 else shapes[2:]
    trails = [*(dnr("A", *points, number=k) for k, points in enumerate(ours, 1)), dnr("A", *theirs, number=9)]
    definition = {"dnr": ["A"], "several": True, "leave_out": [{"id": trails[-1]["properties"]["GlobalID"], "of": "B", "why": "The map names it"}]}
    found = hike(definition, trails, closures=[dnr("A", *theirs, number=9, OpenClosedStatusNonmotor="Closed")])
    assert found["access"]["status"] == "partly_closed"


@pytest.mark.parametrize(
    ("shared", "cut", "second", "counts"),
    [
        *((16, cut, "Closed", True) for cut in ("neither", "ours", "theirs", "both")),
        *((8, cut, "Closed", False) for cut in ("neither", "ours", "theirs", "both")),
        (16, "theirs", "-1", False),  # closed to motors only
    ],
)
def test_how_lines_are_cut_does_not_hide_a_closure(hike, shared, cut, second, counts):
    """The DNR may begin a new line in the middle of the stretch that two trails share, on either of them."""
    half = shared / 2
    ours, theirs = [((0, 0), (1000, 0), (1000, shared), (100, shared))], [((2000, 0), (1000, 0), (1000, 1000))]
    if cut in ("ours", "both"):
        ours = [((0, 0), (1000, 0), (1000, half)), ((100, shared), (1000, shared), (1000, half))]
    if cut in ("theirs", "both"):
        theirs = [((2000, 0), (1000, 0), (1000, half)), ((1000, half), (1000, 1000))]
    theirs.append(((5000, 0), (5000, 1000)))  # far off, so it never counts
    side = [dnr("A", *points, number=k) for k, points in enumerate(theirs, 5)]
    trails = [*(dnr("A", *points, number=k) for k, points in enumerate(ours)), *side]
    definition = {"dnr": ["A"], "leave_out": [{"id": [x["properties"]["GlobalID"] for x in side], "of": "B", "why": "The map names it"}]}
    status = ["Closed", second, "Closed"]
    closures = [dnr("A", *points, number=k, OpenClosedStatusNonmotor=status[k - 5]) for k, points in enumerate(theirs, 5)]
    found = hike(definition, trails, closures=closures)
    assert found["access"]["status"] == ("partly_closed" if counts else "no_closure_listed")
    assert len(found["_sections"]) == (len(theirs) - 1 if counts else 0)


def test_a_reroute_on_a_line_with_the_wrong_name_is_shown_on_both_trails(hike):
    """Its note can be about this trail, as the DNR calls both the same."""
    trails = [dnr("A", (0, 0), (2000, 0), number=1), dnr("A", (1000, 0), (1000, 900), number=2)]
    ours = {"dnr": ["A"], "leave_out": [{"id": "{A (1000, 0)}", "of": "Side Trail", "why": "The map names it"}]}
    status = {"OpenClosedStatusNonmotor": "Temporary Reroute", "PublicComments": "A starts at the other lot"}
    found = hike(ours, trails, reroutes=[dnr("A", (1000, 0), (1000, 900), number=2, **status)])["access"]
    assert found["status"] == "rerouted" and found["notes"] == ["A starts at the other lot"]


def test_what_a_length_that_is_left_out_means_can_be_said(hike):
    why = {"hike": "h", "why": "The DNR ends it at the lake."}
    trails = [dnr("A", (0, 0), (2000, 0))]
    assert hike({"dnr": ["A"]}, trails, left_out=[why, {"hike": "x", "why": "-", "remark": "Not here"}])["remarks"] == []
    found = hike({"dnr": ["A"]}, trails, left_out=[why | {"remark": "The DNR's description ends it at the lake"}])
    assert found["remarks"] == ["The DNR's description ends it at the lake"] and found["confidence"] == "unverified"


def test_a_line_with_the_wrong_name_is_still_a_path_of_its_own_trail(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0)), dnr("B", (1000, 0), (1040, 0))]
    left_out = {"id": "{B (1000, 0)}", "why": "far from the rest"}
    assert hike({"dnr": ["A"], "leave_out": [left_out]}, trails)["shape"] == "disconnected"
    assert hike({"dnr": ["A"], "leave_out": [left_out | {"of": "A"}]}, trails)["shape"] == "one_way"


def test_lines_with_the_name_of_another_trail_go_to_that_trail(hike):
    """Two trails under one name. Each leaves out the lines of the other, several of them for one reason."""
    trails = [dnr("A", (x, 0), (x + 1000, 0), number=x) for x in (0, 1000, 2000, 3000)]
    first, second = ([f["properties"]["GlobalID"] for f in part] for part in (trails[:2], trails[2:]))
    names = {"dnr": ["A"], "osm": ["A"], "near": [-83.43, 45.06, 1]}
    osm = [way(1, (0, 0), (2000, 0), name="A")]
    found = hike(names | {"leave_out": [{"id": second, "of": "B", "why": "B goes on here"}]}, trails, osm)
    assert found["trail_miles"] == pytest.approx(2000 / 1609.344, abs=0.01) and found["confidence"] == "sources_agree"
    one_by_one = hike(names | {"leave_out": [{"id": i, "of": "B", "why": "B goes on here"} for i in second]}, trails, osm)
    assert one_by_one["digest"] == found["digest"]
    other = hike({"dnr": ["A"], "leave_out": [{"id": first, "of": "A", "why": "A itself"}]}, trails)
    assert other["trail_miles"] == found["trail_miles"] and other["digest"] != found["digest"]


def test_a_closure_that_only_the_description_tells(hike):
    trails, text = [dnr("A", (0, 0), (3000, 0))], "Note: this <b>trail</b> is closed to through hikes. It is flat."
    found = hike({"dnr": ["A"], "about": "d"}, trails, text=text)["access"]
    assert (found["status"], found["sections_placed"], found["closed_miles"]) == ("partly_closed", False, 0)
    assert found["as_of"] == "2025-12-31"  # of the description, which can be older than the list
    assert found["notes"] == ["Note: this trail is closed to through hikes."] and found["reasons"] == ["Closed"]
    assert hike({"dnr": ["A"], "about": "d"}, trails, text="This area is closed to hunting.")["access"]["status"] == "no_closure_listed"
    assert hike({"dnr": ["A"]}, trails, text=text)["access"]["status"] == "no_closure_listed"  # about another trail
    yearly = hike({"dnr": ["A"], "about": "d"}, trails, text="Flat. This trail closes each winter season.")["access"]
    assert (yearly["status"], yearly["notes"]) == ("no_closure_listed", ["This trail closes each winter season."])
    assert yearly["as_of"] == "2026-01-01"


def test_trails_from_the_other_layers_of_the_dnr(hike):
    rail = dnr("Grade", (0, 0), (1000, 0), Hiking="Hiking Permissible", Snowmobile="Snowmobile")
    assert hike({"dnr": ["Grade"]}, motorized=[rail])["trail_miles"] == pytest.approx(1000 / 1609.344, abs=0.01)
    walk = dnr(None, (0, 0), (900, 0), TrailNamePrimary="GEM 01")
    del walk["properties"]["Hiking"], walk["properties"]["HikingName"]
    closed = dnr(None, (0, 0), (900, 0), TrailNamePrimary="GEM 01", Hiking="Hiking Permissible", **CLOSED)
    found = hike({"dnr": ["GEM 01"]}, hunter=[walk], closures=[closed])
    assert found["sources"] == ["Michigan DNR"] and found["access"]["status"] == "closed"


def test_a_line_in_two_layers_counts_once(hike):
    line = dnr("A", (0, 0), (1000, 0))
    assert not hike({"dnr": ["A"]}, [line], motorized=[line])["issues"]


def test_only_the_trail_of_that_name_nearby_is_meant(hike):
    osm = [way(1, (0, 0), (1000, 0), name="Blue Trail"), way(2, (7000, 0), (8000, 0), name="Blue Trail")]
    found = hike({"osm": ["Blue Trail"], "near": [-83.43, 45.06, 2]}, osm=osm)
    assert found["trail_miles"] == pytest.approx(1000 / 1609.344, abs=0.01) and found["shape"] == "one_way"


def test_private_stretches_of_a_mapped_trail_are_left_out(hike):
    osm = [way(1, (0, 0), (1000, 0), name="T"), way(2, (1000, 0), (1500, 0), name="T", access="private")]
    osm.append(way(3, (0, 0), (0, 900), name="T", atv="designated"))
    assert hike({"osm": ["T"]}, osm=osm)["trail_miles"] == pytest.approx(1000 / 1609.344, abs=0.01)


def test_the_paths_of_a_park(hike):
    park = {"id": "way/9", "tags": {"name": "P"}, "area": shapely.Polygon(line((-500, -500), (500, -500), (500, 500), (-500, 500))).wkt}
    osm = [
        way(1, (-2000, 0), (400, 0)),  # cut at the edge of the park
        way(2, (400, 0), (400, 400)),
        way(3, (-200, 300), (-100, 300)),  # a scrap
        way(4, (-400, -300), (400, -300), highway="track"),
        way(5, (0, -400), (400, -400), foot="no"),
        way(6, (-400, 400), (-400, 100)),
        way(7, (-510, -490), (-510, 490), name="Main Street", highway="footway", footway="sidewalk"),
    ]
    found = hike({"park": "way/9"}, osm=osm, parks=[park])
    assert found["trail_miles"] == pytest.approx((520 + 400 + 400 + 300) / 1609.344, abs=0.01)
    assert not found["issues"] and "2 separate parts" in found["remarks"][0]
    # The app takes every other shape for one that can be walked from a single start.
    assert found["shape"] == "disconnected" and found["circuit_miles"] is None


def test_the_agency_describes_its_trail(hike):
    trails = [dnr("A", (0, 0), (1000, 0))]
    assert hike({"dnr": ["A"], "about": "d"}, trails)["about"] == {"text": "Flat & sandy.", "source": "Michigan DNR"}
    assert hike({"dnr": ["A"]}, trails)["about"] is None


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


def test_a_long_trail_shows_only_the_closures_of_its_own_region(hike):
    trails = [dnr("A", (-8000, 0), (8000, 0)), dnr("A", (8000, 0), (20000, 0), number=2)]
    far, near = (dnr("A", *points, number=n, **CLOSED) for n, points in ((3, ((12000, 0), (13000, 0))), (4, ((0, 0), (1000, 0)))))
    part = {"dnr": ["A"], "within_region": True}
    assert hike(part, trails, closures=[far])["access"]["status"] == "no_closure_listed"
    assert hike({"dnr": ["A"]}, trails, closures=[far])["access"]["status"] == "partly_closed"
    assert hike(part, trails, closures=[far, near])["access"]["closed_miles"] == pytest.approx(0.62, abs=0.01)


@pytest.mark.parametrize(("shared", "metres"), [(20, []), (40, [40])])
def test_a_closure_on_one_leg_of_a_hairpin_counts_once(hike, shared, metres):
    """The way back is 4 m beside it."""
    osm = [way(1, (0, 0), (1000, 0), (1000, 4), (0, 4), name="A")]
    found = hike({"osm": ["A"]}, osm=osm, closures=[dnr("B", (1000 - shared, -900), (1000 - shared, 0), (1000, 0), (1900, 0), **CLOSED)])
    assert [to_metres(s["geometry"]).length for s in found["_sections"]] == pytest.approx(metres, abs=2)


def test_a_closure_that_changes_over_to_the_other_leg_of_a_hairpin_closes_no_more_than_that(hike):
    """It goes along one leg for 40 m, over to the other, and back along that. The turn is 500 m away."""
    osm = [way(1, (0, 0), (1000, 0), (1000, 4), (0, 4), name="A")]
    found = hike({"osm": ["A"]}, osm=osm, closures=[dnr("B", (460, -900), (460, 0), (500, 0), (501, 4), (460, 4), (460, 900), **CLOSED)])
    assert [to_metres(s["geometry"]).length for s in found["_sections"]] == pytest.approx([80], abs=4)


def test_a_closure_on_a_path_with_a_junction_of_this_trail_counts(hike):
    """The trail forks in the middle of the 40 m that both share."""
    osm = [way(1, (0, 0), (420, 0), name="A"), way(2, (420, 0), (1000, 0), name="A"), way(3, (420, 0), (420, -800), name="A")]
    found = hike({"osm": ["A"]}, osm=osm, closures=[dnr("B", (400, 900), (400, 2), (440, 2), (440, 900), **CLOSED)])
    assert [to_metres(s["geometry"]).length for s in found["_sections"]] == pytest.approx([40], abs=2)


def test_a_closure_just_outside_the_region_is_not_on_the_part_of_a_trail_in_it(hike):
    """The region ends at 9000 m. This trail goes along the border inside, and the other one outside."""
    trails = [dnr("A", (0, 8998), (3000, 8998)), dnr("A", (3000, 8998), (3000, 12000), number=2)]
    part = {"dnr": ["A"], "within_region": True}
    for y, status in ((9002, "no_closure_listed"), (8996, "partly_closed")):
        theirs = dnr("B", (1000, y), (1060, y), (1060, y + 900 if y > 9000 else y - 900), number=3, **CLOSED)
        assert hike(part, trails, closures=[theirs])["access"]["status"] == status


def test_a_closure_of_another_trail_that_covers_the_hike(hike):
    osm, long = [way(1, (0, 0), (300, 0), name="A")], dnr("B", (-900, 9), (900, 9), **CLOSED)
    found = hike({"osm": ["A"]}, osm=osm, closures=[long])["access"]
    assert found["status"] == "closed" and found["closed_miles"] == pytest.approx(300 / 1609.344, abs=0.01)
    # A closure that runs on, and shares more than a crossing with a long hike.
    osm = [way(1, (0, 0), (5000, 0), name="A")]
    beside = dnr("B", (0, 9), (400, 9), (400, 900), **CLOSED)
    found = hike({"osm": ["A"]}, osm=osm, closures=[beside])["access"]
    assert found["status"] == "partly_closed" and found["closed_miles"] == pytest.approx(0.25, abs=0.03)
    across = dnr("B", (400, -900), (420, 900), **CLOSED)
    assert hike({"osm": ["A"]}, osm=osm, closures=[across])["access"]["status"] == "unknown"


@pytest.mark.parametrize("drawn_by", ["the DNR", "OpenStreetMap"])
@pytest.mark.parametrize(
    ("theirs", "metres"),
    [
        ([((400, 0), (500, 0), (500, 900))], [100]),
        ([((400, 900), (400, 4), (500, 4), (500, 900))], [100]),  # drawn a little beside it
        ([((400, -900), (400, 0), (440, 0)), ((440, 0), (480, 0), (480, 900))], [40, 40]),  # the DNR begins a new line on the way
        ([((400, 900), (400, 0), (440, 0), (440, 900)), ((437, 0), (555, 23), (555, 900))], [40]),  # and one forks off at 11 degrees
        ([((400, 0), (500, 0), (500, 900)), ((450, -300), (450, 300))], [100]),  # the other one only crosses
        ([((300, 0), (400, 0), (400, 900)), ((360, -900), (360, 0), (400, 0), (400, -900))], [100, 40]),
        ([((0, 0), (500, 0)), ((300, 0), (312, 0), (312, 900))], [500]),  # a junction on a closed stretch
        ([((400, 0), (500, 0)), ((500, 0), (618, 23), (618, 900))], [100]),  # a fork at 11 degrees where one ends
        ([((400, 0), (409, 0), (409, 900))], []),  # a junction
        ([((400, 900), (400, 0), (424, 0), (424, 900))], []),  # a longer one, near this trail for 34 m, but along it for 24
        ([((100, 0), (120, 0), (120, 900)), ((600, 0), (620, 0), (620, 900))], []),  # two of them
        ([((400, 900), (400, 0), (418, 0), (418, 900)), ((432, 900), (432, 0), (450, 0), (450, 900))], []),  # close together
        ([((400, 900), (400, 0), (420, 0), (420, 900)), ((420, 900), (420, 0), (440, 0), (440, 900))], []),  # and side by side
        ([((500, 0), (618, 23), (618, 900))], []),  # a fork at 11 degrees
        ([((400, 900), (400, 15), (500, 15), (500, 900))], []),  # another path beside it
        ([((200, -300), (800, 300))], []),
    ],
)
def test_a_closure_of_another_trail_is_on_the_path_that_both_share(hike, drawn_by, theirs, metres):
    """And only there. The DNR lists this trail itself as open: the more careful of the two counts."""
    shut = [dnr("B", *points, number=k, **CLOSED) for k, points in enumerate(theirs, 5)]
    if drawn_by == "the DNR":
        found = hike({"dnr": ["A"]}, [dnr("A", (0, 0), (1000, 0))], closures=shut)
    else:
        found = hike({"osm": ["A"]}, osm=[way(1, (0, 0), (1000, 0), name="A")], closures=shut)
    access, sections = found["access"], found["_sections"]
    assert [to_metres(s["geometry"]).length for s in sections] == pytest.approx(metres, abs=2)  # a metre at each end
    if metres:
        assert (access["status"], access["sections_placed"], access["notes"]) == ("partly_closed", True, ["Bridge out"])
        shut = shapely.union_all([to_metres(s["geometry"]) for s in sections], grid_size=0.1).length
        assert access["closed_miles"] == pytest.approx(shut / 1609.344, abs=0.006) and access["as_of"] == "2026-01-01"
        assert {(s["kind"], s["status"], s["note"], s["on_route"]) for s in sections} == {("closed", "Temporarily Closed", "Bridge out", True)}
        assert all(to_metres(found["geometry"]).buffer(0.5).covers(to_metres(s["geometry"])) for s in sections)
    else:
        assert access["status"] == ("no_closure_listed" if drawn_by == "the DNR" else "unknown") and access["sections_placed"] is None


def test_a_closure_at_the_very_limit_counts_in_every_direction():
    # The outline of a slanting line can be drawn a hair further out than the distance says. What it touches counts.
    build = Build.__new__(Build)
    build.dnr, build.reroutes, build.undrawn, build.stands_for = [], [], [], {}
    build.dnr_tree, build.retrieved = shapely.STRtree([]), {"dnr_closures": "2026-01-01"}
    closed = {"OBJECTID": 1, "HikingName": "B", **CLOSED}
    beyond = 0
    for degrees in range(0, 180, 5):
        whole = shapely.affinity.rotate(shapely.LineString([ORIGIN, (ORIGIN.x + 2000, ORIGIN.y)]), degrees, origin=ORIGIN)
        corners = shapely.get_coordinates(whole.buffer(module.NEAR))
        beside = max((shapely.LineString(x) for x in pairwise(corners)), key=lambda x: x.length)
        beyond += not shapely.dwithin(whole, beside, module.NEAR)
        build.closures = [{"p": closed, "g": beside}]
        access, sections = build._access(whole, 1.24, [], [], {"A"}, build._listed({"dnr": ["A"]}, whole))
        assert len(sections) == 1 and access["status"] != "unknown", degrees
    assert beyond  # or this shows nothing


def test_a_closure_that_only_the_trail_layer_lists(hike):
    osm, closed = [way(1, (0, 9), (3000, 9), name="Grade")], dnr("B", (0, 0), (1000, 0), **CLOSED)
    found = hike({"osm": ["Grade"]}, [closed], osm)["access"]
    assert found["status"] == "partly_closed" and found["notes"] == ["Bridge out"]
    # The DNR has it by mistake, and a person said so.
    kept = hike({"dnr": ["B"], "leave_out": [{"id": "{B (0, 0)}", "why": "stray"}]}, [closed, dnr("B", (0, 90), (3000, 90), number=2)])
    assert kept["access"]["status"] == "no_closure_listed"


def test_a_path_for_customers_does_not_confirm_a_trail(hike):
    trails = [dnr("A", (0, 0), (3000, 0))]
    found = hike({"dnr": ["A"]}, trails, [way(1, (0, 0), (3000, 0), access="customers")])
    assert found["confidence"] == "needs_review" and "1.9 mi of this trail is not open to everyone" in found["issues"][0]
    beside = [way(1, (0, 0), (3000, 0), access="private"), way(2, (0, 9), (3000, 9))]
    assert hike({"dnr": ["A"]}, trails, beside)["confidence"] == "sources_agree"


def square(x, y, wide, high):
    return shapely.Polygon(line((x, y), (x + wide, y), (x + wide, y + high), (x, y + high))).wkt


def test_a_park_that_becomes_private(hike):
    # Most of the path is outside, so no share of it can decide.
    osm = [way(1, (0, 0), (1800, 0), name="A"), way(2, (0, 5000), (900, 5000), name="A", foot="yes")]

    def built(definition, access="private"):
        park = {"id": "way/9", "tags": {"name": "P", "access": access}, "area": square(-50, -500, 550, 1000)}
        return hike(definition, osm=osm, parks=[park])["trail_miles"]

    assert built({"park": "way/9"}, "yes") == pytest.approx(520 / 1609.344, abs=0.01)
    with pytest.raises(IndexError):  # it is left out
        built({"park": "way/9"})
    assert built({"osm": ["A"]}, "yes") == pytest.approx(2700 / 1609.344, abs=0.01)
    assert built({"osm": ["A"]}) == pytest.approx((1300 + 900) / 1609.344, abs=0.01)


def test_the_paths_without_a_name_in_an_outline(hike):
    osm = [
        way(1, (-2000, 0), (400, 0)),  # cut at the edge
        way(2, (405, 0), (405, 400), highway="footway"),  # a gap of five metres
        way(3, (-400, 300), (300, 300)),  # does not meet the others
        way(4, (0, 0), (0, -400), name="Deer Trail"),
        way(5, (100, 0), (100, -400), highway="track"),
        way(6, (200, 0), (200, -400), foot="no"),
        way(7, (300, 0), (300, -400), snowmobile="designated"),
    ]
    found = hike({"paths": square(-500, -500, 1000, 1000)}, osm=osm)
    assert found["trail_miles"] == pytest.approx((900 + 405) / 1609.344, abs=0.01)
    assert found["confidence"] == "unverified" and found["shape"] == "one_way" and not found["issues"]
    for x in (3000, 399.999):  # nothing is left there, or a speck
        with pytest.raises(IndexError):
            hike({"paths": square(x, -200, 1000, 1000)}, osm=osm[:1])


def test_a_hike_through_given_points(hike):
    osm = [
        way(1, (0, 0), (1000, 0), name="Shore Trail"),
        way(2, (1000, 0), (1000, 1000), highway="track"),
        way(3, (1000, 1000), (0, 1000)),
        way(4, (0, 1000), (0, 0), name="Hill Trail"),
        way(5, (0, 0), (1000, 1000), foot="no"),
        way(6, (1000, 0), (3000, 0), name="Shore Trail"),
    ]
    around = {"through": line((0, 0), (1000, 500), (0, 1000), (0, 0)), "miles": 2.49}
    found = hike(around, osm=osm)
    assert found["shape"] == "loop" and found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01)
    assert found["road_miles"] == 0 and not found["issues"] and found["confidence"] == "unverified"
    # It says so when the map has changed, and does not take another way in silence.
    longer = hike({**around, "miles": 2.3}, osm=osm)
    assert longer["issues"] == ["The way through the chosen points measures 2.49 mi, and was 2.30 mi when they were chosen"]
    assert len(hike(around, osm=[t for t in osm if t["id"] != 3])["issues"]) == 1
    with pytest.raises(IndexError):  # the trail is gone
        hike(around, osm=[t for t in osm if t["id"] != 2])


def test_a_hike_through_given_points_takes_a_road_only_when_it_says_so(hike):
    osm = [way(1, (0, 0), (1000, 0)), way(2, (1400, 0), (2400, 0))]
    street = way(3, (1000, 0), (1400, 0), highway="residential", name="Pine Street")
    definition = {"through": line((0, 0), (2400, 0)), "miles": 1.49}
    with pytest.raises(IndexError):
        hike(definition, osm=osm, beside=[street])
    for more in ({"beside": [street]}, {"streets": [street]}):  # next to a trail with a name, and any other one
        found = hike({**definition, "on_roads": True}, osm=osm, **more)
        assert found["trail_miles"] == 1.49 and found["road_miles"] == pytest.approx(400 / 1609.344, abs=0.01)
    private = {**street, "tags": {**street["tags"], "access": "private"}}
    with pytest.raises(IndexError):
        hike({**definition, "on_roads": True}, osm=osm, beside=[private])


def test_a_hike_through_given_points_takes_the_ways_it_names(hike):
    osm = [way(1, (0, 0), (1000, 0)), way(2, (1400, 0), (2400, 0))]
    definition = {"through": line((0, 0), (2400, 0)), "miles": 1.49, "also_on": [3]}
    drive = way(3, (1000, 0), (1400, 0), highway="service", service="driveway")
    found = hike(definition, osm=osm, asked=[drive])
    assert found["road_miles"] == pytest.approx(400 / 1609.344, abs=0.01) and found["confidence"] == "unverified"
    # A path that OpenStreetMap does not call open needs a person who knows better.
    private = way(3, (1000, 0), (1400, 0), access="private")
    found = hike(definition, osm=[*osm, private], asked=[private])
    assert found["issues"] == ["OpenStreetMap says that 0.2 mi of this trail is not open to everyone"]
    assert found["confidence"] == "needs_review" and found["access"]["barred"] and not found["road_miles"]
    with pytest.raises(IndexError):  # the way is gone
        hike(definition, osm=osm)


def test_a_stretch_that_only_a_survey_shows_needs_review(hike, tmp_path):
    osm = [way(1, (0, 0), (1000, 0)), way(2, (1400, 0), (2400, 0))]
    drawn = {"type": "Feature", "properties": {"name": "west"}, "geometry": {"type": "LineString", "coordinates": line((1004, 0), (1200, 50), (1395, 0))}}
    about = {"owner": "Survey", "title": "laser scan", "dated": "May 2018", "accuracy": 5, "source": "https://example.org/scan"}
    (tmp_path / "surveys").mkdir()
    (tmp_path / "surveys/s.geojson").write_text(json.dumps({**about, "features": [drawn]}))
    definition = {"through": line((0, 0), (2400, 0)), "miles": 1.49}
    with pytest.raises(IndexError):  # only a hike that asks for it goes there
        hike(definition, osm=osm)
    found = hike({**definition, "drawn": "s"}, osm=osm)
    drawn_from = "It is drawn from the Survey's laser scan of May 2018, to within 5 m"
    assert found["issues"] == [f"OpenStreetMap does not show 0.3 mi of this trail as a path. {drawn_from}"]
    assert found["confidence"] == "needs_review" and found["shape"] == "one_way" and found["road_miles"] == 0
    (stretch,) = found["from_map"]
    assert (stretch["map"], stretch["url"], stretch["accuracy_m"]) == ("Survey, laser scan, May 2018", "https://example.org/scan", 5)
    assert stretch["miles"] == 0.25 and len(stretch["line"]) == 3 and found["sources"] == ["OpenStreetMap"]
    # Who approved the very same line when it was mapped has not approved this.
    same = {"through": line((1004, 0), (1200, 50), (1395, 0)), "miles": 0.25}
    mapped, surveyed = hike(same, osm=[way(3, (1004, 0), (1200, 50), (1395, 0))]), hike({**same, "drawn": "s"}, osm=osm)
    assert mapped["geometry"].equals(surveyed["geometry"]) and mapped["access"] == surveyed["access"]
    assert not mapped["issues"] and mapped["digest"] != surveyed["digest"]
    # The points along it do not cut it, and a trail that is all from the survey does not name OpenStreetMap as its source.
    found = hike({"through": line((1004, 0), (1200, 50), (1395, 0)), "miles": 0.25, "drawn": "s"}, osm=osm)
    assert found["sources"] == ["Survey"] and [m["miles"] for m in found["from_map"]] == [0.25]


def test_an_agency_can_confirm_a_hike_through_given_points(hike):
    osm = [way(1, (0, 0), (3000, 0), name="Shore Trail")]
    found = hike({"through": line((500, 0), (1500, 0)), "miles": 0.62}, [dnr("Shore Trail", (0, 5), (3000, 5))], osm)
    assert found["confidence"] == "sources_agree" and found["sources"] == ["OpenStreetMap", "Michigan DNR"]
    shut = dnr("Shore Trail", (900, 5), (1100, 5), number=3, **CLOSED)
    assert hike({"through": line((500, 0), (1500, 0)), "miles": 0.62}, osm=osm, closures=[shut])["access"]["status"] == "partly_closed"
    assert hike({"through": line((2000, 0), (2900, 0)), "miles": 0.56}, osm=osm, closures=[shut])["access"]["status"] != "partly_closed"


def test_a_hike_through_given_points_keeps_off_a_cycle_track_with_a_path_beside_it(hike):
    osm = [way(1, (0, 0), (1000, 0)), way(2, (1000, 0), (1020, 60), (1980, 60), (2000, 0)), way(4, (2000, 0), (3000, 0))]
    track = way(3, (1000, 0), (2000, 0), highway="cycleway", foot="use_sidepath")
    street = way(5, (1000, 0), (2000, 0), highway="residential", foot="use_sidepath")
    walk = {"through": line((0, 0), (3000, 0))}
    beside = pytest.approx((2960 + 2 * 4000**0.5) / 1609.344, abs=0.01)
    assert hike({**walk, "miles": 1.92}, osm=[*osm, track])["trail_miles"] == beside
    assert hike({**walk, "miles": 1.92, "on_roads": True}, osm=[*osm, track])["trail_miles"] == beside
    # A street like that has a sidewalk, and a hike can still name the track.
    assert hike({**walk, "miles": 1.86, "on_roads": True}, osm=osm, streets=[street])["trail_miles"] == 1.86
    assert hike({**walk, "miles": 1.86, "also_on": [3]}, osm=[*osm, track], asked=[track])["trail_miles"] == 1.86


def test_a_hike_through_given_points_has_the_notices_for_the_trails_it_follows(hike):
    osm = [way(1, (0, 0), (3000, 0), name="Shore Trail")]
    walk = {"through": line((500, 0), (1500, 0)), "miles": 0.62}
    status = {"OpenClosedStatusNonmotor": "Temporary Reroute", "PublicComments": "Use the road"}
    trail, across = dnr("Shore Trail", (0, 5), (3000, 5)), dnr("Hill Trail", (900, -900), (900, 900), number=2)
    moved = dnr("Shore Trail", (900, 5), (1100, 5), number=3, **status)
    for trails in ([], [trail, across]):
        found = hike(walk, trails, osm, reroutes=[moved])["access"]
        assert found["status"] == "rerouted" and found["notes"] == ["Use the road"]
    # Not one further along the trail, nor one for a trail that it only crosses.
    for other in (dnr("Shore Trail", (2000, 5), (2200, 5), number=3, **status), dnr("Hill Trail", (900, 200), (900, 900), number=3, **status)):
        assert hike(walk, [trail, across], osm, reroutes=[other])["access"]["status"] == "unknown"
    # A closed leg of the trail that this one follows counts where the two meet. One of the trail that it crosses does not.
    for name, said in (("Shore Trail", "partly_closed"), ("Hill Trail", "unknown")):
        leg = dnr(name, (1000, 20), (1000, 400), number=4, **CLOSED)
        assert hike(walk, [trail, across], osm, closures=[leg])["access"]["status"] == said
    # What the DNR lists without a line can be anywhere on the trail.
    for name, said in (("Shore Trail", "partly_closed"), ("Hill Trail", "unknown")):
        lost = {**dnr(name, (0, 0), (1, 0), number=4, **CLOSED), "geometry": None}
        assert hike(walk, [trail, across], osm, closures=[lost])["access"]["status"] == said


def test_a_hike_through_given_points_that_follows_a_long_trail_for_a_little_way(hike):
    osm = [way(1, (0, 0), (100, 0)), way(2, (100, 0), (100, 900))]
    walk = {"through": line((0, 0), (100, 900)), "miles": 0.62}
    trail = dnr("Shore Trail", (-1500, 5), (1500, 5))
    status = {"OpenClosedStatusNonmotor": "Temporary Reroute", "PublicComments": "Use the road"}
    lost = {**dnr("Shore Trail", (0, 0), (1, 0), number=4, **CLOSED), "geometry": None}
    assert hike(walk, [trail], osm, closures=[lost])["access"]["status"] == "partly_closed"
    moved = dnr("Shore Trail", (-300, 20), (-10, 20), number=3, **status)
    assert hike(walk, [trail], osm, reroutes=[moved])["access"]["status"] == "rerouted"
    # A short line that crosses it is not a trail that it follows, however near all of that is.
    across = dnr("Hill Trail", (80, 500), (120, 500), number=2)
    lost = {**dnr("Hill Trail", (0, 0), (1, 0), number=4, **CLOSED), "geometry": None}
    assert hike(walk, [across], osm, closures=[lost])["access"]["status"] == "unknown"


def test_a_private_way_is_no_gap_for_a_hike_through_given_points(hike):
    osm = [way(1, (0, 0), (1000, 0)), way(2, (1006, 0), (2000, 0))]
    walk, private = {"through": line((0, 0), (2000, 0)), "miles": 1.24}, way(3, (1000, 0), (1006, 0), access="private")
    assert hike(walk, osm=osm)["trail_miles"] == 1.24
    for more in ({"osm": [*osm, private]}, {"osm": osm, "beside": [private]}, {"osm": osm, "crossings": [private]}):
        with pytest.raises(IndexError):
            hike(walk, **more)
    # It is told when the hike names it.
    assert hike({**walk, "also_on": [3]}, osm=[*osm, private], asked=[private])["access"]["barred"]


def test_a_way_that_a_hike_names_is_taken_on_both_sides_of_a_private_park(hike):
    osm = [way(1, (0, 0), (500, 0)), way(2, (2500, 0), (3000, 0))]
    drive = way(3, (500, 0), (2500, 0), highway="service", service="driveway")
    park = {"id": "way/9", "tags": {"name": "P", "access": "private"}, "area": square(1000, -100, 500, 200)}
    found = hike({"through": line((0, 0), (3000, 0)), "miles": 1.86, "also_on": [3]}, osm=osm, asked=[drive], parks=[park])
    assert (found["trail_miles"], found["road_miles"]) == (1.86, 1.24)
    assert found["issues"] == ["OpenStreetMap says that 0.3 mi of this trail is not open to everyone"]


def test_a_trail_that_may_be_private_says_so(hike):
    osm, why = [way(1, (-2000, 0), (400, 0))], "Nobody knows whose land this is"
    plain, marked = (hike({"paths": square(-2500, -500, 3000, 1000), **more}, osm=osm) for more in ({}, {"may_be_private": why}))
    assert plain["may_be_private"] is None and marked["may_be_private"] == why
    # It says nothing about the route, so an approval stays, and it is no fault that somebody could settle.
    assert plain["digest"] == marked["digest"] and plain["confidence"] == marked["confidence"] and not marked["issues"]
    said = [report([h], [], {"name": "R"}) for h in (plain, marked)]
    assert "May be private" not in said[0] and f"  - May be private: {why}\n" in said[1]


@pytest.mark.parametrize("access", ["yes", "private"])
def test_a_crossing_in_a_private_park_does_not_close_a_gap(hike, access):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1042, 0), (2000, 0))]
    park = {"id": "way/9", "tags": {"name": "P", "access": access}, "area": square(900, -500, 300, 1000)}
    away = [way(2, (0, 400), (900, 400))]
    found = hike({"dnr": ["A"]}, trails, away, [way(1, (1000, 0), (1042, 0))], parks=[park])
    assert bool(found["links"]) == (access == "yes")


def test_a_path_that_touches_a_private_park_stays_open(hike):
    park = {"id": "way/9", "tags": {"name": "P", "access": "private"}, "area": square(400, -2, 8, 500)}
    assert hike({"osm": ["A"]}, osm=[way(1, (0, 0), (1000, 0), name="A")], parks=[park])["shape"] == "one_way"


def test_short_ways_through_a_private_park_are_private(hike):
    # Each is shorter than the gap that may be closed, but not all of them together.
    steps = [way(n + 2, (500 + 8 * n, 0), (508 + 8 * n, 0), name="A") for n in range(5)]
    osm = [way(1, (0, 0), (500, 0), name="A"), *steps, way(9, (540, 0), (1000, 0), name="A")]
    park = {"id": "way/9", "tags": {"name": "P", "access": "private"}, "area": square(500, -50, 40, 100)}
    assert hike({"osm": ["A"]}, osm=osm)["shape"] == "one_way"
    found = hike({"osm": ["A"]}, osm=osm, parks=[park])
    assert found["shape"] == "disconnected" and found["trail_miles"] == pytest.approx(960 / 1609.344, abs=0.005)


def test_a_path_along_the_edge_of_a_private_park_is_outside(hike):
    steps = [way(n + 2, (400 + 8 * n, 0), (408 + 8 * n, 0), name="A") for n in range(5)]
    osm = [way(1, (0, 0), (400, 0), name="A"), *steps, way(9, (440, 0), (900, 0), name="A")]
    park = {"id": "way/9", "tags": {"name": "P", "access": "private"}, "area": square(400, -0.1, 40, 100)}  # as far as rounding goes
    found = hike({"osm": ["A"]}, osm=osm, parks=[park])
    assert found["shape"] == "one_way" and found["trail_miles"] == pytest.approx(900 / 1609.344, abs=0.005)


@pytest.mark.parametrize("definition", [{"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}, {"osm": ["A"]}])
def test_a_private_stretch_does_not_come_back_as_a_link(hike, definition):
    def built(**tags):
        osm = [way(n, (x, 0), (y, 0), name="A", **t) for n, x, y, t in ((1, 0, 400, {}), (2, 400, 480, tags), (3, 480, 1000, {}))]
        return hike(definition, [dnr("A", (0, 0), (1000, 0))], osm)

    before, after = built(), built(access="private")
    assert before["shape"] == "one_way" and after["shape"] == "disconnected" and not after["links"]
    assert before["digest"] != after["digest"]


def test_an_open_path_that_crosses_a_private_stretch_does_not_open_it(hike):
    osm = [way(1, (0, 0), (400, 0), name="A"), way(2, (400, 0), (480, 0), name="A", access="private"), way(3, (480, 0), (1000, 0), name="A")]
    bridge = way(4, (400, -40), (480, 40), bridge="yes")
    assert not hike({"osm": ["A"]}, [dnr("A", (0, 0), (1000, 0))], [*osm, bridge])["links"]


def test_a_link_may_cross_a_private_path_but_not_follow_it(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1040, 0), (2000, 0)), dnr("B", (1000, 0), (1040, 0), (1040, 900))]

    def links(*osm):
        return [x["source"] for x in hike({"dnr": ["A"]}, trails, [way(1, (0, 400), (900, 400)), *osm])["links"]]

    for end in (0, 200, 300):  # straight across, and at an angle
        assert links(way(2, (1020 - end, -300), (1020 + end, 300), access="private")) == ["agency"]
    steps = [way(n + 3, (1000 + 8 * n, 3), (1008 + 8 * n, 3), access="private") for n in range(5)]
    zigzag = way(8, *((1000 + 5 * n, 8 * (-1) ** n) for n in range(9)), access="private")
    joins = way(8, (1008, -300), (1008, 2), (1032, 2), (1032, 300), access="private")
    assert not links(*steps) and not links(zigzag) and not links(joins)
    assert links(*steps, way(9, (1000, 0), (1000, -3), (1040, -3), (1040, 0))) == ["OpenStreetMap"]


@pytest.mark.parametrize(
    "start, track, linked",
    [(1009, [(991, 0), (1009, 0)], False), (1002, [(998, 0), (1002, 0)], True), (1009, [(1004.5, -300), (1004.5, 300)], True)],
)
def test_the_step_onto_an_open_path_is_not_along_a_private_one(hike, start, track, linked):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1060, 0), (2000, 0))]
    osm = [way(1, (0, 400), (900, 400)), way(2, (start, 0), (1060, 0)), way(3, *track, access="private")]
    assert bool(hike({"dnr": ["A"]}, trails, osm)["links"]) == linked


def test_a_narrow_private_park_is_private_too(hike):
    park = {"id": "way/9", "tags": {"name": "P", "access": "private"}, "area": square(-50, -4, 1100, 8)}
    with pytest.raises(IndexError):  # it is left out
        hike({"osm": ["A"]}, osm=[way(1, (0, 0), (1000, 0), name="A")], parks=[park])


def test_a_winding_hike_beside_a_closure(hike):
    # Most of the hike is near the closure, though little of the closure is near the hike.
    bends = [(x + dx, y) for x in range(0, 120, 30) for dx, y in ((0, 0), (0, 60), (15, 60), (15, 0))]
    osm = [way(1, *bends, (120, 0), name="A")]
    found = hike({"osm": ["A"]}, osm=osm, closures=[dnr("B", (-900, 20), (900, 20), **CLOSED)])
    assert found["access"]["status"] == "partly_closed"


def test_only_the_path_a_closure_is_drawn_on_counts(hike):
    osm = [way(1, (0, 0), (3000, 0), name="A"), way(2, (0, 20), (3000, 20), name="A")]
    access = hike({"osm": ["A"]}, osm=osm, closures=[dnr("B", (0, 0), (3000, 0), **CLOSED)])["access"]
    assert access["sections_placed"] and access["status"] == "partly_closed"
    assert access["closed_miles"] == pytest.approx(3000 / 1609.344, abs=0.02)


@pytest.mark.parametrize("drawn_by", ["OpenStreetMap", "the DNR"])
def test_a_closure_of_nearly_all_of_a_short_hike(hike, drawn_by):
    closed = [dnr("A", (0, 0), (180, 0), number=2, **CLOSED)]
    if drawn_by == "the DNR":
        access = hike({"dnr": ["A"]}, [dnr("A", (0, 0), (188, 0))], closures=closed)["access"]
    else:
        access = hike({"osm": ["A"]}, osm=[way(1, (0, 0), (188, 0), name="A")], closures=closed)["access"]
    assert access["status"] == "closed" and access["closed_miles"] == pytest.approx(0.11, abs=0.01)


def test_a_path_that_becomes_private_cancels_a_review(hike):
    trails, path = [dnr("A", (0, 0), (3000, 0))], ((0, 0), (3000, 0))
    before, after = (hike({"dnr": ["A"]}, trails, [way(1, *path, **tags)]) for tags in ({}, {"access": "private"}))
    assert not before["access"]["barred"] and after["access"]["barred"]
    assert before["digest"] != after["digest"]
    # On OpenStreetMap's own lines the route loses that part.
    drawn = {"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}
    parts = [((0, 0), (2300, 0)), ((2300, 0), (3000, 0))]
    before, after = (
        hike(drawn, trails, [way(1, *parts[0], name="A"), way(2, *parts[1], name="A", **tags)]) for tags in ({}, {"access": "private"})
    )
    assert before["digest"] != after["digest"] and after["trail_miles"] == pytest.approx(2300 / 1609.344, abs=0.01)


def test_contradictions_are_noticed(hike, monkeypatch):
    trails, closed = [dnr("A", (0, 0), (3000, 0))], [dnr("A", (0, 0), (1000, 0), number=2, **CLOSED)]
    real = Build._access

    def forgetful(self, *args):
        access, _ = real(self, *args)
        return access | {"status": "no_closure_listed", "closed_miles": 0.0, "sections_placed": None}, []

    monkeypatch.setattr(Build, "_access", forgetful)
    with pytest.raises(AssertionError, match="lists a closure that the hike does not show"):
        hike({"dnr": ["A"]}, trails, closures=closed)


def test_miles_along_a_road_are_counted(hike):
    trails = [dnr("A", (0, 0), (1609, 0), TrailOnRoad="No"), dnr("A", (1609, 0), (3218, 0), number=2, TrailOnRoad="County Road")]
    assert hike({"dnr": ["A"]}, trails)["road_miles"] == pytest.approx(1, abs=0.03)
    osm = [way(1, (0, 0), (1609, 0), name="A"), way(2, (1609, 0), (3218, 0), name="A", highway="residential")]
    assert hike({"osm": ["A"]}, osm=osm)["road_miles"] == pytest.approx(1, abs=0.03)
    assert hike({"osm": ["A"]}, osm=osm[:1])["road_miles"] == 0


def test_an_informal_stretch_belongs_to_a_named_trail_but_not_to_a_park(hike):
    osm = [way(1, (0, 0), (1000, 0), name="A"), way(2, (1000, 0), (1100, 0), name="A", informal="yes"), way(3, (1100, 0), (3000, 0), name="A")]
    assert hike({"osm": ["A"]}, osm=osm)["shape"] == "one_way"
    park = {"id": "way/9", "tags": {"name": "P"}, "area": shapely.Polygon(line((-50, -500), (3050, -500), (3050, 500), (-50, 500))).wkt}
    paths = [way(1, (0, 0), (2000, 0)), way(2, (0, 100), (0, 400), (900, 400), informal="yes")]
    assert hike({"park": "way/9"}, osm=paths, parks=[park])["trail_miles"] == pytest.approx(2000 / 1609.344, abs=0.01)


def county(length, start=0, **properties):
    shape = {"type": "LineString", "coordinates": line((start, 9), (length, 9))}
    return [{"type": "Feature", "properties": properties, "geometry": shape}]


def test_a_county_can_confirm_a_trail_that_only_openstreetmap_has(hike):
    osm = [way(1, (0, 0), (2000, 0), name="A")]

    alone = hike({"osm": ["A"]}, osm=osm)
    assert (alone["confidence"], alone["sources"], alone["other_source_shows"]) == ("unverified", ["OpenStreetMap"], None)
    whole = hike({"osm": ["A"]}, osm=osm, oakland=county(2000))
    assert (whole["confidence"], whole["sources"]) == ("sources_agree", ["OpenStreetMap", "Oakland County"])
    assert whole["digest"] == alone["digest"]  # it says how far to trust the route, and does not change it
    half = hike({"osm": ["A"]}, osm=osm, oakland=county(1000))
    assert half["confidence"] == "unverified" and half["other_source_shows"] == pytest.approx(0.5, abs=0.03)
    assert hike({"osm": ["A"]}, osm=osm, oakland=county(100))["sources"] == ["OpenStreetMap"]


def test_one_source_must_confirm_a_trail_by_itself(hike):
    osm = [way(1, (0, 0), (2000, 0), name="A")]
    parts = hike({"osm": ["A"]}, osm=osm, oakland=county(800), sheet=line((800, 9), (2000, 9)))
    assert parts["confidence"] == "unverified" and parts["other_source_shows"] == pytest.approx(0.61, abs=0.02)
    assert parts["sources"] == ["OpenStreetMap", "Park Service", "Oakland County"]


def test_a_county_map_outvotes_a_rougher_line_of_the_agency(hike):
    """OpenStreetMap and the DNR draw a trail 100 m apart for half of its length."""
    osm, rough = [way(1, (0, 0), (4000, 0), name="A")], ((0, 0), (2000, 0), (2000, 100), (4000, 100))

    def built(*county, dnr_line=rough, draw="OpenStreetMap", **more):
        shapes = [{"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": line(*points)}} for points in county]
        return hike({"dnr": ["A"], "osm": ["A"], "draw": draw, "near": [-83.43, 45.06, 9]}, [dnr("A", *dnr_line)], osm, **(more or {"oakland": shapes}))

    said = "The agency shows 1.3 mi of this trail where OpenStreetMap does not"
    same = ((0, 9), (4000, 9))
    found = built(same)
    assert found["confidence"] == "sources_agree" and not found["issues"]
    assert found["remarks"] == [f"{said}. This follows OpenStreetMap, as Oakland County's own map does"]
    assert found["trail_miles"] == pytest.approx(4000 / 1609.344, abs=0.01)
    # It has to show all of the trail, and nothing of what only the agency's line has.
    for county in ([], [((0, 9), (3000, 9))], [same, ((2000, 100), (4000, 100))], [rough]):
        assert said in built(*county)["issues"]
    # It says nothing for the agency's line, and a map that is not a county's is not asked.
    assert "OpenStreetMap shows 1.2 mi of this trail where the agency does not" in built(same, draw="agency")["issues"]
    refuge = [{"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": line(*same)}}]
    assert said in built(usfws=refuge)["issues"]


def test_a_county_map_says_nothing_about_what_lies_outside(hike):
    """The two draw it 100 m apart for the last 300 m, which are in the next county, and at a place that the county has."""
    osm, rough = [way(1, (0, 0), (4000, 0), name="A")], dnr("A", (0, 0), (1000, 0), (1100, 100), (1500, 100), (1600, 0), (3700, 0), (3750, 100), (4000, 100))
    named = {"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}
    assert not hike(named, [rough], osm, oakland=county(4000))["issues"]
    assert "The agency shows 0.6 mi" in hike(named, [rough], osm, oakland=county(3700))["issues"][0]


@pytest.mark.parametrize(("y", "off"), [(0, 100), (60, 100), (60, 20), (60, 10)])
def test_a_county_map_does_not_dismiss_a_branch(hike, y, off):
    """The agency has a dead end beside its line of the trail, whether that line is rough or not."""
    osm = [way(1, (0, 0), (4000, 0), name="A")]
    main, branch = dnr("A", (0, y), (4000, y)), dnr("A", (1000, y), (1000, y + off), (1700, y + off), number=2)
    named = {"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}
    assert not hike(named, [main], osm, oakland=county(4000))["issues"]
    assert "The agency shows" in hike(named, [main, branch], osm, oakland=county(4000))["issues"][0]


@pytest.mark.parametrize(("off", "settled"), [(190, True), (210, False)])
def test_a_line_far_from_the_trail_is_not_a_rough_one(hike, off, settled):
    osm, far = [way(1, (0, 0), (4000, 0), name="A")], dnr("A", (0, 0), (2000, 0), (2400, off), (4000, off))
    found = hike({"dnr": ["A"], "osm": ["A"], "draw": "OpenStreetMap"}, [far], osm, oakland=county(4000))
    assert bool(found["issues"]) is not settled


def test_almost_enough_is_not_enough(hike):
    found = hike({"osm": ["A"]}, osm=[way(1, (0, 0), (5225, 0), name="A")], oakland=county(4675))  # 188 of 209 points
    assert found["_shown"] == pytest.approx(188 / 209) and found["other_source_shows"] == 0.9
    assert found["confidence"] == "unverified"


def test_a_closure_that_comes_back_every_year_is_told(hike):
    osm, text = [way(1, (0, 0), (2000, 0), name="A")], "Closed in the fall."
    found, far = (hike({"osm": ["A"]}, osm=osm, usfws=county(end, start, SEASONALDESC=text)) for start, end in ((0, 2000), (3000, 5000)))
    assert found["access"]["notes"] == [f"U.S. Fish and Wildlife Service: {text}"] and not far["access"]["notes"]
    assert found["digest"] != hike({"osm": ["A"]}, osm=osm, usfws=county(2000))["digest"]


def test_a_map_sheet_confirms_a_trail_only_when_it_is_close_enough(hike):
    osm = [way(1, (0, 0), (2000, 0), name="A")]
    close = hike({"osm": ["A"]}, osm=osm, sheet=line((0, 20), (2000, 20)))
    assert (close["confidence"], close["sources"], close["remarks"]) == ("sources_agree", ["OpenStreetMap", "Park Service"], [])
    coarse = hike({"osm": ["A"]}, osm=osm, sheet=line((0, 80), (2000, 80)))
    assert (coarse["confidence"], coarse["sources"]) == ("unverified", ["OpenStreetMap"])
    assert coarse["remarks"] == ["The Park Service's map shows a trail along this one, within 100 m (a millimetre on the map)"]
    assert not hike({"osm": ["A"]}, osm=osm, sheet=line((0, 120), (2000, 120)))["remarks"]


def test_one_name_for_several_trails_of_a_place(hike):
    trails = [dnr("A", (0, 0), (1000, 0)), dnr("A", (0, 700), (1000, 700))]
    for definition in ({}, {"several": False}):
        assert hike({"dnr": ["A"], **definition}, trails)["confidence"] == "needs_review"
    found = hike({"dnr": ["A"], "several": True}, trails)
    assert found["shape"] == "disconnected" and found["circuit_miles"] is None  # the app relies on it
    assert found["confidence"] == "unverified" and not found["issues"]
    assert found["remarks"] == ["The trails of this place form 2 separate parts, up to 700 m apart"]


def test_the_paths_that_a_map_sheet_shows_around_a_place(hike):
    osm = [
        way(1, (0, 0), (2000, 0)),
        way(2, (2000, 0), (2000, 900), highway="track", name="Old Road"),
        way(3, (0, 0), (0, 900)),  # not on the map
        way(4, (0, 9), (900, 9), access="private"),
        way(5, (0, 12), (900, 12), highway="residential"),
    ]
    here = {"sheet": "p", "near": [-83.43, 45.06, 3]}
    found = hike(here, osm=osm, sheet=line((0, 0), (2000, 0), (2000, 900)))
    assert found["trail_miles"] == pytest.approx(2900 / 1609.344, abs=0.01)
    assert found["confidence"] == "sources_agree" and found["shape"] == "one_way"
    longer = hike(here, osm=osm, sheet=line((0, 0), (2000, 0), (2000, 2500)))
    assert "The agency shows 1.0 mi of this trail where OpenStreetMap does not" in longer["issues"]


NORTH = {"dnr": ["A"], "picture": "p", "trail": "North Trail"}
PATHS = [dnr("A", (0, 0), (2000, 0), number=1), dnr("A", (2000, 0), (2000, 900), number=2), dnr("A", (0, 0), (0, -3000), number=3)]
DRAWN = [("North Trail", line((0, 60), (1940, 60), (1940, 900))), ("South Trail", line((0, 0), (0, -3000)))]


def test_a_picture_tells_which_of_the_paths_with_one_name_a_trail_takes(hike):
    found = hike(NORTH, PATHS, picture=DRAWN)
    assert found["trail_miles"] == pytest.approx(2900 / 1609.344, abs=0.01) and found["shape"] == "one_way"
    # The agency's lines draw it, and not the picture.
    drawn = shapely.LineString(line((0, 0), (2000, 0), (2000, 900)))
    assert shapely.hausdorff_distance(to_metres(found["geometry"]), to_metres(drawn), densify=0.01) < 1
    assert not found["issues"] and found["remarks"] == [
        "Which paths this trail takes is from the Michigan DNR's map of August 2002. It may have changed since"
    ]


def test_a_picture_confirms_no_route(hike):
    exact = [("North Trail", line((0, 0), (2000, 0), (2000, 900)))]
    for definition, trails, osm in ((NORTH, PATHS, ()), ({"osm": ["A"]}, (), [way(1, (0, 0), (2000, 0), name="A")])):
        found = hike(definition, trails, osm=osm, picture=exact)
        assert found["confidence"] == "unverified" and len(found["sources"]) == 1
    osm = [way(1, (0, 0), (2000, 0), (2000, 900))]
    assert hike(NORTH, PATHS, osm=osm, picture=DRAWN)["confidence"] == "sources_agree"


def test_a_picture_that_the_paths_do_not_fit_needs_review(hike):
    longer = [("North Trail", line((0, 60), (1940, 60), (1940, 1500)))]
    found = hike(NORTH, PATHS, picture=longer)
    assert found["confidence"] == "needs_review"
    assert found["issues"] == ["0.3 mi of this trail is more than 100 m from where the Michigan DNR's map of August 2002 draws it"]


def test_a_hole_that_a_picture_leads_over_is_reported(hike):
    paths = [dnr("A", (0, 0), (900, 0)), dnr("A", (1050, 0), (2000, 0))]
    found = hike(NORTH, paths, picture=[("North Trail", line((0, 30), (2000, 30)))])
    assert found["shape"] == "disconnected" and found["issues"] == ["The lines form 2 separate pieces, up to 150 m apart"]


def test_closures_of_other_paths_with_the_same_name_are_not_on_a_pictured_trail(hike):
    shut = {"OpenClosedStatusNonmotor": "Temporarily Closed"}
    south, crossing = dnr("A", (0, 0), (0, -3000), number=3, **shut), dnr("A", (1000, -400), (1000, 400), number=4, **shut)
    for closure in (south, crossing):
        found = hike(NORTH, PATHS, closures=[closure], picture=DRAWN)
        assert (found["access"]["status"], found["access"]["closed_miles"]) == ("no_closure_listed", 0)
    assert hike(NORTH | {"trail": "South Trail"}, PATHS, closures=[south], picture=DRAWN)["access"]["status"] == "closed"
    # The DNR can also list it only with the trail's own lines.
    found = hike(NORTH, [*PATHS[:2], south], picture=DRAWN)
    assert (found["access"]["status"], found["access"]["sections_placed"]) == ("no_closure_listed", None)
    # One that is on the trail for only a part of its length, and one of a whole segment that the trail uses.
    for closure in (dnr("A", (1900, 0), (2000, 0), (2600, 0), number=5, **shut), dnr("A", (2000, 0), (2000, 900), number=2, **shut)):
        found = hike(NORTH, PATHS, closures=[closure], picture=DRAWN)
        assert found["access"]["status"] == "partly_closed" and found["access"]["closed_miles"] > 0.05


@pytest.mark.parametrize(("off", "on"), [(0, 40), (0, 8), (4, 60)])
def test_a_closure_that_covers_only_the_end_of_a_pictured_trail_counts(hike, off, on):
    shut = dnr("A", (2000 + off, 900 - on), (2000 + off, 900), (2900, 900), number=5, OpenClosedStatusNonmotor="Temporarily Closed")
    access = hike(NORTH, [*PATHS, dnr("A", (2000, 900), (2900, 900), number=4)], closures=[shut], picture=DRAWN)["access"]
    assert access["status"] == "partly_closed" and access["closed_miles"] >= round(on / 1609.344, 2)


def test_a_small_gap_in_the_lines_is_not_drawn(hike):
    paths = [dnr("A", (0, 0), (1000, 0)), dnr("A", (1008, 0), (2000, 0), (2000, 900))]
    found = hike(NORTH, paths, picture=DRAWN)
    assert found["shape"] == "one_way" and not to_metres(found["geometry"]).dwithin(shapely.Point(ORIGIN.x + 1004, ORIGIN.y), 3.5)


def test_a_closure_of_another_trail_on_a_short_stretch_of_a_pictured_trail_counts(hike):
    theirs = ((1200, 900), (1200, 4), (1235, 4), (1235, 900))
    found = hike(NORTH, PATHS, closures=[dnr("Z", *theirs, number=5, **CLOSED)], picture=DRAWN)
    assert found["access"]["status"] == "partly_closed" and found["access"]["sections_placed"]
    assert [to_metres(s["geometry"]).length for s in found["_sections"]] == pytest.approx([35], abs=2)


def test_a_closed_link_of_a_pictured_trail_counts(hike):
    """The drawing of the side path begins 80 m from the trail. The closed segment with the same name fills that."""
    side, status = ((1000, 0), (1000, -90)), {"OpenClosedStatusNonmotor": "Temporarily Closed"}
    paths = [dnr("A", (0, 0), (2000, 0), number=1), dnr("A", *side, number=2), dnr("A", (1000, -90), (1000, -900), number=3)]
    drawn = [("North Trail", line((0, 30), (2000, 30))), ("North Trail", line((1000, -80), (1000, -900)))]
    found = hike(NORTH, paths, closures=[dnr("A", *side, number=2, **status)], picture=drawn)
    assert found["trail_miles"] == pytest.approx(2900 / 1609.344, abs=0.01) and [x["source"] for x in found["links"]] == ["agency"]
    assert found["access"]["status"] == "partly_closed" and found["access"]["closed_miles"] == pytest.approx(90 / 1609.344, abs=0.01)


def test_a_closure_without_a_line_counts_for_every_trail_of_a_picture(hike):
    lost = dnr("A", (0, 0), (9, 0), OpenClosedStatusNonmotor="Temporarily Closed") | {"geometry": None}
    found = hike(NORTH, PATHS, closures=[lost], picture=DRAWN)["access"]
    assert found["status"] == "partly_closed" and found["sections_placed"] is False


def test_a_pictured_trail_is_gone_when_the_agency_lists_it_no_more(hike, tmp_path):
    with pytest.raises(IndexError):  # no hike was built
        hike(NORTH | {"osm": ["A"]}, [dnr("B", (0, 0), (2000, 0))], osm=[way(1, (0, 0), (2000, 0), name="A")], picture=DRAWN)
    assert module.Build(tmp_path, "r").run() == []


# The agency's line and OpenStreetMap's go around a lake on two sides, 600 m apart. A map shows one of them.
WEST = ((0, 0), (1000, 0), (1000, 600), (2000, 600), (2000, 0), (3000, 0))
EAST = ((0, 0), (1000, 0), (1000, -600), (2000, -600), (2000, 0), (3000, 0))
LAKE = {"dnr": ["A"], "osm": ["A"], "near": [-83.43, 45.06, 5], "picture": "p", "trail": "Lake Trail"}


@pytest.mark.parametrize(("draw", "drawn", "has", "lacks"), [("OpenStreetMap", EAST, "The agency", "OpenStreetMap"), ("agency", WEST, "OpenStreetMap", "the agency")])
def test_a_map_settles_where_two_sources_disagree(hike, draw, drawn, has, lacks):
    trails, osm = [dnr("A", *WEST)], [way(1, *EAST, name="A")]
    other = WEST if drawn == EAST else EAST

    def shown(points, off=20):
        return hike(LAKE | {"draw": draw}, trails, osm, picture=[("Lake Trail", line(*((x, y + off) for x, y in points)))])

    found, said = shown(drawn), f"{has} shows 1.3 mi of this trail where {lacks} does not"
    # The route is that of the source, and the label is not better for the map.
    assert shapely.hausdorff_distance(to_metres(found["geometry"]), to_metres(shapely.LineString(line(*drawn))), densify=0.01) < 1
    assert found["confidence"] == "unverified" and not found["issues"]
    assert found["remarks"] == [f"{said}. This follows {lacks}, as the Michigan DNR's map of August 2002 does"]
    straight = ((0, 0), (3000, 0))
    for points in (other, straight):  # it shows the other one, or neither
        assert said in shown(points)["issues"]
    # A map that is good to within 30 m says nothing about a line 40 m from it. Those within 25 m are the same.
    assert said in shown(drawn, off=40)["issues"] and not shown(drawn, off=28)["issues"]


def test_each_page_of_a_map_is_as_good_as_itself(hike):
    """The map is good to within 30 m where nothing else is said. The trail is on two pages, and drawn 40 m off on the second."""
    first = ("Lake Trail", line(*WEST[:3]))
    for off, page, settled in ((40, {"accuracy": 45}, True), (40, {"accuracy": 35}, False), (40, {}, False), (20, {"accuracy": 5}, True)):
        second = ("Lake Trail", line(*((x, y + off) for x, y in WEST[2:])), page)
        found = hike(LAKE | {"draw": "agency"}, [dnr("A", *WEST)], [way(1, *EAST, name="A")], picture=[first, second])
        assert bool(found["issues"]) is not settled
    # That the second page is worse does not make the first one so.
    second = ("Lake Trail", line(*((x, y + 40) for x, y in WEST[2:])), {"accuracy": 45})
    shifted = ("Lake Trail", line(*((x + 40, y) for x, y in WEST[:3])), {"accuracy": 15})
    found = hike(LAKE | {"draw": "agency"}, [dnr("A", *WEST)], [way(1, *EAST, name="A")], picture=[shifted, second])
    assert found["issues"] == ["OpenStreetMap shows 1.3 mi of this trail where the agency does not"]


def test_a_map_that_shows_both_ways_settles_nothing(hike):
    both = [("Lake Trail", line(*EAST)), ("Lake Trail", line(*WEST[1:5]))]
    found = hike(LAKE | {"draw": "OpenStreetMap"}, [dnr("A", *WEST)], [way(1, *EAST, name="A")], picture=both)
    assert "The agency shows 1.3 mi of this trail where OpenStreetMap does not" in found["issues"]


def test_a_branch_that_the_map_shows_is_not_dismissed_on_a_long_trail(hike):
    """OpenStreetMap has half of the trail and a branch. The map has all of it, and the branch."""
    main, wide = ((0, 0), (7000, 0)), LAKE | {"draw": "agency", "near": [-83.43, 45.06, 9]}

    def built(*branches, on_map, half=3500):
        osm = [way(1, (0, 0), (half, 0), name="A")] + [way(i, *b, name="A") for i, b in enumerate(branches, 2)]
        return hike(wide, [dnr("A", *main)], osm, picture=[("Lake Trail", line(*w)) for w in (main, *on_map)])

    branch, short = ((3000, 0), (3000, 500)), [((x, 0), (x, 300)) for x in (1000, 2000)]
    assert "This follows the agency" in built(branch, on_map=[])["remarks"][-1]
    assert built(branch, on_map=[branch])["issues"] == ["OpenStreetMap shows 0.3 mi of this trail where the agency does not"]
    # Two short ones are as much, and more than a tenth of what OpenStreetMap has.
    assert built(*short, on_map=short)["issues"] == ["OpenStreetMap shows 0.3 mi of this trail where the agency does not"]
    # One stretch is enough, however little it is of all that the two differ by.
    far = ((3000, 0), (3000, -1500), (6000, -1500))
    assert built(far, branch, on_map=[branch], half=7000)["issues"] and not built(far, branch, on_map=[], half=7000)["issues"]
    # A spur halfway along it does not make two of it, and neither does a break of up to 100 m where the map is off.
    spur = ((3000, 250), (3075, 250))
    assert built(far, branch, spur, on_map=[branch, spur], half=7000)["issues"]
    assert built(far, branch, on_map=[((3000, 0), (3000, 180)), ((3000, 320), (3000, 500))], half=7000)["issues"]


@pytest.mark.parametrize(("apart", "settled"), [(99.9, False), (100.1, True)])
@pytest.mark.parametrize("turn", [0, 0.05, 0.1])  # a circle drawn with corners is too small in between
def test_a_break_of_exactly_100_m_makes_two_places(hike, tmp_path, apart, settled, turn):
    """It takes all three pieces to be too much, and the last one joins the others."""
    hike({"dnr": ["A"]}, [dnr("A", (0, 0), (3000, 0))])
    x, y = 150 + apart * math.cos(turn), apart * math.sin(turn)  # from the start of one to that of the next
    branch = [[(n * x, 5000 + n * y), (n * x + 150, 5000 + n * y)] for n in (0, 2, 1)]
    mapped, elsewhere = [(0, 0), (9000, 0)], [(0, 90000), (9000, 90000)]
    drawing, other = shapely.MultiLineString([mapped, *branch]), shapely.MultiLineString([*branch, elsewhere])
    assert module.Build(tmp_path, "r")._settled(drawing.buffer(25), shapely.LineString(mapped), other) is settled


def test_a_map_does_not_vouch_for_a_hole_that_openstreetmap_filled(hike):
    trails = [dnr("A", (0, 0), (1000, 0), number=1), dnr("A", (1500, 0), (3000, 0), number=2)]
    osm, map_of = [way(1, (0, 0), (3000, 0), name="A")], [("Lake Trail", line((0, 0), (1000, 0))), ("Lake Trail", line((1500, 0), (3000, 0)))]
    found = hike(LAKE | {"draw": "agency"}, trails, osm, picture=map_of)
    assert found["issues"] == ["OpenStreetMap shows 0.3 mi of this trail where the agency does not"]


@pytest.mark.parametrize("draw", [{}, {"draw": "OpenStreetMap"}, {"draw": "agency"}])
def test_a_trail_that_is_not_on_the_map_stops_the_build(hike, draw):
    """A wrong name must not leave a hike without the map's check."""
    with pytest.raises(ValueError, match="the map p has no Lake Trial"):
        hike(LAKE | {"trail": "Lake Trial"} | draw, [dnr("A", *WEST)], [way(1, *EAST, name="A")], picture=[("Lake Trail", line(*WEST))])


def test_a_map_that_chose_the_lines_does_not_vouch_for_them(hike):
    found = hike(LAKE, [dnr("A", *WEST)], [way(1, *EAST, name="A")], picture=[("Lake Trail", line(*WEST))])
    assert "OpenStreetMap shows 1.3 mi of this trail where the agency does not" in found["issues"]


def test_a_closure_on_the_way_that_the_map_does_not_show_still_counts(hike):
    """The route is not the agency's, so nobody can say that its closure is somewhere else."""
    shut = dnr("A", *WEST[1:5], number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    trails, osm = [dnr("A", *WEST)], [way(1, *EAST, name="A")]
    found = hike(LAKE | {"draw": "OpenStreetMap"}, trails, osm, closures=[shut], picture=[("Lake Trail", line(*EAST))])
    assert found["access"]["status"] == "partly_closed" and found["access"]["sections_placed"] is False


def test_a_trail_that_the_agency_drew_does_not_become_another_one(hike):
    with pytest.raises(IndexError):  # no hike was built
        hike(LAKE | {"draw": "agency"}, [dnr("B", *WEST)], [way(1, *EAST, name="A")], picture=[("Lake Trail", line(*WEST))])


# The agency's line has a hole of 500 m. A map shows the way there, 20 m to the north of where it is.
BROKEN = [dnr("A", (0, 0), (1000, 0), number=1), dnr("A", (1500, 0), (3000, 0), number=2)]
DETOUR = ((1000, 0), (1250, 300), (1500, 0))
OVER = {"dnr": ["A"], "draw": "agency", "picture": "p", "trail": "Lake Trail", "fill": "Lake Trail over the hole"}


def over(*points, off=20, **page):
    """The map, with this way over the hole."""
    ends = [("Lake Trail", line((0, off), (1000, off))), ("Lake Trail", line((1500, off), (3000, off)))]
    return [*ends, ("Lake Trail over the hole", line(*((x, y + off) for x, y in points)), page)]


def drawn_as(found, *points):
    return shapely.hausdorff_distance(to_metres(found["geometry"]), to_metres(shapely.LineString(line(*points))), densify=0.01)


def test_a_hole_that_no_open_map_fills_is_drawn_from_the_map_for_review(hike):
    plain = hike({k: v for k, v in OVER.items() if k != "fill"}, BROKEN, picture=over(*DETOUR))
    assert plain["issues"] == ["The lines form 2 separate pieces, up to 500 m apart"] and plain["from_map"] == []
    found = hike(OVER, BROKEN, picture=over(*DETOUR))
    # The drawing is moved onto the ends of the agency's line, which stays as it is.
    assert found["shape"] == "one_way" and drawn_as(found, (0, 0), *DETOUR, (3000, 0)) < 1
    assert found["trail_miles"] == pytest.approx((2500 + 2 * math.hypot(250, 300)) / 1609.344, abs=0.01)
    assert found["confidence"] == "needs_review" and found["sources"] == ["Michigan DNR"] and not found["links"]
    assert found["issues"] == [
        "0.5 mi of this trail is on no open map. It is drawn from the Michigan DNR's map of August 2002, whose road crossings fit to within 30 m"
    ]
    (part,) = found["from_map"]
    assert part.pop("line") == [pytest.approx(p, abs=2e-6) for p in line(*DETOUR)]
    assert part == {"map": "Michigan DNR, Park, August 2002", "url": "https://example.org/map", "accuracy_m": 30, "miles": 0.49}


@pytest.mark.parametrize(("off", "page", "fits"), [(20, {"accuracy": 15}, True), (28, {}, True), (32, {}, False), (32, {"accuracy": 45}, True)])
def test_a_drawing_has_to_begin_and_end_at_the_trail(hike, off, page, fits):
    """As near as the map is good on that page, or 25 m."""
    found = hike(OVER, BROKEN, picture=over(*DETOUR, off=off, **page))
    assert (found["shape"] == "one_way") is fits and bool(found["from_map"]) is fits and found["confidence"] == "needs_review"


def test_a_drawing_goes_on_where_the_trail_ends(hike):
    """It begins 25 m before the end of the trail and ends in the middle of a loop, where the trail has no end."""
    trails = [BROKEN[0], dnr("A", (1500, 0), (1500, 500), (2000, 500), (2000, -500), (1500, -500), (1500, 0), number=2)]
    found = hike(OVER, trails, picture=over((978, 0), (1250, 300), (1480, 100)))
    drawn = found["from_map"][0]["line"]
    assert found["shape"] == "lollipop"
    assert [drawn[0], drawn[-1]] == [pytest.approx(p, abs=2e-6) for p in line((1000, 0), (1500, 120))]
    # An end of the trail that is further away than the map is wrong is another place.
    found = hike(OVER, BROKEN, picture=over((800, 0), (1250, 300), (1500, 0)))
    assert found["from_map"][0]["line"][0] == pytest.approx(line((800, 0), (0, 0))[0], abs=2e-6)


def test_nothing_is_drawn_where_the_trail_has_no_hole(hike):
    """As when the agency has mapped it since, or when the drawing leads from one place of a part to another."""
    whole = hike(OVER, [*BROKEN, dnr("A", *DETOUR, number=3)], picture=over(*DETOUR))
    assert whole["confidence"] == "unverified" and not whole["from_map"] and not whole["links"]
    crossing = ((1000, 0), (1250, 300), (1700, 200), (1700, -200), (1500, 0))
    for points in (((200, 0), (400, 300), (600, 0)), ((1000, 0), (1250, 300), (1400, 300)), crossing):
        found = hike(OVER, BROKEN, picture=over(*points))
        assert not found["from_map"] and "The lines form 2 separate pieces, up to 500 m apart" in found["issues"]
    # Also not where another path leads from one place of a part to another.
    beside = [way(1, (200, 0), (400, 290), (600, 0))]
    assert not hike(OVER, BROKEN, beside, picture=over((200, 0), (400, 300), (600, 0)))["links"]


PAGE = (1000, 0), (1250, 300), (1400, 120)


@pytest.mark.parametrize(
    ("next_page", "goes_on"),
    [
        (((1330, 210), (1400, 125), (1500, 0)), True),
        (((1440, 72), (1500, 0)), False),  # begins further on
        (((1330, 210), (1330, 125), (1500, 0)), False),  # leads past the end of the first
        (((1250, 300), (1420, 300), (1400, 120), (1500, 0)), False),  # another way to the same place
        (((1392, 130), (1500, 0)), False),  # begins 12 m before that end, where the two can be 15 m off
        (((1410, 108), (1500, 0)), False),  # begins beside that end
    ],
)
def test_a_way_over_a_hole_goes_on_on_the_next_page(hike, next_page, goes_on):
    pages = [(OVER["fill"], line(*((x, y + 20) for x, y in points)), {"accuracy": 15}) for points in (PAGE, next_page)]
    for picture in (pages, pages[::-1], [(name, points[::-1], more) for name, points, more in pages]):
        found = hike(OVER, BROKEN, picture=[*over()[:2], *picture])
        assert (found["shape"] == "one_way") is goes_on and bool(found["from_map"]) is goes_on
        assert not goes_on or drawn_as(found, (0, 0), *DETOUR, (3000, 0)) < 15


@pytest.mark.parametrize(("off", "good", "goes_on"), [(50, 25, False), (50, 60, True), (24, 25, True), (70, 60, False)])
def test_each_end_of_a_way_is_as_good_as_its_own_page(hike, off, good, goes_on):
    """The two other pages are good to 60 m, which says nothing about where the way begins on this one."""
    corners = (1000, off), (1000, 200), (1250, 300), (1400, 120), (1500, 0)
    pages = [(OVER["fill"], line(*corners[k : k + 3]), {"accuracy": 60 if k else good}) for k in range(3)]
    for picture in (pages, pages[::-1], [(name, points[::-1], more) for name, points, more in pages]):
        found = hike(OVER, BROKEN, picture=[*over()[:2], *picture])
        assert (found["shape"] == "one_way") is goes_on
        assert found["issues"][0].endswith("whose road crossings fit to within 60 m") is goes_on
    # A path is the way only as close to each page as that one is good.
    for beside in (20, 40):
        path = way(1, (1000, 0), (1000 + beside, 20), (1000 + beside, 200), (1250, 300), (1400, 120), (1500, 0))
        found = hike(OVER, BROKEN, [path], picture=[*over()[:2], *pages])
        assert bool(found["links"]) is (goes_on and beside < good)


@pytest.mark.parametrize(
    "pages",
    [
        # The first is good to 60 m. The two others show the same 40 m, which is enough for them, as they are good to 25 m.
        ((60, (1000, 0), (1000, 300), (1200, 300)), (25, (1110, 300), (1300, 300)), (25, (1260, 300), (1500, 300), (1500, 0))),
        # It is 40 m off, and still there where the third begins.
        ((60, (1000, 0), (1000, 340), (1290, 340)), (25, (1110, 300), (1300, 300)), (25, (1260, 300), (1500, 300), (1500, 0))),
        # The first and the third are 70 m apart, and only the second is close enough to both.
        ((60, (1000, 0), (1000, 340), (1290, 340)), (35, (1110, 300), (1370, 300)), (25, (1180, 270), (1500, 270), (1500, 0))),
        # The second begins 50 m from the trail, which is not at it, however good the first is.
        ((60, (1000, 0), (1000, 300)), (25, (1000, 50), (1000, 300), (1300, 300)), (25, (1200, 300), (1500, 300), (1500, 0))),
        # The worst is in the middle.
        ((25, (1000, 0), (1000, 300), (1200, 300)), (60, (1110, 300), (1400, 300)), (25, (1300, 300), (1500, 300), (1500, 0))),
    ],
)
def test_two_pages_meet_whatever_others_there_are(hike, pages):
    for order in permutations(pages):
        for turn in product((1, -1), repeat=3):
            shown = [(OVER["fill"], line(*way[::t]), {"accuracy": good}) for (good, *way), t in zip(order, turn, strict=True)]
            found = hike(OVER, BROKEN, picture=[*over()[:2], *shown])
            assert found["shape"] == "one_way" and found["issues"][0].endswith("fit to within 60 m")
            assert drawn_as(found, (0, 0), (1000, 0), (1000, 300), (1500, 300), (1500, 0), (3000, 0)) < 45


@pytest.mark.parametrize(
    ("notch", "pages"),
    [
        # The second page has to be left where the third begins.
        (
            ((9000, 320), (1310, 320), (1310, 365), (9000, 365)),
            ((25, (1000, 0), (1000, 340), (1200, 340)), (35, (1110, 340), (1370, 340)), (60, (1260, 300), (1500, 300), (1500, 0))),
        ),
        # And here it may not be taken before the first ends either.
        (
            ((9000, 320), (1290, 320), (1290, 355), (1180, 355), (1180, 320), (1050, 320), (1050, 365), (9000, 365)),
            ((45, (1000, 0), (1000, 300), (1200, 300)), (35, (1110, 340), (1370, 340)), (60, (1260, 300), (1500, 300), (1500, 0))),
        ),
    ],
)
def test_a_way_changes_pages_where_it_stays_in_the_region(hike, notch, pages):
    for order in permutations(pages):
        for turn in (1, -1):
            shown = [(OVER["fill"], line(*way[::turn]), {"accuracy": good}) for good, *way in order]
            found = hike(OVER | {"within_region": True}, BROKEN, picture=[*over()[:2], *shown], notch=notch)
            assert found["shape"] == "one_way" and len(found["from_map"]) == 1


def test_a_way_ends_where_its_last_page_says(hike):
    """That page is good to 25 m and ends 40 m from where the trail does. The first is good to 60 m, but does not show it."""
    pages = [((1000, 0), (1250, 300), (1400, 300)), 60], [((1250, 300), (1400, 300), (1540, 0)), 25]
    shown = [(OVER["fill"], line(*way), {"accuracy": good}) for way, good in pages]
    found = hike(OVER, BROKEN, picture=[*over()[:2], *shown])
    assert found["shape"] == "network" and len(found["from_map"]) == 1


def test_ways_go_on_only_away_from_the_trail_and_lead_back_to_it():
    trail = shapely.MultiLineString([((0, 0), (100, 0)), ((500, 0), (600, 0)), ((1000, 0), (1100, 0))])
    ways = ((100, 0), (300, 200), (500, 0), (600, 0)), ((500, 0), (600, 0), (800, 200), (1000, 0))
    pages = [(shapely.LineString(way), 25) for way in ways]
    assert len(module._continued(pages, trail)) == 2  # each over its own hole
    without = shapely.MultiLineString([trail.geoms[0], trail.geoms[2]])
    over_both = module._continued(pages, without)[2:]
    assert over_both and all(way.line.length == pytest.approx(shapely.length(shapely.LineString([*ways[0], *ways[1][2:]]))) for way in over_both)
    assert len(module._continued(pages, trail.geoms[0])) == 2  # which would end nowhere


@pytest.mark.parametrize(("end", "start"), [(1502, 1518), (1540, 1500)])
def test_two_holes_beside_each_other_stay_two(hike, end, start):
    """What is between them is short, or both pages show it. So the ways over them could be one."""
    last = max(end, 1520), 0
    trails = [BROKEN[0], dnr("A", (1500, 0), last, number=3), dnr("A", (2000, 0), (3000, 0), number=2)]
    ways = (*DETOUR, (end, 0)), ((start, 0), last, (1750, 300), (2000, 0))
    found = hike(OVER, trails, picture=[*over()[:2], *((OVER["fill"], line(*w)) for w in ways)])
    assert found["shape"] == "one_way" and len(found["from_map"]) == 2


def test_a_map_can_be_there_for_a_hole_only(hike):
    """Then nobody has looked where it draws the rest of the trail, and it cannot tell which lines that takes."""
    alone = {k: v for k, v in OVER.items() if k != "trail"}
    found = hike(alone, BROKEN, picture=over(*DETOUR))
    assert found["shape"] == "one_way" and len(found["issues"]) == 1 and "on no open map" in found["issues"][0]
    with pytest.raises(KeyError):
        hike({k: v for k, v in alone.items() if k != "draw"}, BROKEN, picture=over(*DETOUR))
    # Also not that a branch which only OpenStreetMap has is none of its lines.
    osm, spur = [way(1, (0, 0), (3000, 0), name="A")], way(2, (2000, 0), (2000, 500), name="A")
    short, near = [dnr("A", (0, 0), (3000, 0))], over((1000, 0), (1100, 0), off=0)
    told = "OpenStreetMap shows 0.3 mi of this trail where the agency does not"
    assert hike(alone | {"osm": ["A"]}, short, [*osm, spur], picture=near)["issues"] == [told]


@pytest.mark.parametrize("between", ["trail", "hole", "stray", "other"])
def test_a_trail_that_leaves_the_region_and_comes_back(hike, between):
    """The region ends at 9 km. The DNR has the way between the two parts, or a hole in it, or it is of another trail."""
    points, trails = [(9500, 0), (9500, 5000)], [dnr("A", (5000, 0), (9500, 0)), dnr("A", (9500, 5000), (5000, 5000), number=2)]
    if between == "hole":
        trails.append(dnr("A", points[0], (9500, 4000), number=3))
    else:
        trails.append(dnr("B" if between == "other" else "A", *points, number=3))
    left_out = [{"id": trails[-1]["properties"]["GlobalID"], "why": "W"}] if between == "stray" else []
    found = hike({"dnr": ["A"], "within_region": True, "leave_out": left_out}, trails)
    if between == "trail":
        assert found["shape"] == "disconnected" and not found["issues"]
        assert found["remarks"] == ["The trail is in 2 separate parts here. Between them it goes on outside this region"]
    else:
        assert found["issues"] == ["The lines form 2 separate pieces, up to 5000 m apart"]


def test_a_mapped_path_goes_before_a_drawing(hike):
    """The map says that the trail goes there, and the path where that is."""
    path, picture = ((1000, 0), (1250, 290), (1500, 0)), over(*DETOUR)
    found = hike(OVER, BROKEN, [way(1, *path)], picture=picture)
    assert drawn_as(found, (0, 0), *path, (3000, 0)) < 1 and not found["from_map"]
    assert found["links"] == [{"source": "OpenStreetMap", "metres": pytest.approx(766, abs=2), "map": True}]
    assert found["confidence"] == "needs_review"
    assert found["issues"] == ["This trail has a hole of 0.5 mi. It follows another mapped path there, as the Michigan DNR's map of August 2002 shows"]
    assert "small gaps" not in report([found], [], {"name": "R"})
    # The agency's own path of another name goes first.
    theirs = hike(OVER, [*BROKEN, dnr("B", *path, number=3)], [way(1, *path)], picture=picture)
    assert [x["source"] for x in theirs["links"]] == ["agency"]
    # One that takes another way, a part of one, and a road say nothing.
    road = [way(1, *path, highway="service")]
    for osm, beside in (([way(1, (1000, 0), (1500, 0))], ()), ([way(1, *path[:2])], ()), ((), road)):
        assert drawn_as(hike(OVER, BROKEN, osm, beside=beside, picture=picture), (0, 0), *DETOUR, (3000, 0)) < 1


def test_a_mapped_path_does_not_leave_the_trail_in_the_middle_of_a_bridge(hike):
    """It runs below the bridge first, where two lines of the trail meet. On the ground, it is the trail up to where it leaves it."""
    trails = [dnr("A", (0, 0), (1050, 0), number=1), dnr("A", (1050, 0), (1200, 0), number=3), BROKEN[1]]
    path = (950, 0), (1100, 0), (1250, -100), (1500, 0)
    ground = way(2, *path)
    for start in (985, 990, 995, 1000, 1005):  # rounding does not decide which of the two the trail is on
        found = hike(OVER, trails, [way(1, (start, 0), (1200, 0), bridge="yes"), ground], picture=over(*path, off=0))
        assert found["shape"] == "disconnected" and not found["links"] and not found["from_map"]
    found = hike(OVER, trails, [ground], picture=over(*path, off=0))
    assert found["shape"] == "network" and [x["metres"] for x in found["links"]] == [pytest.approx(449.5, abs=1)]
    # One that comes back and passes below the bridge that it ran along.
    again = (860, 0), (950, 0), (1300, 0), (1350, 300), (1250, -20), (1500, 0)
    trails = [dnr("A", (0, 0), (900, 0), (950, 0), (1300, 0), number=1), BROKEN[1]]
    found = hike(OVER, trails, [way(1, (1210, 0), (1300, 0), bridge="yes"), way(2, *again)], picture=over(*again, off=0))
    assert found["shape"] == "disconnected" and not found["links"] and not found["from_map"]


def test_a_bridge_over_a_hole_is_not_entered_from_beside_it(hike):
    """The trail comes from where the bridge begins, and ends 9 m beside it, 18 m further on."""
    trails = [dnr("A", (1000, 0), (980, 0), (980, 30), (1018, 30), (1018, 9), number=1), BROKEN[1]]
    found = hike(OVER, trails, [way(1, (1000, 0), (1500, 0), bridge="yes")], picture=over((1000, 0), (1500, 0), off=0))
    assert found["shape"] == "disconnected" and not found["links"] and not found["from_map"]


def test_a_mapped_path_counts_from_where_it_leaves_the_trail(hike):
    path = (900, 0), (1000, 0), (1500, 0)
    found = hike(OVER, BROKEN, [way(1, *path)], picture=over(*path, off=0))
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [500]


def test_a_mapped_path_goes_on_over_the_bridge_that_the_trail_ends_on(hike):
    trails = [dnr("A", (0, 0), (900, 0), (1300, 40), number=1), BROKEN[1]]
    osm = [way(1, (900, 0), (950, 6)), way(2, (950, 6), (1300, 40), bridge="yes"), way(3, (1300, 40), (1500, 0), bridge="yes")]
    found = hike(OVER, trails, osm, picture=over((900, 0), (950, 5), (1300, 40), (1500, 0), off=0))
    assert found["shape"] == "one_way" and [x["metres"] for x in found["links"]] == [204]


def test_a_line_between_a_path_and_a_bridge_is_on_the_closer_one(hike):
    """Without a map also when it is only 5 mm closer. Lines are rounded to 0.1 m, so this one is 3.968 m from the path."""
    trails = [dnr("A", (0, 4), (2000, 4), number=1), dnr("A", (1000, 60), (1000, 900), number=2)]
    osm, off = [way(1, (0, 0), (1000, 0), (2000, 0)), way(2, (1000, 0), (1000, 60))], 2 * 3.967897 + 0.005
    found = hike({"dnr": ["A"]}, trails, osm, beside=[way(3, (950, off), (1050, off), highway="residential", bridge="yes")])
    assert found["shape"] == "network" and [x["metres"] for x in found["links"]] == [56]


def test_a_bridge_on_the_way_has_to_be_where_the_map_shows_it(hike):
    path, picture = [(1000, 0), (1250, 290), (1500, 0)], over(*DETOUR)
    near = [way(1, *path[:2]), way(2, *path[1:], bridge="yes")]
    assert [x["metres"] for x in hike(OVER, BROKEN, near, picture=picture)["links"]] == [pytest.approx(766, abs=2)]
    away = [way(1, *path[:2]), way(2, path[1], (1600, 400), path[2], bridge="yes")]
    # This one leads over the trail, which it only meets on the other side.
    past = [way(1, *path[:2], (1480, 24)), way(2, (1480, 24), (1520, -20), bridge="yes"), way(3, (1520, -20), (1524, -4))]
    for osm in (away, past):
        found = hike(OVER, BROKEN, osm, picture=over(*DETOUR, accuracy=30 if osm is away else 48))
        assert found["from_map"] and not found["links"]


@pytest.mark.parametrize("access", ["private", "no"])
def test_nothing_is_drawn_along_a_path_that_is_closed_to_walkers(hike, access):
    found = hike(OVER, BROKEN, [way(1, *DETOUR, access=access)], picture=over(*DETOUR))
    assert found["shape"] == "disconnected" and not found["from_map"] and not found["links"]
    # An open path that begins on a closed one is not the way.
    osm = [way(1, (1009, 0), (1250, 290), (1500, 0)), way(2, (1000, 0), (1009, 0), access=access)]
    assert not hike(OVER, BROKEN, osm, picture=over(*DETOUR))["links"]
    # To cross one is no harm.
    assert hike(OVER, BROKEN, [way(1, (1250, -500), (1250, 900), access=access)], picture=over(*DETOUR))["from_map"]


def test_a_closure_near_a_drawn_stretch_counts(hike):
    shut = dnr("B", (1100, 130), (1250, 310), (1400, 130), number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    access = hike(OVER, BROKEN, closures=[shut], picture=over(*DETOUR))["access"]
    assert access["status"] == "partly_closed" and access["closed_miles"] == pytest.approx(0.29, abs=0.03)
    # Of one that goes elsewhere, only what is beside the trail. Nobody knows better than the map where that is.
    shut = dnr("B", (1060, 90), (1235, 300), (1235, 900), number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    access = hike(OVER, BROKEN, closures=[shut], picture=over(*DETOUR))["access"]
    assert access["sections_placed"] is False and access["closed_miles"] == pytest.approx(0.19, abs=0.03)
    # Even a closed trail that only begins there may be on it, as the map is not good enough to tell.
    shut = dnr("B", (1250, 305), (1250, 1500), number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    assert hike(OVER, BROKEN, closures=[shut], picture=over(*DETOUR))["access"]["status"] == "partly_closed"


# 34 m beside the way over the hole, for 270 m.
ALONG = ((1086, 51), (1259, 258))


@pytest.mark.parametrize(("accuracy", "counts"), [(45, True), (30, False)])
def test_what_is_as_far_from_a_drawn_stretch_as_the_map_is_good_can_be_on_it(hike, accuracy, counts):
    picture = over(*DETOUR, accuracy=accuracy)
    shut = dnr("B", *ALONG, number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    access = hike(OVER, BROKEN, closures=[shut], picture=picture)["access"]
    assert access["status"] == ("partly_closed" if counts else "no_closure_listed")
    assert access["closed_miles"] == (pytest.approx(0.17, abs=0.02) if counts else 0)
    # Also one that is listed without a line, for a trail that may be this one.
    lost = shut | {"geometry": None}
    access = hike(OVER, [*BROKEN, dnr("B", *ALONG, number=9)], closures=[lost], picture=picture)["access"]
    assert access["status"] == ("partly_closed" if counts else "no_closure_listed")
    # And nobody can say that the map does not mean the private path.
    found = hike(OVER, BROKEN, [way(1, *ALONG, access="private")], picture=picture)
    assert bool(found["from_map"]) is not counts and found["shape"] == ("disconnected" if counts else "one_way")


def test_a_closure_does_not_change_the_way_over_a_hole(hike):
    """The agency's path is closed, and OpenStreetMap has another one beside it. The trail stays where it was, and is closed there."""
    path, other = ((1000, 0), (1250, 290), (1500, 0)), way(1, (1000, 0), (1250, 330), (1500, 0))
    shut = dnr("B", *path, number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    before = hike(OVER, [*BROKEN, dnr("B", *path, number=9)], [other], picture=over(*DETOUR))
    after = hike(OVER, [*BROKEN, shut], [other], closures=[shut], picture=over(*DETOUR))
    assert before["geometry"].equals(after["geometry"]) and before["access"]["status"] == "no_closure_listed"
    assert after["access"]["status"] == "partly_closed" and after["access"]["closed_miles"] == pytest.approx(0.48, abs=0.01)
    # Where only OpenStreetMap's path is known, a closure that the map cannot tell from it counts too.
    beside = dnr("B", *ALONG, number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    found = hike(OVER, BROKEN, [other], closures=[beside], picture=over(*DETOUR, accuracy=45))
    assert found["links"] and found["access"]["status"] == "partly_closed"


def test_a_drawing_does_not_join_a_trail_in_the_middle_of_a_bridge(hike):
    here = {"osm": ["A"], "near": [-83.43, 45.06, 9], "draw": "OpenStreetMap", "picture": "p", "trail": "Lake Trail", "fill": "Lake Trail over the hole"}
    sides = [way(1, (0, 0), (1000, 0), name="A"), way(2, (1500, -900), (1500, -200), name="A"), way(4, (1500, 200), (1500, 900), name="A")]
    for more, joined in (({"bridge": "yes"}, False), ({}, True)):
        found = hike(here, osm=[*sides, way(3, (1500, -200), (1500, 200), name="A", **more)], picture=over(*DETOUR))
        assert bool(found["from_map"]) is joined and (found["shape"] != "disconnected") is joined


def test_a_drawing_does_not_leave_the_region(hike):
    """Its edge is north of the trail, and the way over the hole goes up to 300 m."""
    path = [way(1, (1000, 0), (1250, 290), (1500, 0))]
    for edge, kept in ((100, False), (500, True)):
        here = {"definition": OVER | {"within_region": True}, "notch": ((9000, edge), (1000, edge), (1000, 8000), (9000, 8000))}
        assert bool(hike(trails=BROKEN, picture=over(*DETOUR), **here)["from_map"]) is kept
        assert bool(hike(trails=BROKEN, osm=path, picture=over(*DETOUR), **here)["links"]) is kept


# A way over the hole that goes 100 m north of it, and a region that ends 15 m further north.
FLAT = ((1000, 0), (1050, 100), (1450, 100), (1500, 0))
EDGE = ((9000, 115), (1000, 115), (1000, 8000), (9000, 8000))


def test_a_path_that_leaves_the_region_does_not_hide_one_that_does_not(hike):
    here, picture = OVER | {"within_region": True}, over(*FLAT, accuracy=60)
    beyond = dnr("B", (1000, 0), (1050, 140), (1450, 140), (1500, 0), number=9)
    found = hike(here, [*BROKEN, beyond], [way(1, (1000, 0), (1050, 80), (1450, 80), (1500, 0))], picture=picture, notch=EDGE)
    assert [x["source"] for x in found["links"]] == ["OpenStreetMap"] and not found["from_map"]
    # On its own it is the way, and that leaves the region. So nothing is drawn beside it.
    found = hike(here, [*BROKEN, beyond], picture=picture, notch=EDGE)
    assert found["shape"] == "disconnected" and not found["links"] and not found["from_map"]
    # The one that stays in the region can also be the longer one of the same agency.
    longer = dnr("B", (1500, 0), (1450, 105), (1350, 0), (1250, 105), (1150, 0), (1050, 105), (1000, 0), number=10)
    found = hike(here, [*BROKEN, beyond, longer], picture=over(*FLAT, off=0, accuracy=110), notch=EDGE)
    assert [x["source"] for x in found["links"]] == ["agency"] and found["trail_miles"] == 2.06  # 2500 m and 813 m


@pytest.mark.parametrize("notch", [(), EDGE])
@pytest.mark.parametrize("accuracy", [45, 60])
def test_a_closure_beside_a_drawn_stretch_closes_what_it_runs_along(hike, notch, accuracy):
    """Also from beyond the edge of the region, and no more of it when the map is less good."""
    shut = dnr("B", (1100, 135), (1300, 135), number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    access = hike(OVER | {"within_region": True}, BROKEN, closures=[shut], picture=over(*FLAT, accuracy=accuracy), notch=notch)["access"]
    assert access["status"] == "partly_closed" and access["closed_miles"] == 0.12


def test_a_closure_beside_a_drawn_stretch_of_openstreetmaps_trail_closes_no_more(hike):
    here = OVER | {"dnr": [], "osm": ["A"], "near": [-83.43, 45.06, 9], "draw": "OpenStreetMap"}
    sides = [way(1, (0, 0), (1000, 0), name="A"), way(2, (1500, 0), (3000, 0), name="A")]
    # It goes round something, so it is nowhere placed as a section of the trail.
    shut = dnr("B", (1100, 15), (1200, 15), (1250, 45), (1300, 15), (1400, 15), number=9, OpenClosedStatusNonmotor="Temporarily Closed")
    access = hike(here, osm=sides, closures=[shut], picture=over((1000, 0), (1500, 0), accuracy=55))["access"]
    assert access["sections_placed"] is False and access["closed_miles"] == 0.19


def test_a_closure_in_two_pieces_closes_as_much_of_a_drawn_stretch_as_in_one(hike):
    north = shapely.LineString(DETOUR).offset_curve(34).coords[:]
    (*_, before), (after, *_) = (part.coords for part in (shapely.LineString(north[:2]), shapely.LineString(north[-2:])))
    turn = (before[0] + after[0]) / 2, max(y for _, y in north)
    cut = {"OpenClosedStatusNonmotor": "Temporarily Closed"}
    one = [dnr("B", north[0], turn, north[-1], number=9, **cut)]
    two = [dnr("B", north[0], turn, number=9, **cut), dnr("C", turn, north[-1], number=10, **cut)]
    miles = [hike(OVER, BROKEN, closures=shut, picture=over(*DETOUR, accuracy=45))["access"]["closed_miles"] for shut in (one, two)]
    assert miles[0] == miles[1] == pytest.approx(0.49, abs=0.01)


@pytest.mark.parametrize("tags", [{"bridge": "yes"}, {}])
def test_a_drawing_does_not_cross_a_third_part_of_the_trail(hike, tags):
    """It may pass under it, and only a map knows. Two drawings can lead to that part and on from it."""
    trails = [*BROKEN, dnr("A", (1250, 100), (1250, 900), number=3)]
    third = [way(1, (1250, 100), (1250, 250)), way(2, (1250, 250), (1250, 350), **tags), way(3, (1250, 350), (1250, 900))]
    found = hike(OVER, trails, third, picture=over(*DETOUR))
    assert found["shape"] == "disconnected" and not found["from_map"]


def test_a_drawing_does_not_join_a_bridge_that_begins_beside_the_trail(hike):
    """The bridge is 0.4 m from the trail there, and the drawing goes from one to the other."""
    bridge = (950, 200), (950, 0.4), (1200, 0.4), (1200, 100)
    trails = [dnr("A", (0, 0), (1100, 0), number=1), dnr("A", (1500, 0), (3000, 0), number=2), dnr("A", *bridge, number=3)]
    fill = (900, 0), (960, 0.2), (1000, 0.4), (1050, 30), (1250, 300), (1500, 0)
    found = hike(OVER, trails, [way(1, *bridge, bridge="yes")], picture=over(*fill, off=0))
    assert found["shape"] == "disconnected" and not found["from_map"]


@pytest.mark.parametrize("off", [0.4, 8])
@pytest.mark.parametrize("start", [[], [(800, 0), (800, 900)]])
def test_a_drawing_does_not_join_what_ends_beside_it_on_a_bridge(hike, off, start):
    """A third part of the trail, or a branch of the first one. A small gap at the end of a line is closed."""
    trails, bridge = [*BROKEN, dnr("A", *start, (1250, 900), (1250, off), number=3)], way(1, (1250, -100), (1250, 140), bridge="yes")
    straight = over((1000, 0), (1250, 0), (1500, 0))
    found = hike(OVER, trails, [bridge, way(2, (1250, 140), (1250, 900))], picture=straight)
    assert found["shape"] == "disconnected" and not found["from_map"]
    trails[-1] = dnr("A", *start, (1250, 900), (1250, 12), number=3)
    assert hike(OVER, trails, picture=straight)["from_map"]


def test_a_drawing_does_not_join_a_bridge_a_few_metres_on(hike):
    """The trail itself goes on over the bridge, and the drawing leaves it 5 m before and passes below."""
    bent = [dnr("A", (0, 0), (1000, 0), (1005, 3), (1005, 200), number=1), BROKEN[1]]
    bridge, below = way(1, (1005, 3), (1005, 100), bridge="yes"), ((1000, 0), (1005, 5), (1250, 50), (1500, 0))
    assert hike(OVER, bent, [bridge], picture=over(*below, off=0))["shape"] == "disconnected"
    away = (1000, 0), (1005, -5), (1250, -50), (1500, 0)
    assert hike(OVER, bent, [bridge], picture=over(*away, off=0))["from_map"]


@pytest.mark.parametrize("bends", [[], [(1050, 0)]])
def test_a_drawing_leaves_the_trail_where_it_no_longer_follows_it(hike, bends):
    """It begins on the trail, 100 m before the two part. That cannot be in the middle of a bridge."""
    trails = [dnr("A", (0, 0), (1200, 0), number=1), BROKEN[1]]
    drawing = over((1000, 0), *bends, (1100, 0), (1250, -100), (1500, 0), off=0)
    deck = way(1, (1000, 0), (1200, 0), bridge="yes")
    assert hike(OVER, trails, [deck], picture=drawing)["shape"] == "disconnected"
    found = hike(OVER, trails, picture=drawing)
    assert found["shape"] == "network" and found["from_map"][0]["miles"] == 0.28  # 180 m and 269 m
    assert to_metres(shapely.LineString(found["from_map"][0]["line"])).length == pytest.approx(449.5, abs=1)


def test_a_drawing_does_not_leave_a_trail_that_two_bridges_share(hike):
    """The trail ends where one of them does and in the middle of the other. Rounding does not decide which one it is on."""
    trails = [dnr("A", (0, 0), (1000, 0), number=1), dnr("A", (1000, 0), (1300, 0), number=3), BROKEN[1]]
    osm = [way(1, (1210, 0), (1300, 0), bridge="yes"), way(2, (1210, 0), (1500, 0), bridge="yes")]
    drawing = over((950, 0), (1210, 0), (1500, 0), off=0, accuracy=10)
    assert hike(OVER, trails, osm[:1], picture=drawing)["from_map"]
    found = hike(OVER, trails, osm, picture=drawing)
    assert found["shape"] == "disconnected" and not found["links"] and not found["from_map"]


@pytest.mark.parametrize(
    "points",
    [
        # Back onto the trail, before the hole and after it, and back to 5 m beside it.
        [(850, 0), (900, 100), (950, 0), (1000, 0), (1250, 300), (1500, 0)],
        [(1000, 0), (1250, 300), (1500, 0), (1550, 0), (1600, 100), (1650, 0)],
        [(1000, 0), (1000, 100), (900, 100), (900, 5), (880, 100), (880, 300), (1250, 300), (1500, 0)],
    ],
)
def test_a_drawing_leaves_the_trail_only_once(hike, points):
    found = hike(OVER, BROKEN, picture=over(*points, off=0))
    assert found["shape"] == "disconnected" and not found["from_map"]


def test_a_step_onto_a_path_does_not_lead_far_out_of_the_region(hike):
    """The path goes south, and there is a gap of 7 m in the region at both of its legs."""
    path = (1000, 9), (1000, -100), (1500, -100), (1500, 9)
    trails = [dnr("A", (0, 9), (1000, 9), number=1), dnr("A", (1500, 9), (3000, 9), number=2)]
    for low, joined in ((1, False), (6, True)):
        gap = ((9000, low), (900, low), (900, 8), (9000, 8))
        found = hike(OVER | {"within_region": True}, trails, [way(1, *path)], picture=over(*path, off=0), notch=gap)
        assert bool(found["links"]) is joined and (found["shape"] != "disconnected") is joined and not found["from_map"]


def test_every_hole_has_its_own_drawing(hike):
    trails = [*BROKEN, dnr("A", (3500, 0), (4000, 0), number=3)]
    more = ("Lake Trail over the hole", line((3000, 0), (3250, 200), (3500, 0)), {"accuracy": 44.2})
    found = hike(OVER, trails, picture=[*over(*DETOUR), ("Lake Trail", line((3500, 20), (4000, 20))), more])
    assert [x["accuracy_m"] for x in found["from_map"]] == [30, 45] and found["shape"] == "one_way"
    assert found["issues"][0].startswith("0.9 mi of this trail is on no open map") and found["issues"][0].endswith("within 44 m")


def test_a_way_that_is_not_on_the_map_stops_the_build(hike):
    with pytest.raises(ValueError, match="the map p has no Lake Trail over the lake"):
        hike(OVER | {"fill": "Lake Trail over the lake"}, BROKEN, picture=over(*DETOUR))


def test_a_length_on_a_map_is_a_check(hike):
    definition, osm = {"dnr": ["A"]}, [way(1, (0, 0), (3000, 0))]
    claim = {"hikes": ["h"], "measures": "total", "map": "p"}
    good = hike(definition, [dnr("A", (0, 0), (3000, 0))], osm, claims=[claim | {"miles": 1.9, "quote": "A - 1.9 MILES"}])
    assert good["published"] == [{"miles": 1.9, "measures": "total", "url": "https://example.org/map", "agrees": True}]
    assert good["confidence"] == "sources_agree"
    # Unlike an old description, it is not outvoted by the two sources.
    wrong = hike(definition, [dnr("A", (0, 0), (3000, 0))], osm, claims=[claim | {"miles": 3, "quote": "A - 3 MILES"}])
    assert wrong["issues"] == ["Published length is 3 mi but we measure 1.9 mi (the Michigan DNR's map of August 2002)"]
    added = hike(definition, [dnr("A", (0, 0), (3000, 0))], osm, claims=[claim | {"miles": 3, "quote": "1 mi 2 mi", "sum": True}])
    assert added["issues"] == ["Published length is 3 mi but we measure 1.9 mi (the stretches on the Michigan DNR's map of August 2002 together)"]


def test_a_trail_can_be_a_loop_with_a_road_and_stays_as_it_is(hike):
    trails = [dnr("A", (0, 0), (0, 600), (1000, 600), (1000, 0))]
    osm, road = [way(1, (0, 0), (0, 600), (1000, 600), (1000, 0))], way(2, (1000, 0), (0, 0), highway="tertiary", name="Oak Road")
    alone, near, far = hike({"dnr": ["A"]}, trails, osm), hike({"dnr": ["A"]}, trails, osm, beside=[road]), hike({"dnr": ["A"]}, trails, osm, streets=[road])
    assert alone["way_back"] is None and near["way_back"] == far["way_back"]
    assert [near["way_back"][k] for k in ("miles", "loop_miles", "road_miles")] == [0.62, 1.99, 0.62]
    # It is no part of the trail, and says nothing about it.
    assert {k for k in alone if alone[k] != near[k] and k != "_g"} == {"way_back"}
    said = [report([h], [], {"name": "R"}) for h in (alone, near)]
    assert [("A loop of 1.99 mi with 0.62 mi another way back, 0.62 mi of it along roads" in x) for x in said] == [False, True]


def test_no_way_back_on_what_is_not_for_walkers_or_is_closed(hike):
    trails = [dnr("A", (0, 0), (0, 600), (1000, 600), (1000, 0))]
    points = (1000, 0), (0, 0)
    for tags in ({"access": "private"}, {"foot": "no"}):
        road = way(2, *points, highway="tertiary", **tags)
        assert hike({"dnr": ["A"]}, trails, beside=[road])["way_back"] is None is hike({"dnr": ["A"]}, trails, streets=[road])["way_back"]
    road, shut = way(2, *points, highway="tertiary"), dnr("B", *points, OpenClosedStatusNonmotor="Temporarily Closed")
    assert hike({"dnr": ["A"]}, trails, beside=[road])["way_back"]
    assert hike({"dnr": ["A"]}, trails, beside=[road], closures=[shut])["way_back"] is None


def test_the_part_of_a_long_trail_in_a_region_needs_no_way_back(hike):
    # Its ends are where the region ends, not where the trail does.
    trails, road = [dnr("A", (0, 0), (0, 600), (1000, 600), (1000, 0))], way(2, (1000, 0), (0, 0), highway="tertiary")
    assert hike({"dnr": ["A"], "within_region": True}, trails, beside=[road])["way_back"] is None


@pytest.fixture
def in_park(hike, monkeypatch):
    """A hike in a region with a national park, which is the east half of it, and what the park says."""
    monkeypatch.setitem(nps.PARKS, "slbe", ("Pine National Lakeshore", "r"))
    park = {"id": "relation/9", "tags": {"name": "Pine National Lakeshore"}, "area": square(0, -5000, 5000, 10000)}

    def make(definition, osm, *said, **more):
        alerts = [alert(*(x if isinstance(x, tuple) else (x,))) if not isinstance(x, dict) else x for x in said]
        return hike(definition, osm=osm, **{"parks": [park], "alerts": alerts} | more)

    return make


def alert(title, text="", category="Park Closure", **more):
    dates = {"start_date": "", "end_date": "", "road_closure_event_type": "no", "road_closure_road_names": ""}
    return {"site_code": "slbe", "title": title, "description": text, "category": category, "is_active": 1, **dates, **more}


OAK, IN_OAK = {"osm": ["Oak Trail"]}, [way(1, (1000, 0), (3000, 0), name="Oak Trail")]


def test_a_closed_park_closes_its_hikes(in_park):
    text = "Pine National Lakeshore is <b>closed</b> to all\n visitors &amp; staff. Call us."
    found = in_park(OAK, IN_OAK, ("Storm", text))
    access, sections = found["access"], found["_sections"]
    assert access["status"] == "closed" and access["closed_miles"] == found["trail_miles"] and access["sections_placed"] is True
    assert access["reasons"] == ["Park Closure"] and access["as_of"] == "2025-12-30"  # the DNR says nothing about this trail
    assert access["notes"] == ["National Park Service: Storm. Pine National Lakeshore is closed to all visitors & staff. Call us."]
    assert [(s["kind"], s["status"], s["note"], s["on_route"]) for s in sections] == [("closed", "Park Closure", access["notes"][0], True)]
    assert "Storm. Pine National Lakeshore" in report([found], [], {"name": "R"})


def test_a_closed_park_closes_only_what_is_in_it(in_park):
    osm, shut = [way(1, (-3000, 0), (1000, 0), name="Oak Trail")], "The park is closed."
    found = in_park(OAK, osm, shut)
    assert found["access"]["status"] == "partly_closed" and found["access"]["sections_placed"] is True
    assert found["access"]["closed_miles"] == pytest.approx(1000 / 1609.344, abs=0.01)
    assert shapely.length(to_metres(found["_sections"][0]["geometry"])) == pytest.approx(1000, abs=1)
    forked = [way(1, (1000, 0), (3000, 0), name="Oak Trail"), way(2, (2000, 0), (2000, 900), name="Oak Trail")]
    found = in_park(OAK, forked, shut)
    assert found["access"]["status"] == "closed" and [s["on_route"] for s in found["_sections"]] == [True]
    # The outline is not good enough to tell on which side of it a path is that follows it.
    for x in (-500, 10):
        away = in_park(OAK, [way(1, (x, 0), (x, 2000), name="Oak Trail")], shut)["access"]
        assert (away["status"], away["notes"], away["as_of"]) == ("unknown", [], None)


def test_a_closure_of_the_dnr_and_one_of_the_park_are_both_shown(in_park):
    trails = [dnr("Oak Trail", (-2000, 0), (-1000, 0), **CLOSED), dnr("Oak Trail", (-1000, 0), (1000, 0), number=2)]
    found = in_park({"dnr": ["Oak Trail"]}, [], "The park is closed.", trails=trails)["access"]
    assert found["status"] == "partly_closed" and found["closed_miles"] == pytest.approx(2000 / 1609.344, abs=0.01)
    assert found["reasons"] == ["Park Closure", "Temporarily Closed"] and len(found["notes"]) == 2
    assert found["as_of"] == "2025-12-30"  # the older of the two


def test_a_closed_visitor_center_closes_no_trail(in_park):
    found = in_park(OAK, IN_OAK, "The Oak Trail is closed.", ("Visitor Centers are Closed", "All park visitor centers are closed."))
    assert found["access"]["notes"] == ["National Park Service: The Oak Trail is closed."]


def test_only_what_is_in_force_counts(in_park):
    """The closures were read on New Year's Day of 2026."""

    def status(**more):
        return in_park(OAK, IN_OAK, alert("The park is closed.", **more))["access"]["status"]

    past, future = "December, 30 2025 23:59:00", "January, 03 2026 00:00:00"
    assert status() == status(start_date=past) == status(end_date=future) == status(start_date=past, end_date=future) == "closed"
    assert status(end_date=past) == status(start_date=future) == status(is_active=0) == "unknown"


def test_a_closed_trail_closes_the_hike_with_its_name(in_park):
    found = in_park(OAK, IN_OAK, ("Oak Trail Closed", "The Oak Trail within Pine National Lakeshore is closed until further notice."))
    assert found["access"]["status"] == "closed" and found["access"]["sections_placed"] is True
    # Of a hike along two trails, only one.
    osm, both = [*IN_OAK, way(2, (3000, 0), (3000, 1500), name="Elm Trail")], {"name": "Loop", "osm": ["Oak Trail", "Elm Trail"]}
    found = in_park(both, osm, "The Elm Trail is closed.")
    assert found["access"]["status"] == "partly_closed" and found["access"]["sections_placed"] is True
    assert found["access"]["closed_miles"] == pytest.approx(1500 / 1609.344, abs=0.01)
    # A line of the DNR can be some metres off the path. A path that leaves it at a slant is another trail all the same.
    slanted = [way(1, (1000, 9), (3000, 9), name="Oak Trail"), way(2, (3000, 0), (4000, 300), name="Elm Trail")]
    for name, status in (("Oak", "partly_closed"), ("Elm", "no_closure_listed")):
        found = in_park({"dnr": ["A"]}, slanted, f"The {name} Trail is closed.", trails=[dnr("A", (1000, 0), (5000, 0))])
        assert found["access"]["status"] == status
    # Not one that only meets it, and not one outside the park.
    assert in_park(OAK, osm, "The Elm Trail is closed.")["access"]["status"] == "unknown"
    assert in_park(OAK, [way(1, (-3000, 0), (-1000, 0), name="Oak Trail")], "The Oak Trail is closed.")["access"]["status"] == "unknown"


@pytest.mark.parametrize("text", ["A section of the Oak Trail is closed.", "The Oak Trail is closed between the lake and the dune.", "The Oak Trail is closed at night."])
def test_a_closed_part_of_a_trail_has_no_known_place(in_park, text):
    found = in_park(OAK, IN_OAK, text)
    access = found["access"]
    assert (access["status"], access["closed_miles"], access["sections_placed"]) == ("partly_closed", 0, False)
    assert access["notes"] == [f"National Park Service: {text}"] and not found["_sections"]


def test_a_trail_whose_paths_have_other_names_too_is_not_said_to_be_open(in_park):
    osm = [*IN_OAK, way(2, (3000, 0), (3000, 1500), name="Oak Trail (High Trail)")]
    definition = {"name": "Oak Trail", "osm": ["Oak Trail", "Oak Trail (High Trail)"]}
    access = in_park(definition, osm, "The Oak Trail is closed.")["access"]
    assert access["status"] == "partly_closed" and access["sections_placed"] is False
    assert access["closed_miles"] == pytest.approx(2000 / 1609.344, abs=0.01)
    unmapped = in_park(OAK | {"name": "Elm Trail"}, IN_OAK, "The Elm Trail is closed.")["access"]
    assert (unmapped["status"], unmapped["sections_placed"]) == ("partly_closed", False)


@pytest.mark.parametrize("name", ["Oak Trail (High Trail)", "Upper Oak Trail", "Oak Trail Loop"])
def test_a_similar_name_is_another_trail(in_park, name):
    high = {"name": name, "osm": [name]}, [way(1, (1000, 0), (3000, 0), name=name), way(2, (1000, 900), (1500, 900), name="Oak Trail")]
    assert in_park(*high, "The Oak Trail is closed.")["access"]["status"] == "unknown"
    assert in_park(*high, f"The {name} is closed.")["access"]["status"] == "closed"
    assert in_park(OAK, IN_OAK, f"The {name} is closed.")["access"]["status"] == "unknown"


def test_a_closed_road_is_a_note_for_the_hikes_that_touch_it(in_park):
    def access(at, **more):
        roads = ((at, "Slide Road"), (2500, "Pine Road"))
        beside = [way(x, (x, -900), (x, -5), highway="unclassified", name=name) for x, name in roads]
        return in_park(OAK, IN_OAK, alert("Slide Road Closed", "Slide Road is closed to vehicles.", **more), beside=beside)["access"]

    for more in ({}, {"category": "Information", "road_closure_event_type": "incident", "road_closure_road_names": "Slide Road"}):
        near = access(2000, **more)
        assert (near["status"], near["sections_placed"], near["closed_miles"]) == ("unknown", None, 0)
        assert near["notes"] == ["National Park Service: Slide Road Closed. Slide Road is closed to vehicles."] and near["as_of"] == "2025-12-30"
        assert not access(4000, **more)["notes"]
    assert access(2000, category="Information")["notes"] == near["notes"]  # it is closed under any heading


def test_a_long_closed_path_closes_the_hikes_along_a_part_of_it(in_park):
    trail = [dnr("A", (200, 0), (1200, 0))]
    for far in (-3800, -1000):
        found = in_park({"dnr": ["A"]}, [way(1, (1200, 5), (far, 5), name="Oak Trail")], "The Oak Trail is closed.", trails=trail)["access"]
        assert (found["status"], found["sections_placed"], found["closed_miles"]) == ("closed", True, 0.62)
    # One that goes along it for a few metres and then leaves is a note.
    leaves = [way(1, (1200, 5), (1140, 5), (1140, 900), name="Oak Trail")]
    found = in_park({"dnr": ["A"]}, leaves, "The Oak Trail is closed.", trails=trail)["access"]
    assert (found["status"], found["notes"]) == ("no_closure_listed", ["National Park Service: The Oak Trail is closed."])


def test_a_closed_path_does_not_close_the_trail_beside_it(in_park):
    text = "The Oak Trail is closed. Hikers can continue to use the Elm Trail."
    oak, elm = way(1, (0, 20), (5000, 20), name="Oak Trail"), way(2, (1000, 3), (2000, 3), name="Elm Trail")
    trail = {"trails": [dnr("Elm Trail", (1000, 0), (2000, 0))]}
    for name in ("Elm Trail", "Loop 1"):
        for osm in ([oak, elm], [oak]):
            found = in_park({"dnr": ["Elm Trail"], "name": name}, osm, text, **trail)["access"]
            # When nothing tells the two apart, a warning too many is better than one too few.
            assert found["status"] == ("closed" if name == "Loop 1" and osm == [oak] else "no_closure_listed"), (name, osm)
            assert found["notes"] == [f"National Park Service: {text}"]
    # The agency's line can be some metres off, also to the side of another path.
    osm = [way(1, (0, 12), (5000, 12), name="Oak Trail"), way(2, (0, -9), (5000, -9), name="Elm Trail")]
    assert in_park({"dnr": ["Elm Trail"], "name": "Loop 1"}, osm, "The Oak Trail is closed.", **trail)["access"]["status"] == "closed"


def test_a_closure_that_is_over_is_only_a_note(in_park):
    found = in_park(OAK, IN_OAK, ("Oak Trail Closure", "The closure of the Oak Trail has been lifted."))
    assert (found["access"]["status"], len(found["access"]["notes"])) == ("unknown", 1) and not found["_sections"]


def test_a_closure_that_nobody_can_place_is_a_note_for_the_whole_park(in_park):
    text = "The park is closed on Christmas Day."
    found = in_park(OAK, IN_OAK, text)["access"]
    assert (found["status"], found["notes"]) == ("unknown", [f"National Park Service: {text}"])


def test_a_park_that_says_nothing_or_was_never_read(in_park):
    shown = in_park(OAK, IN_OAK, "The park is closed.")["access"]
    for more in ({"alerts": None}, {"alerts": []}, {"alerts": [alert("Hunting", "Wear orange.", "Information")]}):
        access = in_park(OAK, IN_OAK, **more)["access"]
        assert access["status"] == "unknown" != shown["status"] and access["as_of"] is None and access["notes"] == []


def test_a_park_without_an_outline_is_named(tmp_path, in_park):
    in_park(OAK, IN_OAK, "The park is closed.", parks=[])
    build = Build(tmp_path, "r")
    assert build.no_outline == "Pine National Lakeshore" and build.retrieved["nps_slbe"] == "2025-12-30"
