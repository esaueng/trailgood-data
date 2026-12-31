"""Propose a hike for every trail the sources have and no hike uses yet.

`python -m trailgood propose` adds entries to hikes/<region>.json. It never changes or removes one, so ids stay the
same and corrections by hand are kept. Every name and place comes from a source; a proposal says nothing about
whether a trail is right, which is what `python -m trailgood build` checks.
"""

import json
import math
import re
from collections import Counter, defaultdict
from fnmatch import fnmatchcase
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import shape

from . import surveys
from .build import (
    BESIDE,
    NEAR,
    TOUCH,
    _lines,
    _load,
    dnr_trails,
    mapped_paths,
    nameless,
    network,
    park_paths,
    shared_by,
    stands_for,
)
from .geometry import METRES_PER_MILE, SNAP, covered, dissolve, groups_of, join, pieces, to_degrees, to_metres
from .osm import informal, on_foot, road
from .sources import LAND
from .sources import MOTOR

MILE = METRES_PER_MILE
SHORT = 0.1 * MILE  # an official trail below this is a connector or a path to a building
NAMED = 0.5 * MILE  # shortest trail that only OpenStreetMap has
IN_PARK = 1.0 * MILE  # the same, in a park that has an entry for all its paths
PATHS = 0.75 * MILE  # fewest paths for a park to get an entry, where side by side paths count once
PARK = (10e4, 25e6)  # m2: smaller is a playground, larger is not one walk
LONG = 15 * MILE  # a trail this long is cut where it leaves the region
SAME = 1500.0  # m: ways of one name this close together are one trail
CROSSES = "Only crosses the edge of this region."  # why a name is skipped, for as long as that is so
NAMELESS = 1.0 * MILE  # shortest network of paths without a name
EDGE = 20.0  # m: how far the outline of public land may be off
SHORE = 800.0  # m: paths this close to a lake are near it
KNOWN = (1e4, 5e8)  # m2: a smaller lake or island means little to people, and a larger one is near half of everything
COVERED = 0.6  # share of a trail that another hike must have for it to be the same ground
MOTORS = re.compile(
    r"\b(orv|atv|ohv|utv|mccct|mcct|motorcycle|motor|motorsport|snowmobile|jeep|hill climb|cycle trail|gap return loop)\b",
    re.IGNORECASE,
)
ROAD = re.compile(
    r"\b(street|avenue|road|drive|lane|court|boulevard|highway|parkway|alley|terrace|plaza|driveway|st|ave|rd|dr|ln|ct|blvd|hwy"
    r"|two.?track|nfs|fs|fr|route|ramp|bridge|sidewalk|crosswalk|bike lane|entrance|exit|track|forest trail t?\d+|u\.?s\.?.?\d+|m.\d+)\b(?! (trail|loop|path))",
    re.IGNORECASE,
)
CODE = re.compile(r"#\s?\d|winter only|^(UP|LP|SPTR|ORV) ?\d+\b|^ORV \w+ Route$", re.IGNORECASE)
# "Platt Road Greenway" and "Dragon Trail - Segment #7" are trails, whatever they follow and however their parts are told apart.
OWN = re.compile(r"\b(trail|path|pathway|loop|greenway|single.?track)s?( connector)?$", re.IGNORECASE)
NEVER = re.compile(r"\btwo.?track|winter only|^(UP|LP|SPTR|ORV) *\d+\b|^forest trail\W*t?\d", re.IGNORECASE)
SMALL = re.compile(
    r"\b(connect\w*|spur|access|cut.?off|cut.?across|short.?cut|bypass|by.pass|unnamed|parking|campsite|portage|boat|beach walk)\b",
    re.IGNORECASE,
)
TRAIL = re.compile(
    r"\b(trails?|paths?|pathway|loop|greenway|grade|nature|walk|hike|pathways|run|boardwalk|riverwalk)\b", re.IGNORECASE
)
SHORTENED = {"Interp": "Interpretive", "Trl": "Trail", "Mgmt": "Management", "Pt": "Point", "Nct": "NCT", "U S": "US"}
# Why paths outside public land may be private. Whoever owns the land may let people walk there, or not.
OWNER_UNKNOWN = "No record that we use shows all of this land as public"
PAVED = {"paved", "asphalt", "chipseal", "concrete", "concrete:lanes", "concrete:plates", "paving_stones", "paving_stones:lanes", "bricks", "sett"}
# Land of a town or county that its record calls a park, but where the paths belong to something else.
NO_PARK = re.compile(r"golf|\bcamp\b|garden|school|cemetery|fairground|\bzoo\b", re.IGNORECASE)
KINDS = re.compile(
    r"^((hiking|nature|foot|main|equestrian|mountain|bike|biking|paved|horse|ski|multi|multiuse|use|and|beach|campground|river|trails?"
    r"|pathway|loop|bicycle|hike|dune|day|north|south|east|west|lake)\s*)+$",
    re.IGNORECASE,
)


def words(text: str) -> list[str]:
    text = text.lower().replace("&", " and ").replace("'", "").replace("’", "")
    return re.findall(r"[a-z0-9]+", text)


def slug(text: str) -> str:
    return "-".join(words(text))


def core(name: str) -> frozenset[str]:
    """What sets a trail's name apart: "Weary Legs" and "Weary Legs Trail" are one."""
    return frozenset(words(name)) - {"trail", "trails", "pathway", "path", "loop", "the"} or frozenset(words(name))


