"""Maps for a watch from made-up base maps, read back by readers that others wrote."""

import gzip
import itertools
import json
import shutil
import subprocess
from datetime import date

import numpy as np
import pytest
from mapbox_vector_tile import decode, encode
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, TileType, deserialize_directory, zxy_to_tileid
from pmtiles.writer import write

from trailgood import edition, staying, vector, watch
from trailgood.files import ROOT, squeezed

EAST, WEST = [-84.0, 44.0, -83.5, 44.4], [-84.5, 44.0, -84.0, 44.4]
AREAS = [{"id": "east", "bbox": EAST}, {"id": "west", "bbox": WEST}]
BOTH = [-84.5, 44.0, -83.5, 44.4]
DAY = date(2027, 1, 15)
SQUARE = [[(0, 0), (0, 400), (400, 400), (400, 0), (0, 0)]]
DOWN = {"y_coord_down": True}


def feature(kind, shape, points, **tags):
    return {"geometry": {"type": shape, "coordinates": points}, "properties": {"kind": kind, **tags}}


def tile(**layers):
    return encode([{"name": name, "features": features} for name, features in layers.items()], default_options={"extents": 4096, **DOWN})


def made(zoom=13, **layers):
    """What is left of a tile, by layer: the shape, tags and points of each feature."""
    found = decode(watch.tile_of(tile(**layers), zoom), default_options=DOWN)
    assert all(layer["extent"] == 2048 and layer["version"] == 2 for layer in found.values())
    return {n: [(f["geometry"]["type"], f["properties"], f["geometry"]["coordinates"]) for f in layer["features"]] for n, layer in found.items()}


