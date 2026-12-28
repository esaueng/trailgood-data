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
from .osm import ROADS, TRAILS, bridge, road, street

FARTHEST = 8000.0  # m, about 5 mi: nobody walks further along roads to come back to a car
TRAFFIC = 2.0  # a way without much traffic is taken when it is at most this many times as long
SAME = 0.9  # share of a way that the lines of a hike have to follow to count as that trail
MAIN = {"primary", "secondary"}
NEAR = 25.0  # m: how far an agency's line may be from what OpenStreetMap has in the same place
TOUCH = 0.5  # m: how far apart lines of OpenStreetMap that are the same may be


def add(hikes: list[dict], ways: list[tuple[dict, shapely.LineString]], shut, parks: list, terrain, follows) -> None:
    """Gives every trail that ends somewhere else than it starts its `way_back`, or None.

    `ways` are the open ways of OpenStreetMap, each with its tags, `shut` the lines along which an agency lists a closure, and
    `parks` the outlines of public parks. `follows` tells whether a line runs along one in a tree, and does not only cross it.
    """
    # A route for hikers can have a highway in it, a ferry or a road that is not built yet.
    ways = [(tags, line) for tags, line in ways if tags.get("highway") in TRAILS | ROADS]
    for h in hikes:
        h["way_back"] = None
    ending = [h for h in hikes if h["_walk"] is not None and h["shape"] in ("one_way", "near_loop")]
    if not ending or not ways:
        return
    lines = np.array([g for _, g in ways], dtype=object)
    kinds, tree = _kinds(ways, lines, hikes, parks), shapely.STRtree(lines)
    closed = [p for h in hikes for s in h["_sections"] if s["kind"] == "closed" for p in shapely.get_parts(to_metres(s["geometry"]))]
    closed = shapely.STRtree([*shut, *closed])
    others = shapely.STRtree([p for h in hikes if not _for_all(h) for p in shapely.get_parts(h["_g"])])

    def barred(kind: str, line) -> bool:
        """Whether a stretch is listed as closed, or is a trail that others should not be led along."""
        return follows(line, closed, NEAR) or (kind in ("path", "trail") and follows(line, others, SNAP))

    sealed = np.array([bridge(tags) for tags, _ in ways], dtype=bool)
    for h in ending:
        start, end = (shapely.Point(h["_walk"].coords[k]) for k in (0, -1))
        longest = min(h["_walk"].length, FARTHEST)
        near = np.sort(tree.query(start, predicate="dwithin", distance=longest))
        near = near[shapely.distance(lines[near], start) + shapely.distance(lines[near], end) <= longest]
        exact = h["sources"][0] == "OpenStreetMap"  # then the trail is made of the same lines
        found = shortest(end, start, lines[near], kinds[near], sealed[near], h["_g"], longest, exact, barred)
        if found:
            h["way_back"] = _told(h, [(kinds[near[k]], ways[near[k]][0].get("name"), line) for k, line in found], terrain)


def _for_all(hike: dict) -> bool:
    """Whether others can be led along a trail: not if it may be private, or is closed at a place that nobody knows."""
    return not hike["may_be_private"] and hike["access"]["status"] != "closed" and hike["access"]["sections_placed"] is not False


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
    paths = np.flatnonzero(~roads)
    kinds[paths[_share(lines[paths], [h["_g"] for h in hikes if _for_all(h)]) >= SAME]] = "trail"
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


