"""Read trails, parking and county outlines from an OpenStreetMap extract."""

import json
from pathlib import Path

import osmium
import shapely
from osmium.filter import EntityFilter, IdFilter, KeyFilter, TagFilter
from osmium.osm import NODE, RELATION, WAY

TRAILS = {"path", "footway", "track", "bridleway", "cycleway", "steps", "pedestrian"}
MARGIN = 0.5  # degrees kept around the region, for trails that leave it
FORMAT = 2  # raise this whenever what extract() writes changes, so that an old file is not misread


def walkable(tags) -> bool:
    """Whether people on foot may use a way, as far as OpenStreetMap says."""
    foot = tags.get("foot")
    if foot in ("yes", "designated", "permissive"):
        return True
    return foot not in ("no", "private", "customers") and tags.get("access") not in ("no", "private", "customers")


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


def extract(pbf: Path, out: Path, region: dict) -> None:
    west, south, east, north = region["bbox"]
    west, south, east, north = west - MARGIN, south - MARGIN, east + MARGIN, north + MARGIN

    def near(lon: float, lat: float) -> bool:
        return west < lon < east and south < lat < north

    routes, borders = [], {}
    for r in osmium.FileProcessor(str(pbf), RELATION).with_filter(KeyFilter("route", "boundary")):
        tags = {t.k: t.v for t in r.tags}
        ways = [m.ref for m in r.members if m.type == "w"]
        if tags.get("route") in ("hiking", "foot"):
            routes.append({"id": r.id, "name": tags.get("name"), "ways": ways})
        elif tags.get("boundary") == "administrative" and tags.get("admin_level") == "6":
            county = tags.get("name", "").removesuffix(" County")
            if county in region["counties"]:
                borders[county] = ways
    lines = _way_lines(pbf, {w for ways in borders.values() for w in ways})
    route_ways = {w for r in routes for w in r["ways"]}

    trails, parking, crossings = [], [], []
    everything = (
        osmium.FileProcessor(str(pbf), NODE | WAY)
        .with_locations()
        .with_filter(EntityFilter(WAY))
        .with_filter(KeyFilter("highway", "amenity"))
    )
    for w in everything:
        kind = w.tags.get("highway")
        if not (kind in TRAILS or w.id in route_ways or w.tags.get("amenity") == "parking"):
            continue
        points = [(n.lon, n.lat) for n in w.nodes if n.location.valid()]
        if len(points) < 2 or not near(*points[0]):
            continue
        tags = {t.k: t.v for t in w.tags}
        if tags.get("amenity") == "parking":
            if tags.get("access") not in ("private", "no", "customers"):
                centre = shapely.centroid(shapely.linestrings(points))
                parking.append({"id": f"way/{w.id}", "lon": centre.x, "lat": centre.y, "name": tags.get("name")})
            continue
        keep = ("highway", "name", "surface", "access", "foot", "bridge", "tunnel")
        kept = {"id": w.id, "tags": {k: tags[k] for k in keep if k in tags}, "line": points}
        if "crossing" in (tags.get("footway"), tags.get("cycleway"), tags.get("path")) and "name" not in tags:
            crossings.append(kept)
        elif kind and tags.get("footway") != "sidewalk":
            trails.append(kept)
    points_of_interest = osmium.FileProcessor(str(pbf), NODE).with_filter(
        TagFilter(("highway", "trailhead"), ("amenity", "parking"))
    )
    for n in points_of_interest:
        if near(n.location.lon, n.location.lat) and n.tags.get("access") not in ("private", "no", "customers"):
            parking.append(
                {"id": f"node/{n.id}", "lon": n.location.lon, "lat": n.location.lat, "name": n.tags.get("name")}
            )

    counties = {}
    for county in region["counties"]:
        rings = shapely.polygonize([shapely.linestrings(lines[w]) for w in borders.get(county, []) if w in lines])
        if rings.is_empty:
            raise RuntimeError(f"no closed outline for {county} County in the extract")
        counties[county] = shapely.to_wkt(shapely.union_all(rings), rounding_precision=6)
    kept = {t["id"] for t in trails}
    routes = [{**r, "ways": [w for w in r["ways"] if w in kept]} for r in routes]
    body = {
        "format": FORMAT,
        "trails": trails,
        "crossings": crossings,
        "routes": [r for r in routes if r["ways"]],
        "parking": parking,
        "counties": counties,
    }
    part = out.with_suffix(".part")
    part.write_text(json.dumps(body))
    part.replace(out)