def base_map(path, tiles, box, version="4.15.2"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with write(str(path)) as writer:
        for place in sorted(tiles, key=lambda p: zxy_to_tileid(*p)):
            writer.write_tile(zxy_to_tileid(*place), squeezed(tiles[place]))
        header = {"tile_type": TileType.MVT, "tile_compression": Compression.GZIP}
        header |= {k: round(v * 1e7) for k, v in zip(("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7"), box, strict=True)}
        writer.finalize(header, {"version": version})


def read(path):
    with path.open("rb") as f:
        reader = Reader(MmapSource(f))
        return reader.header(), reader.metadata(), {place: decode(gzip.decompress(data), default_options=DOWN) for place, data in all_tiles(reader.get_bytes)}


def wood(x):
    return tile(landuse=[feature("wood", "Polygon", [[(x, 0), (x, 400), (x + 400, 400), (x + 400, 0), (x, 0)]])])


NOTHING = tile(buildings=[feature("building", "Polygon", SQUARE)])


@pytest.fixture
def root(tmp_path):
    """Two regions that share a tile at each zoom, and the overview."""
    (tmp_path / "regions").mkdir()
    for area in AREAS:
        (tmp_path / "regions" / f"{area['id']}.json").write_text(json.dumps(area))
    draw(tmp_path)
    return tmp_path


def draw(root, shift=0):
    """The base maps, as after a download."""
    maps = root / "maps"
    for region, box, columns in (("east", EAST, (5, 6)), ("west", WEST, (4, 5))):
        tiles = {(z, x, 7): wood(10 * z + shift) for z in range(9, 15) for x in columns}
        base_map(edition.stored(maps, "basemap", region), tiles | {(13, 9, 9): NOTHING, (13, 9, columns[0]): wood(900 + columns[0])}, box)
    base_map(edition.stored(maps, "overview"), {(z, 1, 1): wood(10 * z + shift) for z in range(1, 10)}, BOTH)


# As the rules were agreed on with the app, word for word.
LAND = {"wood": "wood", "forest": "wood", "wetland": "wetland", "swamp": "wetland", "farmland": "field", "meadow": "field", "grassland": "field", "orchard": "field", "grass": "field", "scrub": "field", "beach": "sand", "sand": "sand", "park": "park", "nature_reserve": "park", "national_park": "park", "residential": "town", "industrial": "town", "commercial": "town"}  # fmt: skip
COVER = {"forest": "wood", "grassland": "field", "farmland": "field", "scrub": "field", "urban_area": "town", "barren": "sand"}
WATER = {"water": "water", "lake": "water", "ocean": "water", "river": "river", "stream": "stream", "canal": "river", "basin": "water", "other": "water"}
POI = {"water": "lake", "park": "park", "nature_reserve": "park", "national_park": "park", "protected_area": "park", "forest": "park", "camp_site": "camp", "peak": "peak", "parking": "parking", "ranger_station": "ranger", "toilets": "toilet", "drinking_water": "water_tap"}  # fmt: skip


def agreed(source, ty, z, tags):
    k, d, n = tags.get("kind"), tags.get("kind_detail"), tags.get("name")
    if source == "landuse":
        return ("land", (LAND[k], None, None)) if ty == 3 and k in LAND else None
    if source == "landcover":
        return ("land", (COVER[k], None, None)) if ty == 3 and k in COVER and z < 8 else None
    if source == "water":
        return ("water", (WATER[k], n if ty != 3 and k != "stream" or ty == 1 or z >= 12 and ty == 2 else None, None)) if k in WATER else None
    if source == "roads":
        r = None
        if k == "highway":
            r = "highway"
        if k == "major_road":
            r = "major"
        if k == "minor_road":
            r = None if d == "driveway" else ("service" if d == "service" else "minor")
        if k == "path":
            r = None if d in ("sidewalk", "crossing") else ("track" if d == "track" else "path")
        if k == "rail":
            r = "rail"
        name = (tags.get("ref") or n) if r in ("highway", "major") else n if r == "minor" and z == 13 else None
        return ("roads", (r, name, None)) if ty == 2 and r else None
    if source == "places":
        return ("places", (d or k, n, tags.get("population_rank"))) if ty == 1 and n and k != "country" else None
    if source == "pois":
        return ("pois", (POI[k], n, None)) if ty == 1 and k in POI and (n or POI[k] not in ("lake", "park")) else None
    return None


def test_what_goes_in_and_what_stays_out():
    kinds = sorted({*LAND, *COVER, *WATER, *POI, "highway", "major_road", "minor_road", "path", "rail", "ferry", "country", "locality", "cemetery", "building"})
    details = (None, "driveway", "service", "sidewalk", "crossing", "track", "footway", "town")
    more = ({}, {"name": "A"}, {"name": "A", "ref": "M 1"}, {"ref": "M 1", "population_rank": 5}, {"name": "A", "population_rank": 0})
    found = set()
    for source, kind, detail, tags, z, ty in itertools.product((*watch.SOURCES, "earth"), kinds, details, more, range(5, 14), (1, 2, 3)):
        tags = {"kind": kind} | ({"kind_detail": detail} if detail else {}) | tags
        want = agreed(source, ty, z, tags)
        assert watch.shown(source, z, ty, tags) == want, (source, ty, z, tags)
        found.add(want and (want[0], want[1][0]))
    assert len(found) > 25


def test_a_tile_has_the_agreed_layers_and_tags():
    line, point = [(0, 0), (4000, 4000)], (100, 200)
    layers = made(
        landuse=[feature("forest", "Polygon", SQUARE), feature("cemetery", "Polygon", SQUARE)],
        water=[feature("lake", "Point", point, name="Mud Lake"), feature("lake", "Polygon", SQUARE, name="Mud Lake"), feature("stream", "LineString", line, name="Big Creek")],
        roads=[feature("minor_road", "LineString", line, name="Elm Street", ref="12"), feature("path", "LineString", line, name="A trail"), feature("path", "LineString", line, kind_detail="sidewalk")],
        places=[feature("locality", "Point", point, kind_detail="town", name="Größe", population_rank=0), feature("country", "Point", point, name="USA")],
        pois=[feature("parking", "Point", point), feature("park", "Point", point), feature("park", "Point", point, name="A park")],
        buildings=[feature("building", "Polygon", SQUARE)],
    )
    assert list(layers) == ["land", "water", "roads", "places", "pois"]
    assert [tags for _, tags, _ in layers["land"]] == [{"k": "wood"}]
    assert [(shape, tags) for shape, tags, _ in layers["water"]] == [("Point", {"k": "water", "n": "Mud Lake"}), ("Polygon", {"k": "water"}), ("LineString", {"k": "stream", "n": "Big Creek"})]
    assert [tags for _, tags, _ in layers["roads"]] == [{"k": "minor", "n": "Elm Street"}, {"k": "path"}]
    assert layers["places"] == [("Point", {"k": "town", "n": "Größe", "r": 0}, [50, 100])]
    assert [tags for _, tags, _ in layers["pois"]] == [{"k": "parking"}, {"k": "park", "n": "A park"}]


def test_the_cover_lies_on_the_land_and_only_from_far_away():
    both = {"landcover": [feature("barren", "Polygon", SQUARE)], "landuse": [feature("wood", "Polygon", SQUARE)]}
    assert [tags["k"] for _, tags, _ in made(7, **both)["land"]] == ["wood", "sand"]
    assert [tags["k"] for _, tags, _ in made(8, **both)["land"]] == ["wood"]


def test_parts_with_the_same_tags_are_one_feature():
    def way(y, **tags):
        return feature("path", "LineString", [(0, y), (1000, y)], **tags)

    roads = made(roads=[way(0), way(100, kind_detail="track"), way(200), way(300, name="Its name is left out")])["roads"]
    assert [(shape, tags["k"]) for shape, tags, _ in roads] == [("MultiLineString", "path"), ("LineString", "track")]
    assert roads[0][2] == [[[0, y], [500, y]] for y in (0, 100, 150)]
    lots = [feature("parking", "Point", (x, 10)) for x in (0, 40, 20)]
    assert made(pois=lots)["pois"] == [("MultiPoint", {"k": "parking"}, [[0, 5], [20, 5], [10, 5]])]


def test_lines_have_fewer_points_and_specks_are_left_out():
    def line(*points):
        return feature("path", "LineString", list(points))

    # Halved and rounded, 1 step off is left out and 2 steps are not.
    ((_, _, points),) = made(roads=[line((0, 0), (1000, 2), (2000, 0), (3000, 4), (4000, 0))])["roads"]
    assert points == [[0, 0], [1000, 0], [1500, 2], [2000, 0]]
    assert watch.tile_of(tile(roads=[line((9, 10), (8, 10))]), 13) == b""
    ring = [[(0, 0), (0, 2), (2, 2), (2, 0), (0, 0)]]
    assert watch.tile_of(tile(landuse=[feature("wood", "Polygon", ring)]), 13) == b""
    assert watch.tile_of(NOTHING, 13) == b"" == watch.tile_of(b"", 13)


def test_rings_close_and_keep_their_order_and_direction():
    outer = [(0, 0), (0, 4000), (2001, 4001), (4000, 4000), (4000, 0), (0, 0)]
    hole = [(1000, 1000), (3000, 1000), (3000, 3000), (1000, 3000), (1000, 1000)]
    raw = tile(landuse=[feature("wood", "Polygon", [outer, hole]), feature("forest", "Polygon", [[(5 * x, 5 * y) for x, y in SQUARE[0]]])])

    def rings(data, name):
        ((_, _, features),) = [layer for layer in vector.layers(data, (name,))]
        points, sizes, _ = vector.parts([drawn for *_, drawn in features])
        return [part.tolist() for part in np.split(points, np.cumsum(sizes)[:-1])], len(features)

    def area(ring):
        return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in itertools.pairwise(ring)) / 2

    (before, two), (after, one) = rings(raw, "landuse"), rings(watch.tile_of(raw, 13), "land")
    assert (two, one, len(after)) == (2, 1, 3) and all(ring[0] == ring[-1] for ring in after)
    assert [area(r) for r in after] == pytest.approx([area(r) / 4 for r in before], rel=0.002) and area(after[1]) < 0 < area(after[0])
    assert [len(r) for r in after] == [5, 5, 5]  # the point in the middle of a side is gone
    ((shape, _, shapes),) = made(landuse=[feature("wood", "Polygon", [outer, hole]), feature("forest", "Polygon", SQUARE)])["land"]
    assert shape == "MultiPolygon" and [len(polygon) for polygon in shapes] == [2, 1]