def shortest(start, end, lines, kinds, sealed, trail, longest: float, exact: bool, barred) -> list[tuple[int, shapely.LineString]] | None:
    """The way from `start` to `end`, the two ends of the `trail`, as stretches of `lines`, or None if it is longer than `longest`.

    A "path" is only good for the first and the last LINK of it. Two lines meet only where they share a point: one may pass
    over the other on a bridge. Nobody steps onto one that is `sealed`, which is a bridge or a tunnel, in the middle. What
    the trail itself follows is left out, and so is every stretch that is `barred`, which is asked with its kind and its line.
    With `exact` the trail is drawn along the same `lines`.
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
    band, most = trail.buffer(TOUCH if exact else NEAR), NEAR if exact else 3 * NEAR
    shapely.prepare(band)
    edges = [e for e in _off(edges, band, most, exact) if not barred(kinds[e[0]], e[3])]
    while found := _between(edges, kinds, steps, start, end, longest):
        taken, whole = found
        wrong = _astray(taken, whole, kinds, [start, end], trail, band, most, barred)
        if not wrong:
            break
        edges = [e for e in edges if not any(e is x for x in wrong)]
    else:
        return None
    stretches = [(e[0], e[3].coords[::heading]) for e, heading in taken]
    # The steps onto the first line and off the last one belong to these.
    stretches[0] = stretches[0][0], [*start.coords, *stretches[0][1]]
    stretches[-1] = stretches[-1][0], [*stretches[-1][1], *end.coords]
    return [(n, shapely.LineString(coords)) for n, coords in stretches]


def _between(edges: list[tuple], kinds, steps: dict, start, end, longest: float) -> tuple[list[tuple], shapely.LineString] | None:
    """The best way along the `edges`: each that it takes with the direction, 1 or -1, and the line of all of it."""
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
        taken = [(edges[e], heading) for e, heading in [*head, *middle, *((e, -heading) for e, heading in reversed(tail))]]
        whole = shapely.LineString([*start.coords, *(c for e, heading in taken for c in e[3].coords[::heading]), *end.coords])
        if whole.length <= longest:
            return (taken, whole) if taken else None
    return None


def _astray(taken: list[tuple], whole, kinds, ends: list, trail, band, most: float, barred) -> list[tuple]:
    """The edges to do without, as this way back is no good with them, although each alone is. If it is good, there are none.

    A place where lines meet can cut in two what is closed, what is private, or what goes along the trail.
    """
    lines = [shapely.LineString(e[3].coords[::heading]) for e, heading in taken]
    # Each edge has less than SNAP of it, or it would be barred. Whoever goes through one half of it can only go on through the
    # other, or turns off in the middle of it.
    tips = [([a[0], b[0]], [*_tail(x, SNAP), *_head(y, SNAP)]) for (a, b), (x, y) in zip(pairwise(taken), pairwise(lines), strict=True)]
    # The steps between the ends of the trail and the lines are on no edge.
    if ends[0].distance(shapely.Point(lines[0].coords[0])) > TOUCH:
        tips.append(([taken[0][0]], [*ends[0].coords, *_head(lines[0], 2 * SNAP)]))
    if ends[1].distance(shapely.Point(lines[-1].coords[-1])) > TOUCH:
        tips.append(([taken[-1][0]], [*_tail(lines[-1], 2 * SNAP), *ends[1].coords]))
    wrong = []
    for edges, coords in tips:
        kind = next((k for e in edges if (k := kinds[e[0]]) not in ("path", "trail")), "path")
        if barred(kind, shapely.LineString(coords)):
            wrong += edges
    if wrong:
        return wrong
    own = shapely.get_parts(trail).tolist()
    if whole.length > 2 * LINK and covered(whole, own, NEAR) > 0.5:  # it is beside the trail
        return [e for e, _ in taken if covered(e[3], own, NEAR) > 0.5] or [e for e, _ in taken]
    for again in shapely.get_parts(shapely.line_merge(shapely.multilinestrings(_lines(shapely.intersection(whole, band))))):
        if again.length > most:
            # It may begin with the trail and then leave it, so what has to go is where it is furthest from the ends.
            parts = [(e, [p for p in _lines(shapely.intersection(e[3], band)) if p.dwithin(again, TOUCH)]) for e, _ in taken]
            far = [(shapely.distance(shapely.multilinestrings(p), ends).min() if p else -1, e) for e, p in parts]
            return [max(far, key=lambda x: x[0])[1]]
    return []


def _head(line, metres: float):
    return substring(line, 0, metres).coords


def _tail(line, metres: float):
    return substring(line, max(line.length - metres, 0), line.length).coords


def _lines(geometry) -> list:
    return [p for p in shapely.get_parts(geometry) if p.geom_type == "LineString"]


def _off(edges: list[tuple], band, most: float, exact: bool) -> list[tuple]:
    """The edges that do not run along the trail itself, which is in the `band`. One that crosses it has less than `most` metres in there."""
    lines = np.array([e[3] for e in edges], dtype=object)
    close = np.flatnonzero(shapely.intersects(band, lines))
    pieces, of = shapely.get_parts(shapely.intersection(lines[close], band), return_index=True)
    long = shapely.length(pieces)
    beside, longest = np.bincount(close[of], long, len(edges)), np.zeros(len(edges))
    np.maximum.at(longest, close[of], long)
    good = (longest <= most) & ~(exact & (beside > 0.5 * shapely.length(lines)))
    return [e for e, is_good in zip(edges, good, strict=True) if is_good]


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
