"""Combine the sources into hikes, compare them, and label how far each hike can be trusted."""

import hashlib
import heapq
import json
import re
from collections import Counter
from datetime import datetime
from fnmatch import fnmatchcase
from functools import cache, partial
from itertools import combinations, product
from math import ceil, inf
from pathlib import Path
from typing import NamedTuple

import numpy as np
import shapely
from shapely.geometry import shape
from shapely.ops import substring

from . import parks, surveys, through, ways_back
from .claims import description, record_url
from .elevation import FEET, Terrain, climb
from .geometry import (
    GRID,
    LINK,
    SNAP,
    STUB,
    covered,
    dissolve,
    groups_of,
    link,
    miles,
    parts_and_rounds,
    pieces,
    route,
    shape_of,
    to_degrees,
    to_metres,
    ways_off,
)
from .matching import along_paths
from .osm import FORMAT, bridge, informal, on_foot, road, street, walkable
from .places import Places
from .sources import ALSO
from .timber import LOGGED, Timber, holds

NEAR = 25.0  # m: two sources show the same trail when their lines are this close
AGREE = 0.90  # share of a trail another source must show
OFFICIAL_SLACK = 0.05  # allowed gap between an agency's stated and drawn length
CLAIM_SLACK = 0.15  # published lengths are rounded
PARKING = 200.0  # m
TOUCH = 0.5  # m: a link this close to the trail is on it, as far as rounding shows
PLACES = {"park": "paths of this park", "sheet": "paths of this place", "several": "trails of this place"}
PLACES["paths"] = PLACES["sheet"]  # all of these are hikes that are many paths
COUNTIES = [name for name, *_ in ALSO.values() if name.endswith("County")]
STEP = 5.0  # m: a step this short from one path onto another is digitising noise
BESIDE = 200.0  # m: another trail's closure that follows a hike this far is on it. One that crosses it is shorter
SHARED = 30.0  # m: another trail's closure is on this one from here on, where both are one path. A junction is shorter
ROUGH = 200.0  # m: how far an agency's rough line may be from a trail that a county and OpenStreetMap have in the same place
APART = 3000.0  # m: longest way along other open paths and roads between two parts of one trail
SCRAP = 160.0  # m: shorter bits of path that lead nowhere are left out of a park
DNR_LAYERS = ("dnr_hiking", "dnr_partner", "dnr_hunter", "dnr_rail")
RIDDEN = {"dnr_biking": "BikingName", "dnr_equestrian": "EquestrianName"}
RIDERS = {"dnr_biking": "bikes", "dnr_equestrian": "horses"}
BLANK = {None, "", "-1", "Unspecified", "No"}


def closure_kind(status: str | None) -> str | None:
    """'closed', 'reroute' or None. Any wording we don't know counts as closed."""
    if status in BLANK or status == "Open":
        return None
    return "reroute" if "reroute" in status.lower() else "closed"


def told_closed(text: str) -> tuple[list[str], list[str]]:
    """The sentences of a description that say a trail or a part of it is closed, and those that say it closes every year.

    Not those that are only about hunters or riders. A sentence is about every year only when it ends with that, says
    nothing else about a closure, and gives no cause. Any doubt counts as closed now.
    """
    what = r"\b(trail|path|pathway|loop|route|section|segment|portion|bridge|boardwalk)s?"
    shut = rf"{what}(\b.* (is|are|be|been|remains?|stays?)( \w+)?)? closed\b(?! to )"
    walkers = r"\bclosed to ((?!\bopen\b).)*\b(hik|walk|foot|pedestrian|visitor|public|everyone|all (use|traffic|travel))"
    habit = rf"{what}\b.* (closes(?! to )|close (each|every|annually|seasonally|in|for|from|during|at|after|on|due))\b"
    yearly = r"\bclose[ds]? (annually|seasonally|(each|every) (\w+ )?(year|season|winter|spring|summer|fall|autumn))( season)?[.!]?$"
    cause = r"\b(due|because|until|now|currently|temporarily|immediately|today)\b"
    found = [s for s in re.split(r"(?<=[.!?])\s+", text) if re.search(f"{shut}|{walkers}|{habit}", s, re.IGNORECASE)]
    each_year = [
        s
        for s in found
        if re.search(yearly, s, re.IGNORECASE)
        and not re.search(cause, s, re.IGNORECASE)
        and len(re.findall(r"\bclos(e|es|ed|ing|ure|ures)\b", s, re.IGNORECASE)) == 1
    ]
    return [s for s in found if s not in each_year], each_year


def label(issues: list[str], sources: int, other_shows: float | None, reviewed: bool) -> str:
    if reviewed:
        return "checked"
    if issues:
        return "needs_review"
    if sources >= 2 and other_shows is not None and other_shows >= AGREE:
        return "sources_agree"
    return "unverified"


def independent(sources: list[str]) -> int:
    """How many sources can confirm each other. What TrailGood drew with the help of hikers confirms nothing."""
    return sum(name != surveys.NAME for name in sources)


def stands_for(names: set[str], trails: set[str] | None = None) -> dict[str, set[str]]:
    """The trails each DNR name covers. "A And B" is a stretch both use, if either is also a trail by itself."""
    trails, found = names if trails is None else trails, {}
    for name in names:
        parts = name.split(" And ")
        found[name] = set(parts) if any(p in trails for p in parts) else {name}
    return found


def shared_by(name: str | None) -> set[str]:
    """The trails that share a path with a name like "Oak Trail / Elm Trail", "Red/Blue Trail" or "Park (A/B Loops)"."""
    before, inner, after = re.fullmatch(r"(.*\()(.*)(\))|(.*)", name or "").group(1, 2, 3)
    parts = [p.strip() for p in re.split(r"/|;|\+|&| and ", inner if before else name or "", flags=re.IGNORECASE)]
    if len(parts) < 2 or not all(parts):
        return set()
    kind = re.fullmatch(r".*\b(Trail|Loop|Path|Pathway)s?", parts[-1])
    if kind:  # the last word is for all of them
        parts[-1] = parts[-1].removesuffix("s")
        parts = [p if p.endswith(kind[1]) else f"{p} {kind[1]}" for p in parts] + parts[:-1]
    return {f"{before or ''}{p}{after or ''}" for p in parts}


def _by_name(names: list[set]) -> dict:
    """Where in the list each name is. Looking through the whole list for every hike takes minutes."""
    index: dict = {}
    for i, those in enumerate(names):
        for name in those:
            index.setdefault(name, []).append(i)
    return index


def _found(index: dict, names: set[str]) -> list[int]:
    """The places in the list with any of these names, in its order."""
    return sorted({i for name in names for i in index.get(name, ())})


def _between(a, b):
    """Everywhere within LINK of both `a` and `b`."""
    corners = np.array([a.bounds, b.bounds])
    box = (*(corners[:, :2].max(axis=0) - LINK), *(corners[:, 2:].min(axis=0) + LINK))
    return shapely.intersection(*(shapely.clip_by_rect(x, *box).buffer(LINK) for x in (a, b)))


def _slack(claim: dict) -> float:
    return max(claim["miles"] * CLAIM_SLACK, 0.25)


def claim_issue(claim: dict, total: float, loop: float | None = None, ridden: float | None = None) -> str | None:
    """`ridden` is the length with the stretches that the agency has under the same description, but only for riders."""
    said, where = claim["miles"], claim.get("cite") or claim["url"]
    slack = _slack(claim)
    if claim["measures"] == "longest_loop":
        if loop is None:
            return f"Published longest loop is {said:g} mi but we find no loop ({where})"
        if abs(loop - said) <= slack:
            return None
        return f"Published longest loop is {said:g} mi but we measure {loop:.1f} mi ({where})"
    # A page may give the main circuit rather than every mile of trail, or count what only horses may use. What all
    # stretches on a map add up to is not the circuit.
    if any(abs(ours - said) <= slack for ours in (total, None if claim.get("sum") else loop, ridden) if ours is not None):
        return None
    whole = "together these trails are" if len(claim["hikes"]) > 1 else "we measure"
    return f"Published length is {said:g} mi but {whole} {total:.1f} mi ({where})"


def outvoted(claim: dict, total: float, labels: list[str]) -> bool:
    """Whether two maps are to be believed rather than the length in the DNR's own description. `labels` are without it.

    Not when even a walk there and back is shorter than that. Then what the maps agree on is a scrap of the trail.
    """
    whole = 2 * total >= claim["miles"] - _slack(claim)
    return "record" in claim and claim["measures"] == "total" and whole and all(x == "sources_agree" for x in labels)


def digest(geometry, access: dict, sections: list[dict] = (), surveyed=(), report: str | None = None) -> str:
    """Changes whenever the route or its access does, or what of it only a survey shows, so an old review stops counting.

    `report` is the field report that shows it, if it is one, and how good that is: the same line from another file is another one.
    """

    def drawn(lines):
        return sorted(shapely.to_wkt(shapely.normalize(p), rounding_precision=5) for p in shapely.get_parts(lines))

    state = json.dumps([access["status"], access["closed_miles"], access["notes"]])
    shut = sorted(" ".join([s["kind"], s["status"], *drawn(s["geometry"])]) for s in sections)
    if access.get("sections_placed") is False:
        shut.append("not all placed")
    if access.get("barred"):
        shut.append("not open to everyone")
    shut += [f"only {f'drawn with hikers, {report}' if report else 'surveyed'} {line}" for line in drawn(surveyed)]
    return hashlib.sha256("\n".join([*drawn(geometry), state, *shut]).encode()).hexdigest()[:16]


def along(route, line):
    """The part of `route` that `line` runs along, or None unless that accounts for all of `line`.

    An exact match is tried first. It also finds the start of any trail that branches off, which is left out
    when the rest is as close to every point of `line`. Without an exact match nobody can say which trail is
    meant, so it is every trail within NEAR.
    """
    points = shapely.line_interpolate_point(line, np.append(np.arange(0, line.length, 1.0), line.length))
    for reach in (1.0, NEAR):
        band = line.buffer(reach, cap_style="flat")
        found = []
        for part in shapely.get_parts(route):
            for piece in shapely.get_parts(shapely.intersection(part, band)):
                if piece.length > 0:
                    found.append((piece.length >= 0.95 * part.length, piece))
        if not found:
            continue
        found.sort(key=lambda f: f[1].length)
        away = np.array([shapely.distance(p, points) for _, p in found])
        nearest, keep = away.min(axis=0), np.ones(len(found), dtype=bool)
        if nearest.max() > reach:
            continue
        for k, (is_whole, _) in enumerate(found):
            if reach == NEAR or is_whole:
                continue
            keep[k] = False
            if not keep.any() or (away[keep].min(axis=0) > nearest + 0.5).any():
                keep[k] = True
        return shapely.multilinestrings([p for k, (_, p) in zip(keep, found, strict=True) if k])
    return None


def _is_drawn(feature: dict) -> bool:
    return bool((feature.get("geometry") or {}).get("coordinates"))


def for_walkers(properties: dict) -> bool:
    """Whether the DNR lists a line for people on foot. Its hunter walking trails have no such field."""
    return properties.get("Hiking", "Hiking") in ("Hiking", "Hiking Permissible")


def names_walkers(properties: dict, shared: set[str] = frozenset()) -> bool:
    """Whether a closure or reroute is of a trail for people on foot. While one is closed, the DNR can list it for nobody. It keeps its name."""
    return for_walkers(properties) or properties.get("HikingName") not in BLANK or is_shared(properties, shared)


def is_closed(properties: dict) -> bool:
    return closure_kind(properties.get("OpenClosedStatusNonmotor")) == "closed"


def keeps_walkers_out(sentence: str) -> bool:
    """Whether a page says that a trail is not for people on foot, or only for riders. In doubt it does: then nothing is added."""
    walkers, riders = r"\b(?:hik|walk|foot|pedestrian)", r"\b(?:bik|bicycl|cycl|horse|rider|riding|equestrian)\w*\b"
    against = (
        rf"\b(?:no|not|never|closed|prohibited|forbidden|discouraged)\b.*{walkers}",
        rf"{walkers}.*\b(?:not|never|prohibited|forbidden|discouraged|instead)\b",
        rf"{walkers}.*\buse\b.*\b(?:other|another|adjacent|separate|different)\b",
    )
    only = (
        rf"{riders}(?:[ -]\w+)?[ -]only\s*(?:[.!]|$)|{riders}-only\b",
        rf"\bonly (?:for|open to|used by|allows?|permits?)\b.*{riders}",
        rf"\bonly (?:mountain )?{riders} (?:are|is|may|can)\b",
        # Where riders may go says nothing about others: "Horses are restricted to designated equestrian trails."
        rf"\b(?:exclusively|solely|reserved|restricted|limited) (?:for|to)\b.*{riders}(?! (?:trails|paths|routes|loops|areas)\b)",
    )
    # "For bikes only; hikers should ..." are two things. "Open to hikers and bikers only" is one.
    parts = [p for p in re.split(r"[,;:()]| - |[\u2013\u2014]", sentence) if not re.search(walkers, p, re.IGNORECASE)]
    return any(re.search(said, sentence, re.IGNORECASE) for said in against) or any(
        re.search(said, p, re.IGNORECASE) for said in only for p in parts
    )


def shared_pages(cache: Path) -> set[str]:
    """The DNR's pages about trails that list hiking, and whose text does not take that back."""
    pages = [f["properties"] for f in json.loads((cache / "dnr_places.json").read_text())["features"]]
    listed = [p for p in pages if "Hiking" in (p.get("ActivitiesTags") or "").split(", ")]
    return {p["ID"] for p in listed if not any(map(keeps_walkers_out, re.split(r"(?<=[.!?])\s+", description(p))))}


