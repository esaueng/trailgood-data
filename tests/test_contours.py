"""Height lines from made-up hills, read back by a reader of vector tiles that others wrote."""

import gzip
import io
import json
import math
from collections import Counter

import numpy as np
import pytest
import shapely
from mapbox_vector_tile import decode
from PIL import Image
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import write

from trailgood import contours, edition
from trailgood.elevation import CELLS, FEET

X, Y = 1100, 1480  # a tile in the middle of Michigan, both even


def hills(x, y):
    """In metres, with a slope and round hills. `x` and `y` are in tiles from the corner of X, Y."""
    return 250 + 60 * x + 25 * np.sin(9 * x) * np.cos(7 * y)


def elevation(maps, region, columns, ground=hills):
    path = edition.stored(maps, "terrain", region)
    path.parent.mkdir(parents=True, exist_ok=True)
    middle = (np.arange(CELLS) + 0.5) / CELLS
    with write(str(path)) as writer:
        for column in sorted(columns, key=lambda c: zxy_to_tileid(contours.ZOOM, X + c, Y)):
            x, y = np.meshgrid(column + middle, middle)
            value = np.round((np.broadcast_to(ground(x, y), x.shape) + 32768) * 256).astype(int)
            picture = io.BytesIO()
            Image.fromarray(np.dstack([value >> 16, value >> 8 & 255, value & 255]).astype(np.uint8)).save(picture, "PNG")
            writer.write_tile(zxy_to_tileid(contours.ZOOM, X + column, Y), picture.getvalue())
        header = {"tile_type": TileType.PNG, "tile_compression": Compression.NONE}
        header |= dict.fromkeys(("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7", "center_zoom", "center_lon_e7", "center_lat_e7"), 0)
        writer.finalize(header, {})


def degrees(x, y):
    n = 2**contours.ZOOM
    return [(X + x) / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (Y + y) / n))))]


@pytest.fixture
def root(tmp_path):
    """Three regions next to each other. East and middle share a tile. No lake is near."""
    (tmp_path / "regions").mkdir()
    for region in ("east", "middle", "west"):
        (tmp_path / "regions" / f"{region}.json").write_text(json.dumps({"id": region}))
    lake(tmp_path, (90, 90), (91, 91))
    for region, columns in (("west", [-4, -3]), ("middle", [0, 1]), ("east", [1, 2])):
        elevation(tmp_path / "maps", region, columns)
    return tmp_path


def lake(root, *corners):
    (x0, y0), (x1, y1) = corners
    ring = [degrees(x, y) for x, y in [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
    path = root / contours.LAKES
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"features": [{"geometry": {"type": "Polygon", "coordinates": [ring]}}]}))


def draw(root, *regions):
    return contours.make(root / "maps", root, list(regions) or None)


def read(root, region, zoom=contours.NEAR):
    """Every line of a region: its unit, height, what it says about other regions, its tile, and its points in that tile."""
    found = []
    with edition.stored(root / "maps", "contours", region).open("rb") as f:
        for (z, x, y), data in all_tiles(Reader(MmapSource(f)).get_bytes):
            if z != zoom:
                continue
            for unit, layer in decode(gzip.decompress(data), default_options={"y_coord_down": True}).items():
                assert layer["extent"] == contours.EXTENT
                for feature in layer["features"]:
                    shape, about = feature["geometry"], feature["properties"]
                    for line in [shape["coordinates"]] if shape["type"] == "LineString" else shape["coordinates"]:
                        found.append((unit, about["e"], about.get("also", ""), (x, y), np.array(line)))
    return found


def test_lines_are_where_the_ground_has_their_height(root):
    draw(root, "middle")
    for unit, step, metres in (("ft", 20, 1 / FEET), ("m", 10, 1)):
        lines = [line for line in read(root, "middle") if line[0] == unit]
        assert {e % step for _, e, *_ in lines} == {0} and len({e for _, e, *_ in lines}) > 10
        for _, e, _, (x, y), points in lines:
            place = points / contours.EXTENT / 2 + [x / 2 - X, y / 2 - Y]
            inside = place[(place[:, 0] > 0.02) & (place[:, 0] < 1.98) & (place[:, 1] > 0.02) & (place[:, 1] < 0.98)]
            assert np.abs(hills(*inside.T) - e * metres).max(initial=0) < 1.5


