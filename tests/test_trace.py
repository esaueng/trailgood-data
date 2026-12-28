"""Following the trails on a picture of a map made up here."""

import hashlib
import json

import numpy as np
import pytest
import shapely
from made_up import ORIGIN
from PIL import Image, ImageDraw

from trailgood import trace
from trailgood.geometry import to_metres

GREEN, METRES = (30, 130, 60), 5.0
CORNERS = {("A", "1"): (50, 40), ("A", "2"): (400, 40), ("A", "3"): (750, 40), ("B", "1"): (50, 540), ("B", "2"): (400, 540), ("B", "3"): (750, 540)}
TRAIL = [(100, 100), (300, 120), (420, 300), (650, 450)]


def ground(x, y):
    """The page is turned a little, as north is not quite up."""
    turn = np.array([[np.cos(0.05), np.sin(0.05)], [np.sin(0.05), -np.cos(0.05)]])
    return tuple(np.array([ORIGIN.x, ORIGIN.y]) + METRES * (turn @ (x, y)))


def roads(**moved):
    """Where the roads cross on the ground."""
    return {frozenset(names): [shapely.Point(ground(*at))] for names, at in CORNERS.items()} | moved


def picture(*trails, gap=None):
    image = Image.new("RGB", (800, 600), "white")
    pen = ImageDraw.Draw(image)
    for (a, _), (x, y) in CORNERS.items():
        pen.line([(0, y), (800, y)], fill="black", width=2)
        pen.line([(x, 0), (x, 600)], fill="black", width=2)
    for trail in trails or [TRAIL]:
        pen.line(trail, fill=GREEN, width=5, joint="curve")
    if gap:
        pen.rectangle(gap, fill="white")
    return image


def plan(**changes):
    points = [{"at": list(at), "roads": list(names)} for names, at in CORNERS.items()]
    frame = [[0, 0], [800, 0], [800, 600], [0, 600]]
    # Only roughly where the trail goes: up to 8 pixels off, and with no point at its corner.
    trails = {"Green Trail": [[[96, 104], [200, 116], [380, 246], [655, 455]]]}
    return {"points": points, "ink": {"colour": list(GREEN), "within": 30}, "frame": frame, "trails": trails} | changes


def test_where_roads_cross_is_looked_up(tmp_path):
    nodes = {1: (0, 0), 2: (0.01, 0), 3: (0.01, 0.01), 4: (0.02, 0), 5: (0.5, 0), 6: (0.02, 0.01), 7: (0.02, 0.02)}
    ways = [("Main Street", (1, 2, 4, 5)), ("Oak Road", (2, 3)), ("Elm Road", (5, 3)), (None, (4, 6)), ("Main Street", (1, 6)), (None, (6, 7))]
    text = "".join(f'<node id="{i}" version="1" lon="{-84 + x}" lat="{45 + y}"/>' for i, (x, y) in nodes.items())
    for i, (name, at) in enumerate(ways, 1):
        tags = '<tag k="highway" v="road"/>' + (f'<tag k="name" v="{name}"/>' if name else "")
        text += f'<way id="{i}" version="1">{"".join(f"<nd ref='{n}'/>" for n in at)}{tags}</way>'
    (tmp_path / "map.osm").write_text(f'<osm version="0.6">{text}</osm>')
    found = trace.crossings(tmp_path / "map.osm", (-84.1, 44.9, -83.9, 45.1))
    named = {k: v for k, v in found.items() if not any(road.startswith("way/") for road in k)}
    assert set(named) == {frozenset(("Main Street", "Oak Road")), frozenset(("Oak Road", "Elm Road"))}  # the last one is outside
    ((place, *_),) = (named[k] for k in named if "Main Street" in k)
    assert place.distance(to_metres(shapely.Point(-83.99, 45))) < 0.1
    # A road without a name goes by its number, and so may any other. Where a road goes over into its next piece, none meet.
    places = [to_metres(shapely.Point(-83.98, y)) for y in (45, 45.01)]
    for road, where in (("Main Street", places), ("way/1", places[:1]), ("way/5", places[1:])):
        met = found[frozenset((road, "way/4"))]
        assert len(met) == len(where) and all(min(p.distance(q) for q in met) < 0.1 for p in where)
    assert {k for k in found if "way/5" in k} == {frozenset(("way/5", "way/4")), frozenset(("way/5", "way/6"))}
    assert len(found[frozenset(("way/4", "way/6"))]) == 1  # two without a name are not one road


