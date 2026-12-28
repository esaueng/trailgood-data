"""Heights along made-up trails, over ground that is easy to work out."""

import io
import json
import re
from pathlib import Path

import numpy as np
import pytest
import shapely
from made_up import ORIGIN, line, way
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

from trailgood import heights
from trailgood.elevation import FEET, Terrain, climb
from trailgood.geometry import to_degrees
from trailgood.osm import FORMAT

ZOOM = 12
LON, LAT = shapely.get_coordinates(to_degrees(ORIGIN))[0]


def tile_of(lon, lat):
    return int((lon + 180) / 360 * 2**ZOOM), int((1 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2 * 2**ZOOM)


def model(path, height, columns=(-1, 0, 1)):
    """A height model around the middle of the made-up region. `height` is of the columns and rows of all its cells."""
    left, top = tile_of(LON, LAT)
    with path.open("wb") as f:
        writer = Writer(f)
        tiles = [(left + dx, top + dy) for dx in columns for dy in (-1, 0, 1)]
        for x, y in sorted(tiles, key=lambda t: zxy_to_tileid(ZOOM, *t)):
            rows, across = np.mgrid[0:512, 0:512]
            v = np.round((height(across + (x - left) * 512, rows + (y - top) * 512) + 32768) * 256).astype(int)
            picture = io.BytesIO()
            Image.fromarray(np.dstack([v >> 16, v >> 8 & 255, v & 255]).astype(np.uint8)).save(picture, "PNG")
            writer.write_tile(zxy_to_tileid(ZOOM, x, y), picture.getvalue())
        about = {"tile_type": TileType.PNG, "tile_compression": Compression.NONE, "min_zoom": ZOOM, "max_zoom": ZOOM}
        nowhere = ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7", "center_zoom", "center_lon_e7", "center_lat_e7")
        writer.finalize(about | dict.fromkeys(nowhere, 0), {})
    return Terrain(path)


def decoded(text):
    """As the README tells it."""
    found, n, shift = [], 0, 0
    for c in text:
        value = ord(c) - 63
        n |= (value & 31) << shift
        shift += 5
        if value < 32:
            found.append((found[-1] if found else 0) + (~(n >> 1) if n & 1 else n >> 1))
            n = shift = 0
    return [v / 2 for v in found]


def feature(name, *lines, climb_ft=None, shape="loop"):
    return {"id": name, "properties": {"climb_ft": climb_ft, "shape": shape}, "geometry": {"type": "MultiLineString", "coordinates": [line(*points) for points in lines]}}


def on(ground, *lines, ways=(), called=()):
    """Heights of one hike, over ground that is a function of the metres east and north. `called` is its name in OpenStreetMap."""

    def heights_at(points):
        x, y = shapely.get_coordinates(points).T
        return ground(x - ORIGIN.x, y - ORIGIN.y)

    found = heights.texts_of(heights.of_lines([feature("h", *lines)], list(ways), heights_at, {"h": set(called)}))
    return [decoded(t) for t in found["h"].split(" ")] if found else None


def climbs(hikes, ways, ground, called):
    return heights.climbs_of(hikes, heights.of_lines(hikes, ways, ground, called))


def test_heights_are_written_as_the_readme_says():
    text = (Path(__file__).parent.parent / "README.md").read_text()
    written, told = re.search(r'"heights": \{"pine": "([^"]+)"\}`.*?`(\[\[.*?\]\])`', text, re.S).groups()
    assert [decoded(t) for t in written.split(" ")] == json.loads(told)
    assert " ".join(heights.encoded(h) if h else "" for h in json.loads(told)) == written


def test_heights_are_at_even_steps_with_both_ends():
    slope, short, back = on(lambda x, y: 200 + x / 10, [(0, 0), (90, 0)], [(0, 0), (4, 0)], [(100, 0), (50, 0), (0, 0)])
    assert slope == [200, 202, 203.5, 205.5, 207, 209]  # every 18 m
    assert short == [200, 200.5]
    assert back == [210, 208, 206, 204, 202, 200]


def test_a_height_between_two_tiles_is_right(tmp_path):
    terrain = model(tmp_path / "t", lambda i, j: 300 + i * 0.5 + j * 0.25)
    n = 2**ZOOM * 512
    left, top = tile_of(LON, LAT)
    across = np.linspace(-1.5, 1.5, 13)  # cells to each side of where the tiles meet
    lon = (left * 512 + across + 0.5) / n * 360 - 180
    lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (top * 512 + across + 0.5) / n))))
    assert terrain.heights(lon, lat) == pytest.approx(300 + across * 0.75, abs=0.01)
    inside = (left * 512 + 100.3) / n * 360 - 180, np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * (top * 512 + 200.6) / n))))
    assert terrain.heights(*(np.array([v]) for v in inside))[0] == pytest.approx(terrain.height(*inside), abs=0.01)


def gorge(x, y):
    return np.where(np.abs(x) < 45, 180.0, 200.0)