def test_numbers_come_back_as_they_were():
    values = np.array([0, 1, 127, 128, 300, 16_383, 16_384, 2**31, 2**35 - 1])
    assert vector.numbers(vector.varints(values)).tolist() == values.tolist() == vector.numbers(b"".join(map(vector.varint, values))).tolist()
    assert len(vector.numbers(b"")) == 0
    with pytest.raises(ValueError, match="too early"):
        vector.numbers(b"\x80")


@pytest.mark.parametrize("what", ["unpacked", "points", "parts", "features", "values", "packed"])
def test_what_is_too_large_for_the_app_is_never_written(root, monkeypatch, what):
    crowded = [feature("locality", "Point", (x, y), name=f"{x} {y}") for x in range(0, 4000, 1000) for y in range(0, 4000, 1000)]
    base_map(edition.stored(root / "maps", "basemap", "east"), {(z, 5, 7): tile(places=crowded) for z in (11, 12, 13)}, EAST)
    assert watch.make(root / "maps", root, ["east"], DAY) and staying.fitting(root / "maps", root, DAY) == {"east"}
    staying.note(staying.stored(root / "maps", "east")).unlink()
    monkeypatch.setitem(watch.MOST, what, 15)
    with pytest.raises(ValueError, match=f"Too large for a watch.*{what}"):
        watch.write("east", AREAS, root / "maps", root / "new.pmtiles")
    assert not (root / "new.pmtiles").exists()