def test_a_trail_is_placed_by_the_roads_around_it():
    ((name, line),), about = trace.traced(picture(), plan(), roads())
    truth = shapely.LineString([ground(*p) for p in TRAIL])
    assert name == "Green Trail" and shapely.hausdorff_distance(to_metres(line), truth) < 3 * METRES
    assert to_metres(line).length == pytest.approx(truth.length, rel=0.02)
    assert about["accuracy"] < 1 and about["metres_per_pixel"] == METRES and about["on_ink"] > 0.98
    assert about["not_traced_miles"] == 0


def test_a_trail_that_nobody_named_is_reported():
    _, about = trace.traced(picture(TRAIL, [(100, 300), (100, 500)]), plan(), roads())
    assert about["not_traced_miles"] == pytest.approx(200 * METRES / 1609.344, rel=0.1)


def test_a_wrong_crossing_is_refused():
    wrong = {frozenset(("A", "2")): [shapely.Point(ground(420, 40))]}
    with pytest.raises(ValueError, match="m from where it is"):
        trace.traced(picture(), plan(), roads() | wrong)


def test_a_small_error_of_a_crossing_counts():
    off = {frozenset(("A", "2")): [shapely.Point(ground(404, 40))]}
    _, about = trace.traced(picture(), plan(), roads() | off)
    assert about["accuracy"] >= 4 * METRES


def test_roads_that_cross_twice_are_told_apart_by_the_others():
    twice = {frozenset(("A", "2")): [shapely.Point(ground(400, 300)), shapely.Point(ground(400, 40)), shapely.Point(ground(402, 40))]}
    _, about = trace.traced(picture(), plan(), roads() | twice)
    assert about["accuracy"] < 2 * METRES


@pytest.mark.parametrize(
    ("points", "match"),
    [
        (plan()["points"][:5], "it takes 6"),
        ([{"at": [x, 40], "roads": ["A", "1"]} for x in range(0, 600, 100)], "on one line"),
        ([*plan()["points"], {"at": [9, 9], "roads": ["A", "Z"]}], "do not meet here"),
    ],
)
def test_too_little_to_place_a_picture_is_refused(points, match):
    with pytest.raises(ValueError, match=match):
        trace.traced(picture(), plan(points=points), roads())


@pytest.mark.parametrize(
    ("way", "gap", "match"),
    [
        ([[100, 100], [100, 500]], None, "No trail within"),  # none is there
        ([[100, 100], [650, 450]], (330, 170, 370, 240), "with a gap of"),  # more than 100 m are missing
    ],
)
def test_a_line_that_leaves_the_ink_is_refused(way, gap, match):
    with pytest.raises(ValueError, match=match):
        trace.traced(picture(gap=gap), plan(trails={"Green Trail": [way]}), roads())


@pytest.mark.parametrize("colour", ["white", "wood"])
def test_a_colour_that_is_an_area_and_no_line_is_refused(colour):
    image = picture()
    if colour == "wood":  # the trail goes through a forest of its own colour
        ImageDraw.Draw(image).rectangle((200, 60, 380, 300), fill=GREEN)
    ink = {"colour": [255, 255, 255], "within": 30} if colour == "white" else plan()["ink"]
    with pytest.raises(ValueError, match="of the line is on"):
        trace.traced(image, plan(ink=ink), roads())


@pytest.mark.parametrize("colour", ["white", "wood"])
def test_the_edge_of_an_area_is_no_line_either(colour):
    image = Image.new("RGB", (800, 600), "white")
    if colour == "wood":
        ImageDraw.Draw(image).rectangle((100, 100, 600, 400), fill=GREEN)
    ink = {"colour": [255, 255, 255], "within": 30} if colour == "white" else plan()["ink"]
    edge = [[x, 1 if colour == "white" else 101] for x in range(110, 590, 10)]
    with pytest.raises(ValueError, match="of the line is on"):
        trace.traced(image, plan(ink=ink, trails={"Edge": [edge]}), roads())


