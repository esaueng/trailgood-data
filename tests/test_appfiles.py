"""The files for the app, from two made-up regions."""

import base64
import gzip
import json
import math
import re
import subprocess
import zipfile
from datetime import date
from pathlib import Path

import pytest
import shapely

from trailgood import appfiles, contours, edition, output, pack, staying, watch

AREAS = [{"id": i, "name": i.upper(), "counties": ["C"], "bbox": [-84, 44, -83, 46]} for i in ("east", "west")]
READ = {"dnr_closures": "2026-12-27T09:00:00+00:00", "also_ottawa": "2026-12-20T09:00:00+00:00"}
LINE = [[(-83.4, 45.0), (-83.41, 45.0), (-83.42, 45.00001), (-83.43, 45.01)], [(-83.43, 45.01), (-83.43, 45.02)]]


def hike(name, status="unknown", sections=(), digest="a", as_of=None, parking=()):
    access = {"status": status, "closed_miles": 0.0, "sections_placed": None, "reasons": [], "notes": []}
    access |= {"season": None, "as_of": as_of, "barred": False}
    known = dict.fromkeys(("walk_miles", "circuit_miles", "ends_apart_m", "road_miles", "climb_ft", "surface", "about", "other_source_shows", "may_be_private", "way_back"))
    known |= {"id": name, "name": name.title(), "place": "Größe Park", "shape": "one_way", "trail_miles": 3.0}
    known |= {"confidence": "unverified", "sources": ["OpenStreetMap"], "issues": [], "remarks": [], "links": []}
    return known | {"access": access, "digest": digest, "parking": list(parking), "geometry": shapely.MultiLineString(LINE), "_sections": list(sections)}


SHUT = {"kind": "closed", "status": "Temporarily Closed", "note": "Bridge out", "miles": 0.5, "on_route": True}
SHUT |= {"geometry": shapely.multilinestrings([[(-83.400001, 45.000001), (-83.41, 45.0)]])}


def write(hikes, area, read, listed, out, maps):
    """As a build of one region does."""
    output.write(hikes, [], area, read, listed, out / area["id"])
    with zipfile.ZipFile(pack.pack(area["id"], maps / area["id"], out / area["id"])) as z:
        (out / area["id"] / "manifest.json").write_bytes(z.read("manifest.json"))


@pytest.fixture
def build(tmp_path, monkeypatch):
    out, maps = tmp_path / "out", tmp_path / "maps"
    for area in AREAS:
        (maps / area["id"]).mkdir(parents=True)
        for kind in ("basemap", "terrain"):
            (maps / area["id"] / f"{kind}.pmtiles").write_text(f"{kind} of {area['id']}")
    (maps / "overview.pmtiles").write_text("all of it")

    def make(day="2026-12-27", read=READ, listed=5, east=None, west=None, built=1_800_000_000, lined=(), watched=()):
        class Clock(date):
            @classmethod
            def today(cls):
                return date.fromisoformat(day)

        monkeypatch.setattr(output, "date", Clock)
        for area, hikes in zip(AREAS, (east or [hike("pine")], west or [hike("oak")]), strict=True):
            write(hikes, area, read, {"dnr_closures": listed}, out, maps)
        (out / edition.BUILT).write_text(json.dumps({"built": built}))
        return appfiles.make(AREAS, out, maps, lined, watched), out / "app"

    return make


def opened(app, file):
    data = (app / file["name"]).read_bytes()
    assert data[:10] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"  # neither a name nor a time
    return json.loads(gzip.decompress(data))


def test_another_day_and_closure_change_only_the_closures(build):
    first, _ = build()
    later = {"dnr_closures": "2026-12-28T17:00:00+00:00", "also_ottawa": "2026-12-28T17:00:00+00:00"}
    shut = hike("pine", "partly_closed", [SHUT], digest="b", as_of=later["dnr_closures"])
    second, app = build("2026-12-28", later, 6, [shut])
    before = edition.files(first)
    assert [f["name"].rsplit("-", 1)[0] for f in edition.files(second) if f not in before] == ["closures"]
    text = (app / second["regions"][0]["trails"]["name"]).read_bytes()
    assert not re.search(rb"2026-|access|closed|digest|listed|retrieved", gzip.decompress(text))
    again, _ = build("2026-12-28", later, 6, [shut])
    assert again == second