def is_shared(properties: dict, shared: set[str]) -> bool:
    """Whether the DNR's page about a trail says that people hike there, though its map has the line only for riders.

    That does not go for a line with a restriction of its own, such as "Single track mountain bike in summer".
    """
    plain = properties.get("TrailUseCategory") == "Nonmotorized" and properties.get("SpecialRestrictionType") in BLANK
    return plain and properties.get("RecreationSearchTrailID") in shared


def undrawn(features: list[dict], shared: set[str] = frozenset()) -> list[dict]:
    """Closures and reroutes on foot that are listed without a line. They still say that some of the trail is closed."""
    found = [
        _named(f["properties"])
        for f in features
        if names_walkers(f["properties"], shared)
        and not _is_drawn(f)
        and closure_kind(f["properties"].get("OpenClosedStatusNonmotor"))
    ]
    if any(not p.get("HikingName") for p in found):
        raise RuntimeError("The DNR lists a closure with neither a line nor a name")
    return found


def _meets_only_at_ends(way, trail, sealed=()) -> bool:
    """Whether `way` leaves `trail` once, maybe after a stretch they share, and does not come back before its end.

    Where the two cross in between, one may be a bridge over the other. Where one of the `sealed` paths, which
    are bridges and tunnels, crosses the trail, it is one, however close to the end.
    """
    ends = shapely.boundary(way)
    over = shapely.get_parts(shapely.intersection(shapely.union_all(sealed), trail)) if len(sealed) else []
    if any(part.distance(way) < 0.01 and part.distance(ends) > TOUCH for part in over):
        return False
    shared = shapely.intersection(way, shapely.intersection(trail, way.buffer(2 * TOUCH)).buffer(TOUCH))
    return all(part.distance(ends) < 0.01 for part in shapely.get_parts(shared))


def _touches_only_at_ends(way, trail) -> bool:
    """Whether `dissolve` would put the two together nowhere but at the ends of `way`."""
    ends, meet = shapely.boundary(way), shapely.intersection(way, trail, grid_size=GRID)
    return all(part.distance(ends) <= GRID for part in shapely.get_parts(meet))


def _load(path: Path) -> list[dict]:
    """Features with their lines in metres."""
    features = [f for f in json.loads(path.read_text())["features"] if _is_drawn(f)]
    lines = to_metres(np.array([shape(f["geometry"]) for f in features], dtype=object)) if features else []
    return [{"p": f["properties"], "g": g} for f, g in zip(features, lines, strict=True)]


def nameless(trails: list[dict], in_routes: set[int]) -> list[int]:
    """Which of the ways are paths that have no name and are part of no route with one.

    Left out is what `park_paths` leaves out too, and what is there for snowmobiles.
    """

    def counts(tags: dict) -> bool:
        kept = on_foot(tags) and not (road(tags) or informal(tags) or "name" in tags)
        riders = tags.get("snowmobile") in ("yes", "designated", "permissive")
        return kept and not riders and tags["highway"] != "track" and tags.get("footway") != "sidewalk"

    return [i for i, t in enumerate(trails) if counts(t["tags"]) and t["id"] not in in_routes]


def network(outline: str, lines: shapely.STRtree) -> list:
    """Of the `lines` in an outline from hikes/, cut at its edge, the most that hang together."""
    area = shapely.make_valid(to_metres(shapely.from_wkt(outline)), method="structure", keep_collapsed=False)
    inside = shapely.intersection(lines.geometries[lines.query(area, predicate="intersects")], area)
    inside = [p for g in inside for p in _lines(g)]
    if not inside:
        return []
    whole = dissolve(inside)
    # The pieces have their small gaps closed. Only what is mapped is drawn.
    longest = pieces(whole)[0]
    return [p for p in shapely.get_parts(whole) if p.dwithin(longest, TOUCH)]


def park_paths(area, trails: list[dict], lines, tree) -> list:
    """The paths in a park. Left out are tracks, as many are farm lanes or drives, informal paths, and sidewalks."""
    around = area.buffer(20)
    shapely.prepare(around)
    tags = {i: trails[i]["tags"] for i in tree.query(around, predicate="intersects")}
    tags = {i: t for i, t in tags.items() if t.get("highway") != "track" and t.get("footway") != "sidewalk"}
    inside = [i for i, t in tags.items() if on_foot(t) and not informal(t)]
    cut = [p for i in inside for p in shapely.get_parts(shapely.intersection(lines[i], around))]
    return [p for p in cut if p.geom_type == "LineString" and p.length > 0]


def mapped_paths(trails: list[dict], parks: list[dict]) -> tuple[list[dict], np.ndarray]:
    """OpenStreetMap's paths and their lines in metres.

    What lies in a park that is not open to everyone takes the access of the park, unless the path has its own. A
    path that leaves such a park is cut at its edge.
    """
    trails, lines = list(trails), to_metres(np.array([shapely.linestrings(t["line"]) for t in trails], dtype=object))
    tree, inside = shapely.STRtree(lines), {}
    for park in parks:
        if not walkable(park["tags"]):
            # A path along the edge, which often shares its points with the park, is not in it.
            area = shapely.make_valid(to_metres(shapely.from_wkt(park["area"]))).buffer(-TOUCH)
            for i in tree.query(area, predicate="intersects"):
                if not {"access", "foot"} & trails[i]["tags"].keys():
                    inside.setdefault(i, []).append((area, park["tags"]["access"]))
    found = [(t, g) for i, (t, g) in enumerate(zip(trails, lines, strict=True)) if i not in inside]
    for i, areas in inside.items():
        rest = lines[i]
        for area, access in areas:
            shut, rest = shapely.intersection(rest, area), shapely.difference(rest, area)
            found += [({**trails[i], "tags": trails[i]["tags"] | {"access": access}}, p) for p in _lines(shut)]
        found += [(trails[i], p) for p in _lines(rest)]
    return [t for t, _ in found], np.array([g for _, g in found], dtype=object)


def _lines(geometry) -> list:
    """The lines that are left after a cut, without specks too short to mean anything."""
    return [p for p in shapely.get_parts(geometry) if p.geom_type == "LineString" and p.length > TOUCH]


def _stretches(geometry) -> list:
    """The lines that are left after a cut, each from one end or fork to the next."""
    lines = _lines(geometry)
    return _lines(shapely.line_merge(shapely.multilinestrings(lines))) if lines else []


def on_one_path(route, closures: list) -> list[dict]:
    """The `closures` of other trails that `route` shares a path with, each with only the stretch of the route that it closes.

    There the two head the same way, within 18 degrees, no more than STEP from each other, for SHARED or more of the closure.
    Each closure has to do that by itself: next to another one, a path that forks off would look like more of the same.
    """
    found, parts = [], shapely.get_parts(route)
    for f in closures:
        on = []
        for g in _lines(f["g"]):
            points = shapely.points(shapely.get_coordinates(shapely.segmentize(g, 1.0)))
            walked, places = shapely.distance(points[1:], points[:-1]), {}
            off, part = np.full(len(walked), STEP), np.full(len(walked), -1)  # for each metre: how far off the route, and which part of it
            for k in np.flatnonzero(shapely.dwithin(parts, g, STEP)):
                away, places[k] = shapely.distance(points, parts[k]), shapely.line_locate_point(parts[k], points)
                away, along = np.maximum(away[1:], away[:-1]), abs(np.diff(places[k]))
                # Between two legs of a hairpin the nearest place on the route jumps from one to the other.
                same_way = (along > 0.95 * walked) & (along < walked + STEP)
                closer = same_way & ((away < off) | (part < 0) & (away <= off))
                off[closer], part[closer] = away[closer], k
            at, same = np.r_[0, np.cumsum(walked)], np.flatnonzero(part >= 0)
            for steps in np.split(same, np.flatnonzero(at[same[1:]] - at[same[:-1] + 1] > STEP) + 1):
                if walked[steps].sum() < SHARED:
                    continue
                for k in np.unique(part[steps]):
                    here = steps[part[steps] == k]
                    a, b = places[k][here], places[k][here + 1]
                    for n in np.split(np.arange(len(here)), np.flatnonzero(abs(a[1:] - b[:-1]) > STEP) + 1):
                        on.append(substring(parts[k], min(a[n].min(), b[n].min()), max(a[n].max(), b[n].max())))
        if on:
            found.append({"p": f["p"], "g": shapely.multilinestrings(_stretches(shapely.union_all(on))), "placed": True})
    return found


def _ends(lines):
    """The first and the last point of each line, also of one that is closed."""
    return shapely.multipoints(np.column_stack([shapely.get_point(lines, 0), shapely.get_point(lines, -1)]))


def _beside(way, part) -> tuple[float, float]:
    """How many metres `part`, which is beside `way`, heads the same way as it: within 37 degrees, and within 18."""
    points = shapely.points(shapely.get_coordinates(shapely.segmentize(part, 1.0)))
    at = shapely.line_locate_point(way, points)
    along, walked = abs(np.diff(at)), shapely.distance(points[1:], points[:-1])
    whole, direct = abs(at[-1] - at[0]), points[0].distance(points[-1])
    # Every metre of it that does, or all of it if it does so as a whole, as a zigzag does.
    return max(along[along > 0.8 * walked].sum(), whole if whole > 0.8 * direct else 0), along[along > 0.95 * walked].sum()


def _loose_ends(part) -> list:
    """The points where a piece of trail ends, and where nothing else of it goes on."""
    ends = Counter(c for p in shapely.get_parts(part) for c in (p.coords[0], p.coords[-1]))
    return [shapely.Point(c) for c, times in ends.items() if times == 1]


def _moved(line, start, end):
    """A line with its ends moved to these points, and everything between along with them, the more the closer it is."""
    corners = shapely.get_coordinates(line)
    share = np.r_[0, np.cumsum(np.hypot(*np.diff(corners, axis=0).T))][:, None] / line.length
    shift = [shapely.get_coordinates(p)[0] - corners[k] for p, k in ((start, 0), (end, -1))]
    return shapely.LineString(corners + (1 - share) * shift[0] + share * shift[1])


class Way(NamedTuple):
    """What a map shows of a trail, which may take more than one page."""

    line: shapely.LineString
    good: float  # how good the map is, on the worst of its pages
    ends: tuple[float, float]  # how good the pages are that show the two ends
    around: shapely.Geometry  # where the trail can be, along each page no further off than that one is good to


def _continued(ways: list[tuple], trail) -> list[Way]:
    """Every way over a hole that a map shows, the best first. Each of the `ways` is what one page shows, with how good that is.

    A way can go on from page to page, from one end at the `trail` to the other. One page ends on the next, which begins on
    it. Both show the stretch in between, longer than the two could be off, and neither of these two ends is at the trail.
    Only the two pages themselves decide that, so it does not matter what other pages there are, or in which order. The way
    changes over at either end of what both show, as only one of them may keep to the region or clear of something else.
    """

    def at_trail(page: Way, end: int) -> bool:
        return trail.distance(shapely.get_point(page.line, end)) <= page.good

    def onto(a: Way, b: Way) -> tuple[float, float] | None:
        """Where `b` begins along `a`, and where `a` ends along `b`, if the way goes on there."""
        good = max(a.good, b.good)
        off, on = a.line.project(shapely.get_point(b.line, 0)), b.line.project(shapely.get_point(a.line, -1))
        if on == b.line.length or off == 0 or at_trail(a, -1) or at_trail(b, 0):
            return None
        shared = substring(a.line, off, a.line.length), substring(b.line, 0, on)
        same = min(line.length for line in shared) > good >= shapely.hausdorff_distance(*shared, densify=0.1)
        return (off, on) if same else None

    ways = sorted(((line.normalize(), good) for line, good in ways), key=lambda way: (way[1], way[0].wkb))
    found = [Way(line, good, (good, good), line.buffer(good)) for line, good in ways]
    pages = [(k, way) for k, one in enumerate(found) for way in (one, one._replace(line=one.line.reverse()))]
    # The pages so far, the points up to where the way comes to the last of them, and where that is along it.
    begun = [([(k, page)], [], 0.0) for k, page in pages if at_trail(page, 0)]
    for used, before, start in begun:  # which gets longer meanwhile, by one page at a time
        last, taken = used[-1][1], {k for k, _ in used}
        if len(used) > 1 and at_trail(last, -1):
            line = shapely.LineString([*before, *substring(last.line, start, last.line.length).coords])
            around = shapely.union_all([page.around for _, page in used])
            found.append(Way(line, max(page.good for _, page in used), (used[0][1].good, last.good), around))
        for k, page in pages:
            if k not in taken and (both := onto(last, page)):
                off, on = both
                for end, then in ((last.line.length, on), (off, 0.0)):
                    if end > start:
                        begun.append(([*used, (k, page)], [*before, *substring(last.line, start, end).coords], then))
    return sorted(found, key=lambda way: way.good)


def _drawn(f: dict) -> tuple:
    """What tells whether the DNR still has a line as it was, in any of its layers."""
    return f["p"].get("GlobalID"), f["g"].wkb


def _without(own, cut) -> tuple:
    """The lines of a trail, and which are bridges, without the stretches `cut`.

    A bridge with one of them on it goes altogether. One that begins where the bridge ends may reach NEAR onto it.
    """
    (paths, bridges), cut = own, shapely.union_all(shapely.buffer(cut, TOUCH))
    on, metres = shapely.length(shapely.intersection(paths, cut)), shapely.length(paths)
    kept = ~bridges | ((on <= NEAR + 2 * TOUCH) & (on < metres - TOUCH))
    paths, bridges = paths[kept], bridges[kept]
    return np.where(bridges, paths, shapely.difference(paths, cut)), bridges


def _named(properties: dict) -> dict:
    """The hunter and partner trails keep their names in other fields, and so do those for riders."""
    if properties.get("HikingName") not in BLANK:
        return properties
    ridden = " And ".join(dict.fromkeys(properties[k] for k in RIDDEN.values() if properties.get(k) not in BLANK))
    listed = properties.get("Hiking", "No") != "No"
    names = (properties.get("HunterWalkingName"), None if listed else ridden, properties.get("TrailNamePrimary"))
    return properties | {"HikingName": next((name for name in names if name not in BLANK), None)}


