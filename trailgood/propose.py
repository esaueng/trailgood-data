"""Propose a hike for every trail the sources have and no hike uses yet.

`python -m trailgood propose` adds entries to hikes/<region>.json. It never changes or removes one, so ids stay the
same and corrections by hand are kept. Every name and place comes from a source; a proposal says nothing about
whether a trail is right, which is what `python -m trailgood build` checks.
"""

import json
import re
from collections import defaultdict
from fnmatch import fnmatchcase
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import shape

from .build import (
    NEAR,
    _load,
    dnr_trails,
    mapped_paths,
    park_paths,
    shared_by,
    stands_for,
)
from .geometry import METRES_PER_MILE, SNAP, covered, dissolve, to_degrees, to_metres
from .osm import informal, on_foot, road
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
        cache = root / ".cache"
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
        self.ids = {h["id"] for r in self.regions for h in r.body["hikes"]}
        self.said: list[str] = []

    def run(self) -> list[str]:
        self.official("dnr")
        self.official("usfs")
        for region in self.regions:
            self.mapped(region)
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
        at = to_degrees(shapely.Point(middle))
        return [round(at.x, 4), round(at.y, 4), round(reach / 1000 + 0.05, 1)]

    def mapped(self, region: Region) -> None:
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
        region.body["hikes"].sort(key=lambda h: h["id"])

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
    return [f"{r.id}: {len(r.body['hikes'])} hikes, {len(r.body['hikes']) - before[r.id]} of them new" for r in found.regions]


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
