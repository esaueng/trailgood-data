"""python -m trailgood fetch | propose | build | claims | all"""

import argparse
import json
import sys

from . import claims, propose, sources
from .steps import CACHE, REGIONS, ROOT, app_files, build, doubled_ids, fetch, spread


def main() -> int:
    parser = argparse.ArgumentParser(prog="trailgood", description=__doc__)
    parser.add_argument("step", choices=["fetch", "propose", "build", "claims", "all"])
    parser.add_argument("--region", action="append", choices=REGIONS, help="one region; repeat for more, leave out for all")
    parser.add_argument("--quick", action="store_true", help="fetch only the agencies' trails, closures and descriptions")
    parser.add_argument("--allow-unassigned", action="store_true", help="build even if an official trail is not accounted for")
    args = parser.parse_args()
    names, failed = args.region or REGIONS, False
    CACHE.mkdir(exist_ok=True)
    if args.step in ("fetch", "all"):
        if args.quick:
            sources.fetch_all(CACHE, quick=True)
        else:
            fetch(names)
    if args.step == "propose":
        print("\n".join(propose.update_all(ROOT)))
    if args.step in ("claims", "all"):
        found = [c for name in names for c in json.loads((ROOT / "claims" / f"{name}.json").read_text())["claims"]]
        records = json.loads((CACHE / "dnr_places.json").read_text())["features"]
        problems = claims.check(found, {r["properties"]["ID"]: r["properties"] for r in records})
        print("\n".join(problems) or "Every quoted claim is still on its page.")
        failed |= bool(problems)
    if args.step in ("build", "all"):
        if doubled := doubled_ids():
            sys.exit(f"More than one hike has the id {', '.join(doubled)}")
        for said, problems in spread(build, names):
            print("\n".join([said, *problems]))
            failed |= bool(problems) and not args.allow_unassigned
        print(app_files() if set(names) == set(REGIONS) else "The files for the app need a build of every region, so they were not made.")
        print("Read out/<region>/report.md next.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
