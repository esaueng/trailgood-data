"""Download the open data the build uses. Every file is stored with where and when it came from."""

import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from threading import Event, Thread

DNR = "https://gisagoegle.state.mi.us/arcgis/rest/services/DNR/DNRTrailsOPENDATA/MapServer"
USFS = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_TrailNFSPublish_01/MapServer/0"
PLACES = "https://services3.arcgis.com/Jdnp1TjADvSDxMAX/arcgis/rest/services"
MICHIGAN_OSM = "https://download.geofabrik.de/north-america/us/michigan-latest.osm.pbf"
FORESTS = ("0904", "0907", "0910")  # Huron-Manistee, Ottawa and Hiawatha
AGENT = {"User-Agent": "trailgood-data/0.1"}


# Official lines that can confirm a trail drawn from OpenStreetMap: who says so, the layer, which lines, and its number field.
ALSO = {
    "oakland": (
        "Oakland County",
        "https://gisservices.oakgov.com/arcgis/rest/services/Enterprise/EnterpriseRecreationDataMapService/MapServer/1",
        "Status='Existing' AND Type IN ('Park Path','Trail/Shared-Use Path') AND PublicPrivate<>'Private' AND Pedestrian<>'No'",
        "OBJECTID",
    ),
    "ottawa": (
        "Ottawa County",
        "https://gis.miottawa.org/arcgis/rest/services/HostedServices/NonMotorizedPathways/FeatureServer/2",
        "Status='Existing' AND RouteType='Separated Pathway/Shared Use Path'",
        "OBJECTID",
    ),
    "usfws": (
        "U.S. Fish and Wildlife Service",
        "https://services.arcgis.com/QVENGdaPbd4LUkLV/arcgis/rest/services/FWS_HQ_Trails_Cycle_3_Public_View/FeatureServer/1",
        "STATE='MI' AND TRUSE LIKE '%Hiker%'",
        "OBJECTID",
    ),
}

# Who owns the land, to tell where paths without a name are open to all: the layer, which land, its fields, and how much at once.
LAND = {
    "land_dnr": (
        f"{PLACES}/DNRLOTSParcelsOPENDATA/FeatureServer/0",
        "DivisionDepartment IN ('Forest Resources Division','Wildlife Division','Parks and Recreation Division',"
        "'Fisheries Division','Mackinac Island Park Commission')",
        "ObjectID",
        1000,
    ),
    # Of the towns and counties only parks, nature areas and forests. Their other land has golf courses and summer camps.
    # Of nature conservancies and the like what is open, as most of their preserves are. Not of private owners: hunting clubs
    # are given as open too, by default. And all land that is closed.
    "land_usgs": (
        "https://services.arcgis.com/v01gqwM5QqNysAAi/arcgis/rest/services/Fee_Managers_PADUS/FeatureServer/0",
        "State_Nm='MI' AND (Pub_Access='XA' OR Pub_Access='OA' AND (Mang_Type IN ('FED','NGO')"
        " OR Mang_Type IN ('LOC','DIST','JNT') AND Des_Tp IN ('LP','LCA','LRMA')))",
        "OBJECTID,Unit_Nm,Mang_Type,Pub_Access",
        200,
    ),
}

NPS = "https://www.nps.gov/{0}/park-alerts-{0}.json"  # what a park says on its own pages
MOST = 1_000_000  # bytes of that. The longest so far has 5,000

BUSY = 61  # seconds to wait when a server has had enough requests for this minute
FEWEST = 100  # features to ask for at once, at least, however often an answer breaks off
MOTOR = {"orv_routes": 11, "orv_trails": 12, "motorcycle": 13, "cycle_trail": 14, "snowmobile": 15}


class SourceError(RuntimeError):
    """A source answered with an error or with less data than it says it has."""