def no_trail(name: str) -> bool:
    """Whether a name on the map is that of a road or a route for motor vehicles, or only a number."""
    if MOTORS.search(name) or NEVER.search(name) or not re.search(r"[A-Za-z]{2}", name):
        return True
    return bool(ROAD.search(name) or CODE.search(name)) and not OWN.search(re.split(r" ?\(| [-–] | ?#", name)[0])


def without_park(name: str, park: str | None) -> str:
    """ "Ludington Lost Lake Trail" in Ludington State Park is the Lost Lake Trail."""
    parts, known = name.split(), {w.removesuffix("s") for w in words(park or "")} | {"state", "park", "sra"}
    if not park or not words(parts[0]) or words(parts[0])[0].removesuffix("s") not in {w.removesuffix("s") for w in words(park)}:
        return name
    while len(parts) > 1 and all(w.removesuffix("s") in known for w in words(parts[0])):
        parts = parts[1:]
    rest = " ".join(parts).strip()
    return name if KINDS.match(rest) or len(words(rest)) < 2 else rest


def titled(name: str) -> str:
    """The Forest Service writes names in capitals."""
    text = re.sub(r"[A-Za-z]+('[A-Za-z]+)?", lambda m: m[0].capitalize(), " ".join(name.split()))
    for short, full in SHORTENED.items():
        text = re.sub(rf"\b{short}\b", full, text)
    return text if TRAIL.search(text) else f"{text} Trail"


def readable(name: str) -> str:
    if site := re.match(r"GEM (\d+) (.+)", name):  # Grouse Enhanced Management site
        return f"{site[2]} Hunter Walking Trails (GEM {site[1]})"
    return re.sub(r"(?<= )(And|To|Of|The|At)(?= )", lambda m: m[0].lower(), " ".join(name.split()))


def _ground(lines) -> float:
    """The length of `lines` where those side by side count once: a labyrinth is no long walk."""
    return shapely.simplify(lines, 1).buffer(NEAR, quad_segs=2, cap_style="flat").area / (2 * NEAR)


def _together(ends: list[tuple]) -> list[list[int]]:
    """Which lines hang together, when each has two `ends`."""
    first, groups = {}, defaultdict(list)
    pairs = [(i, first.setdefault(c, i)) for i, pair in enumerate(ends) for c in pair]
    for i, group in enumerate(groups_of(len(ends), pairs)):
        groups[group].append(i)
    return list(groups.values())


def _ways(ends: list[tuple], lengths: list[float]) -> tuple:
    """The numbers of the two `ends` of each line in a network, and how far it is from any end to any other."""
    number = {c: n for n, c in enumerate(dict.fromkeys(c for pair in ends for c in pair))}
    a, b = np.array([[number[c] for c in pair] for pair in ends]).T
    far = np.where(np.eye(len(number), dtype=bool), 0.0, np.inf)
    np.minimum.at(far, (np.r_[a, b], np.r_[b, a]), np.r_[lengths, lengths])
    for n in range(len(number)):
        far = np.minimum(far, far[:, n, None] + far[n])
    return a, b, far


def _across(ends: list[tuple], lengths: list[float]) -> float:
    """How far apart two places in a network can be, by the shortest way. Each of its lines has two `ends` and a length."""
    a, b, far = _ways(ends, lengths)
    long = np.array(lengths)
    # Two lines and the ways between their ends make a ring. On that, no place is further away than half of it.
    rings = np.minimum(far[a][:, a] + far[b][:, b], far[a][:, b] + far[b][:, a]) + long + long[:, None]
    np.fill_diagonal(rings, long + far[a, b])
    return rings.max() / 2


def _crossing(ends: list[tuple], lengths: list[float], out: set) -> set[int]:
    """Which lines of a network along a motor route can stay, as they are on a short way from one of the ends `out` to another."""
    a, b, far = _ways(ends, lengths)
    leave = [n for c, n in zip((c for pair in ends for c in pair), np.c_[a, b].ravel(), strict=True) if c in out]
    if not leave:
        return set()
    soon = far[:, leave].min(axis=1)
    short, stay = np.flatnonzero(soon[a] + np.array(lengths) + soon[b] < BESIDE).tolist(), set()
    for group in _together([ends[i] for i in short]):
        group = [short[i] for i in group]
        if _across([ends[i] for i in group], [lengths[i] for i in group]) >= BESIDE:
            # Many short ways make a long one. Two lines that lead from one fork away from the route do not.
            group = [i for i in group if lengths[i] < BESIDE / 2 and out & set(ends[i])]
        stay.update(group)
    return stay


def _beside(paths, edge):
    """The ground of those of these paths near a motor route that stay near it for long. `edge` is where near ends."""
    every, cut, crosses = [(p.coords[0], p.coords[-1]) for p in paths], [], []
    for group in _together(every):
        ends, lengths = [every[i] for i in group], [paths[i].length for i in group]
        if _across(ends, lengths) < BESIDE:
            continue
        meet = Counter(c for pair in ends for c in pair)
        stay = _crossing(ends, lengths, {c for c, n in meet.items() if n == 1 and edge.distance(shapely.Point(c)) < TOUCH})
        for n, i in enumerate(group):
            (crosses if n in stay else cut).append(paths[i])
    ground = [shapely.simplify(p, 1).buffer(0.25 * SNAP, cap_style="flat", join_style="bevel") for p in cut]
    return shapely.difference(shapely.union_all(ground), shapely.union_all(shapely.buffer(crosses, 0.15 * SNAP)))