@pytest.mark.parametrize("trail", [[(150, 100), (550, 500)], [(100, 300), (650, 300)], [(150, 200), (650, 407)]])
def test_a_thick_line_is_a_line_in_every_direction(trail):
    def drawn(width):
        image = Image.new("RGB", (800, 600), "white")
        ImageDraw.Draw(image).line(trail, fill=GREEN, width=width)
        return trace.traced(image, plan(trails={"Thick": [[list(p) for p in trail]]}), roads())

    with pytest.raises(ValueError, match="of the line is on"):
        drawn(26)  # 130 m
    ((_, line),), about = drawn(16)  # 80 m
    assert about["on_ink"] > 0.98
    assert shapely.hausdorff_distance(to_metres(line), shapely.LineString([ground(*p) for p in trail])) < 8 * METRES


@pytest.mark.parametrize("widest", [1, 2, 9, 10])
@pytest.mark.parametrize("turned", [False, True])
def test_a_line_is_as_wide_as_it_may_be_and_not_a_pixel_more(widest, turned):
    for width in (widest, widest + 1):
        ink = np.zeros((60, 80), dtype=bool)
        ink[20 : 20 + width] = True
        lines = trace._lines_of(ink.T, widest).T if turned else trace._lines_of(ink, widest)
        # Not at its ends, where it leaves the picture and has corners.
        assert (lines == (ink & (width == widest)))[:, 10:-10].all()


def test_a_line_that_leads_into_an_area_ends_there():
    ink = np.zeros((60, 80), dtype=bool)
    ink[28:32], ink[10:50, 40:70] = True, True
    lines = trace._lines_of(ink, 10)
    assert lines[28:32, :39].all() and lines[28:32, 72:].all() and not lines[14:46, 44:66].any()


def at(metres):
    """Where the roads cross when a pixel covers this much."""
    return {frozenset(names): [shapely.Point(ground(x * metres / METRES, y * metres / METRES))] for names, (x, y) in CORNERS.items()}


def test_a_line_of_exactly_100_m_is_taken_at_every_scale():
    """A pixel covers a share of that, which a computer rounds one way or the other."""
    for pixels in range(10, 200):
        fit, *_ = trace.fitted(plan()["points"], at(100 / pixels))
        assert trace.scale(fit)[1] == pixels
    image = Image.new("RGB", (800, 600), "white")
    ImageDraw.Draw(image).rectangle((100, 300, 650, 323), fill=GREEN)
    _, about = trace.traced(image, plan(trails={"Wide": [[[130, 312], [620, 312]]]}), at(100 / 24))
    assert about["on_ink"] == 1


@pytest.mark.parametrize("pixels", [10, 23, 24, 25, 27, 49])
def test_a_gap_of_exactly_100_m_is_taken_at_every_scale(pixels):
    def drawn(gap):
        image = Image.new("RGB", (800, 600), "white")
        pen = ImageDraw.Draw(image)
        pen.line([(100, 300), (650, 300)], fill=GREEN, width=5)
        pen.rectangle((350, 200, 349 + gap, 400), fill="white")
        return trace.traced(image, plan(trails={"Gap": [[[130, 300], [620, 300]]]}), at(100 / pixels))

    drawn(pixels)
    with pytest.raises(ValueError, match="with a gap of"):
        drawn(pixels + 1)


def test_a_picture_with_too_few_pixels_is_refused():
    """At 40 m a pixel, a trail three pixels wide would be 120 m. Exactly 10 m is not too much."""
    with pytest.raises(ValueError, match="A pixel covers 40 m"):
        trace.traced(picture(), plan(), at(40))
    for metres in (10, 5, 4, 2.5, 2, 1):
        assert trace.traced(picture(), plan(), at(metres))[1]["metres_per_pixel"] == metres


