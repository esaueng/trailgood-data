"""The steps of `python -m trailgood`, for one region or many at once.

They are not in __main__.py because other processes, which do most of the work, cannot import from there.
"""

import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import shapely

from . import appfiles, edition, osm, output, pack, sources
from .build import Build

ROOT = Path(__file__).resolve().parent.parent
CACHE, OUT = ROOT / ".cache", ROOT / "out"
REGIONS = sorted(p.stem for p in (ROOT / "regions").glob("*.json"))
OVERVIEW = 9  # zoom: one more would make the map of all Michigan about three times as large


def region(name: str) -> dict:
    return json.loads((ROOT / "regions" / f"{name}.json").read_text())


def fetch(names: list[str]) -> None:
    tool = shutil.which("pmtiles", path=str(ROOT / ".tools")) or shutil.which("pmtiles")
    if not tool:
        sys.exit("Install the pmtiles command first: https://github.com/protomaps/go-pmtiles/releases")
    for name in names:
        (CACHE / name).mkdir(parents=True, exist_ok=True)
    newest = max(json.loads(sources.get("https://build-metadata.protomaps.dev/builds.json")), key=lambda b: b["key"])
    maps = {
        "basemap": (f"https://build.protomaps.com/{newest['key']}",),
        "terrain": ("https://download.mapterhorn.com/planet.pmtiles", "--maxzoom=12"),
    }

    def cut(to: Path, where: str, url: str, *extra: str) -> None:
        subprocess.run([tool, "extract", url, str(to), where, *extra], check=True, capture_output=True)

    boxes = [shapely.box(*region(name)["bbox"]) for name in REGIONS]
    state = CACHE / "state.geojson"
    # Around all regions without a dent, so that the lakes between them are not holes in the map.
    state.write_text(shapely.to_geojson(shapely.convex_hull(shapely.union_all(boxes))))
    wanted = [(CACHE / "overview.new.pmtiles", f"--region={state}", *maps["basemap"], f"--maxzoom={OVERVIEW}")]
    for name in names:
        box = f"--bbox={','.join(map(str, region(name)['bbox']))}"
        wanted += [(CACHE / name / f"{kind}.new.pmtiles", box, *source) for kind, source in maps.items()]

    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(sources.fetch_all, CACHE), *(pool.submit(cut, *w) for w in wanted)]
        for job in jobs:
            job.result()
    osm.extract(CACHE / "osm.pbf", {CACHE / name / "osm.new.json": region(name) for name in names})
    # Only when all of it has arrived. A mix of old and new would not match the maps that are published.
    for name in names:
        for new in (*(f"{kind}.new.pmtiles" for kind in maps), "osm.new.json"):
            (CACHE / name / new).replace(CACHE / name / new.replace(".new", ""))
    (CACHE / "overview.new.pmtiles").replace(CACHE / "overview.pmtiles")


def build(name: str) -> tuple[str, list[str]]:
    """Build one region. Returns what to print and what is not accounted for."""
    made = Build(ROOT, name)
    hikes, unassigned = made.run(), made.unassigned()
    if faults := made.faults(hikes):
        raise RuntimeError("\n".join([f"{name} contradicts itself:", *faults]))
    out = OUT / name
    output.write(hikes, unassigned, made.region, made.retrieved, made.listed, out, made.gone)
    packed = pack.pack(name, CACHE / name, out)
    pack.verify(packed)
    with zipfile.ZipFile(packed) as z:  # for the publishing job, which makes the pack again
        (out / "manifest.json").write_bytes(z.read("manifest.json"))
    said = f"{name}: {len(hikes)} hikes {dict(Counter(h['confidence'] for h in hikes))}, {packed.stat().st_size / 1e6:.0f} MB"
    problems = [f"{name}: no hike uses {n}. Add it to hikes/ or to `skipped`." for n in unassigned]
    return said, problems + [f"{name}: no source shows {i} as open to walkers any more" for i in made.gone]


def doubled_ids() -> list[str]:
    """Hike ids that two entries in hikes/ share, in one region or in two."""
    return appfiles.twice(h["id"] for name in REGIONS for h in json.loads((ROOT / "hikes" / f"{name}.json").read_text())["hikes"])


def app_files() -> str:
    """Only after a build of every region, as the app gets all of them in one edition."""
    draft = appfiles.make([region(name) for name in REGIONS], OUT, CACHE)
    small = sum(f["bytes"] for f in edition.files(draft, maps=False))
    return f"app: {sum(r['hikes'] for r in draft['regions'])} hikes, {small / 1e6:.1f} MB without the maps of the regions"


def spread(step, names: list[str]) -> list:
    """`step` for every region, a few at a time. Each needs about a gigabyte of memory."""
    if len(names) == 1:
        return [step(names[0])]
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1, len(names))) as pool:
        return list(pool.map(step, names))