def get(url: str, timeout: float = 90, tries: int = 3, most: int | None = None) -> bytes:
    """What a server answers, or no more than `most` bytes of it. `timeout` is for each wait, not for all of the answer."""
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as r:
                return r.read() if most is None else r.read(most)
        except (OSError, HTTPException):  # the second when an answer breaks off
            if attempt == tries - 1:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def download(url: str, target: Path, waits=(10, 60, 180), timeout: float = 60) -> None:
    """A large file, tried again after each wait. One that breaks off halfway never becomes `target`."""
    part = target.with_suffix(".part")
    for wait in (*waits, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as r, part.open("wb") as f:
                size = int(r.headers["Content-Length"])
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            if (got := part.stat().st_size) != size:  # a connection that closes early raises no error
                raise OSError(f"{url}: expected {size} bytes, got {got}")
            part.replace(target)
            return
        except OSError as error:
            if wait is None:
                error.add_note(f"While downloading {url}")
                raise
            time.sleep(wait)


def arcgis_features(layer: str, params: dict, oid: str, page: int = 2000, fetch=get, at_once: int = 4) -> list[dict]:
    """Every feature of an ArcGIS layer. Raises unless exactly the advertised number arrives."""

    def query(extra: dict) -> dict:
        url = f"{layer}/query?{urllib.parse.urlencode({'where': '1=1', **extra, **params})}"
        reply = json.loads(fetch(url))
        for _ in range(3):
            if reply.get("error", {}).get("code") != 429:
                break
            time.sleep(BUSY)  # so many requests a minute, and no more
            reply = json.loads(fetch(url))
        if "error" in reply:
            raise SourceError(f"{layer}: {reply['error']}")
        return reply

    count = query({"returnCountOnly": "true", "f": "json"})["count"]

    lost = Event()

    def some(offset: int, size: int) -> list[dict]:
        if lost.is_set():  # the others need not find out by themselves
            raise SourceError(f"{layer}: no whole answer")
        wanted = {
            "outFields": "*",
            "outSR": 4326,
            "geometryPrecision": 6,
            "orderByFields": oid,
            "resultOffset": offset,
            "resultRecordCount": size,
            "f": "geojson",
        }
        try:
            return query(wanted)["features"]
        except ValueError as error:  # a server with too much to send may stop anywhere, and not say so
            if size < 2 * FEWEST:
                lost.set()
                raise SourceError(f"{layer}: no whole answer for {size} features") from error
        half = size // 2
        return some(offset, half) + some(offset + half, size - half)

    offsets = range(0, count, page)
    if at_once == 1:  # without other threads, as Python waits for those of a pool before it ends, whoever has given up on them
        features = [f for offset in offsets for f in some(offset, page)]
    else:
        with ThreadPoolExecutor(at_once) as pool:
            features = [f for part in pool.map(lambda offset: some(offset, page), offsets) for f in part]
    if len({f["properties"][oid] for f in features}) != count or len(features) != count:
        raise SourceError(f"{layer}: expected {count} features, got {len(features)}")
    return features


def save(path: Path, url: str, features: list[dict], **more) -> None:
    body = {"source": url, "retrieved": datetime.now(UTC).isoformat(timespec="seconds"), **more, "features": features}
    part = path.with_suffix(".part")
    part.write_text(json.dumps(body))
    part.replace(path)


def described(features: list[dict]) -> int:
    """How many places have a description with any letters in it."""
    from .claims import description  # which needs this module

    places = [f["properties"] for f in features if f["properties"].get("ID") and f["properties"].get("Description2")]
    return sum(any(c.isalpha() for c in description(p)) for p in places)


def fetch_land(cache: Path) -> None:
    """Public land, which only `propose` needs. It is large and changes slowly."""
    for name, (url, where, fields, page) in LAND.items():
        save(cache / f"{name}.json", url, arcgis_features(url, {"where": where, "outFields": fields}, fields.split(",")[0], page))


def fetch_alerts(cache: Path, seconds: float = 60) -> None:
    """What each national park says about closures, with its own date, as one can fail while the others answer.

    Then its last copy is kept, or it is left out when there is none. The DNR's closures never wait for this: whoever has not
    sent everything after so many `seconds` has failed, also when some of it still comes in.
    """
    from .parks import PARKS, check  # which needs this module

    path = cache / "nps_alerts.json"
    try:
        before = json.loads(path.read_text())["parks"]
    except (OSError, ValueError, KeyError):
        before = {}
    answers = {}

    def ask(code: str) -> None:
        url = NPS.format(code)
        try:
            alerts = json.loads(get(url, timeout=20, tries=2, most=MOST))
            check(code, alerts)
            answers[code] = {"source": url, "retrieved": datetime.now(UTC).isoformat(timespec="seconds"), "alerts": alerts}
        except Exception as error:  # whatever is wrong with that page
            answers[code] = repr(error)

    # Nobody can stop a thread that waits for a server, but nothing has to wait for one like these.
    waiting, until = [Thread(target=ask, args=(code,), daemon=True) for code in PARKS], time.monotonic() + seconds
    for thread in waiting:
        thread.start()
    for thread in waiting:
        thread.join(max(until - time.monotonic(), 0))
    found = {}
    for code in PARKS:
        answer, kept = answers.get(code, f"no answer in {seconds} s"), before.get(code)
        if isinstance(answer, str):
            print(f"Keeping the alerts of {code} of {kept['retrieved']}: {answer}" if kept else f"Going on without the alerts of {code}: {answer}")
            answer = kept
        if answer:
            found[code] = answer
    part = path.with_suffix(".part")
    part.write_text(json.dumps({"parks": found}))
    part.replace(path)


def fetch_remarks(cache: Path, seconds: float = 90) -> None:
    """The DNR's timber sales, and what an AI has read in their papers and on the pages of parks, for remarks only.

    When there is a problem with one of them, its last copy is kept, or it is left out. The closures never wait for this either: what
    has not come after so many `seconds` has failed.
    """
    from . import places, timber  # which need this module

    jobs = {"timber sales": (timber.fetch, "dnr_timber.json"), "readings of their papers": (timber.fetch_readings, "timber/readings.json")}
    jobs["rules of parks"] = places.fetch, "pages.json"
    said = dict.fromkeys(jobs, f"no answer in {seconds} s")

    def ask(what: str) -> None:
        try:
            jobs[what][0](cache)
            said[what] = None
        except Exception as error:  # whatever is wrong with that server
            said[what] = repr(error)

    waiting, until = [Thread(target=ask, args=(what,), daemon=True) for what in jobs], time.monotonic() + seconds
    for thread in waiting:
        thread.start()
    for thread in waiting:
        thread.join(max(until - time.monotonic(), 0))
    for what, (_, path) in jobs.items():
        if why := said[what]:
            print(f"{'Keeping the last copy of the' if (cache / path).exists() else 'Going on without the'} {what}: {why}")


def fetch_all(cache: Path, quick: bool = False) -> None:
    """Everything, or with `quick` only what the agencies say, which is what closures come from.

    The closures must not wait for the descriptions or the Forest Service, which are on other servers, or for the map of a
    whole route, or for the timber sales. When there is a problem with one of these, the last copy is kept. Far fewer
    descriptions are a problem for `quick`, but the full download, once a week, believes it. A build works without that map
    and without the sales.
    """
    cache.mkdir(parents=True, exist_ok=True)
    forests = {"where": " OR ".join(f"admin_org LIKE '{f}%'" for f in FORESTS)}
    jobs = [
        ("dnr_hiking", f"{DNR}/2", {}, "OBJECTID"),
        ("dnr_closures", f"{DNR}/0", {}, "OBJECTID"),
        ("dnr_reroutes", f"{DNR}/1", {}, "OBJECTID"),
        ("dnr_hunter", f"{DNR}/9", {}, "OBJECTID"),  # walking trails for grouse hunters, open to all
        ("dnr_partner", f"{DNR}/10", {}, "OBJECTID"),  # on state land, run by others
        ("dnr_rail", f"{DNR}/16", {}, "OBJECTID"),  # says for each stretch whether hiking is allowed
        ("dnr_biking", f"{DNR}/3", {}, "OBJECTID"),  # these two also have what is not for walkers
        ("dnr_equestrian", f"{DNR}/4", {}, "OBJECTID"),
        ("dnr_iron_belle", f"{DNR}/7", {}, "OBJECTID"),  # all of its route, also what is not built yet
        ("dnr_places", f"{PLACES}/DNRRecreationSearchPointsOPENDATA/FeatureServer/0", {}, "OBJECTID"),  # a description can tell a closure
        ("usfs_trails", USFS, forests, "objectid"),
    ]
    if not quick:
        jobs += [
            ("dnr_parks", f"{PLACES}/DNRManagementBoundariesOPENDATA/FeatureServer/8", {}, "OBJECTID"),
            *((f"dnr_{name}", f"{DNR}/{n}", {}, "OBJECTID") for name, n in MOTOR.items()),
            *((f"also_{name}", url, {"where": where}, oid) for name, (_, url, where, oid) in ALSO.items()),
        ]

    def run(job):
        name, url, params, oid = job
        path = cache / f"{name}.json"
        try:
            features = arcgis_features(url, params, oid)
            if name == "dnr_places":
                before = described(json.loads(path.read_text())["features"]) if quick and path.exists() else 0
                if (now := described(features)) <= before / 2:
                    raise SourceError(f"{url}: {now} descriptions, {before} before")
        except Exception as error:  # whatever is wrong with that server
            if name in ("dnr_places", "dnr_iron_belle", "usfs_trails") and path.exists():
                print(f"Keeping {name} of {json.loads(path.read_text())['retrieved']}: {error}")
            elif name == "dnr_iron_belle":
                print(f"Going on without {name}: {error}")
            else:
                error.add_note(f"While downloading {name} from {url}")
                raise
            return
        save(path, url, features)

    def osm():
        target = cache / "osm.pbf"
        if not target.exists() or time.time() - target.stat().st_mtime >= 6 * 86400:
            download(MICHIGAN_OSM, target)

    with ThreadPoolExecutor(5) as pool:
        others = [pool.submit(fetch_alerts, cache), pool.submit(fetch_remarks, cache)]
        for done in [*([] if quick else [pool.submit(osm)]), *(pool.submit(run, j) for j in jobs), *others]:
            done.result()