def public_land(cache: Path) -> tuple[shapely.STRtree, shapely.STRtree]:
    """The land that is open to all, and what is closed to most, like golf courses and camps. Both are many areas that overlap.

    Where the DNR has its own land, that goes before what the USGS calls closed, and before the grounds that a state forest
    shares. The USGS gives all of Camp Grayling as closed, but most of it is state forest that the military may use too.
    """
    state, usgs = (json.loads(p.read_text())["features"] if (p := cache / f"{name}.json").exists() else [] for name in LAND)
    state, usgs = ([f for f in found if f["geometry"]] for found in (state, usgs))
    owned, areas = (
        shapely.make_valid(to_metres(shapely.from_geojson([json.dumps(f["geometry"]) for f in found])), method="structure", keep_collapsed=False)
        for found in (state, usgs)
    )
    about = [f["properties"] for f in usgs]
    shut = np.array([p.get("Pub_Access") == "XA" or bool(NO_PARK.search(p.get("Unit_Nm") or "")) for p in about], dtype=bool)
    grounds = json.loads(p.read_text()) if (p := cache / "grounds.json").exists() else []
    outlines = shapely.make_valid(to_metres(shapely.from_wkt([g["shape"] for g in grounds])), method="structure", keep_collapsed=False)
    shared, tree = np.array([g["shared"] for g in grounds], dtype=bool), shapely.STRtree(owned)
    around = np.concatenate([areas[shut], outlines[shared]])
    around = [shapely.difference(a, shapely.union_all(owned[tree.query(a, predicate="intersects")])) for a in around]
    return shapely.STRtree(np.concatenate([owned, areas[~shut]])), shapely.STRtree([*around, *outlines[~shared]])


def _land_of(shape, land: shapely.STRtree):
    return shapely.union_all(land.geometries[land.query(shape, predicate="dwithin", distance=EDGE)])


def _share(outline: str, whole, ways: shapely.STRtree, marked: np.ndarray) -> float:
    """How much of the lines that the build finds in an outline is `marked` ways.

    Asked of the ways themselves, as two of them can run side by side. What is mapped twice counts once, as a hike has it once.
    """
    area = shapely.make_valid(to_metres(shapely.from_wkt(outline)), method="structure", keep_collapsed=False)
    near = ways.query(whole, predicate="dwithin", distance=TOUCH)
    parts, of = shapely.get_parts(shapely.intersection(ways.geometries[near], area), return_index=True)
    found = shapely.dwithin(parts, whole, TOUCH)
    return shapely.union_all(parts[found & marked[near][of]]).length / shapely.union_all(parts[found]).length


def direction(start, end) -> str:
    """Where `end` is as seen from `start`: north, northeast, east and so on."""
    a, b = to_degrees(start), to_degrees(end)
    east = (b.x - a.x) * math.cos(math.radians(a.y))
    winds = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
    return winds[round(math.degrees(math.atan2(east, b.y - a.y)) / 45) % 8]


class Region:
    def __init__(self, root: Path, name: str):
        self.id, self.path = name, root / "hikes" / f"{name}.json"
        info = json.loads((root / "regions" / f"{name}.json").read_text())
        osm = json.loads((root / ".cache" / name / "osm.json").read_text())
        self.name = info["name"]
        box = shapely.box(*info["bbox"])
        self.counties = {c: to_metres(shapely.intersection(shapely.from_wkt(w), box)) for c, w in osm["counties"].items()}
        self.area = shapely.union_all(list(self.counties.values()))
        # Only for asking whether something is in the region, which a county line to the metre would make slow.
        self.area = shapely.simplify(self.area, 20)
        self.counties = {c: shapely.simplify(a, 20) for c, a in self.counties.items()}
        shapely.prepare(self.area)
        self.routes, self.parks = osm["routes"], osm["parks"]
        self.osm, self.lines = mapped_paths(osm["trails"], self.parks)
        self.outlines = shapely.make_valid(to_metres(np.array([shapely.from_wkt(p["area"]) for p in self.parks], dtype=object)))
        shapely.prepare(self.outlines)
        self.outline_tree = shapely.STRtree(self.outlines)
        self.body = {"hikes": [], "skipped": {"osm": {}, "dnr": {}, "usfs": {}}}
        if self.path.exists():
            self.body = json.loads(self.path.read_text())

    def place(self, name: str, lines) -> str:
        """The smallest named park with most of a trail in it, or the county."""
        whole = shapely.multilinestrings([p for g in lines for p in shapely.get_parts(g)])
        inside = [
            (self.outlines[i].area, self.parks[i]["tags"]["name"])
            for i in self.outline_tree.query(whole, predicate="intersects")
            if shapely.intersection(whole, self.outlines[i]).length > 0.5 * whole.length
        ]
        # A park can hold a wilderness, but people know the park.
        whole_park = [i for i in inside if re.search(r"National (Park|Lakeshore)$", i[1])]
        inside = [i for i in whole_park or inside if core(i[1]) != core(name)]
        return min(inside)[1].strip() if inside else self.county(whole)

    def county(self, whole) -> str:
        shares = {c: shapely.intersection(whole, a).length for c, a in self.counties.items()}
        return f"{max(shares, key=shares.get)} County"