def test_a_changed_fact_changes_the_trails_of_its_region_only(build):
    first, _ = build()
    second, _ = build(west=[hike("oak") | {"trail_miles": 3.1}])
    assert first["regions"][0] == second["regions"][0] and first["regions"][1]["trails"] != second["regions"][1]["trails"]
    assert first["closures"] == second["closures"] and first["catalog"] != second["catalog"]


def test_heights_are_next_to_the_hikes_and_change_nothing_else(build, monkeypatch):
    first, app = build()  # the terrain here is not one, so there are none
    before = [opened(app, r["trails"]) for r in first["regions"]]
    assert all("heights" not in trails for trails in before)
    monkeypatch.setattr(appfiles.heights, "of_region", lambda region, *_: ({"pine": "_{B @"}, {}) if region == "east" else None)
    second, app = build()
    east, west = (opened(app, r["trails"]) for r in second["regions"])
    assert east.pop("heights") == {"pine": "_{B @"} and [east, west] == before
    assert first["catalog"] == second["catalog"] and first["closures"] == second["closures"]


def test_the_app_gets_the_climb_over_bridges(build, monkeypatch):
    walks = [hike(name) | {"walk_miles": 3.0, "climb_ft": 400.0, "low_ft": 600, "high_ft": 700} for name in ("pine", "elm")]
    first, app = build(east=walks)
    regional = {p: p.read_bytes() for p in (app.parent / "east").iterdir()}
    monkeypatch.setattr(appfiles.heights, "of_region", lambda region, *_: ({}, {"pine": {"climb_ft": 250.0, "climb_back_ft": 90.0}}) if region == "east" else None)
    second, app = build(east=walks)
    trails, catalog = opened(app, second["regions"][0]["trails"])["features"], opened(app, second["catalog"])["hikes"]
    assert [f["properties"]["climb_ft"] for f in trails] == [250, 400] and [h["climb_ft"] for h in catalog] == [250, 400, None]
    assert [f["properties"]["climb_back_ft"] for f in trails] == [90, None] == [h["climb_back_ft"] for h in catalog[:2]]
    # What each region publishes stays as it is.
    assert regional == {p: p.read_bytes() for p in (app.parent / "east").iterdir()} and first["regions"][1] == second["regions"][1]


def test_every_hike_says_what_is_known_about_closures(build):
    draft, app = build(east=[hike("pine", "partly_closed", [SHUT]), hike("elm")])
    found = opened(app, draft["closures"])
    assert found["read"] == READ and set(found["hikes"]) == {"pine", "elm", "oak"}
    assert found["hikes"]["elm"]["access"]["status"] == "unknown" and found["hikes"]["elm"]["sections"] == []
    section = {k: SHUT[k] for k in ("kind", "status", "note", "on_route")}
    assert found["hikes"]["pine"]["sections"] == [section | {"lines": [[[-83.400001, 45.000001], [-83.41, 45.0]]]}]


def test_the_catalog_has_every_hike_and_nothing_about_closures(build):
    draft, app = build(east=[hike("pine", "partly_closed", [SHUT])])
    hikes = opened(app, draft["catalog"])["hikes"]
    assert [(h["id"], h["region"]) for h in hikes] == [("pine", "east"), ("oak", "west")]
    assert list(hikes[0]) == ["id", "region", *appfiles.FACTS, "loop_miles", "point", "bbox", "line"]
    assert "clos" not in json.dumps(hikes)
    assert hikes[0]["bbox"] == [-83.43, 45.0, -83.4, 45.02] and hikes[0]["climb_ft"] is None


def test_the_catalog_says_how_long_a_loop_is_and_the_region_has_the_way_back(build):
    way = {"miles": 1.0, "loop_miles": 4.0, "road_miles": 1.0, "main_road_miles": 0, "climb_ft": 10.0, "parts": []}
    draft, app = build(east=[hike("pine") | {"way_back": way}, hike("elm")])
    assert [h["loop_miles"] for h in opened(app, draft["catalog"])["hikes"]] == [4.0, None, None]
    trails = opened(app, draft["regions"][0]["trails"])["features"]
    assert [f["properties"]["way_back"] for f in trails] == [way, None]


