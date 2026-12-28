"""The weather for the app, from the open data of the National Weather Service: forecast, rain map and alerts for all of Michigan.

python -m trailgood.weather build         downloads what is newest and makes the files in out/weather
python -m trailgood.weather lay-out OUT   those files with an index, as in the release, signed with a throwaway key

Every phone downloads the same files for the whole state, so nobody learns which trail someone looks at.
"""

import argparse
import base64
import json
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import alerts, areas, ed25519, edition, forecast, rain, weather_publish
from .appfiles import TEST_KEY, place, squeezed, throwaway
from .steps import CACHE, OUT

FOLDER = OUT / "weather"


def make(folder: Path, now: datetime) -> dict:
    """Writes the files, and what they are. A part that cannot be made is None, and then the last one stays in use."""
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)

    def save(name: str, data: bytes, made: datetime, **more) -> dict:
        part = folder / "part"
        part.write_bytes(data)
        file = edition.about(part, name, weather_publish.ENDINGS[name])
        part.replace(folder / file["name"])
        return {"file": file, "made": int(made.timestamp())} | more

    def the_forecast() -> dict:
        data, what = forecast.make(now, areas.michigan(areas.kept()))
        return save("forecast", data, what.run)

    def the_rain() -> dict:
        data, run, radar = rain.make(now)
        return save("rain", data, run, radar=radar and int(radar.timestamp()))

    def the_alerts() -> dict:
        found = alerts.make(now)
        data = squeezed(json.dumps(found, ensure_ascii=False, separators=(",", ":")).encode())
        return save("alerts", data, datetime.fromtimestamp(found["read"], UTC))

    draft = {"edition": int(now.timestamp())}
    for name, step in (("forecast", the_forecast), ("rain", the_rain), ("alerts", the_alerts)):
        begun = time.monotonic()
        try:
            draft[name] = step()
            print(f"{name}: {draft[name]['file']['bytes'] / 1000:.0f} kB in {time.monotonic() - begun:.0f} s, of {datetime.fromtimestamp(draft[name]['made'], UTC):%d %b %H:%M} UTC")
        except Exception as error:  # noqa: BLE001: whatever is wrong with one must not hold up the others
            draft[name] = None
            print(f"::error title=No new {name}::{type(error).__name__}: {' '.join(str(error).split())}")
    (folder / weather_publish.DRAFT).write_text(json.dumps(draft, indent=1))
    return draft


def lay_out(to: Path, folder: Path, cache: Path) -> int:
    """The files of the last build with an index, as in the release at the time of the build. Returns which edition is there then."""
    draft = json.loads((folder / weather_publish.DRAFT).read_text())
    files = weather_publish.gather(draft, folder)
    if not files:
        raise ValueError("The build made nothing")
    seed = throwaway(cache)
    public = ed25519.public_key(seed)
    index = to / weather_publish.INDEX
    last = edition.read(index.read_bytes()) if index.exists() else None
    to.mkdir(parents=True, exist_ok=True)
    for name, path in files.items():
        place(path, to / name)
    (to / f"{TEST_KEY}.pub").write_text(base64.b64encode(public).decode() + "\n")
    body = weather_publish.payload(draft, last, draft["edition"])
    if body is None:  # nothing newer than what is there
        return last["edition"]
    part = to / "index.part"
    part.write_bytes(edition.index(body, TEST_KEY, seed, public))
    part.replace(index)
    return draft["edition"]


def main() -> int:
    parser = argparse.ArgumentParser(prog="trailgood.weather", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["build", "lay-out"])
    parser.add_argument("out", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.out is None) != (args.step == "build"):
        parser.error("lay-out needs a folder, build takes none")
    if args.step == "lay-out":
        CACHE.mkdir(exist_ok=True)
        print(f"Edition {lay_out(args.out, FOLDER, CACHE)} is in {args.out}, signed with a throwaway key. Never put {TEST_KEY}.pub into an app that others get.")
        return 0
    draft = make(FOLDER, datetime.now(UTC))
    # On GitHub the parts that worked go out all the same, and an issue tells when one stays old.
    return int(any(draft[name] is None for name in weather_publish.ENDINGS))


if __name__ == "__main__":
    sys.exit(main())