def test_a_bridge_does_not_lead_through_the_gorge():
    trail = [(-300, 0), (300, 0)]
    deck = way(1, (-50, 0.2), (50, 0.2), bridge="yes")
    (without,), (crossed,) = on(gorge, trail), on(gorge, trail, ways=[deck])
    assert min(without) == 180 and climb(without) > 10
    assert set(crossed) == {200} and climb(crossed) == 0
    # The bridge can also be a line of its own.
    assert on(gorge, [(-300, 0), (-50, 0)], [(-50, 0), (50, 0)], [(50, 0), (300, 0)], ways=[deck]) == [[200] * 14, [200] * 6, [200] * 14]


def test_only_the_trail_on_a_bridge_is_lifted():
    deck = way(1, (-50, 0), (50, 0), bridge="yes")
    below, far = on(gorge, [(0, -100), (0, 100)], [(-40, 30), (40, 30)], ways=[deck])
    assert set(below) == {180} and set(far) == {180}
    assert min(on(gorge, [(-300, 0), (300, 0)], ways=[way(1, (-50, 0), (50, 0), bridge="no")])[0]) == 180


def test_a_trail_on_the_ground_beside_a_bridge_stays_there():
    deck = [way(1, (-50, 0), (50, 0), bridge="yes", name="Mill Road")]
    for metres in (2, 5, 8):
        (beside,) = on(gorge, [(-300, metres), (300, metres)], ways=deck, called=["Pine Trail"])
        assert min(beside) == 180 and climb(beside) > 10
    # Over the bridge and back beside it: only the way over it is on it.
    (both,) = on(gorge, [(-300, 0), (300, 0), (300, 8), (-300, 8)], ways=deck)
    assert set(both[:30]) == {200} and min(both[31:]) == 180
    # One that only comes up to the end of the bridge is not on it either.
    (joins,) = on(gorge, [(-40, 8), (40, 8), (55, 0), (300, 0)], ways=deck)
    assert joins[0] == joins[1] == 180


def test_an_agency_draws_a_bridge_of_its_trail_a_few_metres_beside_it():
    trail, name = [(-300, 6), (300, 6)], "Pine Trail"
    deck = way(1, (-50, 0), (50, 0), bridge="yes", name=name)
    assert set(on(gorge, trail, ways=[deck], called=[name])[0]) == {200}
    assert min(on(gorge, trail, ways=[deck], called=["Oak Trail"])[0]) == 180
    # As a part of a route with that name.
    deck = way(1, (-50, 0), (50, 0), bridge="yes") | {"names": {name}}
    assert set(on(gorge, trail, ways=[deck], called=[name])[0]) == {200}
    # Not when the trail is on the bridge with another line, nor when it has a path of its own on the ground.
    over, under = on(gorge, [(-300, 0), (300, 0)], trail, ways=[deck], called=[name])
    assert set(over) == {200} and min(under) == 180
    path = way(2, (-60, 7), (60, 7), name=name)
    assert min(on(gorge, trail, ways=[deck, path], called=[name])[0]) == 180


def test_a_trail_that_wavers_beside_its_bridge_is_on_all_of_it():
    trail = [(x, 0.4 if x % 40 else 1.6) for x in range(-300, 301, 20)]
    assert set(on(gorge, trail, ways=[way(1, (-50, 0), (50, 0), bridge="yes")])[0]) == {200}
    # Junctions on a boardwalk cut its trail into short lines.
    parts = [[(-50, 0), (-44, 0)], [(-44, 0), (10, 0)], [(10, 0), (50, 0)]]
    assert all(set(part) == {200} for part in on(gorge, *parts, ways=[way(1, (-50, 0), (50, 0), bridge="yes")]))


def test_a_deck_is_never_under_the_ground_and_a_tunnel_never_above_it():
    def hill(x, y):
        return 200 + np.maximum(0, 40 - np.abs(x))

    trail = [(-300, 0), (300, 0)]
    stairs, tunnel = ([way(1, (-50, 0), (50, 0), **{kind: "yes"})] for kind in ("bridge", "tunnel"))
    assert max(on(hill, trail, ways=stairs)[0]) == 240
    assert set(on(hill, trail, ways=tunnel)[0]) == {200}
    assert min(on(gorge, trail, ways=tunnel)[0]) == 180


def test_the_climb_of_a_walk_goes_over_its_bridge():
    def valley(points):
        return gorge(shapely.get_coordinates(points)[:, 0] - ORIGIN.x, 0) + shapely.get_coordinates(points)[:, 0] / 50 - ORIGIN.x / 50

    over, beside = [(-300, 0), (300, 0)], [(-300, 30), (300, 30)]
    hikes = [feature("over", over, climb_ft=70), feature("beside", beside, climb_ft=70), feature("park", over, shape="network")]
    deck = [way(1, (-50, 0), (50, 0), bridge="yes")]
    assert climbs(hikes, deck, valley, {}) == {"over": {"climb_ft": 40}, "beside": {"climb_ft": 100}}  # 12 m, less at the ends
    assert climbs(hikes, [], valley, {}) == {"over": {"climb_ft": 100}, "beside": {"climb_ft": 100}}