def test_from_far_away_only_the_strong_lines_are_there(root):
    draw(root, "middle")
    for zoom in (contours.FAR, contours.ZOOM):
        lines = read(root, "middle", zoom)
        assert {unit for unit, *_ in lines} == {"ft", "m"}
        assert all(e % contours.STEPS[unit][1] == 0 for unit, e, *_ in lines)
    near, far = (sum(len(line[-1]) for line in read(root, "middle", zoom)) for zoom in (contours.NEAR, contours.FAR))
    assert far < near / 5


def test_a_line_goes_on_in_the_next_tile_and_in_the_next_region(root):
    draw(root, "middle", "east")
    # An app with both regions leaves out what says that the other one has it.
    lines = [line for line in read(root, "middle") if "|east|" not in line[2]] + read(root, "east")
    ends: dict[tuple, list] = {}
    for unit, e, _, (x, y), points in lines:
        if (points[0] == points[-1]).all():
            continue
        for end in (points[0], points[-1]):
            for axis, at in ((0, x), (1, y)):
                if end[axis] in (0, contours.EXTENT):
                    edge = at + end[axis] // contours.EXTENT
                    side = "after" if end[axis] == 0 else "before"
                    ends.setdefault((unit, e, axis, edge, (x, y)[1 - axis]), []).append((side, end[1 - axis]))
    inner = {k: v for k, v in ends.items() if k[2] == 0 and 2 * X < k[3] < 2 * X + 6 or k[2] == 1 and k[3] == 2 * Y + 1}
    assert {k[3] - 2 * X for k in inner if k[2] == 0} == {1, 2, 3, 4, 5}  # both within a region and from one to the other
    for where, found in inner.items():
        before, after = (sorted(at for side, at in found if side == s) for s in ("before", "after"))
        assert len(before) == len(after), where
        assert np.abs(np.array(before) - after).max(initial=0) <= 1, where