def test_the_limits_are_half_of_those_of_the_app():
    assert watch.MOST == {"packed": 500_000, "unpacked": 500_000, "points": 150_000, "parts": 30_000, "features": 2_500, "values": 2_500}
    assert watch.MOST_DIRECTORIES == {"packed": 256_000, "unpacked": 2_000_000}


def test_a_file_has_all_tiles_of_its_zooms(root):
    assert all(watch.make(root / "maps", root, today=DAY).values())
    head, about, tiles = read(staying.stored(root / "maps", "east"))
    # Those it shares with a neighbor too, and not the empty one.
    assert set(tiles) == {(z, x, 7) for z in (11, 12, 13) for x in (5, 6)} | {(13, 9, 5)}
    assert (head["min_zoom"], head["max_zoom"], head["tile_type"], head["tile_compression"]) == (11, 13, TileType.MVT, Compression.GZIP)
    assert head["clustered"] and head["root_offset"] + head["root_length"] <= 16_384
    assert [head[k] / 1e7 for k in ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7")] == EAST
    assert about == {"attribution": "© OpenStreetMap contributors", "format": "trailgood-watch-map-1"}
    assert head["addressed_tiles_count"] == 7 and head["tile_contents_count"] == 4  # the same content is there once
    head, about, tiles = read(staying.stored(root / "maps", "state"))
    assert set(tiles) == {(z, 1, 1) for z in range(5, 10)} | {(10, x, 7) for x in (4, 5, 6)} and head["clustered"]
    assert about["format"] == "trailgood-watch-map-1"


def test_the_same_input_gives_the_same_bytes_and_nothing_tells_where(root, monkeypatch):
    def all_of_them():
        assert all(watch.make(root / "maps", root, today=DAY).values())
        paths = [staying.stored(root / "maps", place) for place in staying.places(AREAS)]
        assert not any(edition.tells_place(p) or str(root).encode() in p.read_bytes() for p in paths)
        found = [p.read_bytes() for p in paths]
        for path in paths:
            path.unlink()
        return found

    first = all_of_them()
    monkeypatch.setattr("time.time", lambda: 2_000_000_000)
    assert all_of_them() == first


@pytest.mark.parametrize("many", [False, True])
def test_the_pmtiles_command_finds_nothing_wrong(root, many):
    tool = shutil.which("pmtiles", path=str(ROOT / ".tools")) or shutil.which("pmtiles")
    if not tool:
        pytest.skip("no pmtiles command")
    if many:  # more than fit into the first directory
        chance = np.random.default_rng(1)
        places, sizes = chance.integers(0, 8192, (6000, 2)).tolist(), chance.integers(1, 250, 6000).tolist()
        letters = "".join(map(chr, chance.integers(97, 123, 7000)))
        tiles = {(13, x, y): tile(places=[feature("town", "Point", (x, y), name=letters[i : i + n])]) for i, ((x, y), n) in enumerate(zip(places, sizes, strict=True))}
        base_map(edition.stored(root / "maps", "basemap", "east"), tiles, EAST)
        assert len(tiles) > 5900
    assert all(watch.make(root / "maps", root, today=DAY).values())
    for place in staying.places(AREAS):
        path = staying.stored(root / "maps", place)
        done = subprocess.run([tool, "verify", str(path)], capture_output=True, text=True, check=False)
        assert done.returncode == 0 and "error" not in (done.stdout + done.stderr).lower(), done.stdout + done.stderr
    with staying.stored(root / "maps", "east").open("rb") as f:
        get, head = MmapSource(f), Reader(MmapSource(f)).header()
        leaves = [e for e in deserialize_directory(get(head["root_offset"], head["root_length"])) if e.run_length == 0]
    assert bool(leaves) == many


def test_a_good_map_stays_when_the_base_map_is_a_new_one(root):
    def say(today=DAY, **more):
        return [text.split(":")[1].split()[0] for text in watch.make(root / "maps", root, today=today, **more)]

    paths = [staying.stored(root / "maps", place) for place in staying.places(AREAS)]
    assert say() == ["made"] * 3
    first = [p.read_bytes() for p in paths]
    draw(root, shift=8)
    assert say() == ["as"] * 3 == say(date(2027, 3, 31)) and [p.read_bytes() for p in paths] == first
    assert staying.fitting(root / "maps", root, DAY) == {"east", "west", "state"}
    # The next quarter.
    assert staying.fitting(root / "maps", root, date(2027, 4, 1)) == set()
    assert say(date(2027, 4, 1)) == ["made"] * 3
    assert all(a != b for a, b in zip(first, [p.read_bytes() for p in paths], strict=True))
    # Half a file, and half a note.
    paths[0].write_bytes(b"half of it")
    staying.note(paths[1]).write_text('{"for": ')
    assert staying.fitting(root / "maps", root, date(2027, 4, 1)) == {"state"} and say(date(2027, 4, 1)) == ["made", "as", "made"]


def test_other_rules_and_another_box_need_a_new_map(root, monkeypatch):
    watch.make(root / "maps", root, today=DAY)
    wider = [*WEST[:3], 44.5]
    (root / "regions" / "west.json").write_text(json.dumps({"id": "west", "bbox": wider}))
    # That of the state has the box of every region.
    assert staying.fitting(root / "maps", root, DAY) == {"east"}
    # A base map of the old box, as when the download failed, is no reason to call its map one of the new box.
    said = watch.make(root / "maps", root, today=DAY)
    assert [good for good in said.values()] == [True, False, False] and "is a map of" in "".join(said)
    assert staying.fitting(root / "maps", root, DAY) == {"east"}
    monkeypatch.setattr(staying, "VERSION", staying.VERSION + 1)
    assert staying.fitting(root / "maps", root, DAY) == set()


def test_one_that_cannot_be_made_takes_nothing_from_the_others(root):
    west = edition.stored(root / "maps", "basemap", "west")

    def only_the_east():
        said = watch.make(root / "maps", root, today=DAY)
        return list(said.values()) == [True, False, False] and staying.fitting(root / "maps", root, DAY) == {"east"}

    west.write_bytes(b"PMTiles, but not all of it")
    assert only_the_east()
    # Another version of the base map can call its roads something else.
    base_map(west, {(z, 4, 7): wood(0) for z in range(9, 15)}, WEST, version="5.0.0")
    assert only_the_east()


def test_the_quarter_of_a_map():
    def quarters(*day):
        return [p["quarter"] for p in staying.purposes("east", AREAS, date(*day))]

    assert quarters(2027, 1, 1) == ["2027-1"] and quarters(2027, 2, 15) == ["2027-1"] and quarters(2027, 11, 30) == ["2027-4"]
    # Made in the last month of a quarter, a map is good for the next one, and what is out is still good.
    assert quarters(2026, 12, 30) == ["2027-1", "2026-4"] and quarters(2027, 3, 31) == ["2027-2", "2027-1"]


def test_what_is_due_is_what_the_release_does_not_have(root):
    watch.make(root / "maps", root, today=DAY)
    names = {}
    for place in staying.places(AREAS):
        path = staying.stored(root / "maps", place)
        names[place] = edition.about(path, "watch" if place == "state" else f"watch-{place}", "pmtiles")
    class Release:
        there = {}

        def assets(self):
            return dict(self.there)

        def upload(self, files):
            self.there |= {n: {"state": "uploaded", "size": p.stat().st_size, "digest": f"sha256:{edition.digest(p)}"} for n, p in files.items()}

    staying.upload(Release(), AREAS, root / "maps", DAY)
    there = Release.there
    notes = [name for name in there if staying.NOTE.fullmatch(name)]
    assert there.keys() == {f["name"] for f in names.values()} | set(notes) and len(there) == 6

    def due(assets=there, areas=AREAS, today=DAY):
        return staying.due(assets, areas, today)

    everything = ["east", "west", "state"]
    assert due() == [] == due(today=date(2027, 3, 31)) and due({}) == everything == due(today=date(2027, 4, 1))
    # A new region is due, and the state with it. So is another box.
    assert due(areas=[*AREAS, {"id": "north", "bbox": EAST}]) == ["north", "state"]
    assert due(areas=[AREAS[0], {"id": "west", "bbox": BOTH}]) == ["west", "state"]
    for name in (names["east"]["name"], next(n for n in notes if n.startswith("watch-east"))):
        assert due({n: a for n, a in there.items() if n != name}) == ["east"]
    for wrong in ({"state": "starter"}, {"digest": None}, {"digest": "sha256:" + "0" * 64}):
        assert due(there | {names["east"]["name"]: there[names["east"]["name"]] | wrong}) == ["east"]
    # The name of a note says all of it, so half of one is enough.
    assert due(there | {name: there[name] | {"state": "starter"} for name in notes}) == []


def test_what_is_due_is_not_known_when_github_does_not_answer(monkeypatch):
    """So nothing is made, and what is out stays out."""
    monkeypatch.setenv("GH_REPO", "someone/something")
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1, b"", b"HTTP 502"))
    with pytest.raises(RuntimeError, match="502"):
        staying.main([])
