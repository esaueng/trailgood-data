"""Read trails, parking and county outlines from an OpenStreetMap extract."""

import json
from pathlib import Path

import osmium
import shapely
from osmium.filter import EntityFilter, IdFilter, KeyFilter, TagFilter
from osmium.osm import AREA, NODE, RELATION, WAY

TRAILS = {"path", "footway", "track", "bridleway", "cycleway", "steps", "pedestrian"}
# Where people walk between two stretches of a trail. Roads for cars only, and drives to a house, are not among them.
ROADS = {"road", "service", "living_street", "residential", "unclassified", "tertiary", "secondary", "primary"}
DRIVES = {"driveway", "drive-through", "emergency_access"}
LANDMARKS = {"city", "town", "village", "hamlet", "peak", "cape"}
# Land that its owner keeps for pupils, members, guests or workers.
GROUNDS = (
    *(("leisure", "golf_course"), ("leisure", "summer_camp"), ("amenity", "school"), ("amenity", "kindergarten")),
    *(("amenity", "grave_yard"), ("landuse", "cemetery"), ("landuse", "military"), ("landuse", "industrial"), ("landuse", "quarry")),
    *(("tourism", "camp_site"), ("tourism", "caravan_site"), ("tourism", "zoo"), ("tourism", "theme_park")),
)
SHARED = (("landuse", "military"), ("tourism", "camp_site"))  # that a state forest can have in it and still be open
MARGIN = 0.5  # degrees kept around the region, for trails that leave it
CLOSE = 0.0014  # degrees: a little more than 100 m each way, the longest link that the build makes to a road
FORMAT = 9  # raise this whenever what extract() writes changes, so that an old file is not misread
KEEP = (
    *("highway", "name", "surface", "access", "foot", "bridge", "tunnel", "bicycle", "horse", "dog", "informal", "service"),
    *("motor_vehicle", "motorcycle", "atv", "ohv", "snowmobile", "golf", "indoor", "layer", "operator", "footway"),
)
MICHIGAN = "26"  # neighbouring states have counties of the same name


def walkable(tags) -> bool:
    """Whether people on foot may use a way, as far as OpenStreetMap says."""
    foot = tags.get("foot")
    if foot in ("yes", "designated", "permissive"):
        return True
    return foot not in ("no", "private", "customers") and tags.get("access") not in ("no", "private", "customers")


def on_foot(tags) -> bool:
    """Whether a way is one people walk for its own sake: allowed on foot, and not made for motors or golf."""
    motors = {tags.get(k) for k in ("motor_vehicle", "motorcycle", "atv", "ohv")}
    return walkable(tags) and not motors & {"yes", "designated", "permissive"} and "golf" not in tags and "indoor" not in tags


def informal(tags) -> bool:
    """Worn by use: nobody signs or repairs it, and whoever runs the land may not want it used."""
    return tags.get("informal") == "yes"


def bridge(tags) -> bool:
    """A bridge or a tunnel: what it crosses is above or below it."""
    return bool({tags.get("bridge"), tags.get("tunnel")} - {None, "no"})


def road(tags) -> bool:
    """A route can follow a road. Every way that is not a trail by itself is one."""
    return tags.get("highway") not in TRAILS


def _way_lines(pbf: Path, ids: set[int]) -> dict[int, list[tuple[float, float]]]:
    """Coordinates of the given ways, tagged or not."""
    refs = {
        w.id: [n.ref for n in w.nodes]
        for w in osmium.FileProcessor(str(pbf), WAY).with_filter(EntityFilter(WAY)).with_filter(IdFilter(ids))
    }
    nodes = {n for way in refs.values() for n in way}
    places = {
        n.id: (n.location.lon, n.location.lat)
        for n in osmium.FileProcessor(str(pbf), NODE).with_filter(EntityFilter(NODE)).with_filter(IdFilter(nodes))
    }
    return {w: [places[n] for n in way if n in places] for w, way in refs.items()}


def _parks(pbf: Path, near) -> list[tuple[list, dict]]:
    """Named parks, nature reserves and other protected land, each with what `near` says about its middle, unless empty."""
    wkt, parks = osmium.geom.WKTFactory(), []
    kinds = (("leisure", "park"), ("leisure", "nature_reserve"), ("boundary", "protected_area"), ("boundary", "national_park"))
    for a in osmium.FileProcessor(str(pbf)).with_areas(TagFilter(*kinds)).with_filter(EntityFilter(AREA)).with_filter(TagFilter(*kinds)):
        if "name" not in a.tags:
            continue
        try:
            shape = shapely.from_wkt(wkt.create_multipolygon(a))
        except RuntimeError:  # the outline is broken in the source
            continue
        middle = shape.representative_point()
        if here := near(middle.x, middle.y):
            tags = {k: a.tags[k] for k in ("name", "leisure", "boundary", "access", "operator", "dog", "website") if k in a.tags}
            if walkable(tags):  # the edge of private land has to stay exact, as a public path can follow it
                shape = shapely.simplify(shape, 0.00005)
            number = f"{'way' if a.from_way() else 'relation'}/{a.orig_id()}"
            parks.append((here, {"id": number, "tags": tags, "area": shapely.to_wkt(shape, rounding_precision=6)}))
    return parks


