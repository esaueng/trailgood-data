"""Shape and length of a trail made of many separate lines."""

import heapq
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import shapely
from pyproj import Geod, Transformer
from shapely.ops import substring

METRES_PER_MILE = 1609.344
GRID = 0.1  # m: what coordinates are rounded to
SNAP = 10.0  # m: line ends this close are the same junction
STUB = 30.0  # m: dead ends shorter than this are digitising noise
CLOSE_ENDS = 150.0  # m: a walk that ends this near its start is a loop in practice
LINK = 100.0  # m: longest stretch of another mapped path that may join two pieces of a trail
_GEOD = Geod(ellps="WGS84")
_TO_M = Transformer.from_crs(4326, 3078, always_xy=True)  # NAD83 / Michigan Oblique Mercator
_TO_DEG = Transformer.from_crs(3078, 4326, always_xy=True)


def to_metres(geometry):
    return shapely.transform(geometry, lambda c: np.column_stack(_TO_M.transform(c[:, 0], c[:, 1])))


def to_degrees(geometry):
    return shapely.transform(geometry, lambda c: np.column_stack(_TO_DEG.transform(c[:, 0], c[:, 1])))


def miles(geometry) -> float:
    """Length on the ground of projected (metre) lines, measured on the ellipsoid."""
    degrees = to_degrees(geometry)
    return sum(_GEOD.geometry_length(part) for part in shapely.get_parts(degrees)) / METRES_PER_MILE


def dissolve(lines) -> shapely.MultiLineString:
    """One geometry with exact repeats removed and lines split where they meet."""
    merged = shapely.union_all(shapely.set_precision(np.asarray(lines, dtype=object), GRID))
    return shapely.multilinestrings([p for p in shapely.get_parts(merged) if p.geom_type == "LineString"])


@dataclass
class Shape:
    kind: str  # loop, near_loop, lollipop, one_way, network or disconnected
    pieces: int
    gap_m: float  # largest distance between a piece and its nearest neighbour
    walk: shapely.LineString | None  # the full walk, for loop, lollipop and one_way (one direction)
    walk_miles: float | None
    ends_apart_m: float | None = None  # near_loop only
    circuit_miles: float | None = None  # network only: see circuit()


def groups_of(count: int, pairs) -> list[int]:
    """Which group each of `count` things is in, when each pair is in one group."""
    parent = list(range(count))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in pairs:
        parent[root(a)] = root(b)
    return [root(i) for i in range(count)]


def join(geometry) -> shapely.MultiLineString:
    """Bridge gaps up to SNAP between a line's end and any other line, along its side or at its end.

    Lines that already meet that close to the end count as one, so that an end among many short paths, as in a
    labyrinth, is not joined to each of them.
    """
    lines = [p for p in shapely.get_parts(geometry) if p.length > 0]
    ends = [{p.coords[0], p.coords[-1]} for p in lines]
    places = sorted(set().union(*ends))
    points = shapely.points(places) if places else []
    near = defaultdict(list)
    for at, j in shapely.STRtree(lines).query(points, predicate="dwithin", distance=SNAP).T:
        near[at].append(j)
    bridges = []
    for at, found in near.items():
        x, y = places[at]
        meet, pairs = {}, []
        for n, j in enumerate(found):
            for c in ends[j]:
                if (c[0] - x) ** 2 + (c[1] - y) ** 2 <= SNAP**2:
                    pairs.append((n, meet.setdefault(c, n)))
        nearest = {}
        away = shapely.distance(points[at], [lines[j] for j in found])
        for group, far, j in zip(groups_of(len(found), pairs), away, found, strict=True):
            nearest[group] = min(nearest.get(group, (far, j)), (far, j))
        bridges += [shapely.shortest_line(points[at], lines[j]) for far, j in nearest.values() if far > 0]
    merged = shapely.union_all([*lines, *bridges], grid_size=0.01)
    return shapely.multilinestrings([p for p in shapely.get_parts(merged) if p.geom_type == "LineString"])


def pieces(geometry) -> list:
    """The separate parts of a trail once gaps up to SNAP are closed, longest first."""
    lines = list(shapely.get_parts(join(geometry)))
    # Joined lines meet at their ends: join() cuts every line where another one touches it.
    first = {}
    pairs = [(i, first.setdefault(p.coords[at], i)) for i, p in enumerate(lines) for at in (0, -1)]
    groups = defaultdict(list)
    for group, line in zip(groups_of(len(lines), pairs), lines, strict=True):
        groups[group].append(line)
    return sorted((shapely.multilinestrings(g) for g in groups.values()), key=lambda g: -g.length)


def _key(point) -> tuple:
    return round(point[0], 2), round(point[1], 2)