class Proposals:
    def __init__(self, root: Path):
        cache, self.maps = root / ".cache", root / "maps"
        self.regions = [Region(root, p.stem) for p in sorted((root / "regions").glob("*.json"))]
        self.dnr = dnr_trails(cache)
        self.usfs = [
            f for f in _load(cache / "usfs_trails.json") if f["p"]["trail_type"] == "TERRA" and f["p"]["terra_motorized"] != "Y"
        ]
        walked = {f["p"]["GlobalID"] for f in self.dnr}
        motors = [f for name in MOTOR for f in _load(cache / f"dnr_{name}.json") if f["p"]["GlobalID"] not in walked]
        motors += [f for f in _load(cache / "usfs_trails.json") if f["p"]["terra_motorized"] == "Y"]
        self.motors = shapely.STRtree([f["g"] for f in motors])
        self.dnr_tree = shapely.STRtree([f["g"] for f in self.dnr])
        self.stands_for = stands_for({f["p"]["HikingName"] for f in self.dnr if f["p"]["HikingName"]}) | {None: set()}
        parks = json.loads((cache / "dnr_parks.json").read_text())["features"]
        self.parks = [(f["properties"]["Facility"], shapely.make_valid(to_metres(shape(f["geometry"])))) for f in parks]
        self.park_tree = shapely.STRtree([a for _, a in self.parks])
        places = json.loads((cache / "dnr_places.json").read_text())["features"]
        self.about = {
            slug(p["Title"]): p["ID"]
            for p in (f["properties"] for f in places)
            if "trail" in (p["LocationTypeTags"] or "").lower()
        }
        self.land, self.closed = public_land(cache)
        marks = json.loads((cache / "landmarks.json").read_text()) if (cache / "landmarks.json").exists() else []
        shapes = shapely.make_valid(to_metres(shapely.from_wkt(np.array([m["shape"] for m in marks], dtype=object))))
        kept = [
            (m["name"], m["kind"], g)
            for m, g in zip(marks, shapes, strict=True)
            if (m["kind"] not in ("lake", "island") or KNOWN[0] <= g.area <= KNOWN[1]) and "Township" not in m["name"]
        ]
        self.marks, self.mark_tree = kept, shapely.STRtree([g for *_, g in kept])
        self.ids = {h["id"] for r in self.regions for h in r.body["hikes"]}
        self.said: list[str] = []
        self.reports = {name: _load(root / "surveys" / f"{name}.geojson") for name, about in surveys.read(root).items() if surveys.is_report(about)}

    def run(self) -> list[str]:
        self.official("dnr")
        self.official("usfs")
        taken = [self.mapped(region) for region in self.regions]
        for region, lines in zip(self.regions, taken, strict=True):
            self.unnamed(region, lines)
            region.body["hikes"].sort(key=lambda h: h["id"])
        self.said += [said for region in self.regions for h in region.body["hikes"] if (said := self._on_other_land(h))]
        return self.said

    def add(self, region: Region, name: str, place: str, **more) -> dict:
        base = slug(name)
        options = [base, f"{base}-{slug(place)}", *(f"{base}-{slug(place)}-{n}" for n in range(2, 99))]
        hike = {"id": next(i for i in options if i not in self.ids), "name": name, "place": place}
        hike |= {k: v for k, v in more.items() if v}
        self.ids.add(hike["id"])
        region.body["hikes"].append(hike)
        return hike

    # Trails of an agency

    def _on_other_land(self, h: dict) -> str | None:
        """What is wrong when a hike says that a line of ours is on public land, and the records do not show that for all of it.

        They are the same that decide about paths of OpenStreetMap without a name, and land that is closed to most does not count.
        """
        if "public_land" not in h or h.get("drawn") not in self.reports:
            return None
        whole = shapely.union_all([f["g"] for f in self.reports[h["drawn"]]])
        off = shapely.difference(whole, shapely.difference(_land_of(whole, self.land).buffer(EDGE), _land_of(whole, self.closed))).length
        if off <= TOUCH:
            return None
        return f"{h['id']}: no record that we use shows {max(off / MILE, 0.01):.2f} mi of surveys/{h['drawn']}.geojson as public. Say `may_be_private` instead of `public_land`"

    def official(self, key: str) -> None:
        """One hike for every official name that no hike uses and nobody chose to skip."""
        used = {n for r in self.regions for h in r.body["hikes"] if not h.get("within_region") for n in h.get(key, [])}
        used |= {n for r in self.regions for n, why in r.body["skipped"].get(key, {}).items() if why != CROSSES}
        split = {(r.id, n) for r in self.regions for h in r.body["hikes"] if h.get("within_region") for n in h.get(key, [])}
        groups = defaultdict(lambda: ([], set()))
        for f in self.dnr if key == "dnr" else self.usfs:
            for name in self.stands_for[f["p"]["HikingName"]] if key == "dnr" else [f["p"]["trail_name"]]:
                if name not in ("-1", None) and not any(fnmatchcase(name, u) for u in used):
                    lines, names = groups[slug(name)]
                    lines.append(f)
                    names.add(name)
        for features, names in groups.values():
            self._official(key, features, sorted(names), split)

    def _official(self, key: str, features: list[dict], names: list[str], split: set) -> None:
        lines = [f["g"] for f in features]
        whole = shapely.multilinestrings([p for g in lines for p in shapely.get_parts(g)])
        name = min(names, key=lambda n: (n != n.strip(), n)).strip()
        shares = {r: shapely.intersection(whole, r.area).length for r in self.regions if r.area.intersects(whole)}
        if not shares:
            return
        home = max(shares, key=shares.get)
        has_part = {r.id for r in self.regions if any((r.id, n) in split for n in names)}
        if has_part:
            self._in_parts(key, names, shares, has_part)
            return
        if whole.length < SHORT:
            home.body["skipped"][key] |= dict.fromkeys(names, "Shorter than a tenth of a mile.")
            return
        if (
            why := self._not_a_hike(name, lines)
            if key == "usfs"
            else "The name is a route number or a code."
            if CODE.search(name)
            else None
        ):
            home.body["skipped"][key] |= dict.fromkeys(names, why)
            return
        if whole.length > LONG and whole.length - shares[home] > MILE:
            self._in_parts(key, names, shares, has_part)
            return
        park = self._park(whole)
        if key == "dnr":
            title = readable(without_park(name, park))
            place = park if park and core(park) != core(name) else self._dnr_place(features, home, whole)
        else:
            title, place = titled(name), self._forest(features[0]["p"])
        record = self.about.get(slug(name)) if key == "dnr" else None
        pages = {f["p"]["RecreationSearchTrailID"] for f in features if "riders" in f["p"]}
        if not record and len(pages) == 1:  # the page that lists hiking there
            record = pages.pop()
        self.add(home, title, place, **{key: names}, **self._same_in_osm(home, title, lines), about=record)

    def _in_parts(self, key: str, names: list[str], shares: dict[Region, float], has_part: set[str]) -> None:
        """A hike in each region that has some of the trail and no part of it yet."""
        name = min(names, key=lambda n: (n != n.strip(), n)).strip()
        title = titled(name) if key == "usfs" else readable(name)
        for r, length in shares.items():
            if r.id in has_part:
                continue
            if length <= 0.25 * MILE:
                r.body["skipped"][key] |= dict.fromkeys(names, CROSSES)
                continue
            for n in names:  # it may have been shorter here before
                r.body["skipped"][key].pop(n, None)
            hike = self.add(
                r, f"{title} ({r.name.split(' (')[0]} part)", "Long-distance trail", within_region=True, **{key: names}
            )
            hike["id"] = self._part_id(title, r)

    def _park(self, whole) -> str | None:
        near = [i for i in self.park_tree.query(whole, predicate="intersects")]
        return next(
            (self.parks[i][0] for i in near if shapely.intersection(whole, self.parks[i][1]).length > 0.5 * whole.length), None
        )

    def _part_id(self, title: str, region: Region) -> str:
        found = f"{slug(title)}-{region.id}"
        self.ids.add(found)
        return found

    def _not_a_hike(self, name: str, lines: list) -> str | None:
        if MOTORS.search(name):
            return "A route for motor vehicles."
        if re.match(r"NFST-?T?\d", name):
            return "A numbered path without a name."
        if SMALL.search(name) and sum(g.length for g in lines) < 0.5 * MILE:
            return "A connector, portage or access path under half a mile."
        if covered(shapely.multilinestrings([p for g in lines for p in shapely.get_parts(g)]), self.dnr_tree, NEAR) > 0.7:
            return "The DNR has this trail under its own name."
        return None

    @staticmethod
    def _dnr_place(features: list[dict], region: Region, whole) -> str:
        kinds = {f["p"].get("TrailSiteType") for f in features}
        name = features[0]["p"]["HikingName"]
        kind = (
            "State forest"
            if "State Forest Pathway" in kinds
            else "State trail"
            if kinds & {"State Trail", "Linear State Park Trail"}
            else None
        )
        return f"{kind}, {region.county(whole)}" if kind else region.place(name, [whole])

    @staticmethod
    def _forest(p: dict) -> str:
        district = p.get("admin_org") or ""
        if district.startswith("0904"):  # one forest on paper, two on the ground
            return "Huron National Forest" if district[-2:] in ("05", "06") else "Manistee National Forest"
        return {"0907": "Ottawa National Forest", "0910": "Hiawatha National Forest"}[district[:4]]

    def _same_in_osm(self, region: Region, title: str, lines: list) -> dict:
        """The OpenStreetMap name of an official trail, so that the build can compare the whole of both."""
        ground = shapely.union_all(lines).buffer(NEAR)
        shapely.prepare(ground)
        found = defaultdict(float)
        for i in np.flatnonzero(shapely.intersects(ground, region.lines)):
            if name := region.osm[i]["tags"].get("name"):
                found[name] += shapely.intersection(region.lines[i], ground).length
        names = [n for n, length in found.items() if length > 0.5 * SHORT and core(n) == core(title)]
        if not names:
            return {}
        middle = shapely.shortest_line(shapely.union_all(lines), shapely.union_all(lines).centroid).coords[0]
        reach = max(shapely.Point(middle).distance(shapely.Point(c)) for g in lines for c in shapely.get_coordinates(g)) + SAME
        return {"osm": sorted(names), "near": self._near(middle, reach)}

    # Trails that only OpenStreetMap has

    @staticmethod
    def _near(middle, reach: float) -> list[float]:
        """The next tenth of a kilometre beyond `reach`, and at least 10 m, as rounding moves the middle by up to 7 m."""
        at = to_degrees(shapely.Point(middle))
        return [round(at.x, 4), round(at.y, 4), math.ceil(reach / 100 + 0.1) / 10]

    def mapped(self, region: Region) -> list:
        """Adds these trails and parks. Returns the lines that a hike has now."""
        taken = self._taken(region)
        found = [c for name, ways in self._names(region).items() for c in self._clusters(region, name, ways)]
        found.sort(key=lambda c: -c[2].length)
        listed = defaultdict(list)  # trails that are hikes already, by name: where they are
        for h in region.body["hikes"]:
            if "near" in h:
                lon, lat, km = h["near"]
                for n in h.get("osm", []):
                    listed[n].append((to_metres(shapely.Point(lon, lat)), km * 1000))
        chosen, parks, tree = [], self._parks(region), shapely.STRtree(taken)
        known = self._official_names(region)
        inside = shapely.union_all([region.outlines[i] for i in parks]) if parks else shapely.Point()
        shapely.prepare(inside)
        for name, ways, whole, near in found:
            if any(whole.distance(point) <= reach for point, reach in listed[name]):
                chosen.append((name, whole))
                continue
            if any(n in shared_by(name) and whole.distance(g) <= SNAP for n, _, g, _ in found):
                continue  # a stretch that several trails share is part of each
            least = IN_PARK if shapely.intersection(whole, inside).length > 0.5 * whole.length else NAMED
            if SMALL.search(name):
                least = max(least, 2 * MILE)
            if whole.length < least or covered(whole, tree, NEAR) > COVERED:
                continue
            if covered(whole, self.motors, NEAR) > COVERED or any(
                core(n) == core(name) and whole.distance(g) < 500 for n, g in known
            ):
                continue
            twins = [
                g
                for n, g in chosen
                if whole.distance(g) < NEAR and covered(whole, shapely.get_parts(g), NEAR) > 0.9 and whole.length > 0.8 * g.length
            ]
            if twins:
                continue
            chosen.append((name, whole))
            place = self._park(whole) or region.place(name, [whole])
            self.add(region, " ".join(name.strip(" \\").split()), place, osm=[name], near=near)
        lines = [*taken, *(p for _, g in chosen for p in shapely.get_parts(g))]
        known = {h["park"] for h in region.body["hikes"] if "park" in h}
        for i, paths in parks.items():
            left = 1 - covered(paths, lines, NEAR) if lines else 1
            if region.parks[i]["id"] not in known and left * _ground(paths) > PATHS and left > 0.4:
                name = region.parks[i]["tags"]["name"].strip()
                title = name if re.search(r"\b(trails?|pathways?)$", name, re.IGNORECASE) else f"{name} trails"
                self.add(region, title, region.county(paths), park=region.parks[i]["id"])
        return lines

    # Paths without a name

    def unnamed(self, region: Region, lines: list) -> None:
        """Networks of paths that have no name. `lines` is what hikes with a name have.

        Those on land that is open to all come first. Then trails on any other land, which may be private. That leaves out
        paved walks around homes and shops, and the grounds of schools, camps and golf courses. A hike keeps the outline
        around its paths, and the build looks up what is in it. So the land is needed only here.
        """
        kept = nameless(region.osm, {w for r in region.routes if r["name"] for w in r["ways"]})
        ways, tags = shapely.STRtree(region.lines[kept]), [region.osm[i]["tags"] for i in kept]
        trails = [t["highway"] in ("path", "bridleway") and t.get("surface") not in PAVED for t in tags]
        lines = [*lines, *(p for h in region.body["hikes"] if "paths" in h for p in network(h["paths"], ways))]
        # A park can lie on the border, and belongs to one region.
        known, every = {h["park"] for r in self.regions for h in r.body["hikes"] if "park" in h}, shapely.STRtree(region.lines)
        for area in (region.outlines[i] for i, p in enumerate(region.parks) if p["id"] in known):
            lines += park_paths(area, region.osm, region.lines, every)
        for h in region.body["hikes"]:
            if "sheet" in h:
                lon, lat, km = h["near"]
                middle, printed = to_metres(shapely.Point(lon, lat)), _load(self.maps / f"{h['sheet']}.geojson")
                lines += [p for f in printed if f["g"].dwithin(middle, km * 1000) for p in shapely.get_parts(f["g"])]
        self._add_networks(region, ways, lines, self.land)
        self._add_networks(region, ways, lines, shapely.STRtree([region.area.buffer(LONG)]), np.array(trails, dtype=bool))

    def _add_networks(self, region: Region, ways: shapely.STRtree, lines: list, land: shapely.STRtree, trails=None) -> None:
        """Adds the networks on this land. `trails` marks some of the ways: then only networks of which half or more are such,
        as they may be private.
        """
        found = []
        for part, shut in self._on_land(region, ways, land):
            for wide in (None, 2 * EDGE, 0.8 * SNAP):  # the last is too narrow for any other path
                outline, whole = self._outline(part, shut, wide, ways, land)
                if shapely.difference(part, whole.buffer(2 * TOUCH)).length < 0.1 * part.length:
                    break
            else:
                continue
            # Along the edge of the land, a path or the edge may be drawn a bit off. Most of it must be on the land.
            if shapely.intersection(whole, _land_of(whole, land)).length <= 0.5 * whole.length:
                continue
            if trails is None or _share(outline, whole, ways, trails) >= 0.5:
                found.append((whole, outline))
        used = {h["name"] for h in region.body["hikes"]}
        for whole, outline in sorted(found, key=lambda f: -f[0].length):
            left = 1 - covered(whole, lines, NEAR)
            if left <= 0.4 or left * _ground(whole) <= NAMELESS:
                continue
            name, place = self._called(region, whole, used)
            used.add(name)
            if name not in region.body["skipped"]["osm"]:
                self.add(region, name, place, may_be_private=OWNER_UNKNOWN if trails is not None else None, paths=outline)
                lines.extend(shapely.get_parts(whole))

    def _on_land(self, region: Region, ways: shapely.STRtree, land: shapely.STRtree) -> list[tuple]:
        """The networks of these ways that are long enough, and what was cut out of each: closed land and ground of motor routes.

        Each is cut where the land ends too.
        """
        # Asking each area for its paths is much faster than asking each path for its areas.
        lines = ways.geometries[np.unique(ways.query(land.geometries, predicate="dwithin", distance=EDGE)[1])]
        pairs = shapely.STRtree(lines).query(lines, predicate="dwithin", distance=SNAP).T
        groups, found = defaultdict(list), []
        for group, line in zip(groups_of(len(lines), pairs), lines, strict=True):
            groups[group].append(line)
        for group in groups.values():
            whole = shapely.union_all(group)
            if whole.length < NAMELESS or not region.area.intersects(whole):
                continue
            shut = shapely.union(self._ridden(whole), self._forbidden(whole))
            inside = _lines(shapely.difference(shapely.intersection(whole, _land_of(whole, land).buffer(EDGE)), shut))
            for part in pieces(dissolve(inside)) if inside else []:
                middle = shapely.shortest_line(part, part.centroid).coords[0]
                if part.length >= NAMELESS and region.area.intersects(shapely.Point(middle)):
                    found.append((part, shut))
        return found

    def _forbidden(self, lines):
        """The closed land near these lines, a bit wider, so that no rounding of an outline reaches into it.

        Where a line goes into it, more is cut off. Otherwise its ends on both sides of a strip or a corner would be close
        enough to count as joined.
        """
        closed = _land_of(lines, self.closed)
        return shapely.union(closed.buffer(2 * TOUCH), shapely.intersection(lines, closed).buffer(SNAP / 2 + 2 * TOUCH))

    def _ridden(self, lines):
        """The ground where these lines stay close to a route for motor vehicles for long, and do not only cross it."""
        band = shapely.union_all(shapely.buffer(self.motors.geometries[self.motors.query(lines, predicate="dwithin", distance=NEAR)], NEAR))
        # With the smallest specks, as one may hold a stretch together.
        near = [p for p in shapely.get_parts(shapely.intersection(join(lines), band)) if p.geom_type == "LineString" and p.length > 0]
        if not near:
            return shapely.Polygon()
        # Paths that come close to each other where they leave the route hang together too. But that can also look like
        # a short cut, and make a stretch seem shorter than it is. So both count.
        both = shapely.multilinestrings(near), join(shapely.multilinestrings(near))
        return shapely.union_all([_beside(shapely.get_parts(shapely.line_merge(net)), shapely.boundary(band)) for net in both])

    def _outline(self, part, shut, wide: float | None, ways: shapely.STRtree, land: shapely.STRtree) -> tuple:
        """An area around these lines as it is saved, without private land and what is `shut`, and what the build finds in it.

        It has few corners, or keeps as close as `wide` to the lines.
        """
        around = part if wide else shapely.concave_hull(shapely.segmentize(part, 50), ratio=0.3)
        around = around.buffer(wide or 2 * EDGE, quad_segs=2)
        area = shapely.intersection(around, _land_of(around, land).buffer(EDGE))
        area = shapely.simplify(area, (wide or 2 * EDGE) / 8)
        for _ in range(5):  # once, but for a path that comes into the area only with its outline
            area = shapely.get_parts(shapely.difference(area, shut))
            area = shapely.union_all([p for p in area if p.geom_type == "Polygon" and p.intersects(part)])
            text = shapely.to_wkt(shapely.set_precision(to_degrees(area), 1e-5), rounding_precision=5)
            whole = shapely.MultiLineString(network(text, ways))
            if whole.is_empty:
                break
            shut = self._ridden(whole)
            if shapely.intersection(whole, shut).length < SNAP:  # what rounding leaves at a crossing
                return text, whole
        return "", shapely.MultiLineString()

    def _called(self, region: Region, whole, used: set[str]) -> tuple[str, str]:
        """A name for paths that have none, after the park they are in or what is near, and the place."""
        place = self._park(whole) or region.place("", [whole])
        county = region.county(whole)
        small = [
            region.outlines[i].area <= PARK[1]
            for i in region.outline_tree.query(whole, predicate="intersects")
            if region.parks[i]["tags"]["name"].strip() == place
        ]
        if any(small) and (name := f"Paths in {place}") not in used:
            return name, county
        near = [self.marks[i] for i in self.mark_tree.query(whole, predicate="dwithin", distance=20 * MILE)]
        near = sorted(((g.distance(whole), name, kind, g) for name, kind, g in near), key=lambda m: m[:3])
        middle = whole.centroid
        sights = [m for m in near if m[2] in ("lake", "peak", "cape") and m[0] <= SHORE]
        islands = [(name, g) for _, name, kind, g in near if kind == "island" and g.covers(middle)]
        near = [m for m in near if m[2] != "island"]
        on_land = place
        for name, _ in islands[:1]:  # which may take a boat
            place = f"{name}, {place}"
        for _, name, _, _ in sights:
            if (name := f"Paths near {name}") not in used:
                return name, place
        for name, g in islands:
            for option in (f"Paths on {name}", f"Paths in the {direction(g.centroid, middle)} of {name}"):
                if option not in used:
                    return option, on_land
        for far, name, _, g in [*sights, *(m for m in near if m[2] not in ("lake", "peak", "cape"))]:
            wind = direction(g.centroid, middle)
            where = f"{wind} of" if far <= SHORE else f"{max(1, round(far / MILE))} mile{'s' * (far >= 1.5 * MILE)} {wind} of"
            options = [f"Paths near {name}"] * (far <= 1.5 * MILE) + [f"Paths {where} {name}"]
            for option in options:
                if option not in used:
                    return option, place
        options = (f"Paths in {county}", *(f"Paths in {county} ({n})" for n in range(2, 999)))
        return next(name for name in options if name not in used), place

    def _official_names(self, region: Region) -> list[tuple]:
        """The agencies' trails here. A mapped trail of the same name beside one is that trail, however it is drawn."""
        found = []
        for h in region.body["hikes"]:
            lines = [f["g"] for f in self.dnr if self.stands_for[f["p"]["HikingName"]] & set(h.get("dnr", []))]
            lines += [f["g"] for f in self.usfs if any(fnmatchcase(f["p"]["trail_name"], n) for n in h.get("usfs", []))]
            if lines:
                found.append((h["name"], shapely.union_all(lines)))
        return found

    def _taken(self, region: Region) -> list:
        """Official lines that a hike in any region uses."""
        used = {k: {n for r in self.regions for h in r.body["hikes"] for n in h.get(k, [])} for k in ("dnr", "usfs")}
        lines = [f["g"] for f in self.dnr if self.stands_for[f["p"]["HikingName"]] & used["dnr"]]
        lines += [f["g"] for f in self.usfs if any(fnmatchcase(f["p"]["trail_name"], n) for n in used["usfs"])]
        plain = {n for h in region.body["hikes"] if "near" not in h and "park" not in h for n in h.get("osm", [])}
        lines += [g for t, g in zip(region.osm, region.lines, strict=True) if t["tags"].get("name") in plain]
        near = shapely.dwithin(region.area, lines, 5000)
        return [p for g, close in zip(lines, near, strict=True) if close for p in shapely.get_parts(g)]

    def _names(self, region: Region) -> dict[str, list[int]]:
        number = defaultdict(set)  # one way can be in several parts
        names = defaultdict(set)
        for i, t in enumerate(region.osm):
            number[t["id"]].add(i)
            if name := t["tags"].get("name"):
                names[name].add(i)
        for r in region.routes:
            if r["name"]:
                names[r["name"]] |= {i for w in r["ways"] if w in number for i in number[w]}
        kept, skipped = {}, region.body["skipped"].get("osm", {})
        listed = {n for h in region.body["hikes"] for n in h.get("osm", [])}  # stays, whatever the rules are today
        for name, ways in names.items():
            if name in skipped:
                continue
            ways = [i for i in ways if on_foot(region.osm[i]["tags"])]
            if name in listed and ways:
                kept[name] = sorted(ways)
                continue
            if no_trail(name):
                continue
            # In much of the north, "Trail" is what a forest road is called.
            tags = {i: region.osm[i]["tags"] for i in ways}
            other = [i for i, t in tags.items() if t.get("highway") == "track" or road(t) or informal(t)]
            if ways and sum(region.lines[i].length for i in other) < 0.5 * sum(region.lines[i].length for i in ways):
                kept[name] = sorted(ways)
        return kept

    def _clusters(self, region: Region, name: str, ways: list[int]) -> list[tuple]:
        """Separate trails of one name, each as (name, ways, lines, near)."""
        lines = region.lines[ways]
        group = list(range(len(ways)))
        for a, b in shapely.STRtree(lines).query(lines, predicate="dwithin", distance=SAME).T:
            if group[a] != group[b]:
                group = [group[a] if g == group[b] else g for g in group]
        found = []
        for g in sorted(set(group)):
            mine = [w for w, x in zip(ways, group, strict=True) if x == g]
            whole = dissolve(region.lines[mine])
            middle = shapely.shortest_line(whole, whole.centroid).coords[0]
            if not region.area.intersects(shapely.Point(middle)):
                continue
            reach = max(region.lines[w].distance(shapely.Point(middle)) for w in mine)
            found.append((name, mine, whole, self._near(middle, reach)))
        return found

    def _parks(self, region: Region) -> dict[int, shapely.Geometry]:
        """Parks with enough paths of their own to be worth an entry."""
        tree, found = shapely.STRtree(region.lines), {}
        for i, park in enumerate(region.parks):
            area = region.outlines[i]
            if not PARK[0] <= area.area <= PARK[1] or park["tags"].get("access") in ("private", "no", "customers"):
                continue
            if not region.area.intersects(area.representative_point()):
                continue
            paths = park_paths(area, region.osm, region.lines, tree)
            if paths and _ground(whole := dissolve(paths)) > PATHS:
                found[i] = whole
        # A park and a reserve can be the same land under two names, and one can lie in the other.
        for i in sorted(found, key=lambda i: region.outlines[i].area):
            others = [j for j in region.outline_tree.query(region.outlines[i]) if j != i and j in found]
            if any(covered(found[i], shapely.get_parts(found[j]), NEAR) > 0.8 for j in others):
                del found[i]
        return found


