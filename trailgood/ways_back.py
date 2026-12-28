"""How to walk back to where a trail starts another way, along roads and other trails, so that it is a loop.

The way back is no part of the trail. It counts for how long the loop is, and never as miles of trail.
"""

import heapq
from collections import Counter, defaultdict
from itertools import pairwise
from math import inf

import numpy as np
import shapely
from shapely.ops import substring

from .elevation import FEET, climb
from .geometry import GRID, LINK, SNAP, _key, covered, miles, to_degrees, to_metres
from .osm import bridge, road, street

FARTHEST = 8000.0  # m, about 5 mi: nobody walks further along roads to come back to a car
TRAFFIC = 2.0  # a way without much traffic is taken when it is at most this many times as long
SAME = 0.9  # share of a way that the lines of a hike have to follow to count as that trail
MAIN = {"primary", "secondary"}
NEAR = 25.0  # m: how far an agency's line may be from what OpenStreetMap has in the same place
TOUCH = 0.5  # m: how far apart lines of OpenStreetMap that are the same may be


def add(hikes: list[dict], ways: list[tuple[dict, shapely.LineString]], parks: list, terrain) -> None:
    """Gives every trail that ends somewhere else than it starts its `way_back`, or None.

    `ways` are the open ways of OpenStreetMap, each with its tags, and `parks` the outlines of public parks.
    """
    for h in hikes:
        h["way_back"] = None
    ending = [h for h in hikes if h["_walk"] is not None and h["shape"] in ("one_way", "near_loop")]
    if not ending or not ways:
        return
    lines = np.array([g for _, g in ways], dtype=object)
    kinds, tree = _kinds(ways, lines, hikes, parks), shapely.STRtree(lines)
    shut = [to_metres(s["geometry"]) for h in hikes for s in h["_sections"] if s["kind"] == "closed"]
    sealed = np.array([bridge(tags) for tags, _ in ways], dtype=bool)
    for h in ending:
        start, end = (shapely.Point(h["_walk"].coords[k]) for k in (0, -1))
        longest = min(h["_walk"].length, FARTHEST)
        near = np.sort(tree.query(start, predicate="dwithin", distance=longest))
        near = near[shapely.distance(lines[near], start) + shapely.distance(lines[near], end) <= longest]
        exact = h["sources"][0] == "OpenStreetMap"  # then the trail is made of the same lines
        found = shortest(end, start, lines[near], kinds[near], sealed[near], h["_g"], longest, exact, shut)
        if found:
            h["way_back"] = _told(h, [(kinds[near[k]], ways[near[k]][0].get("name"), line) for k, line in found], terrain)


def _share(lines, others) -> np.ndarray:
    """How much of each line is within SNAP of one of the others."""
    steps = [np.arange(min(SNAP / 2, length / 2), length, SNAP) for length in shapely.length(lines)]
    of = np.repeat(np.arange(len(lines)), [len(x) for x in steps])
    found = np.zeros(len(of), dtype=bool)
    if len(others) and len(of):
        points = shapely.line_interpolate_point(lines[of], np.concatenate(steps))
        found[shapely.STRtree(shapely.get_parts(others)).query(points, predicate="dwithin", distance=SNAP)[0]] = True
    return np.bincount(of, found, len(lines)) / np.maximum(np.bincount(of, minlength=len(lines)), 1)


def _kinds(ways, lines, hikes: list[dict], parks: list) -> np.ndarray:
    """What each way is: a "road", a "main road", a "trail" of a hike, or else a "path", which may be private for all we know."""
    kinds = np.array(["path"] * len(ways), dtype=object)
    roads = np.array([road(tags) for tags, _ in ways], dtype=bool)
    # Where a hike may be private, or is closed at a place that nobody knows, others are not led along it.
    public = [h for h in hikes if not h["may_be_private"] and h["access"]["status"] != "closed" and h["access"]["sections_placed"] is not False]
    paths = np.flatnonzero(~roads)
    kinds[paths[_share(lines[paths], [h["_g"] for h in public]) >= SAME]] = "trail"
    inside = np.zeros(len(ways), dtype=bool)
    if parks:
        inside[shapely.STRtree(parks).query(lines, predicate="within")[0]] = True
    for i in np.flatnonzero(roads):
        tags = ways[i][0]
        if tags["highway"] in MAIN:
            kinds[i] = "main road"
        elif street(tags) or inside[i]:
            kinds[i] = "road"
    return kinds