def ways_off(bridges, ground) -> list[shapely.MultiPoint]:
    """Where one can leave each of the `bridges`: where it meets a line on the `ground`, or at an end that is no other's.

    Where a bridge begins on another one, or goes on as another one, there is no way down.
    """
    below = {_key(c) for p in ground for c in p.coords}
    uses = Counter(_key(c) for p in {p.wkb: p for p in bridges}.values() for c in p.coords)
    ends = [{_key(p.coords[k]) for k in (0, -1)} for p in bridges]
    return [
        shapely.MultiPoint([c for c in p.coords if (k := _key(c)) in below or (k in tips and uses[k] == 1)])
        for p, tips in zip(bridges, ends, strict=True)
    ]


def link(a, b, paths, sealed=(), longest: float = LINK, decks=()) -> shapely.LineString | None:
    """The shortest way from `a` to `b` along `paths`, unless it is longer than `longest`. See `route`."""
    found = route(a, b, paths, sealed, longest, decks=decks)
    return found and found[0]


def route(a, b, paths, sealed=(), longest: float = LINK, closed=None, decks=()) -> tuple[shapely.LineString, tuple] | None:
    """The shortest way from `a` to `b`, and the paths it takes: their place in `paths` and then `sealed`, and the metres.

    Two paths meet only where they share a point: one may pass over the other on a bridge. For the same reason
    `sealed` paths, which are bridges and tunnels, can be entered only from another path, or where a line of `a` or
    `b` ends at the very point where they begin. And nobody steps onto a trail in the middle of a bridge, or where it
    passes under one. `decks` are the stretches of `a` and `b` that are on a bridge, each with that bridge and the
    ways off it. Such a stretch may be drawn some metres beside its bridge. A path that meets the bridge may then seem
    to meet the trail as many metres further along the bridge.

    With a list of `closed` bridges, which lead nowhere, the length is what counts. The way then also changes between a
    trail and a path at either end of where they run side by side, and not only where they are closest.
    """
    lines = [(k, p) for k, g in enumerate([*paths, *sealed]) for p in shapely.get_parts(g)]
    lines = [(k, p) for k, p in lines if p.geom_type == "LineString" and p.length > 0]
    if not lines or a.distance(b) > longest:
        return None

    def aloft(foot, line, bridges) -> bool:
        """Whether one of the `bridges` is there, with no way off it and without meeting `line`."""
        corners = {_key(c) for c in line.coords}
        for stretch, bridge, off in bridges:
            if stretch.distance(foot) <= GRID:
                step = shapely.shortest_line(bridge, foot)
                here = shapely.Point(step.coords[0])
                along = np.cumsum([0, *(math.dist(*x) for x in pairwise(bridge.coords))]) - bridge.project(here)
                meets = any(abs(d) <= step.length + GRID for d, c in zip(along, bridge.coords, strict=True) if _key(c) in corners)
                # When no way off is known, the distance is not a number.
                if not (meets or off.distance(here) <= GRID):
                    return True
        return False

    def changes(line, x):
        """Where one can go from `line` onto `x`: at the closest point, wherever they come close."""
        near = [p for p in shapely.get_parts(shapely.intersection(x, line.buffer(SNAP))) if not p.is_empty]
        spots = [x, *near]
        if closed is not None:
            spots += [p for p in shapely.get_parts(shapely.boundary(x)) if p.distance(line) <= SNAP]
            beside = [shapely.intersection(p, line.buffer(line.distance(p) + 1)) for p in near]
            spots += [shapely.Point(p.coords[k]) for p in shapely.get_parts(beside) if p.length > 0 for k in (0, -1)]
        for spot in spots:
            point, foot = map(shapely.Point, shapely.shortest_line(line, spot).coords)
            if not aloft(foot, line, above):
                yield line.project(point)

    bridges = [p for g in (closed if closed is not None else ()) for p in shapely.get_parts(g)] + [p for k, p in lines if k >= len(paths)]
    above = [*zip(bridges, bridges, ways_off(bridges, [p for k, p in lines if k < len(paths)]), strict=True), *decks]
    uses = Counter(n for _, line in lines for n in {_key(c) for c in line.coords})
    ways, places = defaultdict(list), {"a": {}, "b": {}}
    shapely.prepare([a, b])
    close = {name: shapely.dwithin(x, [p for _, p in lines], SNAP) for name, x in (("a", a), ("b", b))}
    tips = {name: shapely.boundary(x).buffer(GRID) for name, x in (("a", a), ("b", b))}
    for n, (k, line) in enumerate(lines):
        cuts = {0.0, line.length, *(line.project(shapely.Point(c)) for c in line.coords if uses[_key(c)] > 1)}
        ends = {"a": set(), "b": set()}
        for name, x in (("a", a), ("b", b)):
            if not close[name][n]:
                continue
            tip = shapely.intersection(shapely.boundary(line), tips[name])
            if k < len(paths):
                ends[name] = set(changes(line, x))
            elif tip.geom_type == "Point" and not tip.is_empty and not aloft(tip, line, decks):
                ends[name] = {line.project(tip)}
        corners = {_key(c) for c in line.coords}

        def node(point, n=n, corners=corners) -> tuple:
            """A place where one leaves the path between two of its points is no junction with what passes over it."""
            return _key(point) if _key(point) in corners else (*_key(point), n)

        for start, end in pairwise(sorted(cuts | ends["a"] | ends["b"])):
            coords = substring(line, start, end).coords[:]
            first, last = node(coords[0]), node(coords[-1])
            ways[first].append((last, end - start, coords, k))
            ways[last].append((first, end - start, coords[::-1], k))
        for name, spots in places.items():
            spots.update((node(p.coords[0]), p) for p in shapely.line_interpolate_point(line, sorted(ends[name])))
    starts, goals = places["a"], places["b"]
    queue = [(p.distance(a), n, shapely.shortest_line(a, p).coords[:], ()) for n, p in starts.items()]
    heapq.heapify(queue)
    best, seen = None, set()
    while queue:
        walked, node, coords, used = heapq.heappop(queue)
        if walked > (best[0] if best else longest):
            break
        if node in seen:
            continue
        seen.add(node)
        if node in goals and walked + (rest := goals[node].distance(b)) <= (best[0] if best else longest):
            best = (walked + rest, coords + shapely.shortest_line(goals[node], b).coords[:], used)
        for other, length, along, k in ways[node]:
            if other not in seen:
                heapq.heappush(queue, (walked + length, other, coords + along, (*used, (k, length))))
    return (shapely.LineString(best[1]), best[2]) if best else None