@pytest.mark.parametrize("squeezed", [lambda x, y: (x + y / 5, 0), lambda x, y: (x, y / 2)])
def test_crossings_that_squeeze_the_picture_are_refused(squeezed):
    """All on one line, or half as far apart in one direction as in the other."""
    found = {frozenset(names): [shapely.Point(ground(*squeezed(*at)))] for names, at in CORNERS.items()}
    with pytest.raises(ValueError, match="squeeze the picture"):
        trace.traced(picture(), plan(), found)


@pytest.mark.parametrize(("count", "squeeze", "good"), [(12, 0.85, True), (11, 0.85, False), (12, 0.75, False), (6, 0.95, True)])
def test_a_map_that_was_fitted_to_a_page_takes_twice_as_many_crossings(count, squeeze, good):
    spots = [(x, y) for y in (40, 290, 540) for x in (50, 280, 520, 750)][:count] if count > 6 else [*CORNERS.values()]
    points = [{"at": list(at), "roads": ["A", str(i)]} for i, at in enumerate(spots)]
    found = {frozenset(("A", str(i))): [shapely.Point(ground(x, y * squeeze))] for i, (x, y) in enumerate(spots)}
    if good:
        ((_, line),), about = trace.traced(picture(), plan(points=points), found)
        truth = shapely.LineString([ground(x, y * squeeze) for x, y in TRAIL])
        assert about["accuracy"] < 1 and shapely.hausdorff_distance(to_metres(line), truth) < 3 * METRES
    else:
        with pytest.raises(ValueError, match="squeeze the picture"):
            trace.traced(picture(), plan(points=points), found)


def test_a_crossing_that_the_map_draws_elsewhere_is_measured_and_not_used():
    more = {("C", str(i)): (150 + 100 * i, 290) for i in range(9 - len(CORNERS))}  # nine good ones and one other are ten
    points = plan()["points"] + [{"at": list(at), "roads": list(names)} for names, at in more.items()]
    found = roads() | {frozenset(names): [shapely.Point(ground(*at))] for names, at in more.items()}
    found |= {frozenset(("D", str(i))): [shapely.Point(ground(600, 200 + i))] for i in range(2)}
    off = [{"at": [620, 200 + i], "roads": ["D", str(i)], "why": "Drawn elsewhere."} for i in range(2)]
    _, about = trace.traced(picture(), plan(points=points, misplaced=off[:1]), found)
    assert about["accuracy"] < 1 and about["misplaced"] == [off[0] | {"miss": 20 * METRES}]
    with pytest.raises(ValueError, match="too many to trust"):
        trace.traced(picture(), plan(points=points, misplaced=off), found)
    with pytest.raises(ValueError, match="do not meet here"):
        trace.traced(picture(), plan(points=points, misplaced=[off[0] | {"roads": ["D", "Z"]}]), found)


def test_each_trail_can_have_its_own_colour():
    red, second = (200, 30, 30), [(100, 400), (300, 500)]
    image = picture()
    ImageDraw.Draw(image).line(second, fill=red, width=5)
    trails = plan()["trails"] | {"Red Trail": [[list(p) for p in second]]}
    lines, about = trace.traced(image, plan(trails=trails, ink={"Green Trail": plan()["ink"], "Red Trail": {"colour": list(red), "within": 30}}), roads())
    assert [name for name, _ in lines] == ["Green Trail", "Red Trail"] and about["not_traced_miles"] == 0
    assert shapely.hausdorff_distance(to_metres(lines[1][1]), shapely.LineString([ground(*p) for p in second])) < 3 * METRES
    with pytest.raises(ValueError, match="No trail within"):
        trace.traced(image, plan(trails=trails), roads())
    # What nobody traced counts in every colour.
    image = picture(TRAIL, [(400, 510), (550, 510)])
    ImageDraw.Draw(image).line(second, fill=red, width=5)
    ImageDraw.Draw(image).line([(600, 200), (700, 200)], fill=red, width=5)
    _, about = trace.traced(image, plan(trails=trails, ink={"Green Trail": plan()["ink"], "Red Trail": {"colour": list(red), "within": 30}}), roads())
    assert about["not_traced_miles"] == pytest.approx(250 * METRES / 1609.344, rel=0.1)


