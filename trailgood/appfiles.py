"""The data in the form that an app downloads: every file named after its content, and one signed index.

`python -m trailgood build` makes the files in out/app. With them:

python -m trailgood.appfiles overview                  downloads the map of all Michigan, which is only for the app
python -m trailgood.appfiles make                      once more what the last build made for the app, with the lines and watch maps there are
python -m trailgood.appfiles lay-out OUT               a complete edition of the last build, signed with a throwaway key
python -m trailgood.appfiles bundle OUT                what goes into the app, from the published edition
python -m trailgood.appfiles bundle OUT --from FOLDER  the same, from an edition that was laid out
"""

import argparse
import base64
import json
import math
import os
import shutil
import subprocess
import time
from collections.abc import Container
from pathlib import Path

import numpy as np
import shapely

from . import contours, ed25519, edition, heights, pack, sources, staying, watch
from .files import CACHE, OUT, ROOT, TEST_KEY, encoded, place, squeezed, throwaway
from .output import CREDIT

FACTS = (
    "name", "place", "shape", "trail_miles", "walk_miles", "circuit_miles", "ends_apart_m", "climb_ft", "climb_back_ft", "surface", "confidence",
    "may_be_private",
)  # fmt: skip
# What changes without a change of the trail. The digest is also about closures.
VARIES = ("access", "digest")
OFF = 10.0  # m: how far the line in the catalog may be from the route
DEGREE = 111_320.0  # m
OVERVIEW = 9  # zoom: one more would make the map of all Michigan about three times as large


def outline(route) -> list[str]:
    """A route with fewer points, none of it more than OFF from the full one."""
    metres = np.array([DEGREE * math.cos(math.radians(shapely.get_coordinates(route)[:, 1].mean())), DEGREE])
    merged = shapely.transform(shapely.line_merge(route), lambda points: points * metres)
    lines = []
    for part in shapely.get_parts(shapely.simplify(merged, OFF)):
        points = np.round(shapely.get_coordinates(part) / metres, 5)
        points = points[np.r_[True, (np.diff(points, axis=0) != 0).any(axis=1)]]
        if len(points) > 1:  # not a speck shorter than a metre
            lines.append(encoded(points.tolist()))
    return lines


def point_on(route, parking: list[dict]) -> list[float]:
    """The place on the trail itself nearest to the nearest parking, or else to the middle of the trail's box."""
    west, south, east, north = shapely.bounds(route)
    to = (parking[0]["lon"], parking[0]["lat"]) if parking else ((west + east) / 2, (south + north) / 2)
    scale = np.array([math.cos(math.radians(to[1])), 1])  # so that near is the same in every direction
    way = shapely.shortest_line(shapely.transform(route, lambda points: points * scale), shapely.Point(to * scale))
    return (shapely.get_coordinates(way)[0] / scale).round(5).tolist()


def box_of(route) -> list[float]:
    """The box around a route, never smaller than it."""
    west, south, east, north = shapely.bounds(route).tolist()
    return [*(math.floor(round(v * 1e5, 3)) / 1e5 for v in (west, south)), *(math.ceil(round(v * 1e5, 3)) / 1e5 for v in (east, north))]


def in_catalog(region: str, feature: dict) -> dict:
    p, route = feature["properties"], shapely.from_geojson(json.dumps(feature["geometry"]))
    loop = {"loop_miles": p["way_back"] and p["way_back"]["loop_miles"]}
    where = {"point": point_on(route, p["parking"]), "bbox": box_of(route), "line": outline(route)}
    return {"id": p["id"], "region": region} | {k: p[k] for k in FACTS} | loop | where


def overview(cache: Path = CACHE) -> None:
    """Downloads one base map of the whole state. Apart from `fetch`, as closures must never wait for it."""
    tool = shutil.which("pmtiles", path=str(ROOT / ".tools")) or shutil.which("pmtiles")
    if not tool:
        raise SystemExit("Install the pmtiles command first: https://github.com/protomaps/go-pmtiles/releases")
    cache.mkdir(exist_ok=True)
    newest = max(json.loads(sources.get("https://build-metadata.protomaps.dev/builds.json")), key=lambda b: b["key"])
    # Around all regions without a dent, so that the lakes between them are not holes in the map.
    around = shapely.convex_hull(shapely.union_all([shapely.box(*area["bbox"]) for area in edition.regions(ROOT)]))
    state, new = cache / "state.geojson", cache / "overview.new.pmtiles"
    state.write_text(shapely.to_geojson(around))
    url = f"https://build.protomaps.com/{newest['key']}"
    subprocess.run([tool, "extract", url, str(new), f"--region={state}", f"--maxzoom={OVERVIEW}"], check=True, capture_output=True)
    new.replace(cache / "overview.pmtiles")


