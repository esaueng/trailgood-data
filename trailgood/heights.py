"""Estimated heights along every trail, for the files of the app.

They come from the height model that `climb_ft` comes from, and nobody has measured them on the trail. Only the job for the app
makes them, so nothing here can keep the closures of the regions from going out.
"""

import json
import os
from pathlib import Path

import numpy as np
import shapely

from .elevation import FEET, Terrain, climb
from .geometry import SNAP, shape_of, to_degrees, to_metres
from .osm import FORMAT, bridge
from .steps import ROOT

STEP = 20.0  # m: heights along a line are at most this far apart, as in `elevation.STEP`
UNIT = 0.5  # m: what heights are rounded to. The model is out by more, but steps this small do not add up to climbs
BESIDE = 10.0  # m: how far beyond the ends of a bridge the ground is taken, as the model blurs what is nearer
ON = 1.0  # m: a line this near the middle of a bridge is on it. OpenStreetMap's own lines are within 0.2 m
WAVER = 2.0  # m: how much farther from it such a line may be in between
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


def _stretch(lines, decks, reach: float) -> np.ndarray:
    """Whether each line runs beside its deck, within `reach`, for 10 m or half of either."""
    beside = shapely.length(shapely.intersection(lines, shapely.buffer(decks, reach, cap_style="flat")))
    return beside > np.minimum(10.0, np.minimum(shapely.length(lines), shapely.length(decks)) / 2)


