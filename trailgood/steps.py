"""The steps of `python -m trailgood`, for one region or many at once.

They are not in __main__.py because other processes, which do most of the work, cannot import from there.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from . import osm, output, pack, sources, timber
from .build import Build, official_lines
from .files import CACHE, OUT, ROOT

REGIONS = sorted(p.stem for p in (ROOT / "regions").glob("*.json"))


def region(name: str) -> dict:
    return json.loads((ROOT / "regions" / f"{name}.json").read_text())


def asked(names: list[str]) -> set[int]:
    """The ways of OpenStreetMap that hikes of these regions name by their number. A new region has no hikes yet."""
    files = [ROOT / "hikes" / f"{name}.json" for name in names]
    hikes = [h for f in files if f.exists() for h in json.loads(f.read_text())["hikes"]]
    return {way for h in hikes for way in h.get("also_on", [])}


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

    def cut(name: str, kind: str) -> None:
        url, *extra = maps[kind]
        box = f"--bbox={','.join(map(str, region(name)['bbox']))}"
        to = str(CACHE / name / f"{kind}.new.pmtiles")
        subprocess.run([tool, "extract", url, to, box, *extra], check=True, capture_output=True)

    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(sources.fetch_all, CACHE), *(pool.submit(cut, n, kind) for n in names for kind in maps)]
        for job in jobs:
            job.result()
    osm.extract(CACHE / "osm.pbf", {CACHE / name / "osm.new.json": region(name) for name in names}, official_lines(CACHE), asked(names))
    # Only when all of it has arrived. A mix of old and new would not match the maps that are published, so the time limit of the
    # daily check cannot stop it any more from here on.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    for name in names:
        for new in (*(f"{kind}.new.pmtiles" for kind in maps), "osm.new.json"):
            (CACHE / name / new).replace(CACHE / name / new.replace(".new", ""))


def build(name: str) -> tuple[str, list[str]]:
    """Build one region. Returns what to print and what is not accounted for."""
    made = Build(ROOT, name, timber.ask)
    hikes, unassigned = made.run(), made.unassigned()
    if faults := made.faults(hikes):
        raise RuntimeError("\n".join([f"{name} contradicts itself:", *faults]))
    out = OUT / name
    shown = {n for h in hikes for n in h["access"]["notes"]}
    unused = [a.note for a in made.alerts if a.note not in shown]
    output.write(hikes, unassigned, made.region, made.retrieved, made.listed, out, made.gone, unused)
    packed = pack.pack(name, CACHE / name, out)
    pack.verify(packed)
    with zipfile.ZipFile(packed) as z:  # for the publishing job, which makes the pack again
        (out / "manifest.json").write_bytes(z.read("manifest.json"))
    said = f"{name}: {len(hikes)} hikes {dict(Counter(h['confidence'] for h in hikes))}, {packed.stat().st_size / 1e6:.0f} MB"
    problems = [f"{name}: no hike uses {n}. Add it to hikes/ or to `skipped`." for n in unassigned]
    if made.no_outline:
        problems.append(f"{name}: OpenStreetMap has no {made.no_outline}, so nobody can tell which hikes are in it. See trailgood/parks.py")
    return said, problems + [f"{name}: no source shows {i} as open to walkers any more" for i in made.gone]


def spread(step, names: list[str]) -> list:
    """`step` for every region, a few at a time. Each needs about a gigabyte of memory."""
    if len(names) == 1:
        return [step(names[0])]
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1, len(names))) as pool:
        return list(pool.map(step, names))
