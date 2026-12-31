"""Lines that a person drew with the help of hikers: what such a file may say, and what the build makes of it. All of them are invented."""

import copy
import json
from pathlib import Path

import pytest
import shapely
from made_up import dnr, line, way
from test_build import CLOSED, hike, square

from trailgood import surveys
from trailgood.build import independent, label
from trailgood.geometry import to_metres
from trailgood.output import report

ROOT = Path(__file__).parent.parent
PUBLIC = {"public_land": {"url": "https://example.org/parcels", "quote": "Forest Resources Division"}}
PLACES = [
    *("Trail 4", "Pathway 7", "Old US 27 Trail", "1000 Steps", "Two Hearted River Trail", "Seven Lakes Loop", "Nine Mile Trail", "M-22 Trail"),
    *("May Lake Trail 2", "Trail 3: Power line", "Two-Track Loop", "Hunter Walking Trails (GEM 18)", "Sunset Trail"),
]
PRIVATE = {"may_be_private": "Nobody knows whose land this is"}
OSM = [way(1, (0, 0), (1000, 0)), way(2, (1400, 0), (2400, 0))]
OVER = {"through": line((0, 0), (2400, 0)), "miles": 1.49, "drawn": "pine-lake"}
STRETCH = ((1004, 0), (1200, 50), (1395, 0))
ALONE = {"through": line(*STRETCH), "miles": 0.25, "drawn": "pine-lake"}


def drawn(*points, name="West side of the lake"):
    return {"type": "Feature", "properties": {"name": name}, "geometry": {"type": "LineString", "coordinates": [[round(v, 5) for v in p] for p in line(*points)]}}


def filed(*features, **more):
    """A field report, just as the page writes it."""
    return {
        "type": "FeatureCollection",
        "kind": "field_report",
        "owner": "TrailGood",
        "title": "lines that hikers sent",
        "dated": "2026",
        "accuracy": 15,
        "source": "https://github.com/esaueng/trailgood-data#lines-that-hikers-sent",
        "terms": "Open Database License",
        "method": "Drawn by hand by a person over a map, with the help of lines that hikers sent. No line is here as it was sent.",
        "also_shown": None,
        "corrects": None,
        "features": list(features) or [drawn(*STRETCH)],
        **more,
    }


@pytest.fixture
def folder(tmp_path):
    """Puts files into `surveys/` and hikes into `hikes/`, and reads them."""

    def make(survey, name="pine-lake", hikes=()):
        for kind in ("surveys", "hikes"):
            (tmp_path / kind).mkdir(exist_ok=True)
        text = survey if isinstance(survey, str) else json.dumps(survey)
        (tmp_path / f"surveys/{name}.geojson").write_text(text)
        (tmp_path / "hikes/r.json").write_text(json.dumps({"hikes": list(hikes), "skipped": {}}))
        try:
            return surveys.read(tmp_path)
        finally:
            (tmp_path / f"surveys/{name}.geojson").unlink()

    return make


def save(tmp_path, survey, name="pine-lake"):
    (tmp_path / "surveys").mkdir(exist_ok=True)
    (tmp_path / f"surveys/{name}.geojson").write_text(json.dumps(survey))


# The file


def test_what_is_in_this_repository_can_be_read():
    # The build is not run for a pull request, so this is what keeps a wrong file out of `main`.
    assert surveys.read(ROOT)
    assert all(p.suffix == ".geojson" for p in (ROOT / "surveys").iterdir())


def test_a_file_as_the_page_writes_it_is_fine(folder):
    maps = ("https://www.openstreetmap.org/way/1", "https://example.org/2026/07/map-3.pdf", "https://trails.fit/gpx-help/kmlx?id=2026-07-04")
    for more in ({}, *({"also_shown": x} for x in maps), {"accuracy": 10}, {"accuracy": 22.5}, {"corrects": "h"}):
        assert folder(filed(**more), hikes=[{"id": "h"}])["pine-lake"]["owner"] == "TrailGood"