class Decks:
    """The bridges and tunnels that some trails are on. The model has the ground, so a trail over a gorge would seem to climb
    out of it.

    Another trail can run on the ground beside a bridge, so being near one is not enough. A line has to be on the bridge itself,
    or up to SNAP beside it, as an agency may draw it, when the bridge carries the name of the trail and nothing else fits
    better. Whatever is in doubt stays on the ground.
    """

    def __init__(self, ways: list[dict], trails: np.ndarray, ground: Ground, called: list[set]):
        """`called` are the names in OpenStreetMap of the trail that each of `trails` belongs to."""
        ways = [w for w in ways if len(w["line"]) > 1]
        self.paths = [w for w in ways if not bridge(w["tags"])]
        ways = [w for w in ways if bridge(w["tags"])]
        lines = _projected([w["line"] for w in ways])
        # OpenStreetMap's extract goes far beyond the region, where the model has nothing.
        near = np.unique(shapely.STRtree(trails).query(lines, predicate="dwithin", distance=SNAP)[0])
        ways, self.lines = [ways[i] for i in near], lines[near]
        self.trails, self.called, self.names = trails, called, [w.get("names", {w["tags"].get("name")}) for w in ways]
        self.below = np.array([w["tags"].get("tunnel") not in (None, "no") for w in ways], dtype=bool)
        self.tree = shapely.STRtree(self.lines)
        if len(ways):
            length = shapely.length(self.lines)
            first, last = (shapely.get_coordinates(shapely.line_interpolate_point(self.lines, at)) for at in (np.zeros(len(ways)), length))
            before = first - BESIDE * _direction(self.lines, np.zeros(len(ways)))
            after = last + BESIDE * _direction(self.lines, length)
            self.start, self.end = ground(shapely.points(before)), ground(shapely.points(after))
            # With the ground at both ends that a line comes from, to tell how far to the side of a bridge it is there.
            ends = zip(before, map(shapely.get_coordinates, self.lines), after, strict=True)
            self.longer = np.array([shapely.LineString(np.vstack(parts)) for parts in ends], dtype=object)

    def applied(self, heights, points, line, at) -> np.ndarray:
        """`heights` of `points`, which are at `at` metres of the trails with the numbers `line`. On a deck they go straight from
        one end to the other, but never under the ground on a bridge, nor above it in a tunnel."""
        point, deck = self.tree.query(points, predicate="dwithin", distance=SNAP)
        if not len(point):
            return heights
        along = shapely.line_locate_point(self.lines[deck], points[point])
        same = np.abs((_direction(self.trails[line[point]], at[point]) * _direction(self.lines[deck], along)).sum(axis=1)) > SAME_WAY
        point, deck, along = point[same], deck[same], along[same]
        on = self._on(points[point], line[point], deck, along)
        point, deck, along = point[on], deck[on], along[on]
        order = np.argsort(-shapely.distance(points[point], self.lines[deck]), kind="stable")  # so that the nearest counts
        point, deck, along = point[order], deck[order], along[order]
        straight = self.start[deck] + (self.end[deck] - self.start[deck]) * along / shapely.length(self.lines[deck])
        ground = heights[point]
        fixed = np.where(self.below[deck], np.fmin(ground, straight), np.fmax(ground, straight))
        found = heights.copy()
        found[point] = np.where(np.isnan(ground), np.nan, fixed)
        return found

    def _on(self, points, line, deck, along) -> np.ndarray:
        """Whether each point of a line that goes the way of a deck is on that deck."""
        pairs, which = np.unique(np.c_[line, deck], axis=0, return_inverse=True)
        which = which.reshape(-1)
        lines, decks = self.trails[pairs[:, 0]], self.lines[pairs[:, 1]]
        on = _stretch(lines, decks, ON)[which] & (shapely.distance(points, self.longer[deck]) <= ON + WAVER)
        named = np.array([bool(self.called[a] & self.names[b]) for a, b in pairs], dtype=bool)
        maybe = np.flatnonzero((named & _stretch(lines, decks, SNAP))[which] & ~on)
        if len(maybe):
            on[maybe] = self._is_nearest(points[maybe], line[maybe], deck[maybe], along[maybe])
        return on

    def _is_nearest(self, points, line, deck, along) -> np.ndarray:
        """Whether no other line of the same trail is nearer to the deck, and no other path nearer to the point."""
        across, off = shapely.line_interpolate_point(self.lines[deck], along), shapely.distance(points, self.lines[deck])
        point, other = shapely.STRtree(self.trails).query(across, predicate="dwithin", distance=SNAP)
        nearer = (other != line[point]) & (shapely.distance(across[point], self.trails[other]) < off[point] - ON)
        # All lines of one hike share the same set.
        nearer &= np.array([self.called[a] is self.called[b] for a, b in zip(other, line[point], strict=True)], dtype=bool)
        found = np.ones(len(points), dtype=bool)
        found[point[nearer]] = False
        # At its ends the paths that lead to it are nearer.
        over = np.flatnonzero((along > 0) & (along < shapely.length(self.lines[deck])))
        paths = _projected([w["line"] for w in self.paths])
        point, other = shapely.STRtree(paths).query(points[over], predicate="dwithin", distance=SNAP)
        nearer = shapely.distance(points[over][point], paths[other]) < off[over][point]
        way = _direction(paths[other], shapely.line_locate_point(paths[other], points[over][point]))
        same = np.abs((way * _direction(self.lines[deck[over][point]], along[over][point])).sum(axis=1)) > SAME_WAY
        found[over[point[nearer & same]]] = False
        return found


def along(lines, ground: Ground, decks: Decks) -> list[np.ndarray | None]:
    """Heights at even steps along each line, both ends included. None for a line with a place that no model has."""
    length = shapely.length(lines)
    steps = np.maximum(np.ceil(length / STEP - 1e-6), 1).astype(int)
    first = np.r_[0, np.cumsum(steps + 1)]
    which = np.repeat(np.arange(len(lines)), steps + 1)
    at = (np.arange(first[-1]) - first[which]) / steps[which] * length[which]
    points = shapely.line_interpolate_point(lines[which], at)
    heights = decks.applied(ground(points), points, which, at)
    parts = np.split(heights, first[1:-1])
    return [None if np.isnan(part).any() else part for part in parts]


def of_lines(features: list[dict], ways: list[dict], ground: Ground, called: dict[str, set]) -> dict[str, list]:
    """By the id of a hike: the heights along each of its lines in their order, in steps of UNIT. None where they are unknown.

    `called` has the names of a hike in OpenStreetMap, by its id.
    """
    owners, lines = [], []
    for f in features:
        drawn = f["geometry"]["coordinates"]
        owners += [f["id"]] * len(drawn)
        lines += drawn
    if not lines:
        return {}
    trails, names = _projected(lines), {f["id"]: called.get(f["id"], set()) for f in features}
    found: dict[str, list] = {}
    for owner, heights in zip(owners, along(trails, ground, Decks(ways, trails, ground, [names[o] for o in owners])), strict=True):
        found.setdefault(owner, []).append(None if heights is None else np.round(heights / UNIT) * UNIT)
    return found