def after_build(draw: bool = True) -> str:
    """Only after a build of every region, as the app gets all of them in one edition. With `draw` also the height lines and the maps
    for the watch that are missing or old."""
    if not (OUT / edition.BUILT).exists():
        raise RuntimeError("Run `python -m trailgood build` for all regions first.")
    lined = set()
    try:  # whatever is wrong with the lines, the rest goes out
        if draw:
            print("\n".join(contours.make()))
    except Exception as error:
        print(f"Going on without new height lines: {error!r}")
    try:
        lined = contours.fitting()
    except Exception as error:
        print(f"Going on without height lines: {error!r}")
    watched = set()
    try:  # the same for the maps for the watch
        if draw:
            print("\n".join(watch.make()))
    except Exception as error:
        print(f"Going on without new maps for the watch: {error!r}")
    try:
        watched = staying.fitting()
    except Exception as error:
        print(f"Going on without maps for the watch: {error!r}")
    draft = make(edition.regions(ROOT), OUT, CACHE, lined, watched)
    small = sum(f["bytes"] for f in edition.files(draft, maps=False))
    return f"app: {sum(r['hikes'] for r in draft['regions'])} hikes, {small / 1e6:.1f} MB without the maps of the regions"


def make(areas: list[dict], out: Path, maps: Path, lined: Container[str] = (), watched: Container[str] = ()) -> dict:
    """Writes the files of all regions to out/app, and what they are. The maps stay where they are. `lined` are the regions whose
    height lines are good. Others can be half a file, or belong to another elevation than the one that goes out. `watched` are the
    places whose map for the watch is good."""
    app = out / "app"
    if app.exists():
        shutil.rmtree(app)
    app.mkdir(parents=True)

    def save(stem: str, content: dict | str) -> dict:
        ending, data = "txt", content
        if not isinstance(content, str):
            ending, data = "json.gz", json.dumps(content, ensure_ascii=False, separators=(",", ":"))
        part = app / "part"
        part.write_bytes(squeezed(data.encode()) if ending == "json.gz" else data.encode())
        file = edition.about(part, stem, ending)
        part.replace(app / file["name"])
        return file

    def map_file(kind: str, region: str | None = None) -> dict:
        path = edition.stored(maps, kind, region)
        if not path.exists():
            step = "trailgood fetch" if region else "trailgood.appfiles overview"
            raise RuntimeError(f"{path.name} is missing. Run `python -m {step}` first.")
        return edition.about(path, f"{kind}-{region}" if region else kind, "pmtiles")

    catalog, closures, read, built = [], {}, None, []
    for area in areas:
        region = area["id"]
        manifest = edition.manifest(out, region)
        if any(edition.digest(out / region / name) != manifest["files"][name]["sha256"] for name in pack.DATA):
            raise RuntimeError(f"{region}: these are not the files that the build wrote")
        trails, sections = (json.loads((out / region / f"{name}.geojson").read_text()) for name in ("hikes", "closures"))
        if read is None:
            read = trails["retrieved"]
        # Each region says itself when its sources were read, so this is no fault of its data. The app has one date for all.
        if not trails["retrieved"] == sections["retrieved"] == read:
            raise RuntimeError(f"{region} was built from other downloads than the regions before it. Build all of them at once.")
        closures |= {f["id"]: {"access": f["properties"]["access"], "sections": []} for f in trails["features"]}
        for s in sections["features"]:
            p = s["properties"]
            about = {k: p[k] for k in ("kind", "status", "note", "on_route")} | {"lines": _lines(s["geometry"])}
            closures[p["hike"]]["sections"].append(about)
        lasting = [f | {"properties": {k: v for k, v in f["properties"].items() if k not in VARIES}} for f in trails["features"]]
        head = {"type": "FeatureCollection", "region": region, "license": trails["license"], "attribution": CREDIT}
        known, climbs = heights.of_region(region, lasting, maps, [other["id"] for other in areas]) or ({}, {})
        for f in lasting:
            f["properties"] |= {"climb_back_ft": None} | climbs.get(f["id"], {})
        catalog += [in_catalog(region, f) for f in lasting]
        files = {"trails": save(f"trails-{region}", head | {"features": lasting} | ({"heights": known} if known else {}))}
        files |= {kind: map_file(kind, region) for kind in ("basemap", "terrain")}
        if any(files[Path(name).stem]["sha256"] != manifest["files"][name]["sha256"] for name in pack.MAPS):
            raise RuntimeError(f"{region}: these are not the maps that the build used")
        # Not a map of the pack, and no reason to keep the closures back.
        good = {"contours": lined, "watch": watched}
        files |= {kind: map_file(kind, region) for kind in edition.OPTIONAL if region in good[kind]}
        built.append({"id": region, "hikes": len(lasting), "manifest": edition.digest(out / region / "manifest.json")} | files)
    if len(closures) != len(catalog):  # `build` looks for this first
        raise RuntimeError("More than one hike has the same id")
    draft = {
        "edition": json.loads((out / edition.BUILT).read_text())["built"],
        "catalog": save("catalog", {"hikes": catalog}),
        "closures": save("closures", {"read": read, "hikes": closures}),
        # Here the dates are in another file than in the packs.
        "attribution": save("attribution", pack.ATTRIBUTION.replace("is in hikes.json", "is in the closures file")),
        "overview": map_file("overview"),
        "regions": built,
    }
    if staying.STATE in watched:
        draft["watch"] = map_file("watch")
    edition.gather(draft, areas, app, maps)  # what would stop the job that publishes stops this one
    (app / edition.DRAFT).write_text(json.dumps(draft, indent=1))
    return draft