@pytest.mark.parametrize(
    ("more", "said"),
    [
        ({"kind": "official"}, "`kind` can only be"),
        ({"kind": None}, "`kind` can only be"),
        ({"owner": "Michigan DNR"}, "`owner` has to be: TrailGood"),
        ({"title": "lines that 3 hikers sent"}, "`title` has to be"),
        ({"source": "https://example.org"}, "`source` has to be"),
        ({"terms": "Public domain"}, "`terms` has to be"),
        ({"method": "From the walk of July 4."}, "`method` has to be"),
        ({"type": "Feature"}, "`type` has to be"),
        *(({"dated": x}, "a year and nothing more") for x in ("July 2026", "2026-07", "2026-07-04", "26", "2026 ", "2026\n", "٢٠٢٦", 2026, None)),
        *(({"accuracy": x}, "`accuracy` has to be") for x in (9, 0, -15, 51, "15", None, True, float("nan"), float("inf"))),
        *(({"also_shown": x}, "`also_shown`") for x in ("", "http://example.org", "https://me@example.org/x", "file:///home/me/x.gpx", 5, "https://a.org/a b")),
        ({"also_shown": "https://www.alltrails.com/trail/x"}, "closed service"),
        ({"also_shown": "https://www.google.com/maps/x"}, "closed service"),
        *(({"also_shown": f"https://example.org/{x}"}, "is the file of a track") for x in ("2026-07-04/walk.gpx?id=3", "get?file=walk.FIT", "a.tcx", "a.kml#x", "a.kmz", "a.geojson", "a.gpx.zip", "a%2Egpx")),
        *(({"also_shown": f"https://example.org/{x}"}, "seems to name a person") for x in ("map?sent_by=ann%40example.org", "map?hikers=3", "map?id=4&Users=2", "people/ann@example.org", "a?mail=b")),
        ({"corrects": "no-such-hike"}, "names no hike"),
        ({"corrects": 5}, "`corrects` has to be"),
        ({"corrects": ["h"]}, "`corrects` has to be"),
        ({"features": []}, "`features` has no line"),
        ({"features": None}, "`features` has no line"),
        ({"sent": 3}, "must not have"),
        ({"retrieved": "2026-07-04T10:00:00Z"}, "must not have"),
    ],
)
def test_a_file_that_says_anything_else_is_refused(folder, more, said):
    with pytest.raises(ValueError, match=r"^surveys/pine-lake\.geojson: ") as error:
        folder(filed(**more), hikes=[{"id": "h"}])
    assert said in str(error.value)


@pytest.mark.parametrize("field", sorted(surveys.FIELDS - {"kind"}))
def test_a_file_without_one_of_its_fields_is_refused(folder, field):
    body = filed()
    del body[field]
    with pytest.raises(ValueError, match=f"lacks {field}"):
        folder(body)


def test_a_field_report_that_does_not_say_so_is_no_survey(folder):
    body = filed()
    del body["kind"]
    with pytest.raises(ValueError, match="has no `kind`"):
        folder(body)
    with pytest.raises(ValueError, match="has no `kind`"):
        folder({**{k: v for k, v in body.items() if k not in ("also_shown", "corrects", "source")}, "owner": "Trailgood "})


def test_a_field_cannot_hide_behind_another_one_of_its_name(folder):
    text = json.dumps(filed())
    with pytest.raises(ValueError, match="there twice"):
        folder(text.replace('"dated": "2026"', '"dated": "2026-07-04", "dated": "2026"'))
    with pytest.raises(ValueError, match="there twice"):
        folder(text.replace('"properties": {', '"properties": {"name": "sent on July 4", '))


def test_a_message_does_not_repeat_what_must_not_be_told(folder):
    for body in (filed(sent_by_ann="x"), filed(dated="2026-07-04"), filed(drawn(*STRETCH, name="ann.gpx")), filed(also_shown="https://ann@example.org")):
        with pytest.raises(ValueError, match="surveys/") as error:
            folder(body)
        assert not {"ann", "2026-07-04"} & set(str(error.value).replace("`", " ").replace("_", " ").replace("@", " ").replace(".", " ").split())