def texts_of(known: dict[str, list]) -> dict[str, str]:
    """What `of_lines` found as text, with a space between two lines. Empty where they are unknown."""
    texts = {hike: ["" if heights is None else encoded(heights) for heights in lines] for hike, lines in known.items()}
    return {hike: " ".join(found) for hike, found in texts.items() if any(found)}


def climbs_of(features: list[dict], known: dict[str, list]) -> dict[str, dict]:
    """`climb_ft` of each walk, and `climb_back_ft` of those that are walked back the same way, by the id of the hike.

    They come from the heights that `of_lines` found, which are also what an app draws. A walk joins several lines into one, and
    which of them is on a bridge can only be told line by line. The build has them of the ground alone, and none of a walk that
    leaves its region.
    """
    found = {}
    for f in features:
        if f["properties"]["shape"] in ("network", "disconnected"):  # without one walk
            continue
        lines = _projected(f["geometry"]["coordinates"])
        walk = shape_of(shapely.multilinestrings(list(lines))).walk
        if walk is None:
            continue
        points = shapely.line_interpolate_point(walk, np.linspace(0, walk.length, max(int(np.ceil(walk.length / STEP)), 1) + 1))
        nearest = shapely.STRtree(lines).nearest(points)
        if any(known[f["id"]][line] is None for line in np.unique(nearest)):
            continue
        share, walked = shapely.line_locate_point(lines[nearest], points, normalized=True), np.empty(len(points))
        for line in np.unique(nearest):
            heights, here = known[f["id"]][line], nearest == line
            walked[here] = np.interp(share[here] * (len(heights) - 1), np.arange(len(heights)), heights)
        there, back = (round(climb(heights.tolist()) * FEET, -1) for heights in (walked, walked[::-1]))
        found[f["id"]] = {"climb_ft": there} | ({"climb_back_ft": back} if f["properties"]["shape"] == "one_way" else {})
    return found


def ways_of(mapped: dict) -> list[dict]:
    """All ways of an osm.json, each with its own name and those of the routes along it."""
    routes: dict[int, set] = {}
    for route in mapped["routes"]:
        for way in route["ways"]:
            routes.setdefault(way, set()).add(route["name"])
    ways = [w for kind in ("trails", "crossings", "beside") for w in mapped[kind]]
    return [w | {"names": ({w["tags"].get("name")} | routes.get(w["id"], set())) - {None}} for w in ways]


def names_of(region: str, root: Path) -> dict[str, set]:
    """What OpenStreetMap calls each hike of a region, where its definition says that."""
    path = root / "hikes" / f"{region}.json"
    return {h["id"]: set(h.get("osm", [])) for h in json.loads(path.read_text())["hikes"]} if path.exists() else {}


def of_region(region: str, features: list[dict], maps: Path, others: list[str], root: Path = ROOT) -> tuple[dict, dict] | None:
    """The heights as text and the climbs. None when there is something wrong with the downloads. An app then says that heights
    are not known, but it still gets its closures."""
    terrains = []
    try:
        mapped = json.loads((maps / region / "osm.json").read_text())
        if mapped["format"] != FORMAT:
            raise ValueError("osm.json is of another version")
        for name in (region, *(o for o in others if o != region)):
            terrains.append(Terrain(maps / name / "terrain.pmtiles"))
        known = of_lines(features, ways_of(mapped), Ground(terrains), names_of(region, root))
        return texts_of(known), climbs_of(features, known)
    except Exception as error:  # whatever is wrong with them
        print(f"{'::warning::' * ('GITHUB_ACTIONS' in os.environ)}{region}: going on without heights: {error!r}")
        return None
    finally:
        for terrain in terrains:
            terrain.close()
