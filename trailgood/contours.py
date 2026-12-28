"""Height lines for the mountain map of an app: `python -m trailgood.contours` writes .cache/<region>/contours.pmtiles.

They are drawn from the elevation that the regions come with, every 20 ft with a strong one every 100 ft, and every 10 m with a
strong one every 50 m, for whoever reads heights in metres. Nobody has surveyed them: they are as good as that model.

python -m trailgood.contours          makes those of every region whose elevation has changed, and keeps the others
python -m trailgood.contours key      names all that they are made from, so that a finished set can be found again
python -m trailgood.contours lakes    takes the Great Lakes out of the base maps once more, for lakes/. Needs '.[dev]'
"""

import gzip
import hashlib
import io
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import shapely
from PIL import Image
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

from . import edition
from .elevation import CELLS, FEET
from .files import CACHE, ROOT, squeezed

# Counted up when the lines come out otherwise. Phones then get all of them again, so not for a trifle.
VERSION = 1
ZOOM = 12  # of the elevation
STEPS = {"ft": (20, 100, 1 / FEET), "m": (10, 50, 1.0)}  # between two lines, between two strong ones, and metres in one unit
FAR, NEAR = 11, ZOOM + 1  # zooms: from FAR on the strong lines, at NEAR all of them
EXTENT = 2048  # steps along each side of a tile. At NEAR one is 1.7 m
AROUND = 24  # cells around a tile that are looked at too, so that its lines go on in the next one
BLUR = 1.0  # cells: the model has steps of half a metre, which would make every line on flat land a staircase
SPECK = 12.0  # cells: a ring that is shorter all the way around is left out. That is about 160 m
OFF = 0.2  # cells: how far a line may be from the full one, 2.7 m. At ZOOM and FAR it is about as much on the screen
FARTHER = {FAR: 6.0, ZOOM: 3.0, NEAR: 1.0}  # how many times that, by zoom
ATTRIBUTION = '<a href="https://mapterhorn.com/attribution">© Mapterhorn</a>'
LAKES = Path("lakes") / "great-lakes.geojson"

type Tile = tuple[int, int]


class Elevation:
    """The finest tiles of all regions as one model. Where two regions have the same tile it is the same.

    With `only`, just what the lines of that region are drawn from, as all of it takes half a gigabyte of memory.
    """

    def __init__(self, maps: Path, regions: list[str], only: str | None = None):
        self.owners: dict[Tile, list[str]] = {}
        self.tiles: dict[str, set[Tile]] = {}
        self.data: dict[Tile, bytes] = {}
        self.cells = lru_cache(maxsize=256)(self._cells)
        for region in sorted(regions, key=lambda r: r != only):  # that one first, to know what is next to it
            with edition.stored(maps, "terrain", region).open("rb") as f:
                reader = Reader(MmapSource(f))
                if (found := reader.header()["max_zoom"]) != ZOOM:
                    raise ValueError(f"The elevation of {region} goes to zoom {found}, not {ZOOM}")
                here = {(x, y): data for (z, x, y), data in all_tiles(reader.get_bytes) if z == ZOOM}
            self.tiles[region] = set(here)
            if only and region == only:
                near = self.near(only)
            for tile, data in here.items():
                self.owners.setdefault(tile, []).append(region)
                if only is None or tile in near:
                    self.data.setdefault(tile, data)
        for owners in self.owners.values():
            owners.sort()

    def near(self, region: str) -> set[Tile]:
        """The tiles of a region and those next to them, whether there are any or not."""
        return {(x + i, y + j) for x, y in self.tiles[region] for i in (-1, 0, 1) for j in (-1, 0, 1)}

    def _cells(self, tile: Tile) -> np.ndarray | None:
        if (data := self.data.get(tile)) is None:
            return None
        rgb = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), dtype=np.float64)
        if rgb.shape != (CELLS, CELLS, 3):
            raise ValueError(f"A tile has {rgb.shape} cells")
        return rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768

    def around(self, tile: Tile) -> np.ndarray:
        """The heights of a tile and of AROUND cells of its neighbors. Beside the model its last cells go on."""
        x, y = tile
        rows = [[self.cells((x + i, y + j)) for i in (-1, 0, 1)] for j in (-1, 0, 1)]
        cut = (slice(-AROUND, None), slice(None), slice(None, AROUND))
        whole = np.full((CELLS + 2 * AROUND,) * 2, np.nan)
        place = (slice(None, AROUND), slice(AROUND, -AROUND), slice(-AROUND, None))
        for j, row in enumerate(rows):
            for i, cells in enumerate(row):
                if cells is not None:
                    whole[place[j], place[i]] = cells[cut[j], cut[i]]
        if np.isnan(whole).any():
            whole = np.where(np.isnan(whole), np.pad(rows[1][1], AROUND, mode="edge"), whole)
        return whole

    def digest(self, region: str) -> str:
        """Of all that the lines of a region are drawn from: its own tiles, those next to them, and which regions share them."""
        found = hashlib.sha256()
        for tile in sorted(self.near(region) & self.data.keys()):
            found.update(f"{tile} {self.owners[tile]} ".encode() + hashlib.sha256(self.data[tile]).digest())
        return found.hexdigest()


