"""Estimated heights along every trail, for the files of the app.

They come from the height model that `climb_ft` comes from, and nobody has measured them on the trail. Only the job for the app
makes them, so nothing here can keep the closures of the regions from going out.
"""

import json
import os
from pathlib import Path

import numpy as np
import shapely

from .elevation import Terrain
from .geometry import SNAP, to_degrees, to_metres
from .osm import FORMAT, bridge

STEP = 20.0  # m: heights along a line are at most this far apart, as in `elevation.STEP`
UNIT = 0.5  # m: what heights are rounded to. The model is out by more, but steps this small do not add up to climbs
BESIDE = 10.0  # m: how far beyond the ends of a bridge the ground is taken, as the model blurs what is nearer
SAME_WAY = np.cos(np.radians(30))  # a line at a greater angle to a bridge crosses it


def number(value: int) -> str:
    """One number of the Encoded Polyline Algorithm Format."""
    value = ~(value << 1) if value < 0 else value << 1
    text = ""
    while value >= 0x20:
        text += chr((0x20 | value & 0x1F) + 63)
        value >>= 5
    return text + chr(value + 63)


def encoded(heights) -> str:
    """Heights in metres as steps of UNIT, each as the difference to the one before, and the first to sea level."""
    return "".join(map(number, np.diff(np.round(np.asarray(heights) / UNIT).astype(int), prepend=0).tolist()))


def _projected(lines: list) -> np.ndarray:
    """Lines of (lon, lat), all at once: one after another takes minutes for the state."""
    points = np.array([p[:2] for line in lines for p in line], dtype=float).reshape(-1, 2)
    return to_metres(shapely.linestrings(points, indices=np.repeat(np.arange(len(lines)), [len(line) for line in lines])))


def _direction(lines, at) -> np.ndarray:
    ahead, behind = (shapely.get_coordinates(shapely.line_interpolate_point(lines, np.clip(at + d, 0, shapely.length(lines)))) for d in (3, -3))
    way = ahead - behind
    return way / np.maximum(np.hypot(*way.T), 1e-9)[:, None]


class Ground:
    """Heights of the ground from the model of one region, and from those of the others for a trail that leaves it."""

    def __init__(self, terrains: list[Terrain]):
        self.terrains = terrains

    def __call__(self, points) -> np.ndarray:
        """`points` are projected metres. NaN where no model has a height."""
        lon, lat = shapely.get_coordinates(to_degrees(points)).T
        found = np.full(len(lon), np.nan)
        for terrain in self.terrains:
            if not (missing := np.isnan(found)).any():
                break
            found[missing] = terrain.heights(lon[missing], lat[missing])
        return found


class Decks:
    """The bridges and tunnels at some trails. The model has the ground, so a trail over a gorge would seem to climb out of it."""

    def __init__(self, ways: list[dict], trails: np.ndarray, ground: Ground):
        ways = [w for w in ways if bridge(w["tags"]) and len(w["line"]) > 1]
        lines = _projected([w["line"] for w in ways])
        # OpenStreetMap's extract goes far beyond the region, where the model has nothing.
        near = np.unique(shapely.STRtree(trails).query(lines, predicate="dwithin", distance=SNAP)[0])
        ways, self.lines = [ways[i] for i in near], lines[near]
        self.below = np.array([w["tags"].get("tunnel") not in (None, "no") for w in ways], dtype=bool)
        self.tree = shapely.STRtree(self.lines)
        if len(ways):
            length = shapely.length(self.lines)
            first, last = (shapely.get_coordinates(shapely.line_interpolate_point(self.lines, at)) for at in (np.zeros(len(ways)), length))
            self.start = ground(shapely.points(first - BESIDE * _direction(self.lines, np.zeros(len(ways)))))
            self.end = ground(shapely.points(last + BESIDE * _direction(self.lines, length)))

    def applied(self, heights, points, lines, at) -> np.ndarray:
        """`heights` of `points`, which are on `lines` at `at` metres. On a deck they go straight from one end to the other, but
        never under the ground on a bridge, nor above it in a tunnel."""
        point, deck = self.tree.query(points, predicate="dwithin", distance=SNAP)
        if not len(point):
            return heights
        along = shapely.line_locate_point(self.lines[deck], points[point])
        same = np.abs((_direction(lines[point], at[point]) * _direction(self.lines[deck], along)).sum(axis=1)) > SAME_WAY
        point, deck, along = point[same], deck[same], along[same]
        order = np.argsort(-shapely.distance(points[point], self.lines[deck]), kind="stable")  # so that the nearest counts
        point, deck, along = point[order], deck[order], along[order]
        straight = self.start[deck] + (self.end[deck] - self.start[deck]) * along / shapely.length(self.lines[deck])
        ground = heights[point]
        fixed = np.where(self.below[deck], np.fmin(ground, straight), np.fmax(ground, straight))
        found = heights.copy()
        found[point] = np.where(np.isnan(ground), np.nan, fixed)
        return found


def along(lines, ground: Ground, decks: Decks) -> list[np.ndarray | None]:
    """Heights at even steps along each line, both ends included. None for a line with a place that no model has."""
    length = shapely.length(lines)
    steps = np.maximum(np.ceil(length / STEP - 1e-6), 1).astype(int)
    first = np.r_[0, np.cumsum(steps + 1)]
    which = np.repeat(np.arange(len(lines)), steps + 1)
    at = (np.arange(first[-1]) - first[which]) / steps[which] * length[which]
    points = shapely.line_interpolate_point(lines[which], at)
    heights = decks.applied(ground(points), points, lines[which], at)
    parts = np.split(heights, first[1:-1])
    return [None if np.isnan(part).any() else part for part in parts]


def of_hikes(features: list[dict], ways: list[dict], ground: Ground) -> dict[str, str]:
    """By the id of a hike: the heights along its lines in their order, with a space between two. Empty where they are unknown."""
    owners, lines = [], []
    for f in features:
        drawn = f["geometry"]["coordinates"]
        owners += [f["id"]] * len(drawn)
        lines += drawn
    if not lines:
        return {}
    trails = _projected(lines)
    texts: dict[str, list[str]] = {}
    for owner, heights in zip(owners, along(trails, ground, Decks(ways, trails, ground)), strict=True):
        texts.setdefault(owner, []).append("" if heights is None else encoded(heights))
    return {owner: " ".join(found) for owner, found in texts.items() if any(found)}


def of_region(region: str, features: list[dict], maps: Path, others: list[str]) -> dict[str, str] | None:
    """None when there is something wrong with the downloads. An app then says that heights are not known, but it still gets
    its closures."""
    terrains = []
    try:
        mapped = json.loads((maps / region / "osm.json").read_text())
        if mapped["format"] != FORMAT:
            raise ValueError("osm.json is of another version")
        for name in (region, *(o for o in others if o != region)):
            terrains.append(Terrain(maps / name / "terrain.pmtiles"))
        ways = [w for kind in ("trails", "crossings", "beside") for w in mapped[kind]]
        return of_hikes(features, ways, Ground(terrains))
    except Exception as error:  # whatever is wrong with them
        print(f"{'::warning::' * ('GITHUB_ACTIONS' in os.environ)}{region}: going on without heights: {error!r}")
        return None
    finally:
        for terrain in terrains:
            terrain.close()