def landmarks(pbf: Path) -> list[dict]:
    """Lakes, islands, hills, capes and villages with a name, to tell where something is that has none."""
    points = osmium.FileProcessor(str(pbf), NODE).with_filter(KeyFilter("place", "natural"))
    found = [
        {"name": n.tags["name"], "kind": kind, "shape": f"POINT ({n.location.lon:.5f} {n.location.lat:.5f})"}
        for n in points
        if (kind := n.tags.get("place") or n.tags.get("natural")) in LANDMARKS and "name" in n.tags
    ]
    wkt, wanted = osmium.geom.WKTFactory(), TagFilter(("natural", "water"), ("place", "island"))
    for a in osmium.FileProcessor(str(pbf)).with_areas(wanted).with_filter(EntityFilter(AREA)).with_filter(wanted):
        if "name" in a.tags and a.tags.get("water") not in ("river", "stream", "canal"):
            try:
                shape = shapely.from_wkt(wkt.create_multipolygon(a))
            except RuntimeError:  # the outline is broken in the source
                continue
            shape = shapely.to_wkt(shapely.simplify(shape, 0.0002), rounding_precision=5)
            found.append({"name": a.tags["name"], "kind": "island" if "place" in a.tags else "lake", "shape": shape})
    return found


def grounds(pbf: Path) -> list[dict]:
    """Outlines of the GROUNDS, and of other land that is marked as private. `shared` is whether it is one of the SHARED."""
    wkt, found = osmium.geom.WKTFactory(), []
    wanted = TagFilter(*GROUNDS, ("access", "private"), ("access", "no"))
    for a in osmium.FileProcessor(str(pbf)).with_areas(wanted).with_filter(EntityFilter(AREA)).with_filter(wanted):
        if "highway" in a.tags or "building" in a.tags:  # a road that comes back to its start is no land
            continue
        try:
            shape = shapely.from_wkt(wkt.create_multipolygon(a))
        except RuntimeError:  # the outline is broken in the source
            continue
        shared = any(a.tags.get(k) == v for k, v in SHARED) and walkable(a.tags)
        found.append({"shape": shapely.to_wkt(shapely.simplify(shape, 0.00005), rounding_precision=5), "shared": shared})
    return found


def street(tags) -> bool:
    """A road for the public, as far as OpenStreetMap says. What only serves a place has no name, and may be somebody's drive."""
    return tags.get("highway") in ROADS and (tags["highway"] != "service" or "name" in tags) and walkable(tags)


def _meeting(ways: list[dict], crossings: list[dict], trails: list[dict], official) -> list[dict]:
    """The roads and sidewalks that meet a trail, maybe over a crossing, and the next two from there.

    They are enough to tell how to get from one part of a trail to the next. All of them would be ten times as many.
    What OpenStreetMap has where an agency draws a trail often has no name or is not there at all. So a road that
    comes CLOSE to one of the `official` lines meets it too.
    """
    lines = shapely.STRtree([shapely.linestrings(w["line"]) for w in ways])
    beside = {int(i) for i in lines.query(official, predicate="dwithin", distance=CLOSE)[1]} if len(official) else set()
    met, found = {point for t in trails for point in t["line"]}, []
    for _ in range(3):
        met.update(*(c["line"] for c in crossings if not met.isdisjoint(c["line"])))
        found = [w for i, w in enumerate(ways) if i in beside or not met.isdisjoint(w["line"])]
        met.update(*(w["line"] for w in found))
    return found


