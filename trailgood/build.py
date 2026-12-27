"""Combine the sources into hikes, compare them, and label how far each hike can be trusted."""

import hashlib
import json
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import shape

from .elevation import FEET, Terrain, climb
from .geometry import LINK, SNAP, covered, dissolve, link, miles, pieces, shape_of, to_degrees, to_metres
from .osm import FORMAT, walkable

NEAR = 25.0  # m: two sources show the same trail when their lines are this close
AGREE = 0.90  # share of a trail another source must show
OFFICIAL_SLACK = 0.05  # allowed gap between an agency's stated and drawn length
CLAIM_SLACK = 0.15  # published lengths are rounded
PARKING = 200.0  # m
TOUCH = 0.5  # m: a link this close to the trail is on it, as far as rounding shows
BLANK = {None, "", "-1", "Unspecified", "No"}


def closure_kind(status: str | None) -> str | None:
    """'closed', 'reroute' or None. Any wording we don't know counts as closed."""
    if status in BLANK or status == "Open":
        return None
    return "reroute" if "reroute" in status.lower() else "closed"


def label(issues: list[str], sources: int, other_shows: float | None, reviewed: bool) -> str:
    if reviewed:
        return "checked"
    if issues:
        return "needs_review"
    if sources >= 2 and other_shows is not None and other_shows >= AGREE:
        return "sources_agree"
    return "unverified"


def stands_for(names: set[str]) -> dict[str, set[str]]:
    """The trails each DNR name covers. "A And B" is a stretch both use, if either is also a trail by itself."""
    found = {}
    for name in names:
        parts = name.split(" And ")
        found[name] = set(parts) if any(p in names for p in parts) else {name}
    return found


def claim_issue(claim: dict, total: float, loop: float | None = None) -> str | None:
    said = claim["miles"]
    slack = max(said * CLAIM_SLACK, 0.25)
    if claim["measures"] == "longest_loop":
        if loop is None:
            return f"Published longest loop is {said:g} mi but we find no loop ({claim['url']})"
        if abs(loop - said) <= slack:
            return None
        return f"Published longest loop is {said:g} mi but we measure {loop:.1f} mi ({claim['url']})"
    # A page may give the main circuit rather than every mile of trail.
    if any(abs(ours - said) <= slack for ours in (total, loop) if ours is not None):
        return None
    whole = "together these trails are" if len(claim["hikes"]) > 1 else "we measure"
    return f"Published length is {said:g} mi but {whole} {total:.1f} mi ({claim['url']})"


def digest(geometry, access: dict, sections: list[dict] = ()) -> str:
    """Changes whenever the route or its access does, so an old review stops counting."""

    def drawn(lines):
        return sorted(shapely.to_wkt(shapely.normalize(p), rounding_precision=5) for p in shapely.get_parts(lines))

    state = json.dumps([access["status"], access["closed_miles"], access["notes"]])
    shut = sorted(" ".join([s["kind"], s["status"], *drawn(s["geometry"])]) for s in sections)
    if access.get("sections_placed") is False:
        shut.append("not all placed")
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


