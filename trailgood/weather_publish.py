"""Publish the weather for the app: python3 -m trailgood.weather_publish publish | needed | late

It has a release of its own, `weather`, so nothing here can touch the trails and closures. weather-1.json is signed like the
index of the trails and names the newest files. New files go up first, then the index is replaced, and files that no index has
named for some hours are deleted. Only the standard library and the `gh` command.

publish FOLDER  what `python -m trailgood.weather build` made
needed          prints needed=true or needed=false: whether what is out is old enough for a new edition
late            prints what phones get that is out of date by more than a few missed runs, or nothing. Whether they get its files
                is a matter of `trailgood.served`
"""

import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path

from . import edition, noaa, publish

FORMAT = 1
KIND = "weather"  # inside of what is signed, so that no other signed text can be taken for the weather
TAG = "weather"
INDEX = f"weather-{FORMAT}.json"
NEXT, OLD = f"weather-{FORMAT}-next.json", f"weather-{FORMAT}-old.json"  # neither is ever read by a phone
DRAFT = "files.json"
ENDINGS = {"forecast": "grid", "rain": "grid", "alerts": "json.gz"}
OURS = re.compile(r"(forecast|rain)-[0-9a-f]{16}\.grid|alerts-[0-9a-f]{16}\.json\.gz")
HOUR = 3600
KEPT = 6 * HOUR  # how long a file stays after the last index that named it, at least
# What could not be made anew goes out once more, until it is this old: a forecast is still good then, a rain map is not.
# Nothing older than this goes out at all.
USABLE = {"forecast": 24 * HOUR, "rain": 6 * HOUR, "alerts": 6 * HOUR}
LATE = {"forecast": 7 * HOUR, "rain": 6 * HOUR, "alerts": 4 * HOUR}  # from when on someone has to look
FRESH = 40 * 60
URL = f"https://github.com/esaueng/trailgood-data/releases/download/{TAG}/{INDEX}"
NOTES = (
    "The weather for the TrailGood app: forecast, rain map and alerts for all of Michigan, about every hour, from the open data of the "
    "National Weather Service. The app finds the files through weather-1.json. It can be hours old. For warnings of danger, look at weather.gov."
)