def dnr_trails(cache: Path, closed: bool = False) -> list[dict]:
    """Every line the DNR lists for people on foot, or only the `closed` ones. One line can be in several of its layers."""

    def counts(p: dict) -> bool:
        return is_closed(p) and names_walkers(p) if closed else for_walkers(p)

    found, seen = [], set()
    for layer in DNR_LAYERS:
        new = [f for f in _load(cache / f"{layer}.json") if counts(f["p"]) and f["p"]["GlobalID"] not in seen]
        found += [{"p": _named(f["p"]), "g": f["g"]} for f in new]
        seen |= {f["p"]["GlobalID"] for f in new}
    shared, ridden = shared_pages(cache), {}
    for layer, field in RIDDEN.items():
        for f in _load(cache / f"{layer}.json"):
            if f["p"]["GlobalID"] not in seen and is_shared(f["p"], shared) and (is_closed(f["p"]) or not closed):
                line = ridden.setdefault(f["p"]["GlobalID"], {"p": f["p"] | {"riders": []}, "g": f["g"]})
                line["p"] |= {field: f["p"][field], "riders": [*line["p"]["riders"], RIDERS[layer]]}
    return found + [{"p": _named(f["p"]), "g": f["g"]} for f in ridden.values()]


def official_lines(cache: Path) -> list:
    """Every line that an agency draws a trail with, in degrees."""
    shared, found = shared_pages(cache), []
    for name in (*DNR_LAYERS, *RIDDEN, "usfs_trails"):
        features = json.loads((cache / f"{name}.json").read_text())["features"]
        found += [f for f in features if _is_drawn(f) and (name not in RIDDEN or is_shared(f["properties"], shared))]
    return [shape(f["geometry"]) for f in found]


def _same_segment(one: tuple[str, dict], other: tuple[str, dict]) -> bool:
    """Whether two closures, or two reroutes, are of one segment: the same line, with the same number of either kind."""
    (kind, a), (kind_too, b) = one, other
    alike = any(a["p"].get(k) == b["p"].get(k) is not None for k in ("OBJECTID", "GlobalID"))
    return kind == kind_too and alike and a["g"].wkb == b["g"].wkb


def _numbers(entry: dict) -> list[str]:
    """The lines that an entry of `leave_out` names: one, or several for the same reason."""
    return [entry["id"]] if isinstance(entry["id"], str) else entry["id"]


def printed_by(picture: dict) -> str:
    return f"the {picture['owner']}'s map of {picture['dated']}"


class Gone(RuntimeError):
    """No source shows this trail as open to walkers any more."""