def update_all(root: Path) -> list[str]:
    found = Proposals(root)
    before = {r.id: len(r.body["hikes"]) for r in found.regions}
    found.run()
    for r in found.regions:
        write(r.path, r.body)
        for kind in ("claims", "reviews"):
            path = root / kind / r.path.name
            if not path.exists():
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps({kind: []}) + "\n")
    return [f"{r.id}: {len(r.body['hikes'])} hikes, {len(r.body['hikes']) - before[r.id]} of them new" for r in found.regions] + found.said


def write(path: Path, body: dict) -> None:
    """One hike to a line, so that a change to one is a change to one line."""

    def listed(items: list[str], end: str) -> str:
        return ",\n".join(items) + end

    hikes = listed([f"    {json.dumps(h, ensure_ascii=False)}" for h in body["hikes"]], "\n  ],\n") if body["hikes"] else "  ],\n"
    skipped = []
    for key, names in body["skipped"].items():
        lines = [
            f"      {json.dumps(n, ensure_ascii=False)}: {json.dumps(why, ensure_ascii=False)}"
            for n, why in sorted(names.items())
        ]
        skipped.append(f'    "{key}": {{\n' + listed(lines, "\n    }") if lines else f'    "{key}": {{}}')
    path.write_text('{\n  "hikes": [\n' + hikes + '  "skipped": {\n' + ",\n".join(skipped) + "\n  }\n}\n")
