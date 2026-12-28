"""The way through given points along mapped paths, such as a day hike on the trails of a large park.

Somebody chose the points. Everything between them is what the map has, so the route follows the map when that gets better.
"""

import heapq
from collections import Counter, defaultdict
from itertools import count, pairwise

import numpy as np
import shapely
from shapely.ops import substring

from .geometry import GRID, SNAP, _key

NEAR = 30.0  # m: how far a point may be from its path
REACH = 2000.0  # m: how far from the points their paths are looked for
TOUCH = 0.5  # m: as far as rounding can part what meets
AVOID = 4.0  # a gap in the map counts as this many times its length, so that a mapped way goes first


class Lost(Exception):
    """A point is on no path, or no way leads from it to the next one."""


def through(points: list, lines: list, sealed, shut=()) -> list[tuple[int, shapely.LineString]]:
    """The shortest way from each point to the next one, all in metres: which of the `lines` it takes, and the stretch of it.

    Two lines meet only where they share a point: one may pass over the other on a bridge. Where a line ends within SNAP of
    another one, and neither is `sealed`, which is a bridge or a tunnel, one can go on there, and the gap is not drawn.
    Where `shut` lines, which are mapped ways that are not open, lead over a gap or lie in it, it is no gap in the map.
    """
    # By distance, not by a buffer: GEOS can leave the start itself out of the buffer around a small closed line.
    near = [int(n) for n in np.flatnonzero(shapely.dwithin(shapely.LineString(points), np.array(lines, dtype=object), REACH))]
    uses = Counter(_key(c) for n in near for c in lines[n].coords)
    cuts, corners = {}, {}
    for n in near:
        coords = shapely.get_coordinates(lines[n])
        along = np.r_[0, np.cumsum(np.hypot(*np.diff(coords, axis=0).T))].tolist()
        corners[n] = [*zip(along, map(_key, coords), strict=True)]
        cuts[n] = {at: place for i, (at, place) in enumerate(corners[n]) if uses[place] > 1 or i in (0, len(coords) - 1)}
    tree = shapely.STRtree([lines[n] for n in near])

    def step_onto(n: int, point) -> tuple:
        """The place on a line that is nearest to a point. The line is cut there."""
        at = lines[n].project(point)
        place = next((k for x, k in corners[n] if abs(x - at) <= GRID), (*_key(lines[n].interpolate(at).coords[0]), n))
        cuts[n].setdefault(next((x for x, _ in corners[n] if abs(x - at) <= GRID), at), place)
        return place

    gaps, barred = [], shapely.STRtree(shut)
    for n in (n for n in near if not sealed[n]):
        for end in (0, -1):
            if uses[place := corners[n][end][1]] == 1:
                tip = shapely.Point(lines[n].coords[end])
                others = [near[i] for i in tree.query(tip, predicate="dwithin", distance=SNAP) if near[i] != n and not sealed[near[i]]]
                others = [i for i in others if not _barred(shapely.shortest_line(tip, lines[i]), barred)]
                if others:
                    other = min(others, key=lambda i: lines[i].distance(tip))
                    gaps.append((place, step_onto(other, tip), AVOID * lines[other].distance(tip)))
    spots = [_spot(shapely.Point(p), tree, near, cuts, lines, step_onto) for p in points]

    ways = defaultdict(list)
    for n in near:
        for (a, u), (b, v) in pairwise(sorted(cuts[n].items())):
            ways[u].append((v, b - a, (n, a, b)))
            ways[v].append((u, b - a, (n, a, b)))
    for u, v, metres in gaps:
        ways[u].append((v, metres, None))
        ways[v].append((u, metres, None))
    taken = {}
    for i, (start, end) in enumerate(pairwise(spots)):
        if start == end:
            raise Lost(f"Points {i + 1} and {i + 2} are one place")
        leg = _leg(ways, start, end)
        if leg is None:
            raise Lost(f"No way leads from point {i + 1} to point {i + 2}")
        taken |= dict.fromkeys(x for x in leg if x)  # what is walked twice counts once
    return [(n, substring(lines[n], a, b)) for n, a, b in taken]


def _barred(gap, shut) -> bool:
    """Whether a closed way crosses a gap between its two sides, or some lead from one side to the other. One that only begins at a side does not matter."""
    if gap.length <= 2 * GRID:  # the two meet, and nothing is between them
        return False
    near = shut.geometries[shut.query(gap, "dwithin", SNAP)]
    if shapely.dwithin(substring(gap, GRID, gap.length - GRID), near, GRID / 10).any():
        return True
    # What begins at one side must not reach the other only because the gap is small.
    joined = shapely.get_parts(shapely.union_all(shapely.buffer(near, min(TOUCH, gap.length / 4))))
    return any(part.intersects(gap.interpolate(0)) and part.intersects(gap.interpolate(gap.length)) for part in joined)


def _spot(point, tree, near: list[int], cuts: dict, lines: list, step_onto) -> tuple:
    """Where on the paths a point is: on the nearest one, and at its junction or end if that is within SNAP."""
    found = [near[i] for i in tree.query(point, predicate="dwithin", distance=NEAR)]
    if not found:
        raise Lost(f"No path within {NEAR:.0f} m of {point.x:.0f}, {point.y:.0f}")
    nearest = min(found, key=lambda n: lines[n].distance(point))
    ends = [(point.distance(shapely.Point(place[:2])), place) for place in cuts[nearest].values() if len(place) == 2]
    if ends and (closest := min(ends))[0] <= SNAP:
        return closest[1]
    return step_onto(nearest, point)


def _leg(ways: dict, start, end) -> list | None:
    """What the shortest way from one place to another is made of."""
    order = count()
    queue, before = [(0.0, next(order), start, None, None)], {}
    while queue:
        far, _, place, last, edge = heapq.heappop(queue)
        if place in before:
            continue
        before[place] = last, edge
        if place == end:
            found = []
            while (step := before[place])[0] is not None:
                found.append(step[1])
                place = step[0]
            return found[::-1]
        for other, metres, line in ways[place]:
            if other not in before:
                heapq.heappush(queue, (far + metres, next(order), other, place, line))
    return None
