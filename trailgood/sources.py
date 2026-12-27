"""Download the open data the build uses. Every file is stored with where and when it came from."""

import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

DNR = "https://gisagoegle.state.mi.us/arcgis/rest/services/DNR/DNRTrailsOPENDATA/MapServer"
USFS = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_TrailNFSPublish_01/MapServer/0"
AGENT = {"User-Agent": "trailgood-data/0.1"}


class SourceError(RuntimeError):
    """A source answered with an error or with less data than it says it has."""


def get(url: str, timeout: float = 90, tries: int = 3) -> bytes:
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as r:
                return r.read()
        except OSError:
            if attempt == tries - 1:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def arcgis_features(layer: str, params: dict, oid: str, page: int = 2000, fetch=get) -> list[dict]:
    """Every feature of an ArcGIS layer. Raises unless exactly the advertised number arrives."""

    def query(extra: dict) -> dict:
        reply = json.loads(fetch(f"{layer}/query?{urllib.parse.urlencode({'where': '1=1', **params, **extra})}"))
        if "error" in reply:
            raise SourceError(f"{layer}: {reply['error']}")
        return reply

    count = query({"returnCountOnly": "true", "f": "json"})["count"]

    def one(offset: int) -> list[dict]:
        return query(
            {
                "outFields": "*",
                "outSR": 4326,
                "geometryPrecision": 6,
                "orderByFields": oid,
                "resultOffset": offset,
                "resultRecordCount": page,
                "f": "geojson",
            }
        )["features"]

    with ThreadPoolExecutor(4) as pool:
        features = [f for part in pool.map(one, range(0, count, page)) for f in part]
    if len({f["properties"][oid] for f in features}) != count or len(features) != count:
        raise SourceError(f"{layer}: expected {count} features, got {len(features)}")
    return features


def save(path: Path, url: str, features: list[dict]) -> None:
    body = {"source": url, "retrieved": datetime.now(UTC).isoformat(timespec="seconds"), "features": features}
    part = path.with_suffix(".part")
    part.write_text(json.dumps(body))
    part.replace(path)


def fetch_all(region: dict, cache: Path, quick: bool = False) -> None:
    """Everything, or with `quick` only what the agencies say, which is what closures come from."""
    cache.mkdir(parents=True, exist_ok=True)
    box = {
        "geometry": ",".join(map(str, region["bbox"])),
        "geometryType": "esriGeometryEnvelope",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
    }
    # The state layers are fetched whole: long trails leave the region.
    jobs = [
        ("dnr_hiking", f"{DNR}/2", {}, "OBJECTID"),
        ("dnr_closures", f"{DNR}/0", {}, "OBJECTID"),
        ("dnr_reroutes", f"{DNR}/1", {}, "OBJECTID"),
        ("dnr_motorized", f"{DNR}/16", {"where": "TrailUseCategory='Motorized'"}, "OBJECTID"),
        ("usfs_trails", USFS, box, "objectid"),
    ]

    def run(job):
        name, url, params, oid = job
        save(cache / f"{name}.json", url, arcgis_features(url, params, oid))

    def osm():
        target = cache / "osm.pbf"
        if target.exists() and time.time() - target.stat().st_mtime < 6 * 86400:
            return
        part = target.with_suffix(".part")
        request = urllib.request.Request(region["osm_extract"], headers=AGENT)
        with urllib.request.urlopen(request, timeout=120) as r, part.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        part.replace(target)

    with ThreadPoolExecutor(5) as pool:
        for done in [*([] if quick else [pool.submit(osm)]), *(pool.submit(run, j) for j in jobs)]:
            done.result()
