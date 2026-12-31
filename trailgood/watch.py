"""Small maps for a watch: `python -m trailgood.watch` writes .cache/<region>/watch.pmtiles and .cache/watch.pmtiles.

A watch draws them by itself, so they have only what a hiker looks for, with fewer points and short tags: the region from close
up, and all of Michigan from far away. They are made from the base maps of the regions and the overview.

python -m trailgood.watch            makes those that are missing or do not count any more, and keeps the others
python -m trailgood.watch PLACE...   only these: regions, or `state` for that of all Michigan
"""

import gzip
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import shapely
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, TileType, deserialize_directory, tileid_to_zxy, zxy_to_tileid
from pmtiles.writer import Writer

from . import edition, staying
from .files import CACHE, ROOT, squeezed
from .staying import STATE
from .vector import CLOSE, DRAW, LINE, MOVE, POINT, POLYGON, field, layers, parts, varint, varints

FORMAT = "trailgood-watch-map-1"
ATTRIBUTION = "© OpenStreetMap contributors"
CLOSE_UP = range(11, 14)  # zooms: of a region
FAR = range(5, 11)  # of all Michigan. The last one is not in the overview, but in the base maps of the regions
SOURCE, EXTENT = 4096, 2048  # steps along each side of a tile, there and here
CORNERS = ("min_lon_e7", "min_lat_e7", "max_lon_e7", "max_lat_e7")  # of the box that a file says it has
OFF = 1.0  # steps: how far a line may be from the full one
# Half of what the app takes: bytes, and what is in a tile.
MOST = {"packed": 500_000, "unpacked": 500_000, "points": 150_000, "parts": 30_000, "features": 2_500, "values": 2_500}
MOST_DIRECTORIES = {"packed": 256_000, "unpacked": 2_000_000}

KINDS = "4"  # the version of the base map of Protomaps that has these. A map without its roads must not go out for a quarter
# By the `kind` there. What is not here is left out.
LAND = {
    "wood": "wood", "forest": "wood", "wetland": "wetland", "swamp": "wetland", "farmland": "field", "meadow": "field",
    "grassland": "field", "orchard": "field", "grass": "field", "scrub": "field", "beach": "sand", "sand": "sand", "park": "park",
    "nature_reserve": "park", "national_park": "park", "residential": "town", "industrial": "town", "commercial": "town",
}  # fmt: skip
# From far away, where the base map has little of the above. It lies on top of it.
COVER = {"forest": "wood", "grassland": "field", "farmland": "field", "scrub": "field", "urban_area": "town", "barren": "sand"}
COVERED = 8  # zoom: from here on without it
WATER = {
    "water": "water", "lake": "water", "ocean": "water", "river": "river", "stream": "stream", "canal": "river", "basin": "water",
    "other": "water",
}  # fmt: skip
POI = {
    "water": "lake", "park": "park", "nature_reserve": "park", "national_park": "park", "protected_area": "park", "forest": "park",
    "camp_site": "camp", "peak": "peak", "parking": "parking", "ranger_station": "ranger", "toilets": "toilet",
    "drinking_water": "water_tap",
}  # fmt: skip
NAMED = {"lake", "park"}  # these are nothing without a name
SOURCES = ("landuse", "landcover", "water", "roads", "places", "pois")
LAYERS = ("land", "water", "roads", "places", "pois")

type Tags = tuple[str, str | None, int | None]  # k, n and r


def road(tags: dict) -> str | None:
    kind, detail = tags.get("kind"), tags.get("kind_detail")
    if kind == "minor_road":
        return None if detail == "driveway" else "service" if detail == "service" else "minor"
    if kind == "path":
        return None if detail in ("sidewalk", "crossing") else "track" if detail == "track" else "path"
    return {"highway": "highway", "major_road": "major", "rail": "rail"}.get(kind)


def road_name(kind: str, zoom: int, tags: dict) -> str | None:
    if kind in ("highway", "major"):
        return tags.get("ref") or tags.get("name")
    return tags.get("name") if kind == "minor" and zoom >= CLOSE_UP[-1] else None


