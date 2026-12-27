"""Find the mapped paths that a loosely drawn trail stands for.

A trail on a picture can be drawn 100 m beside the real one, and the next path can be closer than that. So the nearest
path is not always the right one. What decides is the whole way: each point of the drawing may be on any path near it,
and the best choice is the one that stays close and goes about as far along the paths as the drawing does.
"""

import heapq
from collections import defaultdict
from itertools import pairwise, product

import numpy as np
import shapely
from shapely.ops import substring

from .geometry import GRID, STUB, dissolve, join

REACH = 250.0  # m: how far from its drawing a trail is looked for
HOLE = 150.0  # m: a line that ends this near another one can go on there. The hole itself is never drawn
AVOID = 4.0  # a hole counts as this many times its length, so that a real path goes first
STEP = 40.0  # m between the points of a drawing that are looked at
LOOSE = 40.0  # m: how far a drawing is usually off
DETOUR = 20.0  # m: how much longer or shorter one step along the paths is than on the drawing, usually
CHOICES = 10  # paths looked at for each point


def _cut(line, places: set[float]) -> list:
    at = [0.0, *sorted(x for x in places if 0 < x < line.length), line.length]
    return [substring(line, a, b) for a, b in pairwise(at)]


def _holes(edges: list) -> tuple[dict, list]:
    """Short ways on from each dead end to the nearest other line, and where these lines have to be cut for that."""
    uses, tree = defaultdict(set), shapely.STRtree(edges)
    for i, p in enumerate(edges):
        for end in (0, -1):
            uses[p.coords[end]].add(i)
    cuts, holes = defaultdict(set), []
    for end, mine in uses.items():
        if len(mine) > 1:
            continue
        point = shapely.Point(end)
        beside = [int(i) for i in tree.query(point, predicate="dwithin", distance=HOLE) if i not in mine]
        if beside:
            i = min(beside, key=lambda i: edges[i].distance(point))
            at = edges[i].project(point)
            cuts[i].add(at)
            holes.append(shapely.LineString([end, edges[i].interpolate(at).coords[0]]))
    return cuts, holes


class _Paths:
    def __init__(self, lines):
        mapped = dissolve(lines)
        edges = [p for p in shapely.get_parts(join(mapped)) if p.length > 0]
        cuts, holes = _holes(edges)
        edges = [part for i, p in enumerate(edges) for part in _cut(p, cuts[i])]
        real = shapely.covered_by(edges, mapped.buffer(GRID / 4))  # the shortest gap is one GRID
        gaps = [p for p, is_real in zip(edges, real, strict=True) if not is_real]  # between lines that end at one junction
        self.edges = [p for p, is_real in zip(edges, real, strict=True) if is_real]
        self.real = len(self.edges)  # what comes after these is not mapped
        self.long = [p.length for p in [*self.edges, *gaps]] + [AVOID * p.length for p in holes]
        self.edges += gaps + holes
        self.tree = shapely.STRtree(self.edges)
        self.ends = [(p.coords[0], p.coords[-1]) for p in self.edges]
        self.next = defaultdict(list)
        for i, (a, b) in enumerate(self.ends):
            self.next[a].append((b, i))
            self.next[b].append((a, i))
        self.known: dict = {}

    def near(self, point) -> list[tuple[int, float, float]]:
        """The paths near a point: which, how far along it, and how far away."""
        found = [i for i in self.tree.query(point, predicate="dwithin", distance=REACH) if i < self.real]
        spots = [(int(i), self.edges[i].project(point), self.edges[i].distance(point)) for i in found]
        return sorted(spots, key=lambda s: s[2])[:CHOICES]

    def _from(self, node, limit: float) -> dict:
        """The way to every junction up to `limit` metres away: its length, and the junction and path before it."""
        if node not in self.known:
            best, queue = {node: (0.0, None, None)}, [(0.0, node)]
            while queue:
                so_far, at = heapq.heappop(queue)
                if so_far > best[at][0]:
                    continue
                for to, edge in self.next[at]:
                    total = so_far + self.long[edge]
                    if total <= limit and total < best.get(to, (np.inf,))[0]:
                        best[to] = total, at, edge
                        heapq.heappush(queue, (total, to))
            self.known[node] = best
        return self.known[node]

    def way(self, a, b, limit: float):
        """The shortest way between two spots on the paths: its length and how to draw it, or None."""
        (i, from_, _), (j, to, _) = a, b
        best = (abs(from_ - to), [(i, *sorted((from_, to)))]) if i == j else None
        for start, out in ((0, from_), (1, self.edges[i].length - from_)):
            reached = self._from(self.ends[i][start], limit)
            for end, back in ((0, to), (1, self.edges[j].length - to)):
                if (node := self.ends[j][end]) not in reached:
                    continue
                total = out + reached[node][0] + back
                if best is None or total < best[0]:
                    parts = [(i, 0.0, from_) if start == 0 else (i, from_, self.edges[i].length)]
                    parts.append((j, 0.0, to) if end == 0 else (j, to, self.edges[j].length))
                    while reached[node][1] is not None:
                        _, node, edge = reached[node]
                        parts.append((edge, 0.0, self.edges[edge].length))
                    best = total, parts
        return best if best and best[0] <= limit else None