def test_a_loop_over_a_bridge_climbs_out_of_the_dip_beside_it():
    # Over a bridge of its own name, and back on the ground 6 m beside it. As one line, the walk is on the bridge both times.
    over, back = [(-300, 0), (300, 0)], [(300, 0), (290, 6), (-290, 6), (-300, 0)]
    deck = [way(1, (-50, 0), (50, 0), bridge="yes", name="Pine Trail")]
    hike = [feature("h", over, back, climb_ft=110)]
    lines = on(gorge, over, back, ways=deck, called=["Pine Trail"])
    assert min(lines[0]) == 200 and min(lines[1]) == 180

    def heights_at(points):
        return gorge(shapely.get_coordinates(points)[:, 0] - ORIGIN.x, 0)

    change = climbs(hike, deck, heights_at, {"h": {"Pine Trail"}})
    assert change == {"h": {"climb_ft": round(climb(lines[0] + lines[1][1:]) * FEET, -1)}} and 40 <= change["h"]["climb_ft"] <= 60


def test_the_way_back_climbs_what_the_way_there_goes_down():
    def ridge(points):  # 50 m up, then 20 m down
        x = shapely.get_coordinates(points)[:, 0] - ORIGIN.x
        return 200 + np.minimum((x + 1000) / 20, 50 - x / 50)

    hikes = [feature(shape, [(-1000, 0), (1000, 0)], climb_ft=160, shape=shape) for shape in ("one_way", "near_loop")]
    assert climbs(hikes, [], ridge, {}) == {"one_way": {"climb_ft": 160, "climb_back_ft": 60}, "near_loop": {"climb_ft": 160}}


def test_a_walk_over_unknown_heights_keeps_its_climb():
    def half(points):
        return np.where(shapely.get_coordinates(points)[:, 0] - ORIGIN.x > 1000, np.nan, 200.0)

    assert climbs([feature("h", [(0, 0), (900, 0)], [(900, 0), (1100, 0)], climb_ft=70)], [], half, {}) == {}


def test_unknown_is_not_zero():
    def half(x, y):
        return np.where(x > 1000, np.nan, 200.0)

    assert on(half, [(0, 0), (20, 0)], [(990, 0), (1100, 0)], [(20, 0), (40, 0)]) == [[200, 200], [], [200, 200]]
    assert on(half, [(1100, 0), (1200, 0)]) is None


@pytest.fixture
def maps(tmp_path):
    for name in ("east", "west"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "osm.json").write_text(json.dumps({"format": FORMAT, "trails": [], "crossings": [], "beside": [], "routes": []}))
    model(tmp_path / "east" / "terrain.pmtiles", lambda i, j: 200.0 + 0 * i, columns=(0, 1)).close()
    model(tmp_path / "west" / "terrain.pmtiles", lambda i, j: 210.0 + 0 * i, columns=(-1,)).close()
    return tmp_path


def test_a_trail_that_leaves_its_region_gets_the_heights_of_the_next(maps):
    trail = feature("pine", [(0, 0), (-9000, 0)])
    assert {200, 210} <= set(decoded(heights.of_region("east", [trail], maps, ["east", "west"])[0]["pine"]))
    assert heights.of_region("east", [trail], maps, ["east"]) == ({}, {})


def test_a_walk_into_the_next_region_gets_its_climb(maps):
    # The build has only the model of one region, and so no climb.
    trail = feature("pine", [(0, 0), (-9000, 0)], shape="one_way")
    assert heights.of_region("east", [trail], maps, ["east", "west"])[1] == {"pine": {"climb_ft": 30, "climb_back_ft": 0}}
    assert heights.of_region("east", [trail], maps, ["east"])[1] == {}


def test_broken_downloads_leave_heights_unknown(maps, capsys):
    trail = feature("pine", [(0, 0), (100, 0)])
    assert heights.of_region("east", [trail], maps, [])
    (maps / "east" / "osm.json").write_text(json.dumps({"format": FORMAT - 1}))
    assert heights.of_region("east", [trail], maps, []) is None
    (maps / "west" / "terrain.pmtiles").write_text("half of it")
    assert heights.of_region("west", [trail], maps, []) is None
    assert capsys.readouterr().out.count("going on without heights") == 2


def test_the_names_of_a_trail_come_from_its_definition(maps, tmp_path):
    osm = {"format": FORMAT, "trails": [way(7, (-60, 0), (60, 0), bridge="yes")], "crossings": [], "beside": []}
    (maps / "east" / "osm.json").write_text(json.dumps(osm | {"routes": [{"id": 1, "name": "Pine Path", "ways": [7]}]}))
    (tmp_path / "hikes").mkdir()
    (tmp_path / "hikes" / "east.json").write_text(json.dumps({"hikes": [{"id": "pine", "osm": ["Pine Path"]}, {"id": "oak"}]}))
    assert heights.names_of("east", tmp_path) == {"pine": {"Pine Path"}, "oak": set()}
    ways = heights.ways_of(json.loads((maps / "east" / "osm.json").read_text()))
    assert [w["names"] for w in ways] == [{"Pine Path"}]