def test_a_crossing_counts_once():
    """Twice the same one would vouch for itself when the other is left out."""
    three = [p for p in plan()["points"] if p["roads"] in (["A", "1"], ["A", "3"], ["B", "2"])]
    wrong = {frozenset(("A", "3")): [shapely.Point(ground(810, 40))]}
    with pytest.raises(ValueError, match="one place"):
        trace.traced(picture(), plan(points=three * 2), roads() | wrong)
    # Three roads meet in one place. Their pairs are one crossing.
    found = roads() | {frozenset(("A", "C")): roads()[frozenset(("A", "1"))]}
    with pytest.raises(ValueError, match="A and 1, and A and C are one place"):
        trace.traced(picture(), plan(points=[*plan()["points"], {"at": [51, 41], "roads": ["A", "C"]}]), found)


def test_a_name_printed_over_a_trail_does_not_end_it():
    (_, line), about = *trace.traced(picture(gap=(350, 190, 362, 212)), plan(), roads())[0], None
    assert to_metres(line).length == pytest.approx(shapely.LineString(TRAIL).length * METRES, rel=0.02)


def test_dashes_are_one_line():
    image, pen = picture([(0, 0), (1, 0)]), None
    pen = ImageDraw.Draw(image)
    for x in range(100, 600, 20):
        pen.line([(x, 300), (x + 11, 300)], fill=GREEN, width=5)
    way = plan(trails={"Dashed": [[[100, 300], [590, 300]]]})
    with pytest.raises(ValueError, match="of the line is on"):
        trace.traced(image, way, roads())
    ((_, line),), _ = trace.traced(image, way | {"ink": way["ink"] | {"dash": 12}}, roads())
    assert to_metres(line).length == pytest.approx(490 * METRES, rel=0.03)


def test_a_trail_far_outside_the_crossings_is_refused():
    near = {names: at for names, at in CORNERS.items()}
    points = [{"at": [x / 3, y / 3], "roads": list(names)} for names, (x, y) in near.items()]
    found = {frozenset(names): [shapely.Point(ground(x / 3, y / 3))] for names, (x, y) in near.items()}
    with pytest.raises(ValueError, match="too far outside"):
        trace.traced(picture(), plan(points=points), found)


def test_a_picture_is_read_from_a_page_of_a_pdf(tmp_path):
    pytest.importorskip("pypdf")
    picture().save(tmp_path / "map.png")
    picture().save(tmp_path / "map.pdf", quality=95)
    for name in ("map.png", "map.pdf"):
        ((_, line),), _ = trace.traced(trace.picture_of(tmp_path / name), plan(), roads())
        assert to_metres(line).length == pytest.approx(shapely.LineString(TRAIL).length * METRES, rel=0.02)