def blurred(heights: np.ndarray) -> np.ndarray:
    """Smoothed a little. Each cell comes out the same whichever tile it is looked at from."""
    reach = np.arange(-3, 4)
    weights = np.exp(-(reach**2) / (2 * BLUR**2))
    weights /= weights.sum()
    for axis in (0, 1):
        wide = np.pad(heights, [(3, 3) if a == axis else (0, 0) for a in (0, 1)], mode="edge")
        parts = [w * np.take(wide, np.arange(k, k + heights.shape[axis]), axis=axis) for k, w in enumerate(weights)]
        heights = np.sum(parts, axis=0)
    return heights


def lines_of(heights: np.ndarray, unit: str) -> tuple[np.ndarray, np.ndarray]:
    """The lines at every step of a unit and their heights in it, in cells from the corner of the middle tile."""
    from contourpy import LineType, contour_generator  # not where files are only published

    step, _, metres = STEPS[unit]
    drawer = contour_generator(z=heights, line_type=LineType.ChunkCombinedOffset)
    found, levels = [], []
    for level in range(math.ceil(heights.min() / metres / step) * step, math.floor(heights.max() / metres) + 1, step):
        (points,), (starts,) = drawer.lines(level * metres)
        if points is not None:
            which = np.repeat(np.arange(len(starts) - 1), np.diff(starts))
            found.append(shapely.linestrings(points - AROUND + 0.5, indices=which))
            levels.append(np.full(len(starts) - 1, level))
    if not found:
        return np.array([], dtype=object), np.array([], dtype=int)
    lines, levels = np.concatenate(found), np.concatenate(levels)
    # Near the edge of the window a ring is open, but then it is long enough to be kept, or lies beyond the tile.
    keep = ~(shapely.is_closed(lines) & (shapely.length(lines) < SPECK))
    return lines[keep], levels[keep]


def _varints(values: np.ndarray) -> bytes:
    values = values.astype(np.uint64)
    parts = (values[:, None] >> (np.arange(5, dtype=np.uint64) * np.uint64(7))).astype(np.uint64)
    more = parts[:, 1:] > 0
    used = np.c_[np.ones(len(values), dtype=bool), more]
    return ((parts & np.uint64(0x7F)) | np.c_[more, np.zeros(len(values), dtype=bool)] * np.uint64(0x80)).astype(np.uint8)[used].tobytes()


def _varint(value: int) -> bytes:
    return _varints(np.array([value]))