def shortest(start, end, lines, kinds, sealed, trail, longest: float, exact: bool, shut=()) -> list[tuple[int, shapely.LineString]] | None:
    """The way from `start` to `end`, the two ends of the `trail`, as stretches of `lines`, or None if it is longer than `longest`.

    A "path" is only good for the first and the last LINK of it. Two lines meet only where they share a point: one may pass
    over the other on a bridge. Nobody steps onto one that is `sealed`, which is a bridge or a tunnel, in the middle. What
    the trail itself follows is left out, and so is what follows a closed stretch in `shut`. With `exact` the trail is drawn
    along the same `lines`.
    """
    uses = Counter(k for line in lines for k in {_key(c) for c in line.coords})
    edges, steps = [], {"start": {}, "end": {}}  # how far each end of the trail is from the places where one can step onto a line
    for n, line in enumerate(lines):
        corners = [_key(c) for c in line.coords]
        along = np.r_[0, np.cumsum(np.hypot(*np.diff(shapely.get_coordinates(line), axis=0).T))].tolist()
        cuts = {at: k for at, k in zip(along, corners, strict=True) if uses[k] > 1 or at in (0, along[-1])}
        for name, point in (("start", start), ("end", end)):
            if (off := line.distance(point)) > (SNAP if exact else NEAR):
                continue
            at = line.project(point)
            nearest = min(range(len(along)), key=lambda i: abs(along[i] - at))
            if abs(along[nearest] - at) <= GRID:
                at, place = along[nearest], corners[nearest]
            else:
                place = (*_key(line.interpolate(at).coords[0]), n)
            if at in cuts or not sealed[n]:
                cuts[at] = place
                steps[name][place] = off
        edges += [(n, u, v, substring(line, a, b)) for (a, u), (b, v) in pairwise(sorted(cuts.items()))]
    edges = _off(edges, trail, TOUCH if exact else NEAR)
    if len(shut) and edges:
        closed = _share(np.array([e[3] for e in edges], dtype=object), shut)
        edges = [e for e, share in zip(edges, closed, strict=True) if share <= 0.5 and share * e[3].length <= 3 * SNAP]
    ways = defaultdict(list)
    for e, (n, u, v, line) in enumerate(edges):
        ways[u].append((v, line.length, kinds[n], (e, 1)))
        ways[v].append((u, line.length, kinds[n], (e, -1)))
    first, last = (_spread(ways, steps[name], LINK) for name in ("start", "end"))
    for traffic in (TRAFFIC, 1.0):
        seen = _spread(ways, {place: far for place, (far, _) in first.items()}, longest * traffic, {"path": inf, "main road": traffic})
        there = min((p for p in last if p in seen), key=lambda p: seen[p][0] + last[p][0], default=None)
        if there is None:
            return None
        middle, begin = _chain(seen, there)
        (head, _), (tail, _) = _chain(first, begin), _chain(last, there)
        taken = [*head, *middle, *((e, -heading) for e, heading in reversed(tail))]
        stretches = [(edges[e][0], edges[e][3].coords[::heading]) for e, heading in taken]
        whole = shapely.LineString([*start.coords, *(c for _, coords in stretches for c in coords), *end.coords])
        if whole.length <= longest:
            break
    else:
        return None
    if not stretches or (whole.length > 2 * LINK and covered(whole, [*shapely.get_parts(trail)], NEAR) > 0.5):
        return None  # it is beside the trail
    # The steps onto the first line and off the last one belong to these.
    stretches[0] = stretches[0][0], [*start.coords, *stretches[0][1]]
    stretches[-1] = stretches[-1][0], [*stretches[-1][1], *end.coords]
    return [(n, shapely.LineString(coords)) for n, coords in stretches]


def _off(edges: list[tuple], trail, reach: float) -> list[tuple]:
    """The edges that do not run along the trail itself. A road that crosses it is near it only for a moment."""
    lines, band = np.array([e[3] for e in edges], dtype=object), trail.buffer(reach)
    shapely.prepare(band)
    beside, close = np.zeros(len(edges)), shapely.intersects(band, lines)
    beside[close] = shapely.length(shapely.intersection(lines[close], band))
    return [e for e, along in zip(edges, beside, strict=True) if not (along > 3 * reach and along > 0.5 * e[3].length)]


def _spread(ways: dict, seeds: dict, limit: float, times: dict | None = None) -> dict:
    """How far each place within `limit` is from the nearest of the `seeds`, and the last step to it: from where, and along what.

    A kind of way in `times` counts that many times as long as it is.
    """
    queue, seen = [(far, n, place, None) for n, (place, far) in enumerate(seeds.items())], {}
    heapq.heapify(queue)
    count = len(queue)
    while queue:
        far, _, place, step = heapq.heappop(queue)
        if far > limit:
            break
        if place in seen:
            continue
        seen[place] = far, step
        for other, metres, kind, edge in ways[place]:
            if other not in seen and (further := far + metres * (times or {}).get(kind, 1.0)) <= limit:
                count += 1
                heapq.heappush(queue, (further, count, other, (place, edge)))
    return seen


def _chain(seen: dict, place) -> tuple[list, tuple]:
    """What leads to a place, in order, and the seed where it begins."""
    found = []
    while step := seen[place][1]:
        place, edge = step
        found.append(edge)
    return found[::-1], place


def _told(hike: dict, stretches: list[tuple[str, str | None, shapely.LineString]], terrain) -> dict:
    """A way back as in the data: its parts one after the other, and how long all of it is and what it is along."""
    parts, whole = [], []
    for kind, name, line in stretches:
        whole += line.coords
        if parts and parts[-1][:2] == (kind, name):
            parts[-1][2].extend(line.coords[1:])
        else:
            parts.append((kind, name, [*line.coords]))
    parts = [(kind, name, shapely.LineString(coords)) for kind, name, coords in parts]
    total, along = miles(shapely.LineString(whole)), Counter()
    for kind, _, line in parts:
        along[kind] += miles(line)
    heights = terrain.along(shapely.LineString(whole))
    return {
        "miles": round(total, 2),
        "loop_miles": round(miles(hike["_walk"]) + total, 2),
        "road_miles": round(along["road"] + along["main road"], 2),
        "main_road_miles": round(along["main road"], 2),
        "climb_ft": None if heights is None else round(climb(heights) * FEET, -1),
        "parts": [
            {"kind": kind, "name": name, "miles": round(miles(line), 2), "line": shapely.get_coordinates(to_degrees(line)).round(6).tolist()}
            for kind, name, line in parts
        ],
    }