def drawn_pdf(path, says):
    """A page of a PDF with lines and words, and no picture."""
    lines = [([(x, 0), (x, 600)], "0 0 0 RG 2 w") for x in (50, 400, 750)] + [([(0, y), (800, y)], "0 0 0 RG 2 w") for y in (40, 540)]
    lines.append((TRAIL, f"{' '.join(str(c / 255) for c in GREEN)} RG 5 w"))
    page = [f"{pen} {' '.join(f'{x} {600 - y} {how}' for (x, y), how in zip(at, 'mlllll', strict=False))} S" for at, pen in lines]
    page = "\n".join([*page, f"BT /F 9 Tf 60 300 Td ({says}) Tj ET"])
    parts = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>"]
    parts += ["<</Type/Page/Parent 2 0 R/MediaBox[0 0 800 600]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>"]
    parts += [f"<</Length {len(page)}>>stream\n{page}\nendstream", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    text, starts = "%PDF-1.4\n", []
    for i, part in enumerate(parts, 1):
        starts.append(len(text))
        text += f"{i} 0 obj{part}endobj\n"
    rows = "".join(f"{s:010} 00000 n \n" for s in starts)
    path.write_text(f"{text}xref\n0 6\n0000000000 65535 f \n{rows}trailer<</Size 6/Root 1 0 R>>\nstartxref\n{len(text)}\n%%EOF")


def test_a_map_without_a_picture_is_drawn_first(tmp_path):
    pytest.importorskip("pypdf")
    pytest.importorskip("pypdfium2")
    drawn_pdf(tmp_path / "map.pdf", "GREEN TRAIL")
    with pytest.raises(ValueError, match="has no picture on it"):
        trace.picture_of(tmp_path / "map.pdf")
    double = {k: [{**p, "at": [2 * c for c in p["at"]]} for p in v] if k == "points" else v for k, v in plan().items()}
    double |= {"trails": {"Green Trail": [[[2 * x, 2 * y] for x, y in TRAIL]]}, "frame": [[0, 0], [1600, 0], [1600, 1200], [0, 1200]]}
    image = trace.picture_of(tmp_path / "map.pdf", wide=1600)
    ((_, line),), about = trace.traced(image, double, roads())
    assert image.size == (1600, 1200) and about["metres_per_pixel"] == METRES / 2
    assert shapely.hausdorff_distance(to_metres(line), shapely.LineString([ground(*p) for p in TRAIL])) < 2 * METRES


def test_words_that_one_program_does_not_find_are_read_by_another(tmp_path, monkeypatch):
    pypdf = pytest.importorskip("pypdf")
    pytest.importorskip("pypdfium2")
    drawn_pdf(tmp_path / "map.pdf", "0.4 mi. 0.7 mi.")
    monkeypatch.setattr(pypdf.PageObject, "extract_text", lambda self: "")  # as it does when a page has too much drawn on it
    assert trace.said(tmp_path / "map.pdf", ["0.4 mi. 0.7 mi."]) == ["0.4 mi. 0.7 mi."]
    with pytest.raises(ValueError, match="map.pdf does not say '0.8 mi.'"):
        trace.said(tmp_path / "map.pdf", ["0.7 mi.", "0.8 mi."])


def test_a_map_can_be_good_for_its_words_only(tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    pytest.importorskip("pypdfium2")
    saved = tmp_path / ".cache" / "pictures" / "p"
    saved.parent.mkdir(parents=True)
    drawn_pdf(saved, "GREEN TRAIL - 2.5  MILES")
    about = {"owner": "DNR", "title": "T", "dated": "2002", "source": "https://example.org/map", "terms": "Free"}
    about |= {"sha256": hashlib.sha256(saved.read_bytes()).hexdigest(), "quotes": ["GREEN TRAIL - 2.5 MILES"]}
    (tmp_path / "pictures").mkdir()
    (tmp_path / "pictures" / "p.json").write_text(json.dumps(about))
    monkeypatch.setattr(trace, "ROOT", tmp_path)
    trace.main([])
    made = json.loads((tmp_path / "pictures" / "p.geojson").read_text())
    assert made["quotes"] == about["quotes"] and made["features"] == [] and "accuracy" not in made
    (tmp_path / "pictures" / "p.json").write_text(json.dumps(about | {"quotes": ["GREEN TRAIL - 3.5 MILES"]}))
    with pytest.raises(ValueError, match="does not say 'GREEN TRAIL - 3.5 MILES'"):
        trace.main([])


def test_a_map_can_go_on_over_several_pages(tmp_path, monkeypatch):
    """The second one has the rest of the trail, with one crossing drawn 4 pixels off. The last one only says how long the trail is."""
    rest = [(650, 450), (700, 300), (600, 100)]
    other = [(100, 300), (100, 500)]  # on both, and not in the plan
    red = Image.fromarray(np.asarray(picture(rest, other))[..., [1, 0, 2]])
    sheets, texts = {0: picture(TRAIL, other), 2: red}, {2: ["GREEN TRAIL"], 3: ["2.5 MILES"]}
    monkeypatch.setattr(trace, "picture_of", lambda path, page=0, wide=0: sheets[page])
    monkeypatch.setattr(trace, "said", lambda path, quotes, page=0: [q for q in quotes if q in texts[page]])
    monkeypatch.setattr(trace, "crossings", lambda extract, box: roads())
    monkeypatch.setattr(trace, "ROOT", tmp_path)
    saved = tmp_path / ".cache" / "pictures" / "p"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"map")
    first, second = plan(), plan(trails={"Green Trail": [[list(p) for p in rest]]})
    second["points"][0]["at"][0] += 4
    common = {"ink": first.pop("ink"), "frame": first.pop("frame")}  # goes for all pages that say nothing else
    second = {"page": 2, "quotes": ["GREEN TRAIL"], "points": second["points"], "trails": second["trails"]}
    second["ink"] = {"colour": [GREEN[1], GREEN[0], GREEN[2]], "within": 30}
    pages = [{"page": 0} | first, second, {"page": 3, "quotes": ["2.5 MILES"]}]
    about = {"owner": "DNR", "title": "T", "dated": "2002", "source": "https://example.org/map", "terms": "Free", "box": [-84, 45, -83, 46]}
    about |= {"sha256": hashlib.sha256(b"map").hexdigest(), "pages": pages}
    (tmp_path / "pictures").mkdir()
    (tmp_path / "pictures" / "p.json").write_text(json.dumps(about | common))
    trace.main([])
    made = json.loads((tmp_path / "pictures" / "p.geojson").read_text())
    good, worse = (page["accuracy"] for page in made["pages"][:2])
    assert good < 1 < 4 * METRES <= worse and made["accuracy"] == worse
    assert [f["properties"] for f in made["features"]] == [{"name": "Green Trail", "accuracy": a} for a in (good, worse)]
    assert [len(page["points"]) for page in made["pages"][:2]] == [6, 6] and made["pages"][2] == {"page": 3}
    assert [page["page"] for page in made["pages"]] == [0, 2, 3] and made["quotes"] == ["GREEN TRAIL", "2.5 MILES"]
    assert made["not_traced_miles"] == pytest.approx(2 * 200 * METRES / 1609.344, rel=0.1)
    on_the_ground = shapely.LineString([ground(*p) for p in rest])
    assert shapely.hausdorff_distance(to_metres(shapely.geometry.shape(made["features"][1]["geometry"])), on_the_ground) < 6 * METRES
    # A page that nothing places would lose its trails without a word.
    lost = [pages[0], {k: v for k, v in second.items() if k != "points"}]
    with pytest.raises(ValueError, match="Page 3 has trails, but no road crossings"):
        trace.read(saved, about | common | {"pages": lost}, roads())
    # One that does not fit is refused, however good the others are.
    second["points"][0]["at"][0] += 40
    (tmp_path / "pictures" / "p.json").write_text(json.dumps(about | common | {"pages": pages}))
    with pytest.raises(ValueError, match="from where it is"):
        trace.main(["p"])


def test_a_saved_map_is_read_and_another_one_is_refused(tmp_path, monkeypatch):
    saved = tmp_path / ".cache" / "pictures" / "p"
    saved.parent.mkdir(parents=True)
    picture().save(saved, "png")
    about = {"owner": "DNR", "title": "T", "dated": "2002", "source": "https://example.org/map", "terms": "Free", "box": [-84, 45, -83, 46]}
    about |= {"sha256": hashlib.sha256(saved.read_bytes()).hexdigest()}
    (tmp_path / "pictures").mkdir()
    (tmp_path / "pictures" / "p.json").write_text(json.dumps(plan() | about))
    monkeypatch.setattr(trace, "ROOT", tmp_path)
    monkeypatch.setattr(trace, "crossings", lambda extract, box: roads())
    trace.main([])
    made = json.loads((tmp_path / "pictures" / "p.geojson").read_text())
    assert [f["properties"]["name"] for f in made["features"]] == ["Green Trail"]
    assert made["dated"] == "2002" and made["sha256"] == about["sha256"] and made["accuracy"] < 1
    picture([(100, 100), (200, 200)]).save(saved, "png")
    with pytest.raises(SystemExit, match="another picture now"):
        trace.main(["p"])