class Build:
    def __init__(self, root: Path, region_id: str, asks=None):
        """`asks` finds out about a timber sale that is not known yet, as `timber.ask` does. Without it nothing is downloaded."""
        self.cache = root / ".cache"
        local = self.cache / region_id

        def read(kind):
            return json.loads((root / kind / f"{region_id}.json").read_text())

        self.region = read("regions")
        definitions = read("hikes")
        self.hikes, self.skipped = definitions["hikes"], definitions["skipped"]
        # A long trail has a part in each region. Any other trail belongs to one region only.
        self.elsewhere = {"dnr": set(), "usfs": set()}
        for path in sorted((root / "hikes").glob("*.json")):
            if path.stem != region_id:
                other = json.loads(path.read_text())
                for key, names in self.elsewhere.items():
                    names |= {n for h in other["hikes"] if not h.get("within_region") for n in h.get(key, [])}
                    names |= set(other["skipped"].get(key, {}))
        self.gone: list[str] = []
        # Pictures of maps. They tell which paths a trail takes, but are too coarse to confirm a route. What a hike says to
        # `fill` from one needs a person's review.
        self.pictures = {p.stem: (json.loads(p.read_text()), _load(p)) for p in sorted((root / "pictures").glob("*.geojson"))}
        # Lines of paths that no open map has, but that a survey of the ground shows, or that a person drew with the help of hikers.
        # They need a person's review as well.
        self.surveys = {name: (about, _load(root / "surveys" / f"{name}.geojson")) for name, about in surveys.read(root).items()}
        claims = read("claims")
        self.claims = [self._cited(c) for c in claims["claims"]]
        self.told = [x for x in claims.get("left_out", []) if "remark" in x]
        self.reviews = {(r["hike"], r["digest"]) for r in read("reviews")["reviews"]}
        self.dnr, shared = dnr_trails(self.cache), shared_pages(self.cache)
        self.closures, self.reroutes = (
            [{"p": _named(f["p"]), "g": f["g"]} for f in _load(self.cache / f"{layer}.json") if names_walkers(f["p"], shared)]
            for layer in ("dnr_closures", "dnr_reroutes")
        )
        stray = {i for h in self.hikes for x in h.get("leave_out", []) if "of" not in x for i in _numbers(x)}
        # The trail layers list a few closures that the closure layer does not. A line can be for walkers in only one of them.
        for lines in (self.dnr, dnr_trails(self.cache, closed=True)):
            known = {f["p"]["GlobalID"] for f in self.closures} | stray
            self.closures += [f for f in lines if is_closed(f["p"]) and f["p"]["GlobalID"] not in known]
        self.usfs = [f for f in _load(self.cache / "usfs_trails.json") if f["p"]["trail_type"] == "TERRA"]
        # What the DNR lists for others, and not for walkers. The layers for riders do not say so. They also have
        # most of what is for walkers, with the same numbers as in the layers for them.
        walked = {f["p"]["GlobalID"] for f in self.dnr if "riders" not in f["p"]}
        rail = [f for f in _load(self.cache / "dnr_rail.json") if f["p"].get("Snowmobile") == "Snowmobile" and not for_walkers(f["p"])]
        ridden = {f["p"]["GlobalID"]: f for layer in RIDDEN for f in _load(self.cache / f"{layer}.json") if f["p"]["GlobalID"] not in walked}
        self.others = {"snowmobiles": [f["g"] for f in rail], "bikes or horses": [f["g"] for f in ridden.values()]}
        self.others_tree = shapely.STRtree([g for lines in self.others.values() for g in lines])
        # What is left without the lines where the DNR's own page lists hiking too.
        ridden = [f for f in ridden.values() if not is_shared(f["p"], shared)]
        self.not_walked = shapely.STRtree([f["g"] for f in (*rail, *ridden)])
        self.ridden = [({f["p"].get("BikingName"), f["p"].get("EquestrianName")} - BLANK, f) for f in ridden]
        osm = json.loads((local / "osm.json").read_text())
        if osm.get("format") != FORMAT:
            raise RuntimeError(f"Another version made .cache/{region_id}/osm.json. Run `python -m trailgood fetch` first.")
        self.osm, self.osm_lines = mapped_paths(osm["trails"], osm["parks"])
        self.osm_tree = shapely.STRtree(self.osm_lines)
        crossings, crossing_lines = mapped_paths(osm["crossings"], osm["parks"])
        beside, beside_lines = mapped_paths(osm["beside"], osm["parks"])
        every = zip([*self.osm, *crossings, *beside], [*self.osm_lines, *crossing_lines, *beside_lines], strict=True)
        every = [(t, g, i < len(self.osm) + len(crossings)) for i, (t, g) in enumerate(every) if walkable(t["tags"])]
        lines = np.array([g for _, g, _ in every], dtype=object)
        sealed = np.array([bridge(t["tags"]) for t, _, _ in every], dtype=bool)
        paths = np.array([is_path for _, _, is_path in every], dtype=bool)
        # Paths that may close a small gap in a trail, the most trusted first, and which of them are bridges.
        agency = [f["g"] for f in self.dnr if f["p"]["GlobalID"] not in stray] + [f["g"] for f in self.usfs]
        self.paths = {
            "agency": (shapely.STRtree(agency), np.zeros(len(agency), dtype=bool)),
            "OpenStreetMap": (shapely.STRtree(lines[paths]), sealed[paths]),
            "road": (shapely.STRtree(lines), sealed),
        }
        streets = [road(t["tags"]) or t["tags"].get("footway") == "sidewalk" for t, _, _ in every]
        self.open_ways, self.streets = [t["tags"] for t, _, _ in every], mapped_paths(osm["streets"], osm["parks"])
        self.asked = {}  # what hikes name by its number. A way is in several pieces where it leaves a park that is not open to everyone
        for t, g in zip(*mapped_paths(osm.get("asked", []), osm["parks"]), strict=True):
            self.asked.setdefault(t["id"], []).append((t["tags"], g))
        self.known_as = ["roads" if s else t["tags"].get("name", "paths without a name") for s, (t, _, _) in zip(streets, every, strict=True)]
        self.roads = shapely.STRtree([g for t, g, _ in every if road(t["tags"])])
        shut = zip([*self.osm, *beside], [*self.osm_lines, *beside_lines], strict=True)
        self.shut = shapely.STRtree([g for t, g in shut if not walkable(t["tags"])])
        self.barred = shapely.STRtree([*self.shut.geometries, *(g for t, g in zip(crossings, crossing_lines, strict=True) if not walkable(t["tags"]))])
        routes = {}
        for r in osm["routes"]:
            for way in r["ways"]:
                routes.setdefault(way, set()).add(r["name"])
        self.osm_named = _by_name([{t["tags"].get("name")} | routes.get(t["id"], set()) for t in self.osm])
        self.nameless = shapely.STRtree(self.osm_lines[nameless(self.osm, {w for w, names in routes.items() if any(names)})])
        self.sharing = [(i, names) for i, t in enumerate(self.osm) if (names := shared_by(t["tags"].get("name")))]
        self.parking = osm["parking"]
        self.parking_tree = shapely.STRtree(to_metres(shapely.points([(p["lon"], p["lat"]) for p in self.parking])))
        counties = shapely.union_all([shapely.from_wkt(w) for w in osm["counties"].values()])
        # The map area can leave out part of a county: Isle Royale belongs to Keweenaw County.
        self.area = to_metres(shapely.intersection(counties, shapely.box(*self.region["bbox"])))
        shapely.prepare(self.area)
        self.parks = {p["id"]: p for p in osm["parks"]}
        self._read_alerts(osm)
        places = json.loads((self.cache / "dnr_places.json").read_text())
        self.places = {f["properties"]["ID"]: f["properties"] for f in places["features"]}
        everywhere = {"Michigan DNR": self.dnr, "USDA Forest Service": self.usfs}
        everywhere |= {name: _load(self.cache / f"also_{key}.json") for key, (name, *_) in ALSO.items()}
        self.seasonal = {}  # closures that come back every year, without dates, and the lines they are for
        for key, (name, *_) in ALSO.items():
            for f in _load(self.cache / f"also_{key}.json"):
                if text := " ".join((f["p"].get("SEASONALDESC") or "").split()):
                    self.seasonal.setdefault(f"{name}: {text}", []).append(f["g"])
        self.sheets = {}  # official maps: who made one, its lines, and what a millimetre on it covers
        for path in sorted((root / "maps").glob("*.geojson")):
            sheet, lines = json.loads(path.read_text()), _load(path)
            everywhere[sheet["owner"]] = everywhere.get(sheet["owner"], []) + lines
            self.sheets[path.stem] = sheet["owner"], shapely.STRtree([f["g"] for f in lines]), sheet["scale"] / 1000
        # Every agency's lines here, whatever it calls them.
        self.agencies = {name: [f["g"] for f in fs if self.area.intersects(f["g"])] for name, fs in everywhere.items()}
        self.agencies = {name: shapely.STRtree(lines) for name, lines in self.agencies.items() if lines}
        self.terrain = Terrain(local / "terrain.pmtiles")
        downloads = {
            name: json.loads((self.cache / f"{name}.json").read_text())
            for name in (*DNR_LAYERS, *RIDDEN, "dnr_closures", "dnr_reroutes", "usfs_trails", *(f"also_{key}" for key in ALSO))
        }
        self.undrawn = [
            p
            for name, d in downloads.items()
            if name.startswith("dnr_")
            for p in undrawn([f for f in d["features"] if name not in RIDDEN or is_shared(f["properties"], shared)], shared)
        ]
        named = [p for p in [*(f["p"] for f in [*self.dnr, *self.closures, *self.reroutes]), *self.undrawn] if p.get("HikingName")]
        # The name of a closure that is listed for nobody must not divide the name of a trail.
        self.stands_for = stands_for({p["HikingName"] for p in named}, {p["HikingName"] for p in named if for_walkers(p)})
        self.dnr_named = _by_name([self._trails(f["p"]) for f in self.dnr])
        self.dnr_tree = shapely.STRtree([f["g"] for f in self.dnr])
        # The paths and roads along which the DNR lists a closure. Without a line, one may be anywhere on its trail.
        unsure = set().union(*(self._trails(p) for p in self.undrawn))
        shut = [f["g"] for f in self.closures if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"]
        self.listed_shut = shapely.STRtree([*shut, *(f["g"] for f in self.dnr if self._trails(f["p"]) & unsure)])
        ways = self.paths["road"][0]
        self.still_open, self.listed_closed = ways.geometries.copy(), np.zeros(len(ways.geometries), dtype=bool)
        for k in np.unique(ways.query(self.listed_shut.geometries, predicate="dwithin", distance=NEAR)[1]):
            way = ways.geometries[k]
            if any(self._follows(p, self.listed_shut, NEAR, careful=True) for p in shapely.get_parts(way)):
                near = self.listed_shut.query(way, predicate="dwithin", distance=NEAR)
                shut = shapely.union_all(shapely.buffer(self.listed_shut.geometries[near], NEAR))
                self.still_open[k], self.listed_closed[k] = shapely.difference(way, shut), True
        self.retrieved = {name: d["retrieved"] for name, d in (downloads | {"dnr_places": places}).items()}
        self.retrieved |= {f"nps_{code}": said["retrieved"] for code, said in self.told_by_parks.items()}
        self.listed = {name: len(d["features"]) for name, d in downloads.items()}
        # Now is when the closures were read, as for the alerts below.
        self.timber = Timber(self.cache, self.region["bbox"], datetime.fromisoformat(self.retrieved["dnr_closures"]).astimezone(parks.MICHIGAN), asks)
        if self.timber.retrieved:
            self.retrieved["dnr_timber"] = self.timber.retrieved
        self.run_by = Places(self.cache, osm["parks"], self.timber.today)

    def _read_alerts(self, osm: dict) -> None:
        """What the National Park Service closes now in the park of this region, and where that park is, if there is one.

        Now is when the closures of the DNR were read, so that the same downloads always give the same data.
        """
        path = self.cache / "nps_alerts.json"
        self.told_by_parks = json.loads(path.read_text())["parks"] if path.exists() else {}
        self.alerts, self.no_outline = [], None
        code = next((c for c, (_, region) in parks.PARKS.items() if region == self.region["id"]), None)
        if code is None:
            return
        outline = [p["area"] for p in osm["parks"] if p["tags"]["name"] == parks.PARKS[code][0]]
        if not outline:
            self.no_outline = parks.PARKS[code][0]
            return
        self.park_area, self.park_source = shapely.make_valid(to_metres(shapely.from_wkt(outline[0]))), f"nps_{code}"
        self.park_middle = self.park_area.buffer(-NEAR)
        shapely.prepare([self.park_area, self.park_middle])
        # By name, the paths in the park that have it, or that have none but are in a route with it, and the roads.
        routes = {}
        for r in osm["routes"]:
            for way in r["ways"] if r["name"] else ():
                routes.setdefault(way, set()).add(parks.key(r["name"]))
        self.park_paths, self.park_roads = {}, {}
        beside = zip(osm["beside"], to_metres(np.array([shapely.linestrings(t["line"]) for t in osm["beside"]], dtype=object)), strict=True)
        for t, g in [*zip(self.osm, self.osm_lines, strict=True), *beside]:
            names = {parks.key(t["tags"]["name"])} if "name" in t["tags"] else routes.get(t["id"], ())
            for name in names if self.park_area.dwithin(g, NEAR) else ():
                (self.park_roads if road(t["tags"]) or parks.is_road(name) else self.park_paths).setdefault(name, []).append(g)
        now = datetime.fromisoformat(json.loads((self.cache / "dnr_closures.json").read_text())["retrieved"]).astimezone(parks.MICHIGAN)
        hikes = {parks.key(n) for h in self.hikes for n in (h["name"], *h.get("osm", []))}
        trails = {*self.park_paths, *(n for n in hikes - self.park_roads.keys() if not parks.is_road(n))}
        said = [a for a in self.told_by_parks.get(code, {"alerts": []})["alerts"] if parks.in_force(a, now)]
        self.alerts = [x for a in said if (x := parks.read(a, code, trails, self.park_roads.keys() - trails, now))]

    def _in_park(self, whole):
        """The part of a hike in the national park, or None. A path that only follows the edge is not in it: no outline is that good."""
        inside = _stretches(shapely.intersection(whole, self.park_area))
        parts = [p for p in pieces(shapely.multilinestrings(inside)) if self.park_middle.intersects(p)] if inside else []
        kept = [p for p in inside if any(p.dwithin(part, TOUCH) for part in parts)]
        return shapely.multilinestrings(kept) if kept else None

    def _park_says(self, h: dict, whole, reach: float) -> tuple[list, list, list]:
        """What the National Park Service closes of a hike: the stretches, and what has no known place. And notes about the rest.

        `reach` is how far a mapped path may be from a hike that takes it.
        """
        shut, lost, notes = [], [], []
        inside = self._in_park(whole) if self.alerts and self.park_area.intersects(whole) else None
        if inside is None:
            return shut, lost, notes
        name, called = parks.key(h["name"]), {parks.key(n) for n in h.get("osm", [])}
        tree, near = shapely.STRtree(shapely.get_parts(inside)), inside.buffer(reach)

        def beside(trail: str) -> list:
            """The paths with this name that go along the hike somewhere, and do not only cross it."""
            return [g for g in self.park_paths.get(trail, []) if self._follows(g, tree, reach, careful=True)]

        def taken(trail: str) -> list:
            """Those of them that the hike takes, for LINK or most of the path. One that leaves the hike at a slant is beside it for less."""
            return [g for g in beside(trail) if reach == TOUCH or shapely.intersection(g, near).length > min(LINK, g.length / 2)]

        for a in self.alerts:
            p = {"OBJECTID": 0, "OpenClosedStatusNonmotor": a.status, "PublicComments": a.note}
            if a.whole:
                shut.append({"p": p, "g": inside, "placed": True})
                continue
            for trail, partly in a.trails.items():
                own, lines = trail == name or called == {trail}, taken(trail)
                on = _stretches(shapely.intersection(inside, shapely.union_all(shapely.buffer(lines, reach, cap_style="flat"))))
                if on and reach != TOUCH and not own and trail not in called:
                    # An agency's line is that near to a trail beside its own too. It has its own path there, or the alert names it.
                    others = shapely.STRtree([g for n, paths in self.park_paths.items() if n != trail for g in paths])
                    apart = name not in self.park_paths and name in a.about
                    on = [] if apart else [x for x in on for x in self._closest_to(shapely.multilinestrings(lines), x, SNAP, others)]
                if on and not partly:
                    shut.append({"p": p, "g": shapely.multilinestrings(on), "placed": True})
                # Nobody can tell where it is. Or the hike has this name, and paths that have another one or none.
                if (on or own or trail in called) and (partly or not on or own and sum(x.length for x in on) < AGREE * inside.length):
                    lost.append(p)
                elif not on and beside(trail):
                    notes.append(a.note)
            on_road = any(inside.dwithin(g, NEAR) for n in a.about for g in self.park_roads.get(n, []))
            if a.everyone or on_road or a.about & {name, *called} or any(map(beside, a.about)):
                notes.append(a.note)
        return shut, lost, notes

    def _cited(self, claim: dict) -> dict:
        """A claim with the page to read it on, and how to call that."""
        if "record" in claim:
            return {"url": record_url(claim["record"]), "cite": "the DNR's own description", **claim}
        if "map" in claim:
            picture, _ = self.pictures[claim["map"]]
            cite = f"the stretches on {printed_by(picture)} together" if claim.get("sum") else printed_by(picture)
            return {"url": picture["source"], "cite": cite, **claim}
        return claim

    def unassigned(self) -> list[str]:
        """Official hiking trails in the region that no hike uses and nobody chose to skip."""
        used = {
            key: {*(n for h in self.hikes for n in h.get(key, [])), *self.skipped.get(key, {}), *names}
            for key, names in self.elsewhere.items()
        }
        found = {("DNR", n, "dnr") for f in self.dnr if self.area.intersects(f["g"]) for n in self._trails(f["p"]) if n}
        found |= {
            ("Forest Service", f["p"]["trail_name"], "usfs")
            for f in self.usfs
            if f["p"]["terra_motorized"] != "Y" and self.area.intersects(f["g"])
        }
        return sorted(f"{who}: {name}" for who, name, key in found if not any(fnmatchcase(name, u) for u in used[key]))

    def _trails(self, properties: dict) -> set[str]:
        """The DNR trails that a line, closure or reroute belongs to."""
        name = properties.get("HikingName")
        return self.stands_for.get(name, {name})

    def _shared(self, named: list[int], names: set[str]) -> list[int]:
        """The paths whose name says that a trail shares them with others, as far as they join its own."""
        left = {i for i, found in self.sharing if found & names} - set(named)
        reached, new = set(), set(named)
        while new:
            near = shapely.STRtree(self.osm_lines[list(new)])
            new = {i for i in left if len(near.query(self.osm_lines[i], predicate="dwithin", distance=SNAP))}
            reached, left = reached | new, left - new
        return sorted(reached)

    def _follows(self, way, closed, reach: float = SNAP, careful: bool = False) -> bool:
        """Whether `way` runs along one of the `closed` lines, and does not only cross it.

        It does where they head the same way, within 37 degrees, for SNAP or half of `way`. For less than that, most of
        a closed line has to. Many a bridge crosses at an angle, so it is within 18 degrees then, unless `careful`.
        """
        near, metres = way.buffer(reach, cap_style="flat"), 0.0
        for line in closed.geometries[closed.query(near, predicate="intersects")]:
            beside = 0.0
            for part in _lines(shapely.intersection(line, near)):
                same, straight = _beside(way, part)
                metres += same
                beside += same if careful else straight
            if beside > line.length / 2:
                return True
        return metres > min(SNAP, way.length / 2)

    def _open(self, way, source: str) -> bool:
        """Whether a link avoids the paths that are closed to walkers. OpenStreetMap's open paths do, but not the steps onto them."""
        steps = [shapely.LineString(way.coords[:2]), shapely.LineString(way.coords[-2:])]
        parts = [x for x in steps if x.length > STEP] + ([way] if source == "agency" else [])
        return not any(self._follows(x, self.shut) for x in parts)

    def _closest_to(self, deck, part, lead: float, tree=None) -> list:
        """`part` of a trail, or if other paths and bridges are closer to most of it than `deck`, only what is left.

        They have to head the same way, within 18 degrees, and be closer by more than `lead`. `tree` has them, or else it is all.
        """
        tree, corners = tree or self.paths["road"][0], shapely.get_coordinates(shapely.segmentize(part, 1.0))
        steps = shapely.linestrings(np.stack([corners[:-1], corners[1:]], axis=1))
        middle, walked, points = shapely.centroid(steps), shapely.length(steps), shapely.points(corners)
        off, closer = shapely.distance(middle, deck), np.zeros(len(steps), dtype=bool)
        for other in tree.geometries[tree.query(part, predicate="dwithin", distance=off.max())]:
            along = abs(np.diff(shapely.line_locate_point(other, points)))
            closer |= (along > 0.95 * walked) & (shapely.distance(middle, other) < off - lead)
        return _stretches(shapely.multilinestrings(steps[~closer])) if walked[closer].sum() > part.length / 2 else [part]

    def _decks(self, whole, lead: float = 0.0) -> list[tuple]:
        """The stretches of a trail that are on a bridge, each with that bridge and the ways off it.

        An agency's line may run up to SNAP beside its bridge.
        """
        tree, sealed = self.paths["road"]
        near, found = np.unique(tree.query(shapely.get_parts(whole), predicate="dwithin", distance=SNAP)[1]), []
        for deck in tree.geometries[near[sealed[near]]]:
            if not shapely.dwithin(_ends([deck])[0], whole, SNAP):
                continue
            beside = _stretches(shapely.intersection(whole, deck.buffer(SNAP, cap_style="flat")))
            on = {p: _beside(deck, p)[0] for part in beside for p in self._closest_to(deck, part, lead)}
            if sum(on.values()) > min(STEP, deck.length / 2):
                meets = tree.query(deck, predicate="dwithin", distance=GRID)
                off, *_ = ways_off([deck, *tree.geometries[meets[sealed[meets]]]], tree.geometries[meets[~sealed[meets]]])
                found += [(part, deck, off) for part, metres in on.items() if metres > TOUCH]
        return found

    def _linked(self, whole, own=None, area=None) -> tuple:
        """`whole` with small gaps closed along other mapped paths, the source of each link, and the links.

        `own` are the lines OpenStreetMap has for this very trail, and which are bridges. They can fill a longer hole
        in an agency's line. A bridge is never cut, as a cut would look like an end where one can step onto it. No link
        follows a path beyond `area`, and `own` holds none there. Only the step onto a path, SNAP at most, may cross it.
        """
        parts, links, added = pieces(whole), [], []
        group = list(range(len(parts)))
        decks = self._decks(whole)

        def close_gap(i: int, j: int, paths, bridges, source: str, longest: float = LINK, **about) -> None:
            way = link(parts[i], parts[j], paths[~bridges], paths[bridges], longest, decks)
            if way is not None and _meets_only_at_ends(way, whole, paths[bridges]) and self._open(way, source):
                links.append({"source": source, "metres": round(way.length), **about})
                added.append(way)
                group[:] = [group[i] if g == group[j] else g for g in group]

        near = shapely.STRtree(parts).query(parts, predicate="dwithin", distance=LINK).T
        pairs = sorted((parts[i].distance(parts[j]), i, j) for i, j in near if i < j)
        # A path before a road, and where the two are closest before anywhere else they are close.
        for on_road, anywhere, (_, i, j) in product((False, True), (False, True), pairs):
            if group[i] == group[j]:
                continue
            around = _between(parts[i], parts[j]) if anywhere else shapely.shortest_line(parts[i], parts[j]).buffer(LINK)
            for source in ("road",) if on_road else ("agency", "OpenStreetMap"):
                tree, sealed = self.paths[source]
                found = tree.query(around, predicate="intersects")
                if area is not None:
                    found = found[~sealed[found] | shapely.covered_by(tree.geometries[found], area)]
                    around = shapely.intersection(around, area)
                paths = np.where(sealed[found], tree.geometries[found], shapely.intersection(tree.geometries[found], around))
                if group[i] != group[j]:
                    about = {"road": True} if on_road else {}  # or a sidewalk
                    close_gap(i, j, paths, sealed[found], "OpenStreetMap" if on_road else source, **about)
        if own and len(set(group)) > 1:
            # Only where it leaves the agency's line, so that no stretch counts twice.
            sealed = own[1]
            paths = np.where(sealed, own[0], shapely.difference(own[0], whole.buffer(SNAP - TOUCH)))
            for _, i, j in sorted((parts[i].distance(parts[j]), i, j) for i, j in combinations(range(len(parts)), 2)):
                if group[i] != group[j]:
                    close_gap(i, j, paths, sealed, "OpenStreetMap", inf, own=True)
        return dissolve([*shapely.get_parts(whole), *added]) if added else whole, links, added

    def _for_walkers(self, own) -> tuple:
        """OpenStreetMap's lines for a trail without what the DNR lists for others only. Such a trail may still cross one."""
        paths = own[0]
        near = self.not_walked.geometries[np.unique(self.not_walked.query(paths, predicate="dwithin", distance=NEAR)[1])]
        listed = shapely.intersection(shapely.union_all(paths), shapely.union_all(shapely.buffer(near, NEAR)))
        return _without(own, [p for p in _stretches(listed) if p.length > LINK])

    def _drawn_twice(self, whole, own) -> list:
        """The stretches of `own`, a trail's lines in OpenStreetMap, that the agency's `whole` has in another place.

        Both lead from and to the same places there, and OpenStreetMap has no path where the agency's line is.
        """
        paths, bridges = own
        mapped, found = shapely.union_all(paths), []
        near = np.unique(self.osm_tree.query(whole, predicate="dwithin", distance=2 * NEAR))
        known = self.osm_lines[[i for i in near if walkable(self.osm[i]["tags"])]]
        apart = _stretches(shapely.difference(whole, mapped.buffer(NEAR)))
        for part in pieces(shapely.multilinestrings(apart)) if apart else []:
            for pair in combinations([p for p in _loose_ends(part) if p.distance(mapped) <= LINK], 2):
                here = link(*pair, part.geoms, longest=inf)
                if here is None or here.length <= TOUCH or covered(here, known, NEAR) > 0.5:
                    continue
                pair = [shapely.shortest_line(mapped, p).interpolate(0) for p in pair]
                if there := link(*pair, paths[~bridges], paths[bridges], 2 * here.length):
                    found.append(there)
        return found

    def _completed(self, whole, own, area=None) -> tuple:
        """An agency's trail with the rest of it that OpenStreetMap has under the same name, the new links, and that rest.

        Only what joins the trail counts, and nothing that the DNR lists for others than walkers. Where both draw the
        same stretch, but in different places, the agency's line stays and the other is not added.
        """
        twice = self._drawn_twice(whole, own)
        own = _without(self._for_walkers(own), twice)
        paths, bridges = _without(own, [whole.buffer(NEAR - TOUCH)])
        # A bridge that crosses the trail anywhere but at its own ends does not meet it.
        decks = paths[bridges]
        over = shapely.intersects(whole, shapely.difference(decks, shapely.buffer(_ends(decks), TOUCH)))
        rest = _stretches(shapely.union_all([*paths[~bridges], *decks[~over]]))
        # The bits that are left where such a stretch begins mean nothing.
        rest = [p for p in rest if p.length > (LINK if p.dwithin(shapely.union_all(twice), 2 * TOUCH) else STUB)]
        while rest:
            done, links, added = self._linked(dissolve([*shapely.get_parts(whole), *rest]), own, area)
            joined = shapely.union_all([part for part in pieces(done) if part.distance(whole) < TOUCH])
            kept = [p for p in rest if p.distance(joined) < TOUCH]
            if len(kept) == len(rest):
                return done, links, added, rest
            rest = kept
        return whole, [], [], []

    def _filled(self, whole, ways: list[Way], area=None) -> tuple:
        """`whole` with holes filled where a map draws the way: the new links along mapped paths, these, and what is only drawn.

        Each that is returned comes with how good the map is. One of the `ways` is left out unless each end is as close to a part
        of the trail as the page that shows it is good, and nothing joins these two parts yet. Where the agency or OpenStreetMap
        has a path all along it, that is the way, also while the DNR lists it as closed: the route is the same then, and the
        closure is on it. Else it is the drawing, with its ends moved onto the trail, but not where a path that is closed to
        walkers may be the one that the map means. None joins the trail in the middle of a bridge, joins a third part of it, or
        leaves the `area`.
        """
        links, added, sketched = [], [], []

        def mapped(near, around, source: str):
            """A path of this source that leads from one part to the other without leaving `around`."""
            tree, sealed = self.paths[source]
            found = tree.query(around, predicate="intersects")
            found = found[~sealed[found] | shapely.covered_by(tree.geometries[found], around)]
            paths, bridges = (tree.geometries[found[on]] for on in (~sealed[found], sealed[found]))
            decks = on_bridges()
            way = link(*near, shapely.intersection(paths, around), bridges, inf, decks)
            if way is None or not _meets_only_at_ends(way, whole, bridges) or not self._open(way, source):
                return None
            rest, ends = parted(way), shapely.boundary(way)
            if rest is None:
                return None
            # `link` has seen to the ends of `way`. Where a stretch that they share was cut off, the two part somewhere else.
            for end in shapely.get_parts(shapely.boundary(rest)):
                on = [(deck, off) for stretch, deck, off in decks if stretch.distance(end) <= GRID < end.distance(ends)]
                if any(not off.distance(shapely.shortest_line(deck, end).interpolate(0)) <= GRID for deck, off in on):
                    return None
            return rest

        def on_bridges():
            """See `_decks`. Where a path runs right below a bridge, rounding does not decide which of the two the trail is on."""
            return self._decks(whole, lead=0.01)

        def parted(way):
            """`way` without what it shares with the trail. None where the two part more than once, or touch in between."""
            way, *others = _stretches(shapely.difference(way, whole, grid_size=GRID)) or [None]
            return way if way is not None and not others and _touches_only_at_ends(way, whole) else None

        def foot(part, end, good: float):
            """Where the drawing goes on: where this part of the trail ends, or else where it is closest."""
            loose = [p for p in _loose_ends(part) if p.distance(end) <= good]
            return min(loose, key=end.distance) if loose else shapely.shortest_line(part, end).interpolate(0)

        def stays(way) -> bool:
            """Whether it is in the `area`, but for a step onto a path at its edge."""
            return area is None or shapely.difference(way, area).length <= SNAP

        for line, good, goods, around in ways:
            parts, ends = pieces(whole), [shapely.get_point(line, k) for k in (0, -1)]
            i, j = (int(np.argmin(shapely.distance(parts, end))) for end in ends)
            near = parts[i], parts[j]
            if any(part.distance(end) > off for part, end, off in zip(near, ends, goods, strict=True)):
                continue
            inside = around if area is None else shapely.intersection(around, area)
            found = ((mapped(near, inside, source), source) for source in ("agency", "OpenStreetMap"))
            way, source = next((x for x in found if x[0] is not None and stays(x[0])), (None, None))
            if way is None:
                # Where open data has a way, but one that leaves the region, the drawing would be a wrong one inside.
                if area is not None and any(mapped(near, around, source) is not None for source in ("agency", "OpenStreetMap")):
                    continue
                drawing = _moved(line, *(foot(*at) for at in zip(near, ends, goods, strict=True)))
                drawing = parted(drawing)
                way = None if drawing is None else link(*near, [drawing], longest=inf, decks=on_bridges())
                # One that comes back to the trail before its end is no way over a hole.
                if way is None or drawing.length - way.length > SNAP or not stays(way) or self._follows(way, self.shut, good, careful=True):
                    continue
            # It has to join the two parts and nothing else, not even a third part that ends beside it. Nobody can tell
            # whether that one meets it or is on a bridge there.
            together = dissolve([*shapely.get_parts(whole), way])
            count, rounds = parts_and_rounds(whole)
            if parts_and_rounds(together) != (count - 1, rounds):
                continue
            if source is None:
                sketched.append((way, good))
            else:
                links.append({"source": source, "metres": round(way.length), "map": True})
                added.append((way, good))
            whole = together
        return whole, links, added, sketched

    def _ways_between(self, whole, maps=()) -> list[str]:
        """How far it is from part to part of `whole` along open paths and roads, and along which.

        Where no way is known, a gap of up to LINK is only told, and so is one between parts that none of the `maps` joins,
        each of which has the lines of one source for this trail. Empty when parts are left that nothing explains.
        """
        parts, found = pieces(whole), []
        group = list(range(len(parts)))
        (tree, sealed), decks = self.paths["road"], self._decks(whole)

        def way(i: int, j: int, longest: float) -> tuple | None:
            close = np.intersect1d(*(tree.query(parts[k], predicate="dwithin", distance=longest) for k in (i, j)))
            on_ground, bridges = close[~sealed[close]], close[sealed[close]]
            shut, close = bridges[self.listed_closed[bridges]], [on_ground, bridges[~self.listed_closed[bridges]]]
            shortest = route(parts[i], parts[j], *(self.still_open[k] for k in close), longest, tree.geometries[shut], decks)
            if shortest is None or not self._open(shortest[0], "OpenStreetMap") or self._follows(shortest[0], self.listed_shut, NEAR, careful=True):
                return None
            along = Counter()
            for k, metres in shortest[1]:
                along[self.known_as[np.concatenate(close)[k]]] += metres
            return shortest[0].length, along

        near = shapely.STRtree(parts).query(parts, predicate="dwithin", distance=APART).T
        # The shortest ways first, so that none leads along a third part. Until one is found, `length` is what it exceeds.
        queue = [(parts[i].distance(parts[j]), i, j, None) for i, j in near if i < j]
        heapq.heapify(queue)
        while queue:
            length, i, j, along = heapq.heappop(queue)
            if group[i] == group[j]:
                continue
            if along is None:
                longest = min(max(2 * length, 5 * LINK), APART)
                if shortest := way(i, j, longest):
                    heapq.heappush(queue, (shortest[0], i, j, shortest[1]))
                elif longest < APART:
                    heapq.heappush(queue, (longest, i, j, None))
                continue
            group = [group[i] if g == group[j] else g for g in group]
            names = [name for name, metres in along.most_common(3) if metres > SNAP] or [name for name, _ in along.most_common(1)]
            found.append(f"{length:.0f} m along {', '.join(names)}")
        if len(set(group)) == 1:
            return found
        gaps = sorted((a.distance(b), i, j) for i, a in enumerate(parts) for j, b in enumerate(parts[:i]) if group[i] != group[j])
        # A closure must not go unnoticed. One this far from both parts can be on a way between them, mapped or not.
        off = [shapely.distance(self.listed_shut.geometries, part) for part in parts]
        if any((off[i] + off[j] <= max(APART, 2 * length) + 2 * NEAR).any() for length, i, j in gaps):
            return []
        joined = []
        for lines in maps:
            both = [*parts, *pieces(shapely.union_all(lines))]
            near = shapely.STRtree(both).query(both, predicate="dwithin", distance=NEAR).T
            joined.append(groups_of(len(both), [(i, j) for i, j in near if max(i, j) >= len(parts)]))
        for length, i, j in gaps:
            if group[i] == group[j]:
                continue
            here, there = ([k for k, g in enumerate(group) if g == group[x]] for x in (i, j))
            if length <= LINK:
                found.append(f"{length:.0f} m without a known open way")
            elif joined and all({g[k] for k in here}.isdisjoint(g[k] for k in there) for g in joined):
                found.append(f"{length:.0f} m, a gap in both maps")
            else:
                return []
            group = [group[i] if g == group[j] else g for g in group]
        return found

    def _goes_on_outside(self, whole, wanted: set[str], left_out: set[str]) -> bool:
        """Whether the parts of `whole` hang together along the lines that the DNR has for the same trail outside this region."""
        lines = [f["g"] for i in _found(self.dnr_named, wanted) if (f := self.dnr[i])["p"]["GlobalID"] not in left_out]
        beyond = shapely.get_parts(shapely.difference(lines, self.area))
        around = pieces(dissolve([*shapely.get_parts(whole), *(p for p in beyond if not p.is_empty)]))
        return any(all(piece.distance(part) <= GRID for part in pieces(whole)) for piece in around)

    def _unfinished(self, whole, name: str) -> str | None:
        """What the DNR's own map of the whole route of an unfinished trail has here besides `whole`.

        None when that map does not join the parts of `whole`, as then something else is wrong, or when there is no such map.
        """
        path = self.cache / f"{name}.json"
        mapped = _load(path) if path.exists() else []
        parts = pieces(whole)
        lines = [*parts, *(f["g"] for f in mapped)]
        near = shapely.STRtree(lines).query(lines, predicate="dwithin", distance=SNAP).T
        # That two parts are near each other does not join them. Something on the map has to.
        group = groups_of(len(lines), [(i, j) for i, j in near if max(i, j) >= len(parts)])
        if len(set(group[: len(parts)])) > 1:
            return None
        rest = {"of hiking route": [], "of bike route": [], "that are only proposed": []}
        for f in mapped:
            state, kind = (f["p"].get(k) or "" for k in ("IBTStatus", "IBTType"))
            if "Proposed" in state + kind:
                rest["that are only proposed"].append(f["g"])
            elif state == "Existing" and ("Hiking" in kind or "Biking" in kind):  # the others are ferries and spurs
                rest["of hiking route" if "Hiking" in kind else "of bike route"].append(f["g"])
        here = shapely.difference(self.area, whole.buffer(NEAR))
        rest = {what: miles(shapely.intersection(shapely.union_all(lines), here)) for what, lines in rest.items()}
        more = " and ".join(", ".join(f"{x:.0f} mi {what}" for what, x in rest.items() if x >= 0.5).rsplit(", ", 1))
        return "The DNR's map of the whole route joins them" + (f". It also has {more} here" if more else "")

    def run(self) -> list[dict]:
        built, self.gone = [], []
        for h in self.hikes:
            try:
                built.append(self._hike(h))
            except Gone:
                self.gone.append(h["id"])
        shapes, called = {h["id"]: h["_g"] for h in built}, {h["id"]: set(h.get("dnr", [])) for h in self.hikes}
        for h in built:
            h["blind_label"] = label(h["_before_claims"], independent(h["sources"]), h["_shown"], False)
        for claim in self.claims:
            if not set(claim["hikes"]) <= shapes.keys():
                continue
            together = dissolve([p for i in claim["hikes"] for p in shapely.get_parts(shapes[i])])
            form = shape_of(together)
            loop = form.circuit_miles or (form.walk_miles if form.kind in ("loop", "near_loop") else None)
            # The DNR's description of a trail can count what it lists for riders only.
            wanted = set().union(*(called[i] for i in claim["hikes"])) if "record" in claim else set()
            ridden = [f["g"] for names, f in self.ridden if names & wanted and f["p"].get("RecreationSearchTrailID") == claim["record"]]
            ridden = [p for g in (*ridden, together) for p in shapely.get_parts(g)] if ridden else None
            ours, meant = miles(together), [h for h in built if h["id"] in claim["hikes"]]
            issue = claim_issue(claim, ours, loop, ridden and miles(dissolve(ridden)))
            kept = issue and outvoted(claim, ours, [h["blind_label"] for h in meant])
            for h in meant:
                h["published"].append({k: claim[k] for k in ("miles", "measures", "url")} | {"agrees": issue is None})
                if kept:
                    all_of = " for these trails together" if len(meant) > 1 else ""
                    h["remarks"].append(f"The DNR's description says {claim['miles']:g} mi{all_of}. Two maps agree on {ours:.1f} mi")
                elif issue:
                    h["_issues"].append(issue)
        by_hand = {}  # the timber sales that a remark speaks of
        for x in self.told:
            if holds(x, self.timber):
                for h in (h for h in built if h["id"] == x["hike"]):
                    h["remarks"].append(x["remark"])
                    by_hand.setdefault(h["id"], set()).update(x.get("sales", ()))
        self.timber.learn({sale for h in built for sale in self.timber.near(h["_g"])})
        for h in built:
            begun = any(LOGGED.search(x) for x in (*h["access"]["reasons"], *h["access"]["notes"]))
            said, h["_timber"] = self.timber.on(h["_g"], h["trail_miles"], by_hand.get(h["id"], ()), begun)
            h["remarks"] += [said] if said else []
            h["_place"] = self.run_by.of(h["_g"])
            h["remarks"] += self.run_by.says(h["_place"], h["access"]["sections_placed"] is not None)
            mark = digest(h["geometry"], h["access"], h["_sections"], h["_surveyed"], h["_report"])
            sources, shown = independent(h["sources"]), h["_shown"]
            h["confidence"] = label(h["_issues"], sources, shown, (h["id"], mark) in self.reviews)
            h["issues"], h["digest"] = h["_issues"], mark
        self._ways_back(built)
        return built

    def _ways_back(self, hikes: list[dict]) -> None:
        """How to walk back to the start another way, for trails that end elsewhere. It is about the trail, and no part of it."""
        ways = [*zip(self.open_ways, self.paths["road"][0].geometries, strict=True)]
        ways += [(t["tags"], line) for t, line in zip(*self.streets, strict=True) if walkable(t["tags"])]
        public = [to_metres(shapely.from_wkt(p["area"])) for p in self.parks.values() if walkable(p["tags"])]
        ways_back.add(hikes, ways, self.listed_shut.geometries, [*shapely.make_valid(public)], self.terrain, partial(self._follows, careful=True))

    def faults(self, hikes: list[dict]) -> list[str]:
        """Results that cannot be right whatever the sources say. One of these must stop a build."""
        found, defined = [], {h["id"]: h for h in self.hikes}
        shut = [f for f in self.closures if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"]
        for h in hikes:
            access, sections = h["access"], h["_sections"]
            placed, limited = access["sections_placed"], access["status"] in ("closed", "partly_closed", "rerouted")
            if h["circuit_miles"] and h["circuit_miles"] > 2 * h["trail_miles"]:
                found.append(f"{h['id']}: its circuit is longer than walking everything twice")
            if limited != (placed is not None) or (placed and not (sections and all(s["on_route"] for s in sections))):
                found.append(f"{h['id']}: its closed sections do not match its status, {access['status']}")
            if access["closed_miles"] and not any(s["kind"] == "closed" for s in sections):
                found.append(f"{h['id']}: miles are closed, but no section is")
            listed, inside = self._listed(defined[h["id"]], h["_g"]), self._inside(defined[h["id"]], h["_g"])
            if any(listed(f) and inside(f["g"]) for f in shut) and access["status"] not in ("closed", "partly_closed"):
                found.append(f"{h['id']}: the DNR lists a closure that the hike does not show")
        return found

    def _inside(self, h: dict, whole=None):
        """Which lines with the name of a hike are on it, as the name can stand for more than the hike has."""
        if h.get("within_region"):  # a closure in another region says nothing about this part of a long trail
            return self.area.intersects
        if "picture" not in h or "draw" in h:  # then it has all lines with this name
            return lambda line: True
        on, around = whole.buffer(TOUCH, cap_style="flat"), whole.buffer(NEAR)

        def follows(line) -> bool:
            """Another path that only begins or crosses here is seldom this near for so long."""
            exact, near = (max((p.length for p in _lines(shapely.intersection(line, x))), default=0) for x in (on, around))
            return exact > STEP or near > min(3 * NEAR, line.length / 2)

        return follows

    def _listed(self, h: dict, whole):
        """A test for whether the DNR lists a closure for the trail that is `whole`: by its name, unless that is on the wrong line.

        A line that is a part `of` another trail has its closures there. They are here too where this trail runs along such
        lines for more than SNAP, all together: how the DNR cuts its lines into pieces must not hide a closure. That goes only
        for the very line that somebody looked at. One that the DNR has drawn anew since may be on this trail, unless all of
        it runs along those lines, more than APART from this trail, such as on a trail with the same name in another county.
        """
        names, numbers = set(h.get("dnr", [])), {i for x in h.get("leave_out", []) if "of" in x for i in _numbers(x)}
        misnamed = {_drawn(f) for f in self.dnr if f["p"].get("GlobalID") in numbers} if numbers else set()
        shut = {
            _drawn(f): f["g"]
            for f in self.closures
            if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed" and _drawn(f) in misnamed
        }
        strips = [(p, p.buffer(NEAR, cap_style="flat")) for p in shapely.get_parts(whole)] if shut else []
        along = {k: sum(_beside(p, x)[0] for p, near in strips for x in _lines(shapely.intersection(g, near))) for k, g in shut.items()}
        elsewhere = misnamed - ({k for k, metres in along.items() if metres} if sum(along.values()) > SNAP else set())
        theirs = shapely.union_all([f["g"].buffer(NEAR) for f in self.dnr if f["p"].get("GlobalID") in numbers] if numbers else [])

        def listed(f) -> bool:
            if not self._trails(f["p"]) & names or _drawn(f) in elsewhere:
                return False
            return shapely.dwithin(whole, f["g"], APART) or not shapely.covered_by(f["g"], theirs)

        return listed

    def _both_maps(self, whole, official: list[dict], wanted: set[str], named: list[int]) -> list[list]:
        """All that an agency and OpenStreetMap have for a trail, when each alone shows every part under the trail's own name.

        What is not for walkers or left out of the hike counts too: where a map has that, it does not have a gap.
        """
        agency, walked = [f["g"] for f in official], [self.osm_lines[i] for i in named if on_foot(self.osm[i]["tags"])]
        parts = pieces(whole)
        for lines in (agency, walked):
            around = shapely.union_all(shapely.buffer(lines, NEAR)) if lines else shapely.Point()
            if any(shapely.intersection(part, around).length < AGREE * part.length for part in parts):
                return []
        others = self.others_tree.geometries[self.others_tree.query(whole, predicate="dwithin", distance=APART)]
        return [[*agency, *others, *(self.dnr[i]["g"] for i in _found(self.dnr_named, wanted))], [self.osm_lines[i] for i in named]]

    def _as_county(self, mapped, other) -> str | None:
        """The county whose own map shows a trail where `mapped` has it, and not where the agency's rougher line does.

        That line has to go along with what the county shows. Further than ROUGH from it, it may be another part of the trail,
        or in a place that the county's map does not have. And it has to be there instead of the trail. Where another line of
        the agency is nearer to the trail, it is a branch, which counts as if the county showed it too.
        """
        rough = shapely.difference(other, mapped.buffer(NEAR))
        along = [shapely.line_interpolate_point(p, np.arange(0, p.length, STEP)) for p in shapely.get_parts(mapped)]
        nearest = shapely.get_point(shapely.shortest_line(other, np.concatenate(along)), 0)
        branches = shapely.difference(rough, shapely.union_all(shapely.buffer(nearest, STEP))).buffer(TOUCH)
        for name in COUNTIES:
            if tree := self.agencies.get(name):
                near = tree.geometries[np.unique(tree.query(mapped, predicate="dwithin", distance=ROUGH + NEAR))]
                around = shapely.union_all([g.buffer(NEAR) for g in near])
                beside = shapely.covered_by(rough, shapely.intersection(mapped, around).buffer(ROUGH))
                if beside and covered(mapped, near, NEAR) >= AGREE and self._settled(around.union(branches), mapped, other):
                    return name
        return None

    def _settled(self, around, mapped, other) -> bool:
        """Whether a map of the agency shows a trail where `mapped` has it, and not where the `other` source does.

        `around` is where the map shows it, as good as it is. Where the two are so close that it shows both, that speaks against it.
        What is left may be no more than the two could differ by without a map, and not all in one place.
        """
        theirs, ours = _lines(shapely.difference(other, mapped.buffer(NEAR))), _lines(shapely.difference(mapped, other.buffer(NEAR)))
        # A branch can have forks of its own, and the map can lose it for a moment. It is one branch all the same.
        places = []
        for p in (p for g in theirs for p in _lines(shapely.intersection(g, around))):
            near = [place for place in places if place.distance(p) <= LINK]
            places = [place for place in places if place.distance(p) > LINK] + [shapely.union_all([p, *near])]
        against = [miles(place) for place in places]
        missing = sum(miles(p) for g in ours for p in _lines(shapely.difference(g, around)))
        few = max(0.2, (1 - AGREE) * min(miles(mapped), miles(other)))
        return max(against, default=0) <= 0.2 and max(sum(against), missing) <= few

    def _hike(self, h: dict) -> dict:
        wanted, left_out = set(h.get("dnr", [])), {i for x in h.get("leave_out", []) for i in _numbers(x)}
        dnr = [f for i in _found(self.dnr_named, wanted) if (f := self.dnr[i])["p"]["GlobalID"] not in left_out]
        usfs = [f for f in self.usfs if any(fnmatchcase(f["p"]["trail_name"], n) for n in h.get("usfs", []))]
        if h.get("within_region"):
            dnr, usfs = ([f for f in found if self.area.intersects(f["g"])] for found in (dnr, usfs))
        official = dnr or usfs
        called = set(h.get("osm", []))
        named = _found(self.osm_named, called)
        if "near" in h:  # many parks have a "Blue Trail"
            lon, lat, km = h["near"]
            middle = to_metres(shapely.Point(lon, lat))
            named = [i for i in named if self.osm_lines[i].distance(middle) <= km * 1000]
            if "sheet" in h:
                printed = self.sheets[h["sheet"]][1]
                printed = printed.geometries[printed.query(middle, predicate="dwithin", distance=km * 1000)]
                named = self._printed(shapely.STRtree(printed), middle, km * 1000)
        named += self._shared(named, called)
        own_name, not_open, surveyed = named, 0.0, []
        drawn_by_osm = not official or h.get("draw") == "OpenStreetMap"
        if not drawn_by_osm:
            lines = [f["g"] for f in official]
            roads = [f["g"] for f in dnr if (f["p"].get("TrailOnRoad") or "").endswith("Road")] if dnr else None
        elif "park" in h:
            lines, roads = self._park_paths(h["park"]), []
        elif "paths" in h:
            lines, roads = network(h["paths"], self.nameless), []
        elif "through" in h:
            lines, roads, not_open, surveyed = self._through(h)
        else:
            # Private stretches and routes for motor vehicles are left out, even when they carry the name.
            named = [i for i in named if on_foot(self.osm[i]["tags"])]
            lines = [self.osm_lines[i] for i in named if "near" in h or self.area.intersects(self.osm_lines[i])]
            roads = [self.osm_lines[i] for i in named if road(self.osm[i]["tags"])]
        by_hikers = bool(surveyed) and surveys.is_report(self.surveys[h["drawn"]][0])
        on_map, to_fill = [], []  # this trail on a map of the agency, and of that the ways over holes, each with how good it is
        chosen = "picture" in h and "draw" not in h  # out of the agency's lines with this name, which stands for more
        if "picture" in h:
            printed_on, trails = self.pictures[h["picture"]]
            # Which lines a trail takes, the map can only tell from all of it.
            whole_trail = h["trail"] if chosen else h.get("trail")
            for name, found in ((whole_trail, on_map), (h.get("fill"), to_fill)):
                # Each page of a map is as good as its own road crossings.
                found += [(f["g"], max(NEAR, f["p"].get("accuracy", printed_on["accuracy"]))) for f in trails if f["p"]["name"] == name]
                if name and not found:
                    raise ValueError(f"{h['id']}: the map {h['picture']} has no {name}")
            if h.get("draw") != "OpenStreetMap" and not official:
                lines = []  # what OpenStreetMap has under this name is another trail
        on_map += to_fill
        drawing = [g for g, _ in on_map]
        if chosen and lines:
            lines = along_paths(drawing, lines)
            band = shapely.union_all(shapely.buffer(lines, TOUCH, cap_style="flat"))
            dnr, usfs = ([f for f in found if shapely.intersection(f["g"], band).length > STEP] for found in (dnr, usfs))
        if not lines:
            raise Gone(h["id"])
        whole = dissolve([p for g in lines for p in shapely.get_parts(g)])
        own = [] if drawn_by_osm else [i for i in named if on_foot(self.osm[i]["tags"])]
        own = own and (self.osm_lines[own], np.array([bridge(self.osm[i]["tags"]) for i in own], dtype=bool))
        if h.get("within_region"):
            whole = dissolve(shapely.get_parts(shapely.intersection(whole, self.area)))
            if own:  # a bridge is all in the region or left out
                kept = ~own[1] | shapely.covered_by(own[0], self.area)
                paths, bridges = own[0][kept], own[1][kept]
                own = np.where(bridges, paths, shapely.intersection(paths, self.area)), bridges
        mapped, issues, remarks, area = whole, [], [], self.area if h.get("within_region") else None
        whole, links, added = self._linked(mapped, own, area)
        extra = []  # what only OpenStreetMap has
        if own and h.get("draw") == "both":
            whole, new, ways, extra = self._completed(whole, own, area)
            links, added = links + new, added + ways
        whole, new, ways, sketched = self._filled(whole, _continued(to_fill, whole), area)
        links, added, by_map = links + new, [*added, *(way for way, _ in ways)], [*ways, *sketched, *surveyed]
        inside = self._inside(h, whole)
        filled = [way for way, about in zip(added, links, strict=True) if "own" in about]  # holes in the agency's line
        theirs_alone = [*extra, *filled] if extra else []  # no difference, but the parts that `both` is for
        for way in [*added, *extra] if roads is not None else []:
            on = shapely.union_all(self.roads.geometries[self.roads.query(way, predicate="intersects")])
            roads += _lines(shapely.intersection(way, on.buffer(0.01)))
        form, total = shape_of(whole), miles(whole)
        place = next((words for key, words in PLACES.items() if h.get(key)), None)
        if place and form.kind == "disconnected":
            # Several paths of one place, which need not meet.
            remarks.append(f"The {place} form {form.pieces} separate parts, up to {form.gap_m:.0f} m apart")
        elif form.kind == "disconnected" and "whole_route" in h and (rest := self._unfinished(whole, h["whole_route"])):
            remarks.append(f"The trail is in {form.pieces} separate parts here, up to {form.gap_m / 1000:.1f} km apart. {rest}")
        elif form.kind == "disconnected" and area is not None and self._goes_on_outside(whole, wanted, left_out):
            remarks.append(f"The trail is in {form.pieces} separate parts here. Between them it goes on outside this region")
        elif form.kind == "disconnected" and (ways := self._ways_between(whole, self._both_maps(whole, official, wanted, own_name))):
            remarks.append(f"The trail is in {form.pieces} separate parts. Between them: {'; '.join(ways)}")
        elif form.kind == "disconnected":
            issues.append(f"The lines form {form.pieces} separate pieces, up to {form.gap_m:.0f} m apart")

        if not_open:
            issues.append(f"OpenStreetMap says that {max(not_open, 0.1):.1f} mi of this trail is not open to everyone")
        if "through" in h and abs(total - h["miles"]) > max(0.1, h["miles"] * OFFICIAL_SLACK):
            issues.append(f"The way through the chosen points measures {total:.2f} mi, and was {h['miles']:.2f} mi when they were chosen")

        stated = sum((f["p"].get("SegmentLengthMiles") or f["p"].get("gis_miles") or 0) for f in official)
        measured = miles(mapped)
        if not drawn_by_osm and not chosen and not h.get("within_region") and abs(stated - measured) > max(0.1, stated * OFFICIAL_SLACK):
            issues.append(f"The agency states {stated:.2f} mi but its own lines measure {measured:.2f} mi")

        if drawing:
            their_map = printed_by(printed_on)
            if chosen:
                remarks.append(f"Which paths this trail takes is from {their_map}. It may have changed since")
            there, routed = shapely.union_all(drawing), miles(whole)
            apart = [(1 - covered(a, [*shapely.get_parts(b)], LINK)) * miles(a) for a, b in ((there, whole), (whole, there))]
            if "trail" in h and max(apart[0] / miles(there), apart[1] / routed) > 1 - AGREE:
                issues.append(f"{max(apart):.1f} mi of this trail is more than {LINK:.0f} m from where {their_map} draws it")
            if sketched:
                known = f"{sum(miles(way) for way, _ in sketched):.1f} mi of this trail is on no open map"
                issues.append(f"{known}. It is drawn from {their_map}, whose road crossings fit to within {max(good for _, good in sketched):.0f} m")
            if led := sum(miles(way) for way, about in zip(added, links, strict=True) if "map" in about):
                issues.append(f"This trail has a hole of {led:.1f} mi. It follows another mapped path there, as {their_map} shows")

        beside_shut = 0.0
        if by_hikers:
            sketched, drawn = surveyed, sum(miles(g) for g, _ in surveyed)
            issues.append(f"{drawn:.1f} mi of this trail is drawn by TrailGood with the help of hikers' GPS, to within {ceil(surveyed[0][1])} m. OpenStreetMap does not show it there")
            # A path in OpenStreetMap that is private is left out. A line of our own on top of it must not bring it back in silence.
            along = [(g, good) for g, good in surveyed if self._follows(g, self.barred, good, careful=True)]
            if beside_shut := sum(covered(g, self.barred, good) * miles(g) for g, good in along):
                issues.append(f"{max(beside_shut, 0.1):.1f} mi of what hikers helped to draw is along a way that OpenStreetMap says is not open to everyone")
        elif surveyed:
            printed_on, sketched = self.surveys[h["drawn"]][0], surveyed
            shown_by = f"the {printed_on['owner']}'s {printed_on['title']} of {printed_on['dated']}, to within {printed_on['accuracy']} m"
            issues.append(f"OpenStreetMap does not show {sum(miles(g) for g, _ in surveyed):.1f} mi of this trail as a path. It is drawn from {shown_by}")

        agencies = ["Michigan DNR"] * bool(dnr) + ["USDA Forest Service"] * bool(usfs)
        shown, conflict = None, bool(not_open or beside_shut)
        if drawn_by_osm:
            shares = dict.fromkeys(agencies, covered(mapped, [f["g"] for f in official], NEAR)) if official else {}
            around = mapped.buffer(NEAR)
            for name, tree in self.agencies.items():
                lines = tree.geometries[np.unique(tree.query(around))]
                if name not in shares and (share := covered(mapped, lines, NEAR)) > 0.1:
                    shares[name] = share
            # One source must show the trail by itself. Several that each show a part of it do not confirm it.
            only = surveyed and sum(miles(g) for g, _ in surveyed) > 0.99 * total
            drawer = surveys.NAME if by_hikers else printed_on["owner"] if surveyed else None
            sources = [drawer if only else "OpenStreetMap", *sorted(shares, key=shares.get, reverse=True)]
            sources += [surveys.NAME] if by_hikers and not only else []
            shown = max(shares.values(), default=None)
            for owner, tree, millimetre in self.sheets.values():
                # Too coarse to confirm the route, but it does say that a trail goes there.
                if (shown or 0) < AGREE and covered(mapped, tree, millimetre) >= AGREE:
                    remarks.append(f"The {owner}'s map shows a trail along this one, within {millimetre:.0f} m (a millimetre on the map)")
        else:
            sources = agencies
            nearby = np.unique(self.osm_tree.query(mapped.buffer(NEAR)))
            shown = covered(mapped, self.osm_lines[[i for i in nearby if walkable(self.osm[i]["tags"])]], NEAR)
            barred = covered(mapped, self.osm_lines[nearby], NEAR) - shown
            if conflict := barred > 1 - AGREE and barred * measured > 0.2:
                issues.append(f"OpenStreetMap says that {barred * measured:.1f} mi of this trail is not open to everyone")
            # What OpenStreetMap drew is from one source. A link along another trail of the agency can be from both.
            open_paths = self.paths["OpenStreetMap"][0]
            both = [(way, covered(way, open_paths, NEAR)) for way, about in zip(added, links, strict=True) if about["source"] == "agency"]
            shown = (shown * measured + sum(share * miles(way) for way, share in both)) / total
            if shown > 0.1 or extra:
                sources.append("OpenStreetMap")
            if (alone := sum(map(miles, theirs_alone))) >= 0.05:
                remarks.append(f"Only OpenStreetMap shows {alone:.1f} mi of this trail. The agency leaves that part out")
        listed = dict.fromkeys(self.others, 0.0)  # miles of this trail that the DNR lists, but not for walkers
        if same := [p for names, f in self.ridden if names & wanted and not chosen and inside(f["g"]) for p in shapely.get_parts(f["g"])]:
            same = _lines(shapely.difference(dissolve(same), whole.buffer(NEAR)))
            listed["bikes or horses"] = sum(map(miles, same))
        others = [f["g"] for f in official] if drawn_by_osm else [self.osm_lines[i] for i in named]
        if "sheet" in h:
            others = list(printed)
        if h.get("within_region"):
            others = [p for g in others for p in _lines(shapely.intersection(g, self.area))]
        if close := [g for g in others if h.get("draw") == "both" or g.distance(mapped) < 2000]:
            close = shapely.multilinestrings([p for g in close for p in shapely.get_parts(g)])
            known = [*shapely.get_parts(mapped), *theirs_alone]
            stray = 1 - covered(close, known, NEAR)
            if dnr and not drawn_by_osm:
                # The agency knows the rest of the trail, but does not list it for hiking.
                have = [*shapely.get_parts(whole)]
                for users, lines in self.others.items():
                    before = covered(close, have, NEAR)
                    known, have = known + lines, have + lines
                    listed[users] = max(listed[users], (covered(close, have, NEAR) - before) * miles(close))
                    stray = 1 - covered(close, known, NEAR)
            # The ends of a filled hole are near the agency's line, but all of it is OpenStreetMap's.
            hole = 0 if extra else sum(map(miles, filled))
            differ = [x if share > 1 - AGREE and x > 0.2 else 0 for share, x in ((stray, stray * miles(close)), (hole / total, hole))]
            if any(differ):
                has, lacks = ("the agency", "OpenStreetMap") if drawn_by_osm else ("OpenStreetMap", "the agency")
                shows = f"{has[0].upper()}{has[1:]} shows {max(differ):.1f} mi of this trail where {lacks} does not"
                around = shapely.union_all([g.buffer(good) for g, good in on_map])
                # No map says that a trail follows the agency where a hole in the agency's line was filled, or where nobody has
                # looked at the rest of the trail on it.
                if by_hikers:  # nor does any map settle it for a line that we drew ourselves
                    issues.append(f"{has[0].upper()}{has[1:]} shows {max(differ):.1f} mi of this trail where this line does not go")
                elif drawing and "trail" in h and not chosen and not differ[1] and self._settled(around, mapped, close):
                    remarks.append(f"{shows}. This follows {lacks}, as {their_map} does")
                elif drawn_by_osm and (county := self._as_county(mapped, close)):
                    remarks.append(f"{shows}. This follows {lacks}, as {county}'s own map does")
                else:
                    issues.append(shows)

        if shared := [f for f in dnr if "riders" in f["p"]]:
            users = " or ".join(sorted({kind for f in shared for kind in f["p"]["riders"]}))
            if (ridden := covered(whole, [f["g"] for f in shared], NEAR if drawn_by_osm else TOUCH) * total) >= 0.05:
                remarks.append(f"The DNR's map has {ridden:.1f} mi of this trail for {users} only. Its page about the trail lists hiking too")
        for users, more in listed.items():
            if more > 0.2:
                remarks.append(f"The DNR lists {more:.1f} mi more of this trail for {users} only. It is left out")

        # Naming the file is not enough: the way through the points may take none of it.
        if any(about.get("corrects") == h["id"] and not (by_hikers and h["drawn"] == name) for name, (about, _) in self.surveys.items()):
            remarks.append(f"TrailGood has drawn a part of this trail anew with the help of hikers' GPS. It is not in this line yet: {surveys.ABOUT}")

        theirs = [*extra, *(way for way, about in zip(added, links, strict=True) if about["source"] == "OpenStreetMap")]
        about = self._about(h.get("about"))
        told, yearly = told_closed(about["text"]) if about else ([], [])
        theirs = None if drawn_by_osm else theirs
        park = self._park_says(h, whole, TOUCH if drawn_by_osm else NEAR)
        names, listed = None if "through" in h else set(h.get("dnr", [])), self._listed(h, whole)
        access, sections = self._access(whole, total, dnr, usfs, names, listed, added, inside, theirs, told, by_map, park, area)
        access["barred"] = conflict
        access["notes"] += yearly
        access["notes"] += [note for note, lines in self.seasonal.items() if covered(mapped, lines, NEAR) > 0.1]
        result = {
            "id": h["id"],
            "name": h["name"],
            "place": h["place"],
            "shape": form.kind,
            "trail_miles": round(total, 2),
            "walk_miles": None if form.walk_miles is None else round(form.walk_miles, 2),
            "ends_apart_m": form.ends_apart_m,
            "circuit_miles": None if form.circuit_miles is None else round(form.circuit_miles, 2),
            "road_miles": None if roads is None else round(covered(whole, roads, 5.0) * total, 2) if roads else 0.0,
            "climb_ft": None,
            "low_ft": None,
            "high_ft": None,
            "surface": self._surface(dnr),
            "access": access,
            "may_be_private": h.get("may_be_private"),
            "parking": self._parking(whole),
            "dogs": "unknown",
            "about": about,
            "sources": sources,
            "other_source_shows": None if shown is None else round(shown, 3),
            "links": links,
            "from_map": [
                {
                    "map": surveys.NAME if by_hikers else f"{printed_on['owner']}, {printed_on['title']}, {printed_on['dated']}",
                    "url": surveys.ABOUT if by_hikers else printed_on["source"],
                    **({"kind": surveys.KIND} if by_hikers else {}),
                    "accuracy_m": ceil(good),
                    "miles": round(miles(way), 2),
                    "line": shapely.get_coordinates(shapely.set_precision(to_degrees(way), 0.000001)).round(6).tolist(),
                }
                for way, good in sketched
            ],
            "remarks": remarks,
            "published": [],
            "geometry": shapely.set_precision(to_degrees(whole), 0.000001),
            "_g": whole,
            "_walk": None if h.get("within_region") else form.walk,
            "_shown": shown,
            "_sections": sections,
            "_surveyed": to_degrees(shapely.MultiLineString([line for line, _ in surveyed])),
            "_report": f"{h['drawn']} to {float(surveyed[0][1])!r} m" if by_hikers else None,
            "_issues": issues,
            "_before_claims": list(issues),
        }
        heights = [self.terrain.along(p) for p in shapely.get_parts(whole)]
        if all(x is not None for x in heights):
            flat = [v for x in heights for v in x]
            result["low_ft"], result["high_ft"] = (round(f(flat) * FEET) for f in (min, max))
            if form.walk is not None:
                result["climb_ft"] = round(climb(self.terrain.along(form.walk)) * FEET, -1)
        return result

    def _access(self, whole, total: float, dnr: list, usfs: list, names: set | None, listed, links=(), inside=lambda line: True, theirs=None, told=(), by_map=(), park=((), (), ()), area=None) -> tuple[dict, list[dict]]:
        """What the sources say about closures, and where on the route each closure and reroute is.

        `listed` tells which closures the DNR lists for this trail, and `names` is what it calls the trail. That is None for a
        route through chosen points, which has no name there. A notice for a trail that it follows counts for it within NEAR.
        `theirs` are the stretches of `whole` that OpenStreetMap drew, or None when it drew all of it. `told` is what the
        DNR's description says about a closure, which its list may not have. `by_map` are the stretches that go where a map
        shows the trail, each with how good that is: a closure as far from one can be on it. `park` is what `_park_says` found.
        Nothing outside `area` counts, if there is one.
        """

        def on_link(line) -> bool:
            """A link may follow another trail, so a closure that comes this near one counts."""
            return any(line.distance(x) <= SNAP for x in links) or any(
                line.distance(x) <= SNAP or self._follows(x, shapely.STRtree([line]), good, careful=True) for x, good in by_map
            )

        shapely.prepare(whole)

        @cache
        def around():
            """Only drawn when a closure may be near, which few are."""
            outline = whole.buffer(NEAR)
            shapely.prepare(outline)
            return outline

        def on_route(line) -> bool:
            """Whether a closure listed for another trail is on this one, and does not only cross it."""
            # The outline decides. It can be a hair further out than the distance says, so that only rules out the rest.
            if not (shapely.dwithin(whole, line, NEAR + 1) and shapely.intersects(around(), line)):
                return False
            near = shapely.intersection(line, around())
            longest = max((p.length for p in shapely.get_parts(near)), default=0)
            beside = shapely.intersection(whole, line.buffer(NEAR)).length
            return near.length > 0.5 * line.length or beside > 0.5 * whole.length or longest >= BESIDE

        if chosen := names is None:
            strips, followed = [(p, p.buffer(NEAR, cap_style="flat")) for p in shapely.get_parts(whole)], Counter()
            for f in (self.dnr[i] for i in self.dnr_tree.query(whole, predicate="dwithin", distance=NEAR)):
                metres = sum(_beside(p, x)[1] for p, near in strips for x in _lines(shapely.intersection(f["g"], near)))
                followed.update(dict.fromkeys(self._trails(f["p"]) - BLANK, metres))
            names = {name for name, metres in followed.items() if metres > SNAP}  # one that only crosses does not count

            def listed(f) -> bool:
                return bool(self._trails(f["p"]) & names) and shapely.dwithin(whole, f["g"], NEAR)

        shut = [f for f in dnr if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"]
        mine = {f["p"]["OBJECTID"] for f in dnr}
        within = [(x, SNAP) for x in links] + list(by_map)
        beside = self.dnr_tree.query([x for x, _ in within], predicate="dwithin", distance=[d + 1 for _, d in within])[1] if within else []
        others = [f for i in np.unique(beside) if (f := self.dnr[i])["p"]["OBJECTID"] not in mine and on_link(f["g"])]
        shut += [f for f in others if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"]
        rest = []
        for f in self.closures:
            if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed":
                if inside(f["g"]) and (listed(f) or on_route(f["g"])) or on_link(f["g"]):
                    shut.append(f)
                elif shapely.dwithin(whole, f["g"], STEP) and (area is None or area.intersects(f["g"])):
                    rest.append(f)
        shut += on_one_path(whole, rest)
        detours = [f for f in dnr if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "reroute"]
        # The note of a reroute can be about any trail with the name, wherever its line is.
        detours += [f for f in self.reroutes if inside(f["g"]) and (listed(f) or on_route(f["g"]) if chosen else self._trails(f["p"]) & names)]
        lost = [p for p in self.undrawn if self._trails(p) & names.union(*(self._trails(f["p"]) for f in others))]
        lost += [{"OpenClosedStatusNonmotor": "Closed", "PublicComments": sentence} for sentence in told]
        read = ["dnr_closures"] * bool(dnr or shut or detours or lost) + ["dnr_places"] * bool(told) + ([self.park_source] if any(park) else [])
        shut, lost = [*shut, *park[0]], [*lost, *park[1]]
        said = [f["p"] for f in shut + detours] + lost
        notes = sorted({" ".join(p["PublicComments"].split()) for p in said if p.get("PublicComments")}.union(park[2]))
        sections, placed, on, loose = [], not lost, [], []
        # The DNR lists the same segment in its trail layer and its closure layer. One of its two numbers for it does
        # not say so alone, as two layers could number different segments alike.
        every = []
        for listed_as in [("closed", f) for f in shut] + [("reroute", f) for f in detours]:
            again = [k for k, other in enumerate(every) if _same_segment(other, listed_as)]
            every = [x for k, x in enumerate(every) if k not in again] + [listed_as]
        for kind, f in sorted(every, key=lambda x: (x[0], x[1]["p"]["OBJECTID"], x[1]["g"].wkb)):
            found = f["g"] if "placed" in f else along(whole, f["g"])  # some were cut from the route itself
            placed &= found is not None
            line = f["g"] if found is None else found
            if kind == "closed":
                (loose if found is None else on).append(line)
            sections.append(
                {
                    "kind": kind,
                    "status": f["p"]["OpenClosedStatusNonmotor"],
                    "note": " ".join((f["p"].get("PublicComments") or "").split()) or None,
                    "miles": round(miles(line), 2),
                    "on_route": found is not None,
                    "geometry": shapely.set_precision(to_degrees(line), 0.000001),
                }
            )
        # A closure that was placed closes that section. Of one that was not, what counts is where it follows the route:
        # exactly on the agency's lines, as the DNR draws a closure on its own trail, and nearby on OpenStreetMap's.
        nearby = shapely.union_all(shapely.buffer(loose, NEAR))
        if theirs is not None:
            exact = shapely.buffer(loose, 5.0, cap_style="flat")
            nearby = shapely.union_all([*exact, shapely.intersection(nearby, shapely.union_all(shapely.buffer(theirs, TOUCH)))])
        # On a stretch that goes where a map shows the trail, only that: it is as far from a closure as the map is good.
        merged, there = shapely.union_all(_stretches(shapely.union_all(loose))), [x.buffer(TOUCH) for x, _ in by_map]
        nearby = shapely.difference(nearby, shapely.union_all(there))
        unsure = [shapely.intersection(merged.buffer(good, cap_style="flat"), x) for x, (_, good) in zip(there, by_map, strict=True)]
        band = shapely.union_all([nearby, *unsure, *shapely.buffer(on, TOUCH, cap_style="flat")])
        closed = shapely.intersection(whole, band).length / whole.length * total
        seasons = {f["p"].get("hiker_pedestrian_managed") for f in usfs} - {None, "01/01-12/31"}
        if closed >= 0.95 * total:
            status = "closed"
        elif shut or any(closure_kind(p["OpenClosedStatusNonmotor"]) == "closed" for p in lost):
            status = "partly_closed"
        elif detours or lost:
            status = "rerouted"
        else:
            status = "no_closure_listed" if dnr else "unknown"
        access = {
            "status": status,
            "closed_miles": round(closed, 2),
            "sections_placed": placed if sections or lost else None,
            "reasons": sorted({p["OpenClosedStatusNonmotor"] for p in said if closure_kind(p["OpenClosedStatusNonmotor"]) == "closed"}),
            "notes": notes,
            "season": sorted(seasons) or None,
            "as_of": min((self.retrieved[k] for k in read), default=None),
        }
        return access, sections

    def _printed(self, printed, middle, reach: float) -> list[int]:
        """OpenStreetMap's paths around a place that an official map shows too, whatever their names."""
        near = self.osm_tree.query(middle, predicate="dwithin", distance=reach)
        lines = {i: self.osm_lines[i] for i in near if on_foot(self.osm[i]["tags"]) and not road(self.osm[i]["tags"])}
        return [i for i, line in lines.items() if covered(line, printed, NEAR) >= AGREE]

    def _park_paths(self, park: str) -> list:
        """The paths of a park, without scraps that lead nowhere."""
        if park not in self.parks or not walkable(self.parks[park]["tags"]):
            return []
        area = shapely.make_valid(to_metres(shapely.from_wkt(self.parks[park]["area"])))
        lines = park_paths(area, self.osm, self.osm_lines, self.osm_tree)
        if not lines:
            return []
        whole = dissolve(lines)
        kept = shapely.STRtree([p for part in pieces(whole) if part.length >= SCRAP for p in part.geoms])
        # The pieces have their small gaps closed. Only what is mapped is drawn.
        return [p for p in shapely.get_parts(whole) if kept.query(p, predicate="dwithin", distance=TOUCH).size]

    def _through(self, h: dict) -> tuple[list, list, float, list]:
        """The paths of a hike that goes through given points, and which of them are roads, how many miles are not open to everyone, and
        what only a survey shows, with how good that is.

        It keeps off roads unless it says otherwise, and off cycle tracks with a path for walkers beside them. What is in `also_on` it may take whatever it is: a park's drive without
        a name, or a path that OpenStreetMap calls private and the agency does not.
        """
        ways = [(t["tags"], g) for t, g in zip(self.osm, self.osm_lines, strict=True) if on_foot(t["tags"]) and not road(t["tags"])]
        ways = [(tags, g) for tags, g in ways if tags.get("foot") != "use_sidepath"]
        if h.get("on_roads"):
            every = [*zip(self.open_ways, self.paths["road"][0].geometries, strict=True)]
            every += [(t["tags"], g) for t, g in zip(*self.streets, strict=True)]
            ways += [(tags, g) for tags, g in every if street(tags)]
        points = to_metres(shapely.points(h["through"]))
        try:
            if gone := [i for i in h.get("also_on", []) if i not in self.asked]:
                raise through.Lost(f"OpenStreetMap has no way {gone[0]}, or `fetch` has not run since it was added")
            asked = [way for i in h.get("also_on", []) for way in self.asked[i]]
            ways += asked
            mapped = len(ways)
            ours, private = self._drawn_paths(h["id"], h["drawn"]) if "drawn" in h else ([], [])
            ways += ours
            wanted = {g.wkb for _, g in asked}
            near = self.barred.geometries[self.barred.query(shapely.linestrings(shapely.get_coordinates(points)), "dwithin", through.REACH)]
            shut = [*(g for g in near if g.wkb not in wanted), *private]
            found = through.through(shapely.get_coordinates(points), [g for _, g in ways], [bridge(tags) for tags, _ in ways], shut)
        except through.Lost as e:
            print(f"{h['id']}: {e}")
            raise Gone(h["id"]) from e
        roads = [g for i, g in found if road(ways[i][0])]
        surveyed = shapely.get_parts(shapely.line_merge(shapely.MultiLineString([g for i, g in found if i >= mapped])))
        drawn = [(g, self.surveys[h["drawn"]][0]["accuracy"]) for g in surveyed]
        return [g for _, g in found], roads, sum(miles(g) for i, g in found if not walkable(ways[i][0])), drawn

    def _drawn_paths(self, hike: str, name: str) -> tuple[list[tuple[dict, shapely.LineString]], list]:
        """The paths of a file in `surveys/`, and what of them nobody may take.

        What hikers helped to draw is treated like a path of OpenStreetMap: what lies in a private park is private too.
        """
        survey, lines = self.surveys[name]
        if not surveys.is_report(survey):
            return [({"highway": "path"}, f["g"]) for f in lines], []
        paths = [{"tags": {"highway": "path"}, "line": f["geometry"]["coordinates"]} for f in survey["features"]]
        found = [(t["tags"], g) for t, g in zip(*mapped_paths(paths, [*self.parks.values()]), strict=True)]
        if private := [g for tags, g in found if not on_foot(tags)]:
            where = "in a park that OpenStreetMap says is not open to everyone, and is left out"
            print(f"{hike}: {sum(map(miles, private)):.2f} mi of surveys/{name}.geojson is {where}")
        return [(tags, g) for tags, g in found if on_foot(tags)], private

    def _about(self, record: str | None) -> dict | None:
        """The DNR's own description of a trail."""
        if (place := self.places.get(record)) is None:
            return None
        text = description(place)
        return {"text": text, "source": "Michigan DNR"} if text else None

    def _surface(self, dnr: list) -> str | None:
        share = Counter()
        for f in dnr:
            if f["p"].get("SurfaceType") not in BLANK:
                share[f["p"]["SurfaceType"]] += f["g"].length
        return share.most_common(1)[0][0] if share else None

    def _parking(self, whole) -> list[dict]:
        found = self.parking_tree.query(whole, predicate="dwithin", distance=PARKING)
        ranked = sorted(found, key=lambda i: self.parking_tree.geometries[i].distance(whole))
        return [
            {"lon": round(p["lon"], 6), "lat": round(p["lat"], 6), "name": p["name"], "osm": p["id"]}
            for p in (self.parking[i] for i in ranked[:3])
        ]