def test_the_point_is_on_the_trail(build):
    lot = {"lon": -83.4301, "lat": 45.021, "name": None, "osm": "node/1"}
    draft, app = build(east=[hike("pine", parking=[lot]), hike("elm")])
    by_parking, alone, _ = (h["point"] for h in opened(app, draft["catalog"])["hikes"])
    assert by_parking == [-83.43, 45.02]
    assert shapely.MultiLineString(LINE).distance(shapely.Point(alone)) < 1e-5


def test_the_point_can_be_between_two_corners():
    straight = shapely.multilinestrings([[(-83.40, 45.0), (-83.38, 45.01)]])  # 2 km
    assert appfiles.point_on(straight, [{"lon": -83.39, "lat": 45.005}]) == [-83.39, 45.005]
    lon, lat = appfiles.point_on(straight, [{"lon": -83.391, "lat": 45.0065}])
    assert straight.distance(shapely.Point(lon, lat)) < 1e-5
    # As near as it gets on the ground, not in degrees.
    away = [math.hypot((x + 83.391) * 78_700, (y - 45.0065) * 111_320) for x, y in [(lon, lat), *(straight.geoms[0].interpolate(i / 1000, normalized=True).coords[0] for i in range(1001))]]
    assert away[0] < min(away) + 1


def test_a_box_is_never_smaller_than_the_trail():
    box = appfiles.box_of(shapely.multilinestrings([[(-83.400001, 45.000001), (-83.300009, 45.100009)]]))
    assert box == [-83.40001, 45.0, -83.3, 45.10001]


def decoded(text):
    """As the README tells it."""
    numbers, n, shift = [], 0, 0
    for c in text:
        value = ord(c) - 63
        n |= (value & 31) << shift
        shift += 5
        if value < 32:
            numbers.append(~(n >> 1) if n & 1 else n >> 1)
            n = shift = 0
    lat = lon = 0
    points = []
    for a, b in zip(numbers[::2], numbers[1::2], strict=True):
        lat, lon = lat + a, lon + b
        points.append((lon / 1e5, lat / 1e5))
    return points


def test_lines_are_encoded_as_everyone_does():
    # The example in Google's description of the format, which has the latitude first.
    points = [(-120.2, 38.5), (-120.95, 40.7), (-126.453, 43.252)]
    assert appfiles.encoded(points) == "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
    assert decoded(appfiles.encoded(points)) == points


def test_the_example_in_the_readme():
    text = (Path(__file__).parent.parent / "README.md").read_text()
    line, points = re.search(r'"line": \["([^"]+)"\]` is one line through\s+`(\[\[.*?\]\])`', text).groups()
    assert decoded(line) == [tuple(p) for p in json.loads(points)] and appfiles.encoded(json.loads(points)) == line


def test_a_line_stays_near_the_route():
    wavy = shapely.LineString([(-83.4 + i / 5000, 45 + (i % 7) / 9000) for i in range(300)])
    loop = shapely.Point(-83.5, 45).buffer(0.001).exterior
    route = shapely.MultiLineString([wavy, loop])
    lines = [shapely.LineString(decoded(t)) for t in appfiles.outline(route)]
    assert len(lines) == 2 and sum(len(x.coords) for x in lines) < 366
    ours, theirs = (shapely.transform(shapely.union_all(g), lambda p: p * [78_700, 111_320]) for g in (lines, [route]))
    assert ours.hausdorff_distance(theirs) < appfiles.OFF + 1


def test_builds_that_do_not_belong_together_are_refused(build, tmp_path):
    build()
    out, maps = tmp_path / "out", tmp_path / "maps"
    write([hike("oak")], AREAS[1], READ | {"dnr_closures": "later"}, {}, out, maps)
    with pytest.raises(RuntimeError, match="other downloads"):
        appfiles.make(AREAS, out, maps)
    build()
    (maps / "west" / "terrain.pmtiles").write_text("another map")
    with pytest.raises(RuntimeError, match="west: these are not the maps"):
        appfiles.make(AREAS, out, maps)
    build_file = out / "east" / "closures.geojson"
    build_file.write_text(build_file.read_text() + " ")
    with pytest.raises(RuntimeError, match="east: these are not the files"):
        appfiles.make(AREAS, out, maps)


def test_the_files_of_an_earlier_build_are_refused(build, tmp_path):
    draft, app = build()
    maps = tmp_path / "maps"
    assert edition.gather(draft, AREAS, app, maps)
    write([hike("oak")], AREAS[1], READ | {"dnr_closures": "2026-12-28T17:00:00+00:00"}, {}, app.parent, maps)
    with pytest.raises(ValueError, match="west is of another build"):
        edition.gather(draft, AREAS, app, maps)