def water_name(shape: int, kind: str, zoom: int, tags: dict) -> str | None:
    """Of a lake at its point, of a river along its line, and of a stream only from close up."""
    if shape == POINT or shape == LINE and (kind != "stream" or zoom >= 12):
        return tags.get("name")
    return None


def shown(source: str, zoom: int, shape: int, tags: dict) -> tuple[str, Tags] | None:
    """The layer and the tags of a feature of the base map, or None when it is left out."""
    kind, name = tags.get("kind"), tags.get("name")
    if source == "landuse" and shape == POLYGON and kind in LAND:
        return "land", (LAND[kind], None, None)
    if source == "landcover" and shape == POLYGON and kind in COVER and zoom < COVERED:
        return "land", (COVER[kind], None, None)
    if source == "water" and kind in WATER:
        return "water", (WATER[kind], water_name(shape, WATER[kind], zoom, tags) or None, None)
    if source == "roads" and shape == LINE and (drawn := road(tags)):
        return "roads", (drawn, road_name(drawn, zoom, tags) or None, None)
    if source == "places" and shape == POINT and name and kind != "country":
        return "places", (tags.get("kind_detail") or kind, name, tags.get("population_rank"))
    if source == "pois" and shape == POINT and kind in POI and (name or POI[kind] not in NAMED):
        return "pois", (POI[kind], name or None, None)
    return None


