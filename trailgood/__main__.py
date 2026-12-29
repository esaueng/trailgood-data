"""python -m trailgood fetch | propose | build | claims | all"""

import argparse
import json
import shutil
import signal
import sys
import time
from collections import Counter
from pathlib import Path

from . import claims, edition, osm, propose, sources
from .steps import CACHE, OUT, REGIONS, ROOT, build, fetch, spread


def doubled_ids(root: Path = ROOT) -> list[str]:
    """Hike ids that two entries in hikes/ share, in one region or in two."""
    found = Counter(h["id"] for p in sorted((root / "hikes").glob("*.json")) for h in json.loads(p.read_text())["hikes"])
    return sorted(i for i, n in found.items() if n > 1)


def main() -> int:
    parser = argparse.ArgumentParser(prog="trailgood", description=__doc__)
    parser.add_argument("step", choices=["fetch", "propose", "build", "claims", "all"])
    parser.add_argument("--region", action="append", choices=REGIONS, help="one region; repeat for more, leave out for all")
    parser.add_argument("--quick", action="store_true", help="fetch only the agencies' trails, closures and descriptions")
    parser.add_argument("--allow-unassigned", action="store_true", help="build even if an official trail is not accounted for")
    parser.add_argument("--regions-only", action="store_true", help="build without the files for the app")
    args = parser.parse_args()
    names, failed = args.region or REGIONS, False
    CACHE.mkdir(exist_ok=True)
    if args.step in ("fetch", "all"):
        if args.quick:
            sources.fetch_all(CACHE, quick=True)
        else:
            before = signal.getsignal(signal.SIGTERM)
            fetch(names)
            if args.step == "all":
                signal.signal(signal.SIGTERM, before)  # as the end of `fetch` ignores it
    if args.step == "propose":
        land = [CACHE / f"{name}.json" for name in (*sources.LAND, "landmarks", "grounds")]
        if not all(p.exists() and time.time() - p.stat().st_mtime < 30 * 86400 for p in land):
            sources.fetch_land(CACHE)
            land[-2].write_text(json.dumps(osm.landmarks(CACHE / "osm.pbf")))
            land[-1].write_text(json.dumps(osm.grounds(CACHE / "osm.pbf")))
        print("\n".join(propose.update_all(ROOT)))
    if args.step in ("claims", "all"):
        found = [c for name in names for c in json.loads((ROOT / "claims" / f"{name}.json").read_text())["claims"]]
        records = json.loads((CACHE / "dnr_places.json").read_text())["features"]
        maps = {p.stem: json.loads(p.read_text()) for p in (ROOT / "pictures").glob("*.geojson")}
        problems = claims.check(found, {r["properties"]["ID"]: r["properties"] for r in records}, maps)
        print("\n".join(problems) or "Every quoted claim is still on its page.")
        failed |= bool(problems)
    if args.step in ("build", "all"):
        if doubled := doubled_ids():
            sys.exit(f"More than one hike has the id {', '.join(doubled)}")
        shutil.rmtree(OUT / "app", ignore_errors=True)  # of an earlier build, so that nobody can publish it as new
        (OUT / edition.BUILT).unlink(missing_ok=True)
        for said, problems in spread(build, names):
            print("\n".join([said, *problems]))
            failed |= bool(problems) and not args.allow_unassigned
        if set(names) != set(REGIONS):
            print("The files for the app need a build of every region, so they were not made.")
        else:
            (OUT / edition.BUILT).write_text(json.dumps({"built": int(time.time())}))
        if set(names) == set(REGIONS) and not args.regions_only:
            from . import appfiles  # here, so that nothing wrong with it can stop the data of the regions

            print(appfiles.after_build())
        print("Read out/<region>/report.md next.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