def circuit(edges) -> float | None:
    """Miles for one walk around the outside of all the loops, taking links between loops twice.

    Dead ends are left out. The outline of a hair-thin buffer passes an outside edge once and a link on
    both sides, which is exactly that walk.
    """
    edges = list(edges)
    while True:
        degree = _degree(edges)
        inner = [e for e in edges if degree[e[0]] > 1 and degree[e[1]] > 1]
        if len(inner) == len(edges):
            break
        edges = inner
    if not edges:
        return None
    # Lines that share a junction may still end metres apart. Close those gaps, or the walk would slip
    # through them and count both sides of every line.
    ends = defaultdict(list)
    for a, b, line in edges:
        ends[a].append(line.coords[0])
        ends[b].append(line.coords[-1])
    middle = {n: tuple(np.mean(at, axis=0)) for n, at in ends.items()}
    closed = [shapely.LineString([middle[a], *line.coords, middle[b]]) for a, b, line in edges]
    thin = shapely.union_all(closed).buffer(0.05, cap_style="flat", join_style="mitre")
    around = max(miles(shapely.multilinestrings([p.exterior.coords])) for p in shapely.get_parts(thin))
    return around if around >= 0.1 else None


def _network(geometry) -> list[tuple]:
    """The lines of a trail once gaps up to SNAP are closed, each with the places where it begins and ends."""
    lines = list(shapely.get_parts(join(geometry)))
    nodes = {c: n for n, c in enumerate(sorted({p.coords[i] for p in lines for i in (0, -1)}))}
    ends = shapely.points(list(nodes))
    group = groups_of(len(nodes), shapely.STRtree(ends).query(ends, predicate="dwithin", distance=SNAP).T)
    edges = [(group[nodes[p.coords[0]]], group[nodes[p.coords[-1]]], p) for p in lines]
    return [e for e in edges if not (e[0] == e[1] and e[2].length < 2 * SNAP)]


def parts_and_rounds(geometry) -> tuple[int, int]:
    """How many separate parts `shape_of` sees in a trail, and how many ways round there are in all of them."""
    edges = _network(geometry)
    count = len(_pieces(edges))
    return count, len(edges) - len(_degree(edges)) + count


def shape_of(geometry) -> Shape:
    edges = _without_stubs(_network(geometry))
    shape = _shape(edges)
    if shape.kind == "network":
        plain = _without_stubs(_without_corners(edges))
        if len(plain) < len(edges) and sum(e[2].length for e in plain) >= 0.98 * sum(e[2].length for e in edges):
            other = _shape(plain)
            if other.walk and _rounds_fit(geometry, 0 if other.kind in ("one_way", "near_loop") else 1):
                return other
    return shape