def undrawn(features: list[dict]) -> list[dict]:
    """Hiking closures and reroutes listed without a line. They still say that some of the trail is closed."""
    found = [
        f["properties"]
        for f in features
        if f["properties"].get("Hiking") == "Hiking"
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


def _load(path: Path) -> list[dict]:
    """Features with their lines in metres."""
    features = [f for f in json.loads(path.read_text())["features"] if _is_drawn(f)]
    lines = to_metres(np.array([shape(f["geometry"]) for f in features], dtype=object)) if features else []
    return [{"p": f["properties"], "g": g} for f, g in zip(features, lines, strict=True)]


class Build:
    def __init__(self, root: Path, region_id: str):
        self.cache = root / ".cache"

        def read(kind):
            return json.loads((root / kind / f"{region_id}.json").read_text())

        self.region = read("regions")
        definitions = read("hikes")
        self.hikes, self.skipped = definitions["hikes"], definitions["skipped"]
        self.claims = read("claims")["claims"]
        self.reviews = {(r["hike"], r["digest"]) for r in read("reviews")["reviews"]}
        self.dnr = _load(self.cache / "dnr_hiking.json")
        self.closures = [f for f in _load(self.cache / "dnr_closures.json") if f["p"].get("Hiking") == "Hiking"]
        self.reroutes = [f for f in _load(self.cache / "dnr_reroutes.json") if f["p"].get("Hiking") == "Hiking"]
        self.usfs = [f for f in _load(self.cache / "usfs_trails.json") if f["p"]["trail_type"] == "TERRA"]
        self.snowmobile = [
            f["g"]
            for f in _load(self.cache / "dnr_motorized.json")
            if f["p"].get("Snowmobile") == "Snowmobile" and f["p"].get("Hiking") != "Hiking"
        ]
        osm = json.loads((self.cache / "osm.json").read_text())
        if osm.get("format") != FORMAT:
            raise RuntimeError("Another version made .cache/osm.json. Run `python -m trailgood fetch` first.")
        self.osm = osm["trails"]
        self.osm_lines = to_metres(np.array([shapely.linestrings(t["line"]) for t in self.osm], dtype=object))
        self.osm_tree = shapely.STRtree(self.osm_lines)
        public = [t for t in [*self.osm, *osm["crossings"]] if walkable(t["tags"])]
        public_lines = to_metres(np.array([shapely.linestrings(t["line"]) for t in public], dtype=object))
        sealed = [bool({t["tags"].get("bridge"), t["tags"].get("tunnel")} - {None, "no"}) for t in public]
        # Paths that may close a small gap in a trail, the most trusted first, and which of them are bridges.
        stray = {x["id"] for h in self.hikes for x in h.get("leave_out", [])}
        agency = [f["g"] for f in self.dnr if f["p"]["GlobalID"] not in stray] + [f["g"] for f in self.usfs]
        self.paths = {
            "agency": (shapely.STRtree(agency), np.zeros(len(agency), dtype=bool)),
            "OpenStreetMap": (shapely.STRtree(public_lines), np.array(sealed, dtype=bool)),
        }
        routes = {}
        for r in osm["routes"]:
            for way in r["ways"]:
                routes.setdefault(way, set()).add(r["name"])
        self.osm_names = [{t["tags"].get("name")} | routes.get(t["id"], set()) for t in self.osm]
        self.parking = osm["parking"]
        self.parking_tree = shapely.STRtree(to_metres(shapely.points([(p["lon"], p["lat"]) for p in self.parking])))
        self.area = to_metres(shapely.union_all([shapely.from_wkt(w) for w in osm["counties"].values()]))
        shapely.prepare(self.area)
        self.terrain = Terrain(self.cache / "terrain.pmtiles")
        downloads = {
            name: json.loads((self.cache / f"{name}.json").read_text())
            for name in ("dnr_hiking", "dnr_closures", "dnr_reroutes", "dnr_motorized", "usfs_trails")
        }
        self.undrawn = [p for name, d in downloads.items() if name.startswith("dnr_") for p in undrawn(d["features"])]
        named = [f["p"] for f in [*self.dnr, *self.closures, *self.reroutes]] + self.undrawn
        self.stands_for = stands_for({p["HikingName"] for p in named if p.get("HikingName")})
        self.retrieved = {name: d["retrieved"] for name, d in downloads.items()}
        self.listed = {name: len(d["features"]) for name, d in downloads.items()}

    def unassigned(self) -> list[str]:
        """Official hiking trails in the region that no hike uses and nobody chose to skip."""
        used = {
            "dnr": [n for h in self.hikes for n in h.get("dnr", [])] + list(self.skipped["dnr"]),
            "usfs": [n for h in self.hikes for n in h.get("usfs", [])] + list(self.skipped["usfs"]),
        }
        found = {("DNR", n, "dnr") for f in self.dnr if self.area.intersects(f["g"]) for n in self._trails(f["p"])}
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

    def _linked(self, whole) -> tuple:
        """`whole` with small gaps closed along other mapped paths, the source of each link, and the links."""
        parts, links, added = pieces(whole), [], []
        group = list(range(len(parts)))
        near = shapely.STRtree(parts).query(parts, predicate="dwithin", distance=LINK).T
        for _, i, j in sorted((parts[i].distance(parts[j]), i, j) for i, j in near if i < j):
            if group[i] == group[j]:
                continue
            around = shapely.shortest_line(parts[i], parts[j]).buffer(LINK)
            for source, (tree, sealed) in self.paths.items():
                found = tree.query(around, predicate="intersects")
                close = shapely.intersection(tree.geometries[found], around)
                bridges = close[sealed[found]]
                way = link(parts[i], parts[j], close[~sealed[found]], bridges)
                if way is not None and _meets_only_at_ends(way, whole, bridges):
                    links.append({"source": source, "metres": round(way.length)})
                    added.append(way)
                    group = [group[i] if g == group[j] else g for g in group]
                    break
        return dissolve([*shapely.get_parts(whole), *added]) if added else whole, links, added

    def run(self) -> list[dict]:
        built = [self._hike(h) for h in self.hikes]
        shapes = {h["id"]: h["_g"] for h in built}
        for claim in self.claims:
            together = dissolve([p for i in claim["hikes"] for p in shapely.get_parts(shapes[i])])
            form = shape_of(together)
            loop = form.circuit_miles or (form.walk_miles if form.kind in ("loop", "near_loop") else None)
            issue = claim_issue(claim, miles(together), loop)
            for h in built:
                if h["id"] in claim["hikes"]:
                    h["published"].append({k: claim[k] for k in ("miles", "measures", "url")} | {"agrees": issue is None})
                    if issue:
                        h["_issues"].append(issue)
        for h in built:
            mark = digest(h["geometry"], h["access"], h["_sections"])
            sources, shown = len(h["sources"]), h["other_source_shows"]
            h["blind_label"] = label(h["_before_claims"], sources, shown, False)
            h["confidence"] = label(h["_issues"], sources, shown, (h["id"], mark) in self.reviews)
            h["issues"], h["digest"] = h["_issues"], mark
        return built

    def _hike(self, h: dict) -> dict:
        wanted, left_out = set(h.get("dnr", [])), {x["id"] for x in h.get("leave_out", [])}
        dnr = [f for f in self.dnr if self._trails(f["p"]) & wanted and f["p"]["GlobalID"] not in left_out]
        usfs = [f for f in self.usfs if any(fnmatchcase(f["p"]["trail_name"], n) for n in h.get("usfs", []))]
        official = dnr or usfs
        named = [i for i, names in enumerate(self.osm_names) if names & set(h.get("osm", []))]
        drawn_by_osm = not official or h.get("draw") == "OpenStreetMap"
        if not drawn_by_osm:
            lines = [f["g"] for f in official]
        else:
            lines = [self.osm_lines[i] for i in named if self.area.intersects(self.osm_lines[i])]
        if not lines:
            raise RuntimeError(f"{h['id']}: no source has this trail any more")
        whole = dissolve([p for g in lines for p in shapely.get_parts(g)])
        if h.get("within_region"):
            whole = dissolve(shapely.get_parts(shapely.intersection(whole, self.area)))
        mapped, issues, remarks = whole, [], []
        whole, links, added = self._linked(mapped)
        form, total = shape_of(whole), miles(whole)
        if form.kind == "disconnected":
            issues.append(f"The lines form {form.pieces} separate pieces, up to {form.gap_m:.0f} m apart")

        stated = sum((f["p"].get("SegmentLengthMiles") or f["p"].get("gis_miles") or 0) for f in official)
        measured = miles(mapped)
        if not drawn_by_osm and not h.get("within_region") and abs(stated - measured) > max(0.1, stated * OFFICIAL_SLACK):
            issues.append(f"The agency states {stated:.2f} mi but its own lines measure {measured:.2f} mi")

        agencies = ["Michigan DNR"] * bool(dnr) + ["USDA Forest Service"] * bool(usfs)
        shown = None
        if drawn_by_osm:
            sources = ["OpenStreetMap", *agencies]
            if official:
                shown = covered(mapped, [f["g"] for f in official], NEAR)
        else:
            sources = agencies
            nearby = self.osm_lines[np.unique(self.osm_tree.query(mapped.buffer(NEAR)))]
            shown = covered(mapped, nearby, NEAR)
            if shown > 0.1:
                sources.append("OpenStreetMap")
        others = [f["g"] for f in official] if drawn_by_osm else [self.osm_lines[i] for i in named]
        close = [g for g in others if g.distance(mapped) < 2000]
        if close and not h.get("within_region"):
            close = shapely.multilinestrings([p for g in close for p in shapely.get_parts(g)])
            stray = 1 - covered(close, shapely.get_parts(mapped), NEAR)
            if dnr and not drawn_by_osm:
                # The agency knows the rest of the trail, but does not list it for hiking.
                hiking = 1 - covered(close, [*shapely.get_parts(mapped), *self.snowmobile], NEAR)
                if (snow := (stray - hiking) * miles(close)) > 0.2:
                    remarks.append(f"The DNR lists {snow:.1f} mi more of this trail for snowmobiles only. It is left out")
                stray = hiking
            if stray > 1 - AGREE and (away := stray * miles(close)) > 0.2:
                has, lacks = ("The agency", "OpenStreetMap") if drawn_by_osm else ("OpenStreetMap", "the agency")
                issues.append(f"{has} shows {away:.1f} mi of this trail where {lacks} does not")

        access, sections = self._access(whole, total, dnr, usfs, set(h.get("dnr", [])), added)
        result = {
            "id": h["id"],
            "name": h["name"],
            "place": h["place"],
            "shape": form.kind,
            "trail_miles": round(total, 2),
            "walk_miles": None if form.walk_miles is None else round(form.walk_miles, 2),
            "ends_apart_m": form.ends_apart_m,
            "circuit_miles": None if form.circuit_miles is None else round(form.circuit_miles, 2),
            "climb_ft": None,
            "low_ft": None,
            "high_ft": None,
            "surface": self._surface(dnr),
            "access": access,
            "parking": self._parking(whole),
            "dogs": "unknown",
            "sources": sources,
            "other_source_shows": None if shown is None else round(shown, 3),
            "links": links,
            "remarks": remarks,
            "published": [],
            "geometry": shapely.set_precision(to_degrees(whole), 0.000001),
            "_g": whole,
            "_sections": sections,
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

    def _access(self, whole, total: float, dnr: list, usfs: list, names: set, links=()) -> tuple[dict, list[dict]]:
        """What the sources say about closures, and where on the route each closure and reroute is."""

        def on_link(line) -> bool:
            """A link may follow another trail, so a closure that comes this near one counts."""
            return any(line.distance(x) <= SNAP for x in links)

        band = whole.buffer(NEAR)
        shapely.prepare(band)
        shut = [f for f in dnr if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"]
        mine = {f["p"]["OBJECTID"] for f in dnr}
        others = [f for f in self.dnr if links and f["p"]["OBJECTID"] not in mine and on_link(f["g"])]
        shut += [f for f in others if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"]
        shut += [
            f
            for f in self.closures
            if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "closed"
            and (self._trails(f["p"]) & names or shapely.intersection(f["g"], band).length > 0.5 * f["g"].length or on_link(f["g"]))
        ]
        detours = [f for f in dnr if closure_kind(f["p"].get("OpenClosedStatusNonmotor")) == "reroute"]
        detours += [f for f in self.reroutes if self._trails(f["p"]) & names]
        lost = [p for p in self.undrawn if self._trails(p) & names.union(*(self._trails(f["p"]) for f in others))]
        said = [f["p"] for f in shut + detours] + lost
        notes = sorted({" ".join(p["PublicComments"].split()) for p in said if p.get("PublicComments")})
        closed = 0.0
        if shut:
            closed = min(total, covered(whole, [f["g"] for f in shut], 5.0) * total)
        sections, placed = [], not lost
        # The DNR lists the same segment in its trail layer and its closure layer. Its number alone does not say
        # so, as two layers could number different segments alike.
        listed = {
            (kind, f["p"]["OBJECTID"], f["g"].wkb): f
            for kind, fs in (("closed", shut), ("reroute", detours))
            for f in fs
        }
        for (kind, _, _), f in sorted(listed.items(), key=lambda x: x[0]):
            on_route = along(whole, f["g"])
            placed &= on_route is not None
            line = f["g"] if on_route is None else on_route
            sections.append(
                {
                    "kind": kind,
                    "status": f["p"]["OpenClosedStatusNonmotor"],
                    "note": " ".join((f["p"].get("PublicComments") or "").split()) or None,
                    "miles": round(miles(line), 2),
                    "on_route": on_route is not None,
                    "geometry": shapely.set_precision(to_degrees(line), 0.000001),
                }
            )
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
            "as_of": self.retrieved["dnr_closures"] if dnr or sections or lost else None,
        }
        return access, sections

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