def test_a_tile_of_two_regions_is_the_same_in_both_and_drawn_once(root):
    draw(root, "middle", "east")

    def of(region, column):
        lines = [line for line in read(root, region) if line[3][0] // 2 == X + column]
        return Counter((unit, e, tile, points.tobytes()) for unit, e, _, tile, points in lines), {also for _, _, also, *_ in lines}

    (shared, marked), (same, bare) = of("middle", 1), of("east", 1)
    assert shared == same and shared
    assert marked == {"|east|"} and bare == {""}
    assert of("middle", 0)[1] == {""} and of("east", 2)[1] == {""}  # those are there only once, so always drawn


def test_no_line_is_on_a_great_lake(root):
    lake(root, (0.5, -1), (1.25, 2))
    draw(root, "middle")
    across = np.concatenate([points[:, 0] / contours.EXTENT / 2 + tile[0] / 2 - X for *_, tile, points in read(root, "middle")])
    assert ((across <= 0.501) | (across >= 1.249)).all()
    assert (across < 0.5).any() and (across > 1.3).any()
    lake(root, (-1, -1), (3, 2))
    draw(root, "middle")
    assert read(root, "middle") == []


def test_flat_land_has_no_lines_and_specks_are_left_out(root):
    def bump(x, y):
        return 251.0 + 6 * np.exp(-(((x - 0.3) * CELLS) ** 2 + ((y - 0.3) * CELLS) ** 2) / 4) + 30 * np.exp(-(((x - 0.7) ** 2 + (y - 0.7) ** 2) * 400))

    elevation(root / "maps", "west", [-4], lambda x, y: 251.0 + 0 * x)
    elevation(root / "maps", "middle", [0], bump)
    elevation(root / "maps", "east", [2], lambda x, y: 251.0 + 0 * x)
    draw(root)
    assert read(root, "west") == []
    middle = [points / contours.EXTENT / 2 + [tile[0] / 2 - X, tile[1] / 2 - Y] for *_, tile, points in read(root, "middle")]
    assert middle and all((np.hypot(*(points - 0.7).T) < 0.2).all() for points in middle)


def test_lines_are_only_drawn_again_when_the_elevation_changed(root):
    assert all("drawn" in text for text in draw(root))
    files = {r: edition.stored(root / "maps", "contours", r) for r in ("east", "middle", "west")}
    first, key = {r: (p.read_bytes(), p.stat().st_mtime_ns) for r, p in files.items()}, contours.key(root / "maps", root)
    # The same download again, as every week.
    for region, columns in (("west", [-4, -3]), ("middle", [0, 1]), ("east", [1, 2])):
        elevation(root / "maps", region, columns)
    assert all("as before" in text for text in draw(root)) and contours.key(root / "maps", root) == key
    assert {r: (p.read_bytes(), p.stat().st_mtime_ns) for r, p in files.items()} == first

    elevation(root / "maps", "west", [-4, -3], lambda x, y: hills(x, y) + 3)
    assert [text.split(":")[1].split()[0] for text in draw(root)] == ["as", "as", "drawn"]
    assert contours.key(root / "maps", root) != key
    # What is next to a region counts too, and a file that was changed is not taken for a good one.
    elevation(root / "maps", "east", [1, 2], lambda x, y: hills(x, y) + np.where(x > 2, 3, 0))
    files["west"].write_bytes(b"half of it")
    assert all("drawn" in text for text in draw(root))
    # Drawn again from the same, they are the same file, and nobody has to download it.
    before = {r: p.read_bytes() for r, p in files.items()}
    for region in files:
        contours._note(root / "maps", region).unlink()
    assert all("drawn" in text for text in draw(root)) and {r: p.read_bytes() for r, p in files.items()} == before


def test_only_whole_lines_of_this_elevation_go_out(root):
    def fitting():
        return contours.fitting(root / "maps", root)

    assert fitting() == set()
    draw(root)
    assert fitting() == {"east", "middle", "west"}
    # Half a file, as when the job was stopped while it wrote.
    edition.stored(root / "maps", "contours", "west").write_bytes(b"half of it")
    assert fitting() == {"east", "middle"}
    # New elevation, and the lines were not drawn again. Those of a neighbor end in it.
    elevation(root / "maps", "east", [1, 2], lambda x, y: hills(x, y) + np.where(x > 2, 3, 0))
    assert fitting() == set()
    draw(root, "middle")
    assert fitting() == {"middle"}
    # Half a note takes nothing from the others, and the next run draws the lines again.
    note = contours._note(root / "maps", "middle")
    draw(root)
    note.write_text(note.read_text()[:20])
    assert fitting() == {"east", "west"}
    assert "drawn" in draw(root, "middle")[0] and fitting() == {"east", "middle", "west"}
    note.unlink()
    assert fitting() == {"east", "west"}


def test_a_file_says_what_it_is_and_nothing_about_where_it_was_made(root):
    draw(root, "middle")
    path = edition.stored(root / "maps", "contours", "middle")
    with path.open("rb") as f:
        reader = Reader(MmapSource(f))
        head, about = reader.header(), reader.metadata()
    assert (head["min_zoom"], head["max_zoom"], head["tile_type"], head["tile_compression"]) == (11, 13, TileType.MVT, Compression.GZIP)
    box = [*degrees(0, 1), *degrees(2, 0)]
    assert [head[k] / 1e7 for k in ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7")] == pytest.approx(box, abs=1e-6)
    assert set(about) == {"name", "attribution", "vector_layers"} and "Mapterhorn" in about["attribution"]
    assert not edition.tells_place(path) and str(root).encode() not in path.read_bytes()


def test_the_outline_of_the_great_lakes():
    lakes = contours.great_lakes()

    def is_lake(lon, lat):
        return len(lakes.query(shapely.Point(lon, lat), predicate="intersects")) > 0

    # Michigan, Superior, Huron, Erie, Saginaw Bay, Grand Traverse Bay
    assert all(is_lake(*at) for at in [(-86.4, 44.3), (-87.4, 47.0), (-83.22, 45.3), (-83.0, 41.8), (-83.6, 43.85), (-85.6, 44.9)])
    # Lake of the Clouds, Higgins Lake, Sleeping Bear Dunes, Isle Royale, Beaver Island, the Porcupine Mountains
    assert not any(is_lake(*at) for at in [(-89.73, 46.80), (-84.72, 44.47), (-86.05, 44.88), (-88.8, 48.0), (-85.54, 45.65), (-89.8, 46.77)])