def payload(draft: dict, last: dict | None, now: float) -> bytes | None:
    """What gets signed, or None when it would say nothing else than the last. `made` of each part is when its model ran, or when the alerts were read."""
    last = last or {}
    body = {"format": FORMAT, "kind": KIND, "edition": draft["edition"], "published": datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    for name in ENDINGS:
        # NOAA can answer with something older than the last time. Of two with the same time, the one that is out: phones have it.
        parts = [part for part in (last.get(name), draft[name]) if part]
        newest = max(parts, key=lambda part: (part["made"], part.get("radar") or 0), default=None)
        body[name] = newest if newest and now - newest["made"] < USABLE[name] else None
    changed = [name for name in ENDINGS if body[name] != last.get(name)]
    if not changed:
        return None
    if last and not any(body[name] for name in changed):  # something only got too old. That must not pass for new weather.
        body["published"] = last["published"]
    return json.dumps(body, separators=(",", ":")).encode()


def gather(draft: dict, folder: Path) -> dict[str, Path]:
    """The files the build made, by name. Refuses any that is not what it wrote down."""
    found = {}
    if type(draft["edition"]) is not int or set(draft) != {"edition", *ENDINGS}:
        raise ValueError("The build describes its files in a way that is not known")
    for name, ending in ENDINGS.items():
        if part := draft[name]:
            file = part["file"]
            if not OURS.fullmatch(file["name"]) or edition.about(folder / file["name"], name, ending) != file or type(part["made"]) is not int:
                raise ValueError(f"{name}: this is not the file that the build made")
            found[file["name"]] = folder / file["name"]
    return found


def replace_index(release, signed: bytes) -> None:
    """GitHub cannot replace a file in one step. So the new one goes up under another name, and then only names change."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / NEXT
        path.write_bytes(signed)
        publish.add(release, {NEXT: path}, {NEXT: (len(signed), hashlib.sha256(signed).hexdigest())})
    there = release.assets()
    old = there.get(INDEX)
    try:
        if old:
            release.rename(old, OLD)
        release.rename(there[NEXT], INDEX)
    except RuntimeError:
        if old and INDEX not in release.assets():  # if this fails too, the next run does it
            release.rename(old, INDEX)
        raise
    if old:
        release.delete(old)


def repair(release) -> None:
    """Puts right what a run that broke off left behind."""
    there = release.assets()
    for name in (INDEX, NEXT, OLD):
        if name in there and (name == NEXT or there[name]["state"] != "uploaded"):
            release.delete(there.pop(name))
    if OLD in there:
        if INDEX in there:
            release.delete(there[OLD])
        else:
            release.rename(there[OLD], INDEX)


def send(release, draft: dict, files: dict[str, Path], key: tuple[str, bytes, bytes], now: float) -> bool:
    """Publishes an edition, unless a newer one is out or nothing in it is new. A part of it that is older than what is out stays behind."""
    repair(release)
    live = release.assets().get(INDEX)
    last = edition.read(release.read(live)) if live else None
    if last and draft["edition"] <= last["edition"]:
        print(f"Edition {last['edition']} is out already, so {draft['edition']} is not published.")
        return False
    body = payload(draft, last, now)
    if body is None:
        print("The build got nothing newer than what is out, so nothing is published.")
        return False
    used = [part["file"] for name in ENDINGS if (part := draft[name]) and json.loads(body)[name] == part]
    publish.add(release, {file["name"]: files[file["name"]] for file in used}, {file["name"]: (file["bytes"], file["sha256"]) for file in used})
    key_id, seed, public = key
    replace_index(release, edition.index(body, key_id, seed, public))
    print(f"Edition {draft['edition']} is out, signed with {key_id}.")
    named = {part["file"]["name"] for index in (json.loads(body), last or {}) for name in ENDINGS if (part := index.get(name))}
    try:
        there = release.assets()
        gone = [name for name, asset in there.items() if OURS.fullmatch(name) and name not in named and _age(asset, now) > KEPT]
        for name in gone:
            release.delete(there[name])
        print(f"Deleted {len(gone)} files that are no longer used.")
    except RuntimeError as error:  # everything is out. The next run tries again.
        print(f"::warning title=Old files were not deleted::{' '.join(str(error).split())}")
    return True


def _age(asset: dict, now: float) -> float:
    return now - datetime.fromisoformat(asset["created_at"]).timestamp()


def live(url: str = URL, keys: Path = publish.ROOT / "keys") -> dict | None:
    """What is out now, or None when there is nothing that a phone would take."""
    try:
        body = edition.read(noaa.get(url), keys)
        return body if body.get("kind") == KIND else None
    except (OSError, HTTPException, ValueError, KeyError, noaa.Missing) as error:
        print(f"The index cannot be used: {error}", file=sys.stderr)
        return None


def is_needed(body: dict | None, now: float) -> bool:
    """`published` moves only with something new, so a run that got nothing doesn't keep the next one from trying."""
    return body is None or now - edition.published(body) > FRESH


def late(body: dict | None, now: float) -> list[str]:
    if body is None:
        return ["nothing can be downloaded"]
    hours = lambda part: f"{(now - part['made']) / HOUR:.0f} hours old"  # noqa: E731
    return [f"{name}: {hours(part) if (part := body[name]) else 'missing'}" for name in ENDINGS if not body[name] or now - body[name]["made"] > LATE[name]]


def main(step: str, folder: str | None = None) -> None:
    if step == "needed":
        print(f"needed={str(is_needed(live(), time.time())).lower()}")
    elif step == "late":
        print("; ".join(late(live(f"{publish.SERVER}{TAG}/{INDEX}"), time.time())))
    elif step == "publish" and folder:
        key = publish.signer(publish.ROOT / "keys")  # first, so that no other command sees it
        if key is None:
            raise SystemExit("INDEX_SIGNING_KEY is not set, so nothing was published. Phones keep the weather they have.")
        draft = json.loads((Path(folder) / DRAFT).read_text())
        files = gather(draft, Path(folder))
        send(publish.Release(os.environ["GH_REPO"], os.environ.get("GITHUB_SHA", "main"), TAG, "Weather for the app", NOTES), draft, files, key, time.time())
        if not files:  # after what got too old is gone
            raise SystemExit("The build made nothing: neither forecast nor rain map nor alerts.")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:3])