def broken(change):
    feature = copy.deepcopy(drawn(*STRETCH))
    change(feature)
    return feature


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda f: f.update(id="k7"), "must not have"),
        (lambda f: f["properties"].update(time="10:00"), "must not have"),
        (lambda f: f["geometry"].update(times=[1, 2]), "must not have"),
        (lambda f: f["properties"].clear(), "lacks name"),
        (lambda f: f.update(properties=None), "is no object"),
        (lambda f: f["geometry"].update(type="MultiLineString"), "LineString"),
        (lambda f: f["geometry"].update(type="Point"), "LineString"),
        (lambda f: f["geometry"]["coordinates"][0].append(201.5), "without a height or a time"),
        (lambda f: f["geometry"]["coordinates"][0].reverse(), "longitude comes first"),
        (lambda f: f["geometry"]["coordinates"].__setitem__(0, [-83.417256, 45.06]), "more than 5 decimals"),
        (lambda f: f["geometry"]["coordinates"].__setitem__(0, ["-83.4", 45.06]), "has to be [longitude"),
        (lambda f: f["geometry"]["coordinates"].__setitem__(0, [float("nan"), 45.06]), "not in Michigan"),
        (lambda f: f["geometry"].update(coordinates=[[-83.4, 45.06]] * 2), "two points"),
        (lambda f: f["geometry"].update(coordinates=[]), "two points"),
        (lambda f: f["geometry"].update(coordinates=None), "has to be [longitude"),
    ],
)
def test_a_line_with_anything_else_is_refused(folder, change, said):
    with pytest.raises(ValueError, match="surveys/pine-lake") as error:
        folder(filed(drawn(*STRETCH), broken(change)))
    assert said in str(error.value) and "line 2" in str(error.value)


@pytest.mark.parametrize(
    "name",
    [
        *("", "  ", "a\nb", "x" * 101, 5, None),
        *("hike.gpx", "walk 3.geojson", "2026-07-04", "4/7/2026", "Walked July 4", "4 July", "Sept. 2026", "at 10:45", "20260704"),
        *("3f2a9c1e", "6fa459ea-ee8a-3ca4-894e-db77e160355e", "k7qz91xmw2vb", "ann@example.org", "https://example.org/x"),
        *("from 3 hikers", "two people", "seen by several walkers", "12 GPS tracks", "walked 4 times"),
        *("Pine Loop (hikers: 3)", "Pine Loop - eleven hikers", "Pine Loop - walked at 8pm", "hikers who sent this: 3", "3Hikers", "ElevenHikers", "hikers_3"),
        *("twenty-one people", "twentyone people", "a dozen walks", "the second walker", "sent twice", "\u0663 hikers", "\uff13 hikers", "one track", "HIKERS THREE"),
        *("8 p.m.", "at 8.30 am", "20:15", "eight o'clock", "Pine Loop, noon", "in the morning", "half past eight", "20h15", "at sunset", "at 8"),
    ],
)
def test_the_name_of_a_line_tells_nothing_about_who_sent_it(folder, name):
    with pytest.raises(ValueError, match="`name` of line 1"):
        folder(filed(drawn(*STRETCH, name=name)))


@pytest.mark.parametrize("name", ["Trail 4, from the power line to South Pinegrove Drive", "St. Ignace Loop", "M-28 to County Road 510", "Marsh 2", "Maple Trail", "1836 Trail", *PLACES])
def test_the_name_of_a_trail_can_have_numbers(folder, name):
    assert folder(filed(drawn(*STRETCH, name=name)))


def test_the_names_of_our_own_hikes_would_do():
    names = {h["name"] for p in (ROOT / "hikes").glob("*.json") for h in json.loads(p.read_text())["hikes"]}
    # A few can look like a count, and a line can always be named after something else. More than that, and the filter is too wide.
    assert len(names) > 1000 and sum(map(surveys.tells, names)) <= len(names) / 500


BAD = ["2026-07-04", "pine-2026-07-04", "Pine Lake", "pine_lake", "from-3-hikers", "pine-3f2a9c1e", "pine-july-4", "ann-hikers-eleven", "ann-8pm"]