def fewer(places: np.ndarray, sizes: np.ndarray, shapes: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The parts in whole steps of the new tile and with fewer points, and which of the parts are left."""

    def without_repeats(points, part):
        fresh = np.r_[True, (np.diff(part) != 0) | (np.diff(points, axis=0) != 0).any(axis=1)]
        return points[fresh], part[fresh]

    part = np.repeat(np.arange(len(sizes)), sizes)
    points, part = without_repeats(np.rint(places * (EXTENT / SOURCE)), part)
    least = np.where(shapes == POLYGON, 4, np.where(shapes == LINE, 2, 1))
    count = np.bincount(part, minlength=len(sizes))
    lines = np.flatnonzero((count >= least) & (shapes != POINT))
    if len(lines):
        drawn = np.isin(part, lines)
        whole = shapely.linestrings(points[drawn], indices=np.searchsorted(lines, part[drawn]))
        simple, which = shapely.get_coordinates(shapely.simplify(whole, OFF, preserve_topology=False), return_index=True)
        single = shapes[part] == POINT
        points, part = np.r_[points[single], simple], np.r_[part[single], lines[which]]
        order = np.argsort(part, kind="stable")
        points, part = without_repeats(points[order], part[order])
        count = np.bincount(part, minlength=len(sizes))
    kept = count >= least
    return points[kept[part]].astype(np.int64), count[kept], np.flatnonzero(kept)


def drawing(points: np.ndarray, sizes: np.ndarray, shape: int) -> bytes:
    """Parts in the form that a vector tile has them."""
    ends = np.cumsum(sizes)
    if shape == POLYGON:  # the end of a ring is not told, only that it closes
        points, sizes = np.delete(points, ends - 1, axis=0), sizes - 1
        ends = np.cumsum(sizes)
    moves = np.diff(points, axis=0, prepend=np.zeros((1, 2), dtype=np.int64))
    moves = ((moves << 1) ^ (moves >> 63)).reshape(-1)
    if shape == POINT:  # all of them in one move
        return varints(np.r_[len(points) << 3 | MOVE, moves])
    starts = ends - sizes
    # Where one ring closes and the next one begins, that comes first which is first here.
    commands = [(2 * ends, np.full(len(ends), 1 << 3 | CLOSE))] if shape == POLYGON else []
    commands += [(2 * starts, np.full(len(starts), 1 << 3 | MOVE)), (2 * starts + 2, (sizes - 1) << 3 | DRAW)]
    where, what = (np.concatenate(both) for both in zip(*commands, strict=True))
    return varints(np.insert(moves, where, what))


def layer_of(name: str, features: list[tuple[int, Tags, bytes]]) -> tuple[bytes, int]:
    """A layer of a tile, and how many values it has."""
    keys = [key for i, key in enumerate("knr") if any(tags[i] is not None for _, tags, _ in features)]
    values: dict[str | int, int] = {}
    body = field(1, name.encode())
    for shape, tags, drawn in features:
        about = [(keys.index(key), values.setdefault(v, len(values))) for key, v in zip("knr", tags, strict=True) if v is not None]
        body += field(2, field(2, b"".join(varint(n) for pair in about for n in pair)) + varint(3 << 3) + varint(shape) + field(4, drawn))
    body += b"".join(field(3, key.encode()) for key in keys)
    body += b"".join(field(4, field(1, v.encode()) if isinstance(v, str) else varint(5 << 3) + varint(v)) for v in values)
    return field(3, body + varint(5 << 3) + varint(EXTENT) + varint(15 << 3) + varint(2)), len(values)


def tile_of(data: bytes, zoom: int) -> bytes:
    """A tile for the watch from the same one of the base map, or nothing when nothing is left. All parts with the same tags are
    one feature."""
    found = {}
    for name, extent, features in layers(data, SOURCES):
        if extent != SOURCE:
            raise ValueError(f"The layer {name} of the base map has {extent} steps along a tile, not {SOURCE}")
        found[name] = features
    groups: dict[tuple[str, int, Tags], int] = {}
    drawings, group = [], []
    for source in SOURCES:
        for shape, tags, drawn in found.get(source, ()):
            if (what := shown(source, zoom, shape, tags)) and drawn:
                drawings.append(drawn)
                group.append(groups.setdefault((what[0], shape, what[1]), len(groups)))
    if not drawings:
        return b""
    kinds, group = list(groups), np.array(group)
    places, sizes, of = parts(drawings)
    points, sizes, kept = fewer(places, sizes, np.array([shape for _, shape, _ in kinds])[group][of])
    group = group[of][kept]
    order = np.argsort(group, kind="stable")
    points = points[np.argsort(np.repeat(group, sizes), kind="stable")]
    group, sizes = group[order], sizes[order]
    made: dict[str, list] = {name: [] for name in LAYERS}
    ends = np.r_[0, np.cumsum(sizes)]
    for number in np.unique(group).tolist():
        first, last = np.searchsorted(group, [number, number + 1])
        layer, shape, tags = kinds[number]
        made[layer].append((shape, tags, drawing(points[ends[first] : ends[last]], sizes[first:last], shape)))
    whole = [layer_of(name, features) for name, features in made.items() if features]
    tile = b"".join(layer for layer, _ in whole)
    _within(MOST, unpacked=len(tile), points=len(points), parts=len(sizes), features=len(np.unique(group)), values=sum(n for _, n in whole))
    return tile


def _within(most: dict[str, int], **found: int) -> None:
    """The app refuses what is too large, so such a file must never go out."""
    if over := {what: n for what, n in found.items() if n > most[what]}:
        raise ValueError(f"Too large for a watch: {over}")


def tiles(path: Path, zooms: range, box: list[float]) -> dict[int, bytes]:
    """The tiles of a map at these zooms, by their number, packed as they are."""
    with path.open("rb") as f:
        reader = Reader(MmapSource(f))
        head = reader.header()
        corners = [head[key] / 1e7 for key in CORNERS]
        if max(abs(a - b) for a, b in zip(corners, box, strict=True)) > 1e-5:
            raise ValueError(f"{path.name} is a map of {corners}, not of {box}")
        if (head["tile_type"], head["tile_compression"]) != (TileType.MVT, Compression.GZIP) or head["max_zoom"] < zooms[-1]:
            raise ValueError(f"{path.name} is not a base map up to zoom {zooms[-1]}")
        if (version := str(reader.metadata().get("version"))).split(".")[0] != KINDS:
            raise ValueError(f"{path.name} is of version {version}, which can have other kinds than {KINDS}. Look at the rules first")
        return {zxy_to_tileid(*place): data for place, data in all_tiles(reader.get_bytes) if place[0] in zooms}


def around(boxes: list[list[float]]) -> list[float]:
    west, south, east, north = zip(*boxes, strict=True)
    return [min(west), min(south), max(east), max(north)]


def source_of(place: str, areas: list[dict], maps: Path) -> tuple[dict[int, bytes], list[float]]:
    """The tiles that a map is made from, and the box around it."""
    boxes = {area["id"]: area["bbox"] for area in areas}
    if place != STATE:
        return tiles(edition.stored(maps, "basemap", place), CLOSE_UP, boxes[place]), boxes[place]
    box = around(list(boxes.values()))
    found = {}
    for region in boxes:  # where two of them have the same tile it is the same
        found = tiles(edition.stored(maps, "basemap", region), FAR[-1:], boxes[region]) | found
    return found | tiles(edition.stored(maps, "overview"), FAR[:-1], box), box


def write(place: str, areas: list[dict], maps: Path, target: Path) -> None:
    found, box = source_of(place, areas, maps)
    part = target.with_suffix(".part")
    with part.open("wb") as f:
        writer = Writer(f)
        for number in sorted(found):
            zoom = tileid_to_zxy(number)[0]
            if tile := tile_of(gzip.decompress(found[number]), zoom):
                packed = squeezed(tile)
                _within(MOST, packed=len(packed))
                writer.write_tile(number, packed)
        header = {"tile_type": TileType.MVT, "tile_compression": Compression.GZIP}
        header |= {key: round(at * 1e7) for key, at in zip(CORNERS, box, strict=True)}
        # Nothing about when, where or with what it was made.
        writer.finalize(header, {"attribution": ATTRIBUTION, "format": FORMAT})
    with part.open("rb") as f:
        get, head = MmapSource(f), Reader(MmapSource(f)).header()
        directories = [get(head["root_offset"], head["root_length"])]
        for leaf in deserialize_directory(directories[0]):
            if leaf.run_length == 0:
                directories.append(get(head["leaf_directory_offset"] + leaf.offset, leaf.length))
        _within(MOST_DIRECTORIES, packed=sum(map(len, directories)), unpacked=sum(len(gzip.decompress(d)) for d in directories))
    part.replace(target)


def _make(job: tuple[str, Path, Path, date]) -> tuple[str, bool]:
    """The map of one place, unless the one that is there is still good. What is wrong with one says nothing about the others."""
    place, maps, root, today = job
    began, areas, target = time.monotonic(), edition.regions(root), staying.stored(maps, place)
    wanted = staying.purposes(place, areas, today)
    try:
        if staying.made_for(target) in wanted:
            return f"{place}: as before, {target.stat().st_size / 1e6:.1f} MB", True
        staying.note(target).unlink(missing_ok=True)
        write(place, areas, maps, target)
        staying.write_note(target, wanted[0])
    except Exception as error:
        return f"{place}: no new map for the watch: {error!r}", False
    return f"{place}: made in {time.monotonic() - began:.0f} s, {target.stat().st_size / 1e6:.1f} MB", True


def make(maps: Path = CACHE, root: Path = ROOT, only: list[str] | None = None, today: date | None = None) -> dict[str, bool]:
    """Makes what is missing or not good any more. Gives what to say about each, and whether there is a good one now."""

    def size(place: str) -> int:
        path = edition.stored(maps, "overview") if place == STATE else edition.stored(maps, "basemap", place)
        return path.stat().st_size if path.exists() else 0

    # The largest first, so that no process is left alone with it at the end.
    places = sorted(only or staying.places(edition.regions(root)), key=size, reverse=True)
    today = today or datetime.now(UTC).date()
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1, len(places))) as pool:
        return dict(sorted(pool.map(_make, [(place, maps, root, today) for place in places])))


def main(arguments: list[str]) -> None:
    if not set(arguments) <= set(staying.places(edition.regions(ROOT))):
        raise SystemExit(__doc__)
    made = make(only=arguments)
    print("\n".join(made))
    if not all(made.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