def test_a_failed_download_keeps_the_last_overview(tmp_path, monkeypatch):
    (tmp_path / "overview.pmtiles").write_text("old")
    monkeypatch.setattr(appfiles.shutil, "which", lambda *_, **__: "pmtiles")
    monkeypatch.setattr(appfiles.sources, "get", lambda _: b'[{"key": "1.pmtiles"}]')

    def run(command, **_):
        Path(command[3]).write_text("new")
        if broken:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", run)
    broken = True
    with pytest.raises(subprocess.CalledProcessError):
        appfiles.overview(tmp_path)
    assert (tmp_path / "overview.pmtiles").read_text() == "old"
    broken = False
    appfiles.overview(tmp_path)
    assert (tmp_path / "overview.pmtiles").read_text() == "new"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "regions").mkdir()
    (tmp_path / "keys").mkdir()
    for area in AREAS:
        (tmp_path / "regions" / f"{area['id']}.json").write_text(json.dumps(area))
    return tmp_path


def test_an_edition_can_be_laid_out_and_bundled(build, root):
    build()
    folder = root / "edition"
    first = appfiles.lay_out(folder, root / "out", root / "maps", root)
    signed = (folder / edition.INDEX).read_bytes()
    assert appfiles.lay_out(folder, root / "out", root / "maps", root) == first and (folder / edition.INDEX).read_bytes() == signed
    draft, _ = build(built=1_800_000_060)
    second = appfiles.lay_out(folder, root / "out", root / "maps", root)
    assert (first, second) == (1_800_000_000, 1_800_000_060)  # and with the same key, so that an update can be tried
    build(built=1_700_000_000)
    with pytest.raises(ValueError, match="built before"):
        appfiles.lay_out(folder, root / "out", root / "maps", root)
    body = edition.read((folder / edition.INDEX).read_bytes(), folder)
    assert body["edition"] == second and list(body["regions"][0]) == ["id", "name", "counties", "bbox", "hikes", "trails", "basemap", "terrain"]
    names = {f["name"] for f in edition.files(body)}
    assert {p.name for p in folder.iterdir()} == names | {edition.INDEX, "throwaway.pub"} and len(names) == 10
    appfiles.bundle(root / "bundle", folder, root)
    assert {p.name for p in (root / "bundle").iterdir()} == {n for n in names if not n.startswith(("basemap", "terrain"))} | {edition.INDEX}
    with pytest.raises(SystemExit):
        appfiles.bundle(root / "bundle", folder, root)
    (folder / draft["catalog"]["name"]).write_text("damaged")
    with pytest.raises(ValueError, match="damaged"):
        appfiles.bundle(root / "other", folder, root)


def test_height_lines_are_in_the_index_but_not_in_the_app(build, root):
    without, _ = build()
    for region in ("east", "west"):
        (root / "maps" / region / "contours.pmtiles").write_text(f"lines of {region}")
    draft, _ = build(built=1_800_000_060, lined={"west"})  # those of the east are there, but not good
    east, west = draft["regions"]
    assert "contours" not in east and west.pop("contours")["name"].startswith("contours-west-")
    assert draft["regions"] == without["regions"]  # everything else is as it was, the pack of the region too
    appfiles.lay_out(root / "edition", root / "out", root / "maps", root)
    body = edition.read((root / "edition" / edition.INDEX).read_bytes(), root / "edition")
    assert [list(r)[5:] for r in body["regions"]] == [["trails", "basemap", "terrain"], ["trails", "basemap", "terrain", "contours"]]
    assert (root / "edition" / body["regions"][1]["contours"]["name"]).read_text() == "lines of west"
    appfiles.bundle(root / "bundle", root / "edition", root)
    assert not list((root / "bundle").glob("contours*"))
    # An index never names a file that is not next to it.
    build(built=1_800_000_120, lined={"west"})
    (root / "maps" / "west" / "contours.pmtiles").write_text("other lines")
    appfiles.lay_out(root / "third", root / "out", root / "maps", root)
    body = edition.read((root / "third" / edition.INDEX).read_bytes(), root / "third")
    assert not any("contours" in r for r in body["regions"]) and {f["name"] for f in edition.files(body)} <= {p.name for p in (root / "third").iterdir()}