@pytest.mark.parametrize("name", BAD)
def test_the_name_of_the_file_tells_nothing_either(folder, name):
    with pytest.raises(ValueError, match="name the file after the place") as error:
        folder(filed(), name=name)
    # The log of a refused build is public too, whatever else is wrong with the file.
    said = [str(error.value)]
    for body in (filed(dated="2026-07-04"), {**filed(), "kind": "x"}, {k: v for k, v in filed().items() if k != "kind"}, "{", "[]"):
        with pytest.raises(ValueError, match="surveys/") as error:
            folder(body, name=name)
        said.append(str(error.value))
    with pytest.raises(ValueError, match="there is no") as error:
        folder(filed(), hikes=[{"id": "h", **OVER, "drawn": name}])
    assert not any(name in x for x in [*said, str(error.value)])


def test_a_survey_of_the_ground_is_read_as_before(folder):
    body = {"owner": "Survey", "title": "laser scan", "dated": "May 2018", "accuracy": 5, "source": "https://example.org", "features": [], "note": "x"}
    assert folder(body, name="2018_scan") == {"2018_scan": body}


# The hike that takes it


@pytest.mark.parametrize(
    ("more", "said"),
    [
        ({}, "either `may_be_private` or `public_land`"),
        ({**PRIVATE, **PUBLIC}, "either `may_be_private` or `public_land`"),
        ({"may_be_private": " "}, "has to say why"),
        ({"public_land": True}, "`public_land` has to have"),
        ({"public_land": {"url": "https://example.org"}}, "`public_land` has to have"),
        ({"public_land": {"url": "https://example.org", "quote": ""}}, "`public_land` has to have"),
        ({"public_land": {"url": "the county", "quote": "Public"}}, "has to be an address"),
        ({**PRIVATE, "drawn": "pine"}, "there is no surveys/pine.geojson"),
    ],
)
def test_a_hike_has_to_say_whose_land_the_line_is_on(folder, more, said):
    with pytest.raises(ValueError, match="^h: ") as error:
        folder(filed(), hikes=[{"id": "h", **OVER, **more}])
    assert said in str(error.value)


def test_only_a_hike_through_points_can_take_it(folder):
    with pytest.raises(ValueError, match="only a hike with `through`"):
        folder(filed(), hikes=[{"id": "h", "osm": ["A"], "drawn": "pine-lake", **PRIVATE}])
    for land in (PRIVATE, PUBLIC):
        assert folder(filed(), hikes=[{"id": "h", **OVER, **land}])


def test_a_hike_that_hikers_helped_to_draw_says_so(hike, tmp_path):
    save(tmp_path, filed())
    found = hike({**OVER, **PUBLIC}, osm=OSM)
    assert found["issues"] == ["0.3 mi of this trail is drawn by TrailGood with the help of hikers' GPS, to within 15 m. OpenStreetMap does not show it there"]
    assert found["confidence"] == "needs_review" and found["shape"] == "one_way" and found["trail_miles"] == 1.49
    assert found["sources"] == ["OpenStreetMap", "TrailGood, with the help of hikers' GPS"]
    (stretch,) = found["from_map"]
    assert {k: v for k, v in stretch.items() if k != "line"} == {
        "map": "TrailGood, with the help of hikers' GPS",
        "url": "https://github.com/esaueng/trailgood-data#lines-that-hikers-sent",
        "kind": "field_report",
        "accuracy_m": 15,
        "miles": 0.25,
    }
    # Alone it is no line of OpenStreetMap, and nothing tells the year.
    alone = hike({**ALONE, **PRIVATE}, osm=OSM)
    assert alone["sources"] == ["TrailGood, with the help of hikers' GPS"] and alone["may_be_private"] == PRIVATE["may_be_private"]
    for h in (found, alone):
        said = report([h], [], {"name": "R"}) + json.dumps({k: v for k, v in h.items() if not k.startswith("_") and k != "geometry"})
        assert "2026" not in said.replace(f"Built {said.split('Built ')[1][:10]}", "") and "also in TrailGood" not in said