def _field(number: int, data: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def geometry(lines: list[np.ndarray]) -> bytes:
    """Lines of whole steps in the form that a vector tile has them."""
    commands, at = [], np.zeros((1, 2), dtype=np.int64)
    for points in lines:
        moves = np.diff(np.r_[at, points], axis=0)
        moves = ((moves << 1) ^ (moves >> 63)).reshape(-1)
        commands += [[1 << 3 | 1], moves[:2], [(len(points) - 1) << 3 | 2], moves[2:]]
        at = points[-1:]
    return _varints(np.concatenate(commands))


def tile_of(layers: dict[str, list[tuple[int, str, bytes]]]) -> bytes:
    """A vector tile. Each feature has the height `e` and, where other regions have the same line, their ids in `also`."""
    whole = b""
    for name, features in layers.items():
        if not features:
            continue
        heights, others = sorted({e for e, _, _ in features}), sorted({also for _, also, _ in features if also})
        body = _field(1, name.encode())
        for e, also, drawn in features:
            tags = [0, heights.index(e)] + ([1, len(heights) + others.index(also)] if also else [])
            body += _field(2, _field(2, _varints(np.array(tags))) + _varint(3 << 3) + _varint(2) + _field(4, drawn))
        body += b"".join(_field(3, key) for key in ((b"e", b"also") if others else (b"e",)))
        body += b"".join(_field(4, _varint(5 << 3) + _varint(e)) for e in heights)
        body += b"".join(_field(4, _field(1, also.encode())) for also in others)
        body += _varint(5 << 3) + _varint(EXTENT) + _varint(15 << 3) + _varint(2)
        whole += _field(3, body)
    return whole


def steps_of(lines: np.ndarray, levels: np.ndarray, box: tuple[float, float, float], zoom: int, water) -> list[tuple[int, bytes]]:
    """The part of the lines in a square, `box` being its corner and its side in cells, as geometry by height."""
    left, top, side = box
    off = OFF * FARTHER[zoom]
    inside = shapely.clip_by_rect(lines, left, top, left + side, top + side)
    if water is not None:
        inside = shapely.difference(inside, water)
    parts, which = shapely.get_parts(shapely.line_merge(inside), return_index=True)
    parts = shapely.simplify(parts, off, preserve_topology=False)
    long = (shapely.get_num_coordinates(parts) > 1) & (shapely.length(parts) > off)
    points, line = shapely.get_coordinates(parts[long], return_index=True)
    size = EXTENT / (CELLS * 2 ** (ZOOM - zoom))
    corner = np.array([left, top]) if zoom >= ZOOM else np.zeros(2)
    points = np.round((points - corner) * size).astype(np.int64)
    fresh = np.r_[True, (np.diff(line) != 0) | (np.diff(points, axis=0) != 0).any(axis=1)] if len(line) else np.array([], dtype=bool)
    points, line = points[fresh], line[fresh]
    drawn: dict[int, list] = {}
    heights = levels[which[long]]
    if len(line):
        for part in np.split(np.arange(len(line)), np.flatnonzero(np.diff(line)) + 1):
            if len(part) > 1:
                drawn.setdefault(int(heights[line[part[0]]]), []).append(points[part])
    return [(e, drawn[e]) for e in sorted(drawn)]


def _place(tile: Tile, points) -> np.ndarray:
    """From longitude and latitude to cells from the corner of a tile."""
    n = 2**ZOOM * CELLS
    lon, lat = np.asarray(points).T
    x, y = (lon + 180) / 360, (1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2
    return np.c_[x * n - tile[0] * CELLS, y * n - tile[1] * CELLS]


def drawn(tile: Tile, model: Elevation, lakes) -> dict[tuple[int, int, int], dict[str, list[tuple[int, list]]]]:
    """All lines of a tile of the elevation, by the tile that they go into and by unit."""
    x, y = tile
    n = 2**ZOOM
    west, east = x / n * 360 - 180, (x + 1) / n * 360 - 180
    north, south = (math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + j) / n)))) for j in (0, 1))
    water = None
    near = lakes.query(shapely.box(west, south, east, north), predicate="intersects")
    if len(near):
        # One at a time, as they are cut into pieces that touch.
        pieces = shapely.transform(lakes.geometries[near], lambda points: _place(tile, points))
        water = shapely.union_all(shapely.intersection(shapely.make_valid(pieces), shapely.box(-1, -1, CELLS + 1, CELLS + 1)))
        if water.is_empty:
            water = None
        elif shapely.covers(water, shapely.box(0, 0, CELLS, CELLS)):
            return {}
    heights = blurred(model.around(tile))
    found: dict[tuple[int, int, int], dict] = {}
    for unit, (_, strong, _) in STEPS.items():
        lines, levels = lines_of(heights, unit)
        if not len(lines):
            continue
        half = CELLS / 2
        for i in (0, 1):
            for j in (0, 1):
                near = (NEAR, 2 * x + i, 2 * y + j)
                found.setdefault(near, {})[unit] = steps_of(lines, levels, (i * half, j * half, half), NEAR, water)
        main = levels % strong == 0
        found.setdefault((ZOOM, x, y), {})[unit] = steps_of(lines[main], levels[main], (0, 0, CELLS), ZOOM, water)
        found.setdefault((FAR, x // 2, y // 2), {})[unit] = [
            (e, [points + np.array([x % 2, y % 2]) * (EXTENT // 2) for points in parts])
            for e, parts in steps_of(lines[main], levels[main], (0, 0, CELLS), FAR, water)
        ]
    return found


def write(region: str, model: Elevation, lakes, target: Path) -> None:
    """The lines of one region, exactly as far as its elevation goes, so that they end where its hills do."""
    layers: dict[tuple[int, int, int], dict[str, list]] = {}
    for tile in sorted(model.tiles[region]):
        # Where several regions have this tile, an app that has more than one of them draws it once.
        also = "".join(f"|{other}" for other in model.owners[tile] if other < region)
        for place, units in drawn(tile, model, lakes).items():
            for unit, features in units.items():
                more = [(e, also and also + "|", geometry(parts)) for e, parts in features]
                layers.setdefault(place, {u: [] for u in STEPS})[unit].extend(more)
    part = target.with_suffix(".part")
    with part.open("wb") as f:
        writer = Writer(f)
        for number, place in sorted((zxy_to_tileid(*place), place) for place in layers):
            if data := tile_of(layers[place]):
                writer.write_tile(number, squeezed(data))
        n = 2**ZOOM
        xs, ys = zip(*model.tiles[region], strict=True)
        west, east = (int((x / n * 360 - 180) * 1e7) for x in (min(xs), max(xs) + 1))
        north, south = (int(math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n)))) * 1e7) for y in (min(ys), max(ys) + 1))
        header = {"tile_type": TileType.MVT, "tile_compression": Compression.GZIP}
        header |= {"min_lon_e7": west, "max_lon_e7": east, "min_lat_e7": south, "max_lat_e7": north}
        header |= {"center_zoom": ZOOM, "center_lon_e7": (west + east) // 2, "center_lat_e7": (south + north) // 2}
        fields = {"e": "Number", "also": "String"}
        about = [{"id": unit, "fields": fields, "minzoom": FAR, "maxzoom": NEAR} for unit in STEPS]
        # Nothing about when, where or with what it was made.
        writer.finalize(header, {"name": f"Height lines of {region}", "attribution": ATTRIBUTION, "vector_layers": about})
    part.replace(target)


def great_lakes(root: Path = ROOT) -> shapely.STRtree:
    """Where no line is needed. It ends 30 m from the shore, as the water of the base map lies over the lines anyway. So it does no
    harm that a line with fewer points may reach a few metres into it."""
    known = json.loads((root / LAKES).read_text())["features"]
    return shapely.STRtree([shapely.from_geojson(json.dumps(f["geometry"])) for f in known])


def outline_lakes(maps: Path, root: Path = ROOT) -> int:
    """Writes `LAKES` from the base maps. It is kept in git: were it made every week, all lines would change with it."""
    from mapbox_vector_tile import decode  # only here

    zoom, side = 10, 2 * 20037508.342789244 / 2**10
    metre = 1 / math.cos(math.radians(45))  # in the units of the projection, which are smaller up here
    found, seen = [], set()
    for area in edition.regions(root):
        with edition.stored(maps, "basemap", area["id"]).open("rb") as f:
            for (z, x, y), data in all_tiles(Reader(MmapSource(f)).get_bytes):
                if z != zoom or (x, y) in seen:
                    continue
                seen.add((x, y))
                water = decode(gzip.decompress(data)).get("water", {"features": []})
                for feature in water["features"]:
                    if "Polygon" in feature["geometry"]["type"]:
                        shape = shapely.make_valid(shapely.geometry.shape(feature["geometry"]))
                        scale, corner = side / water["extent"], np.array([x * side, -(y + 1) * side])
                        found.append(shapely.transform(shape, lambda points, s=scale, c=corner: points * s + c))
    whole = shapely.get_parts(shapely.union_all(shapely.buffer(found, 2)))
    # Without the rivers that flow into them.
    inner = shapely.buffer(shapely.buffer(whole[shapely.area(whole) > 300e6 * metre**2], -150 * metre), 120 * metre)
    parts = shapely.get_parts(shapely.simplify(inner, 30 * metre))
    parts = parts[shapely.area(parts) > 3e6 * metre**2]  # the bays behind a narrow channel too

    def to_degrees(points):
        x, y = points.T / (side * 2**zoom)
        return np.c_[x * 360 - 180, np.degrees(np.arctan(np.sinh(math.pi * (1 + 2 * y))))].round(4)

    lakes = shapely.get_parts(shapely.make_valid(shapely.transform(parts, to_degrees)))
    lakes = [g for g in lakes if g.geom_type == "Polygon"]
    body = ",\n".join(json.dumps({"type": "Feature", "properties": {}, "geometry": shapely.geometry.mapping(g)}) for g in lakes)
    head = {"type": "FeatureCollection", "about": "The Great Lakes up to 30 m from the shore, from the base maps of the regions"}
    head |= {"license": "ODbL-1.0", "attribution": "© OpenStreetMap contributors"}
    (root / LAKES).parent.mkdir(exist_ok=True)
    (root / LAKES).write_text(f'{json.dumps(head, ensure_ascii=False)[:-1]}, "features": [\n{body}\n]}}\n')
    return int(shapely.get_num_coordinates(lakes).sum())


def made_from(region: str, model: Elevation, root: Path = ROOT) -> str:
    lakes = hashlib.sha256((root / LAKES).read_bytes()).hexdigest()
    return hashlib.sha256(f"{VERSION} {region} {lakes} {model.digest(region)}".encode()).hexdigest()


def _note(maps: Path, region: str) -> Path:
    return edition.stored(maps, "contours", region).with_suffix(".json")


def _is_from(maps: Path, region: str, wanted: str) -> bool:
    """Whether the lines of a region are there, whole, and drawn from this."""
    target, note = edition.stored(maps, "contours", region), _note(maps, region)
    if not target.exists() or not note.exists():
        return False
    try:
        return json.loads(note.read_text()) == {"from": wanted, "sha256": edition.digest(target)}
    except ValueError:  # half a note
        return False


def fitting(maps: Path = CACHE, root: Path = ROOT) -> set[str]:
    """The regions whose lines are whole and belong to the elevation that is there now. Without any note there is nothing to read."""
    regions = [area["id"] for area in edition.regions(root)]
    if not any(_note(maps, region).exists() for region in regions):
        return set()
    model = Elevation(maps, regions)
    return {region for region in regions if _is_from(maps, region, made_from(region, model, root))}


def _make(job: tuple[str, list[str], Path, Path]) -> str:
    """The lines of one region, unless the ones that are there were drawn from the same."""
    region, regions, maps, root = job
    began, target, note = time.monotonic(), edition.stored(maps, "contours", region), _note(maps, region)
    model = Elevation(maps, regions, only=region)
    wanted = made_from(region, model, root)
    if _is_from(maps, region, wanted):
        return f"{region}: as before, {target.stat().st_size / 1e6:.1f} MB"
    note.unlink(missing_ok=True)
    write(region, model, great_lakes(root), target)
    note.write_text(json.dumps({"from": wanted, "sha256": edition.digest(target)}))
    return f"{region}: drawn in {time.monotonic() - began:.0f} s, {target.stat().st_size / 1e6:.1f} MB"


def make(maps: Path = CACHE, root: Path = ROOT, only: list[str] | None = None) -> list[str]:
    regions = [area["id"] for area in edition.regions(root)]
    # The largest first, so that no process is left alone with it at the end.
    jobs = sorted(only or regions, key=lambda r: -edition.stored(maps, "terrain", r).stat().st_size)
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1, len(jobs))) as pool:
        return sorted(pool.map(_make, [(r, regions, maps, root) for r in jobs]))


def key(maps: Path = CACHE, root: Path = ROOT) -> str:
    regions = [area["id"] for area in edition.regions(root)]
    model = Elevation(maps, regions)
    return hashlib.sha256("".join(made_from(r, model, root) for r in regions).encode()).hexdigest()[:32]


def main(arguments: list[str]) -> None:
    if arguments == ["key"]:
        print(key())
    elif arguments == ["lakes"]:
        print(f"{LAKES}: {outline_lakes(CACHE)} points")
    elif set(arguments) <= {area["id"] for area in edition.regions(ROOT)}:
        print("\n".join(make(only=arguments)))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