def _points(line) -> tuple[list, float]:
    """Points along a line about STEP apart, both ends included, and how far apart they are."""
    count = max(2, round(line.length / STEP) + 1)
    return list(shapely.line_interpolate_point(line, np.linspace(0, line.length, count))), line.length / (count - 1)


def _matched(drawn, paths: _Paths, coming=None, going=None) -> list:
    """The stretches of path that one drawn line stands for.

    `coming` and `going` are the drawn lines before and after it. They help to tell which path it ends on, and nothing
    of them is kept.
    """
    points, steps, kept = [], [], []
    for line in (coming, drawn, going):
        if line is not None:
            more, step = _points(line)
            points += more[1:] if points else more
            steps += [step] * (len(points) - 1 - len(steps))
            kept += [line is drawn] * (len(steps) - len(kept))
    spots, limit = [paths.near(p) for p in points], 4 * STEP + 2 * REACH
    parts, costs, before = [], None, []

    def finish():
        """Go back along the best choices so far, and keep the paths between them."""
        if costs:
            at = int(np.argmin(costs))
            for links, keep in reversed(before):
                at, used = links[at]
                parts.extend(used if keep else [])

    for last, here, step, keep in zip([[], *spots], spots, [0.0, *steps], [False, *kept], strict=False):
        away = [(d / LOOSE) ** 2 / 2 for _, _, d in here]
        ways = [[paths.way(a, b, limit) for a in last] for b in here] if costs else []
        links = []
        for options in ways:
            total = [c + abs(w[0] - step) / DETOUR if w else np.inf for c, w in zip(costs, options, strict=True)]
            k = int(np.argmin(total))
            links.append((total[k], k, options[k][1] if options[k] else []))
        if not links or all(t == np.inf for t, _, _ in links):  # no path here, or none that goes on. Start again
            finish()
            costs, before = away, []
        else:
            costs = [t + d for (t, _, _), d in zip(links, away, strict=True)]
            before.append(([(k, used) for _, k, used in links], keep))
    finish()
    return [substring(paths.edges[i], a, b) for i, a, b in parts if b > a and i < paths.real]


def along_paths(drawings: list, lines: list) -> list:
    """The parts of `lines` that the drawings stand for, all in metres."""
    around = shapely.union_all([d.buffer(3 * REACH) for d in drawings])
    near = [p for g in lines if g.intersects(around) for p in shapely.get_parts(g)]
    if not near:
        return []
    paths, found, (drawn, joining) = _Paths(near), [], _strokes(drawings)
    for i, d in enumerate(drawn):
        ways = [[_away(drawn[k], end) for k in joining[end] if k != i] or [None] for end in (d.coords[0], d.coords[-1])]
        for coming, going in product(*ways):
            found += _matched(d, paths, coming and shapely.reverse(coming), going)
    if not found:
        return []
    return _without_stubs(dissolve(found), [shapely.Point(end) for end, lines in joining.items() if len(lines) == 1])


def _strokes(drawings: list) -> tuple[list, dict]:
    """The drawn lines from junction to junction, and which of them meet at each end. None begins where it ends."""
    lines, joining = [], defaultdict(list)
    for p in shapely.get_parts(shapely.line_merge(join(dissolve(drawings)))):
        lines += _cut(p, {p.length / 2}) if p.is_ring else [p]
    for i, p in enumerate(lines):
        for end in {p.coords[0], p.coords[-1]}:
            joining[end].append(i)
    return lines, joining


def _away(line, end):
    """The first stretch of a line on the way from one of its ends."""
    return substring(line if line.coords[0] == end else shapely.reverse(line), 0, 2 * REACH)


def _without_stubs(whole, ends: list) -> list:
    """Without the short dead ends where the best way looked into a side path, except where a drawing ends."""
    parts = list(shapely.get_parts(shapely.line_merge(whole)))
    while True:
        uses = defaultdict(int)
        for p in parts:
            for i in (0, -1):
                uses[p.coords[i]] += 1
        short = [
            p
            for p in parts
            if p.length < 2 * STUB
            and len(parts) > 1
            and (uses[p.coords[0]] == 1) != (uses[p.coords[-1]] == 1)
            and all(e.distance(shapely.Point(p.coords[i])) > REACH for e in ends for i in (0, -1) if uses[p.coords[i]] == 1)
        ]
        if not short:
            return parts
        parts = list(shapely.get_parts(shapely.line_merge(shapely.union_all([p for p in parts if p not in short]))))
