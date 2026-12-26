"""python -m trailgood fetch | build | claims | all"""

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import claims, osm, output, sources
from .build import Build

ROOT = Path(__file__).resolve().parent.parent


def fetch(region: dict, cache: Path) -> None:
    tool = shutil.which("pmtiles", path=str(ROOT / ".tools")) or shutil.which("pmtiles")
    if not tool:
        sys.exit("Install the pmtiles command first: https://github.com/protomaps/go-pmtiles/releases")
    cache.mkdir(exist_ok=True)
    newest = max(json.loads(sources.get("https://build-metadata.protomaps.dev/builds.json")), key=lambda b: b["key"])
    box = f"--bbox={','.join(map(str, region['bbox']))}"

    def cut(url: str, name: str, *extra: str) -> None:
        part = cache / f"{name}.part.pmtiles"
        subprocess.run([tool, "extract", url, str(part), box, *extra], check=True, capture_output=True)
        part.replace(cache / f"{name}.pmtiles")

    with ThreadPoolExecutor(3) as pool:
        for job in [
            pool.submit(sources.fetch_all, region, cache),
            pool.submit(cut, f"https://build.protomaps.com/{newest['key']}", "basemap"),
            pool.submit(cut, "https://download.mapterhorn.com/planet.pmtiles", "terrain", "--maxzoom=12"),
        ]:
            job.result()
    osm.extract(cache / "osm.pbf", cache / "osm.json", region)


def main() -> int:
    parser = argparse.ArgumentParser(prog="trailgood", description=__doc__)
    parser.add_argument("step", choices=["fetch", "build", "claims", "all"])
    parser.add_argument("--region", default="northeast-michigan")
    parser.add_argument("--quick", action="store_true", help="fetch only the agencies' trails and closures")
    parser.add_argument("--allow-unassigned", action="store_true", help="build even if an official trail is not accounted for")
    args = parser.parse_args()
    cache, out = ROOT / ".cache", ROOT / "out"
    failed = False
    if args.step in ("fetch", "all"):
        region = json.loads((ROOT / "regions" / f"{args.region}.json").read_text())
        if args.quick:
            sources.fetch_all(region, cache, quick=True)
        else:
            fetch(region, cache)
    if args.step in ("claims", "all"):
        problems = claims.check(json.loads((ROOT / "claims" / f"{args.region}.json").read_text())["claims"])
        print("\n".join(problems) or "Every quoted claim is still on its page.")
        failed |= bool(problems)
    if args.step in ("build", "all"):
        build = Build(ROOT, args.region)
        hikes, unassigned = build.run(), build.unassigned()
        output.write(hikes, unassigned, build.region, build.retrieved, build.listed, out)
        packed = output.pack(args.region, cache, out)
        output.verify_pack(packed)
        print(f"{len(hikes)} hikes: {dict(Counter(h['confidence'] for h in hikes))}")
        print(f"{packed.relative_to(ROOT)}: {packed.stat().st_size / 1e6:.1f} MB. Read out/report.md next.")
        for name in unassigned:
            print(f"No hike uses {name}. Add it to hikes/ or to `skipped`.")
        failed |= bool(unassigned) and not args.allow_unassigned
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