def _without_corners(edges) -> list[tuple]:
    """Leaves out all but the shortest of the short lines that join the same two places.

    Where a trail leaves a road at a sharp angle, the next end along the road is so near the trail that both sides of
    the corner do, once gaps are closed. That is no way round.
    """
    short = defaultdict(list)
    for n, (a, b, line) in enumerate(edges):
        if line.length < 2 * SNAP:
            short[min(a, b), max(a, b)].append((line.length, n))
    longer = {n for found in short.values() for _, n in sorted(found)[1:]}
    return [e for n, e in enumerate(edges) if n not in longer]


def _rounds_fit(geometry, most: int) -> bool:
    """Whether the lines have no more ways round than this before any gap is closed, and no small one, such as an island."""
    drawn = shapely.union_all(shapely.get_parts(geometry), grid_size=0.01)
    found = shapely.length(shapely.get_parts(shapely.polygonize(shapely.get_parts(drawn))))
    found = found[found >= 2 * SNAP]  # shorter ones are never counted, see _network()
    return len(found) <= most and bool(np.all(found >= 8 * SNAP))


def _shape(edges) -> Shape:
    groups = _pieces(edges)
    if len(groups) > 1:
        shapes = [shapely.union_all([e[2] for e in g]) for g in groups]
        gap = max(min(s.distance(o) for o in shapes if o is not s) for s in shapes)
        return Shape("disconnected", len(groups), round(gap, 1), None, None)
    degree = _degree(edges)
    cycles = len(edges) - len(degree) + 1
    leaves = [n for n, d in degree.items() if d == 1]
    busiest = max(degree.values())
    if cycles == 0 and len(leaves) == 2:
        kind = "one_way"
    elif cycles == 1 and not leaves:
        kind = "loop"
    elif cycles == 1 and len(leaves) == 1 and busiest == 3:
        kind = "lollipop"
    else:
        return Shape("network", 1, 0.0, None, None, circuit_miles=circuit(edges))
    walk = _walk(edges, leaves[0] if leaves else edges[0][0], back=kind == "lollipop")
    if kind == "one_way":
        apart = shapely.Point(walk.coords[0]).distance(shapely.Point(walk.coords[-1]))
        if apart <= min(CLOSE_ENDS, 0.1 * walk.length):
            return Shape("near_loop", 1, 0.0, walk, miles(walk), ends_apart_m=round(apart))
    return Shape(kind, 1, 0.0, walk, miles(walk))


def _degree(edges) -> dict[int, int]:
    degree: dict[int, int] = defaultdict(int)
    for a, b, _ in edges:
        degree[a] += 1
        degree[b] += 1
    return degree


def _without_stubs(edges):
    while True:
        degree = _degree(edges)
        stubs = [e for e in edges if e[2].length < STUB and (degree[e[0]] == 1) != (degree[e[1]] == 1)]
        if not stubs or len(stubs) == len(edges):
            return edges
        shortest = min(stubs, key=lambda e: e[2].length)
        edges = [e for e in edges if e is not shortest]


def _pieces(edges) -> list[list]:
    at = defaultdict(list)
    for e in edges:
        at[e[0]].append(e)
        at[e[1]].append(e)
    seen, groups = set(), []
    for start in at:
        if start in seen:
            continue
        stack, nodes = [start], {start}
        while stack:
            for a, b, _ in at[stack.pop()]:
                for n in (a, b):
                    if n not in nodes:
                        nodes.add(n)
                        stack.append(n)
        seen |= nodes
        groups.append([e for e in edges if e[0] in nodes])
    return groups


def _walk(edges, start: int, back: bool) -> shapely.LineString:
    """Follow every edge once from start; for a lollipop, return along the stem."""
    left, node, coords, visited = list(edges), start, [], {}
    while left:
        visited.setdefault(node, len(coords))
        edge = next((e for e in left if node in e[:2]), None)
        if edge is None:
            raise ValueError("walk broken")
        left.remove(edge)
        forward = edge[0] == node
        coords += list(edge[2].coords) if forward else list(edge[2].coords)[::-1]
        node = edge[1] if forward else edge[0]
    if back:
        coords += coords[: visited[node]][::-1]
    return shapely.LineString(coords)


def covered(lines, others, distance: float = 25.0, step: float = 25.0) -> float:
    """Share of `lines` that lies within `distance` metres of `others`, a list or an STRtree of lines."""
    points = []
    for line in shapely.get_parts(lines):
        at = np.arange(min(step / 2, line.length / 2), line.length, step)
        points.extend(shapely.line_interpolate_point(line, at))
    if not len(others) or not points:
        return 0.0
    tree = others if isinstance(others, shapely.STRtree) else shapely.STRtree(others)
    hits, _ = tree.query(points, predicate="dwithin", distance=distance)
    return len(set(hits.tolist())) / len(points)