def test_a_survey_and_a_field_report_with_one_line_are_two_things(hike, tmp_path):
    body = filed()
    save(tmp_path, body)
    ours = hike({**ALONE, **PRIVATE}, osm=OSM)
    save(tmp_path, {"owner": "Survey", "title": "laser scan", "dated": "May 2018", "accuracy": 15, "source": "https://example.org/scan", "features": body["features"]})
    scan = hike({**ALONE, **PRIVATE}, osm=OSM)
    assert ours["geometry"].equals(scan["geometry"]) and ours["digest"] != scan["digest"]
    assert scan["sources"] == ["Survey"] and scan["from_map"][0]["map"] == "Survey, laser scan, May 2018" and "kind" not in scan["from_map"][0]


def test_a_person_can_approve_it_and_it_still_says_where_it_is_from(hike, tmp_path, monkeypatch):
    save(tmp_path, filed())
    mark = hike({**OVER, **PUBLIC}, osm=OSM)["digest"]
    from trailgood.build import Build

    monkeypatch.setattr(Build, "_ways_back", lambda self, built: None)
    (tmp_path / "reviews/r.json").write_text(json.dumps({"reviews": [{"hike": "h", "digest": mark}]}))
    (found,) = Build(tmp_path, "r").run()
    assert found["confidence"] == "checked" and found["from_map"][0]["kind"] == "field_report" and "hikers' GPS" in found["issues"][0]


def test_it_never_confirms_a_trail(hike, tmp_path):
    both = ["OpenStreetMap", surveys.NAME]
    assert independent(both) == 1 and independent([*both, "Michigan DNR"]) == 2
    assert label([], independent(both), 1.0, False) == "unverified"
    # Not the one that it is drawn beside, whether that hike takes it or not.
    along = way(1, (0, 0), (2400, 0), name="Shore Trail")
    save(tmp_path, filed(drawn((0, 5), (2400, 5))))
    for definition in ({"osm": ["Shore Trail"]}, {"through": line((0, 0), (2400, 0)), "miles": 1.49}):
        found = hike(definition, osm=[along])
        assert (found["confidence"], found["sources"], found["other_source_shows"]) == ("unverified", ["OpenStreetMap"], None)
    # And where an agency shows all of it, a person still has to look.
    save(tmp_path, filed())
    found = hike({**OVER, **PUBLIC}, [dnr("A", (0, 0), (1004, 0), (1200, 50), (1395, 0), (2400, 0))], OSM)
    assert found["other_source_shows"] == 1 and found["sources"] == ["OpenStreetMap", "Michigan DNR", surveys.NAME]
    assert found["blind_label"] == found["confidence"] == "needs_review"
    assert "100% also in Michigan DNR\n" in report([found], [], {"name": "R"})


def test_no_map_settles_a_difference_for_it(hike, tmp_path):
    save(tmp_path, filed())
    trail = dnr("A", (0, 0), (1000, 0), (1000, 900), (1400, 900), (1400, 0), (2400, 0))
    found = hike({**OVER, **PUBLIC, "dnr": ["A"], "draw": "OpenStreetMap"}, [trail], OSM)
    assert "The agency shows 1.3 mi of this trail where this line does not go" in found["issues"]
    assert not any("follows OpenStreetMap" in x or "where OpenStreetMap does not" in x for x in found["issues"] + found["remarks"])


def test_a_closure_as_far_from_it_as_it_is_good_counts(hike, tmp_path):
    save(tmp_path, filed(accuracy=40))
    shut = dnr("Shore Trail", (1100, 60), (1200, 85), (1300, 60), number=3, **CLOSED)
    assert hike({**OVER, **PUBLIC}, osm=OSM, closures=[shut])["access"]["status"] == "partly_closed"


# Land