def extract(pbf: Path, regions: dict[Path, dict], official=(), asked=frozenset()) -> None:
    """Writes a file for each region. Reading the extract takes far longer than sorting it, so it is read for all at once.

    `official` are the lines of the agencies' trails, in degrees. The ways with the numbers in `asked` are kept whatever they are.
    """
    boxes = [(w - MARGIN, s - MARGIN, e + MARGIN, n + MARGIN) for w, s, e, n in (r["bbox"] for r in regions.values())]

    def near(lon: float, lat: float) -> list[int]:
        """The regions this is in, by their number."""
        return [i for i, (west, south, east, north) in enumerate(boxes) if west < lon < east and south < lat < north]

    routes, borders, wanted = [], {}, {county for r in regions.values() for county in r["counties"]}
    for r in osmium.FileProcessor(str(pbf), RELATION).with_filter(KeyFilter("route", "boundary")):
        tags = {t.k: t.v for t in r.tags}
        ways = [m.ref for m in r.members if m.type == "w"]
        if tags.get("route") in ("hiking", "foot"):
            routes.append({"id": r.id, "name": tags.get("name"), "ways": ways})
        elif tags.get("boundary") == "administrative" and tags.get("admin_level") == "6":
            county = tags.get("name", "").removesuffix(" County")
            if county in wanted and tags.get("nist:state_fips", MICHIGAN) == MICHIGAN:
                borders[county] = ways
    lines = _way_lines(pbf, {w for ways in borders.values() for w in ways})
    route_ways = {w for r in routes for w in r["ways"]}

    found = [{kind: [] for kind in ("trails", "crossings", "beside", "asked", "parking", "parks")} for _ in regions]
    everything = (
        osmium.FileProcessor(str(pbf), NODE | WAY)
        .with_locations()
        .with_filter(EntityFilter(WAY))
        .with_filter(KeyFilter("highway", "amenity"))
    )
    for w in everything:
        kind = w.tags.get("highway")
        if not (kind in TRAILS | ROADS or w.id in route_ways | asked or w.tags.get("amenity") == "parking"):
            continue
        points = [(n.lon, n.lat) for n in w.nodes if n.location.valid()]
        if len(points) < 2 or not (here := near(*points[0])):
            continue
        tags = {t.k: t.v for t in w.tags}
        if tags.get("amenity") == "parking":
            if tags.get("access") not in ("private", "no", "customers"):
                centre = shapely.centroid(shapely.linestrings(points))
                for i in here:
                    found[i]["parking"].append({"id": f"way/{w.id}", "lon": centre.x, "lat": centre.y, "name": tags.get("name")})
            continue
        kept = {"id": w.id, "tags": {k: tags[k] for k in KEEP if k in tags}, "line": points}
        for i in here if w.id in asked else ():
            found[i]["asked"].append(kept)
        if "crossing" in (tags.get("footway"), tags.get("cycleway"), tags.get("path")) and "name" not in tags:
            group = "crossings"
        elif kind and (w.id in route_ways or (kind in TRAILS and (tags.get("footway") != "sidewalk" or "name" in tags))):
            group = "trails"
        elif kind and tags.get("service") not in DRIVES:
            group = "beside"
        else:
            continue
        for i in here:
            found[i][group].append(kept)
    points_of_interest = osmium.FileProcessor(str(pbf), NODE).with_filter(
        TagFilter(("highway", "trailhead"), ("amenity", "parking"))
    )
    for n in points_of_interest:
        if n.tags.get("access") not in ("private", "no", "customers"):
            for i in near(n.location.lon, n.location.lat):
                found[i]["parking"].append(
                    {"id": f"node/{n.id}", "lon": n.location.lon, "lat": n.location.lat, "name": n.tags.get("name")}
                )
    for here, park in _parks(pbf, near):
        for i in here:
            found[i]["parks"].append(park)

    for (out, region), got in zip(regions.items(), found, strict=True):
        trails = got["trails"]
        named = [t for t in trails if "name" in t["tags"] or t["id"] in route_ways]
        beside = _meeting(got["beside"], got["crossings"], named, official)
        kept_beside = {w["id"] for w in beside}
        counties = {}
        for county in region["counties"]:
            rings = shapely.polygonize([shapely.linestrings(lines[w]) for w in borders.get(county, []) if w in lines])
            if rings.is_empty:
                raise RuntimeError(f"no closed outline for {county} County in the extract")
            counties[county] = shapely.to_wkt(shapely.union_all(rings), rounding_precision=6)
        kept = {t["id"] for t in trails}
        walked = [{**r, "ways": [w for w in r["ways"] if w in kept]} for r in routes]
        body = {
            "format": FORMAT,
            "trails": trails,
            "crossings": got["crossings"],
            "beside": beside,
            "streets": [w for w in got["beside"] if w["id"] not in kept_beside and street(w["tags"])],
            "asked": got["asked"],
            "routes": [r for r in walked if r["ways"]],
            "parking": got["parking"],
            "parks": got["parks"],
            "counties": counties,
        }
        part = out.with_suffix(".part")
        part.write_text(json.dumps(body))
        part.replace(out)