def test_maps_for_the_watch_are_in_the_index_and_only_the_one_of_the_state_in_the_app(build, root):
    without, _ = build()
    for place in ("east", "west", "state"):
        staying.stored(root / "maps", place).write_text(f"small map of {place}")
    draft, _ = build(built=1_800_000_060, watched={"west", "state"})  # that of the east is there, but not good
    assert draft["watch"]["name"].startswith("watch-") and "watch" not in draft["regions"][0]
    assert draft["regions"][1]["watch"]["name"].startswith("watch-west-")
    assert edition.without_lost(draft, ()) == without | {"edition": 1_800_000_060}  # everything else is as it was
    appfiles.lay_out(root / "edition", root / "out", root / "maps", root)
    body = edition.read((root / "edition" / edition.INDEX).read_bytes(), root / "edition")
    assert list(body) == ["format", "edition", "published", *edition.WHOLE, "watch", "regions"] and body["format"] == 1
    assert [list(r)[5:] for r in body["regions"]] == [["trails", "basemap", "terrain"], ["trails", "basemap", "terrain", "watch"]]
    assert all(set(file) == {"name", "bytes", "sha256"} for file in staying.of(body).values())
    assert (root / "edition" / body["regions"][1]["watch"]["name"]).read_text() == "small map of west"
    appfiles.bundle(root / "bundle", root / "edition", root)
    assert [p.read_text() for p in (root / "bundle").glob("watch*")] == ["small map of state"]
    # An index never names a file that is not next to it.
    build(built=1_800_000_120, watched={"west", "state"})
    staying.stored(root / "maps", "state").write_text("another map")
    staying.stored(root / "maps", "west").unlink()
    appfiles.lay_out(root / "third", root / "out", root / "maps", root)
    body = edition.read((root / "third" / edition.INDEX).read_bytes(), root / "third")
    assert staying.of(body) == {} and {f["name"] for f in edition.files(body)} <= {p.name for p in (root / "third").iterdir()}
    appfiles.bundle(root / "bundled", root / "third", root)
    assert not list((root / "bundled").glob("watch*"))


def test_an_edition_goes_out_when_lines_and_maps_for_the_watch_cannot_be_made(build, root, monkeypatch, capsys):
    build()  # the terrain here is not one
    for name, value in (("OUT", root / "out"), ("CACHE", root / "maps"), ("ROOT", root)):
        monkeypatch.setattr(appfiles, name, value)
    for module, name in ((contours, "make"), (contours, "fitting"), (watch, "make"), (staying, "fitting")):
        monkeypatch.setattr(module, name, lambda step=getattr(module, name): step(root / "maps", root))
    # What an earlier run left, with a note that nobody can read.
    (root / "maps" / "west" / "contours.pmtiles").write_text("lines of west")
    (root / "maps" / "west" / "contours.json").write_text("{")
    (root / "maps" / "west" / "watch.pmtiles").write_text("small map of west")
    (root / "maps" / "west" / "watch.json").write_text("{")
    assert "2 hikes" in appfiles.after_build()
    said = capsys.readouterr().out
    assert "Going on without new height lines" in said and "Going on without height lines" in said
    assert "west: no new map for the watch" in said and "state: no new map for the watch" in said
    draft = json.loads((root / "out" / "app" / edition.DRAFT).read_text())
    assert edition.without_lost(draft, ()) == draft  # nothing that an edition can be without

    def broken():
        raise MemoryError

    monkeypatch.setattr(watch, "make", broken)
    monkeypatch.setattr(staying, "fitting", broken)
    assert "2 hikes" in appfiles.after_build() and json.loads((root / "out" / "app" / edition.DRAFT).read_text()) == draft


def test_an_index_that_no_known_key_signed_is_refused(build, root):
    build()
    appfiles.lay_out(root / "edition", root / "out", root / "maps", root)
    signed = (root / "edition" / edition.INDEX).read_bytes()
    with pytest.raises(ValueError, match="No key"):
        edition.read(signed, root / "keys")
    outer = json.loads(signed)
    outer["payload"] = base64.b64encode(base64.b64decode(outer["payload"]).replace(b'"hikes":1', b'"hikes":2')).decode()
    with pytest.raises(ValueError, match="No key"):
        edition.read(json.dumps(outer).encode(), root / "edition")