def test_a_line_in_a_private_park_is_left_out_like_a_path_of_openstreetmap(hike, tmp_path, capsys):
    save(tmp_path, filed())
    park = {"id": "way/9", "tags": {"name": "Club", "access": "private"}, "area": square(1100, -100, 200, 300)}
    mapped = [*OSM, way(3, *STRETCH)]
    through_osm = {"through": OVER["through"], "miles": 1.49}
    assert hike(through_osm, osm=mapped)["trail_miles"] == 1.49
    for definition, osm in ((through_osm, mapped), ({**OVER, **PUBLIC}, OSM), ({**OVER, **PRIVATE}, OSM)):
        with pytest.raises(IndexError):  # there is no such hike
            hike(definition, osm=osm, parks=[park])
    assert "surveys/pine-lake.geojson is in a park that OpenStreetMap says is not open to everyone" in capsys.readouterr().out
    # Not even over a strip so narrow that it could be a gap in the map.
    strip = park | {"area": square(1196, -100, 8, 300)}
    with pytest.raises(IndexError):
        hike({**OVER, **PUBLIC}, osm=OSM, parks=[strip])
    # In a park that is open, or beside one that is not, it stays.
    for area, access in ((park["area"], "yes"), (square(1100, 200, 200, 300), "private")):
        assert hike({**OVER, **PUBLIC}, osm=OSM, parks=[{**park, "tags": {"name": "Club", "access": access}, "area": area}])["trail_miles"] == 1.49


def test_a_line_along_a_private_path_says_so(hike, tmp_path):
    save(tmp_path, filed())
    private = way(3, *((x, y + 8) for x, y in STRETCH), access="private")
    found = hike({**OVER, **PUBLIC}, osm=[*OSM, private])
    assert "0.3 mi of what hikers helped to draw is along a way that OpenStreetMap says is not open to everyone" in found["issues"]
    assert found["access"]["barred"] and found["digest"] != hike({**OVER, **PUBLIC}, osm=OSM)["digest"]
    # One that only crosses it does not matter.
    across = way(3, (1150, -300), (1150, 300), access="private")
    found = hike({**OVER, **PUBLIC}, osm=[*OSM, across])
    assert len(found["issues"]) == 1 and not found["access"]["barred"]


def test_an_approval_is_for_one_file_as_good_as_it_was(hike, tmp_path):
    save(tmp_path, filed())
    first = hike({**ALONE, **PRIVATE}, osm=OSM)
    save(tmp_path, filed(accuracy=15.0, also_shown="https://example.org"))  # nothing of the line has changed
    assert hike({**ALONE, **PRIVATE}, osm=OSM)["digest"] == first["digest"]
    save(tmp_path, filed(), "other-lake")
    other = hike({**ALONE, **PRIVATE, "drawn": "other-lake"}, osm=OSM)
    save(tmp_path, filed(accuracy=45))
    rougher = hike({**ALONE, **PRIVATE}, osm=OSM)
    save(tmp_path, filed(accuracy=15.00001))  # which the hike says as 16 m
    hardly = hike({**ALONE, **PRIVATE}, osm=OSM)
    assert all(first["geometry"].equals(h["geometry"]) for h in (other, rougher, hardly))
    assert len({h["digest"] for h in (first, other, rougher, hardly)}) == 4


# What it corrects


def test_a_hike_that_it_corrects_says_so_until_it_takes_it(hike, tmp_path):
    save(tmp_path, filed(corrects="h"))
    osm = [way(1, (0, 0), (2400, 0), name="A")]
    trail = [dnr("A", (0, 0), (2400, 0))]
    plain = hike({"osm": ["A"]}, trail, osm)
    assert plain["remarks"] == [f"TrailGood has drawn a part of this trail anew with the help of hikers' GPS. It is not in this line yet: {surveys.ABOUT}"]
    assert plain["confidence"] == "sources_agree" and not plain["issues"]
    assert not hike({**OVER, **PUBLIC}, osm=OSM)["remarks"]
    # To name the file is not to take it: here the way through the points is all on the map.
    unused = hike({"through": line((0, 0), (900, 0)), "miles": 0.56, "drawn": "pine-lake", **PUBLIC}, osm=OSM)
    assert unused["remarks"] == plain["remarks"] and not unused["from_map"] and unused["sources"] == ["OpenStreetMap"]
    save(tmp_path, filed(corrects="another"))
    with pytest.raises(ValueError, match="names no hike"):
        hike({"osm": ["A"]}, osm=osm)


def test_the_line_is_where_it_was_drawn(hike, tmp_path):
    save(tmp_path, filed())
    built = to_metres(shapely.LineString(hike({**ALONE, **PRIVATE}, osm=OSM)["from_map"][0]["line"]))
    assert built.hausdorff_distance(to_metres(shapely.LineString(line(*STRETCH)))) < 2