def _lines(geometry: dict) -> list:
    return [geometry["coordinates"]] if geometry["type"] == "LineString" else geometry["coordinates"]


def lay_out(to: Path, out: Path, maps: Path, root: Path = ROOT) -> int:
    """All files of the last build with an index, as in the release. The key is made here and belongs to this computer."""
    areas, app = edition.regions(root), out / "app"
    draft = json.loads((app / edition.DRAFT).read_text())
    files = edition.gather(draft, areas, app, maps)
    draft = edition.without_lost(draft, files)
    seed = throwaway(maps)
    body, public = edition.payload(draft, areas, time.time()), ed25519.public_key(seed)
    last = edition.read((to / edition.INDEX).read_bytes()) if (to / edition.INDEX).exists() else None
    if not edition.is_new(json.loads(body), last):
        return draft["edition"]
    to.mkdir(parents=True, exist_ok=True)
    for name, path in files.items():
        place(path, to / name)
    (to / f"{TEST_KEY}.pub").write_text(base64.b64encode(public).decode() + "\n")
    signed = edition.index(body, TEST_KEY, seed, public)
    part = to / "index.part"
    part.write_bytes(signed)
    part.replace(to / edition.INDEX)
    return draft["edition"]


def bundle(to: Path, source: Path | None, root: Path = ROOT) -> int:
    """What an app is delivered with: everything of one edition but the maps of the regions."""
    if to.exists() and any(to.iterdir()):
        raise SystemExit(f"{to} is not empty")
    to.mkdir(parents=True, exist_ok=True)

    def get(names: list[str]) -> None:
        if source:
            for name in names:
                shutil.copyfile(source / name, to / name)
        else:
            wanted = [x for name in names for x in ("--pattern", name)]
            subprocess.run(["gh", "release", "download", "app-files", "--repo", "esaueng/trailgood-data", "--dir", str(to), *wanted], check=True)

    get([edition.INDEX])
    body = edition.read((to / edition.INDEX).read_bytes(), source or root / "keys")
    files = edition.files(body, maps=False)
    get([f["name"] for f in files])
    for f in files:
        stem, ending = f["name"].split(".", 1)
        if edition.about(to / f["name"], stem.rsplit("-", 1)[0], ending) != f:
            raise ValueError(f"{f['name']} is damaged")
    return body["edition"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="trailgood.appfiles", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["overview", "make", "lay-out", "bundle"])
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--from", dest="source", type=Path, help="a folder that `lay-out` made, instead of the release")
    args = parser.parse_args()
    if (args.out is None) != (args.step in ("overview", "make")):
        parser.error("lay-out and bundle need a folder, the others take none")
    if args.step == "overview":
        overview()
    elif args.step == "make":
        print(after_build(draw=False))
    elif args.step == "lay-out":
        number = lay_out(args.out, OUT, CACHE)
        print(f"Edition {number} is in {args.out}, signed with a throwaway key. Never put {TEST_KEY}.pub into an app that others get.")
    else:
        number = bundle(args.out, args.source)
        print(f"Edition {number} is in {args.out}." + (" It is signed with a throwaway key and only for tests." if args.source else ""))


if __name__ == "__main__":
    main()
