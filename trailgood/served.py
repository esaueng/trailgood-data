"""Whether phones can get what is published: python3 -m trailgood.served

Prints what is wrong at data.trailgood.app, nothing when all is well, or `unknown` when GitHub does not say what is published. A job at
Cloudflare (cloudflare/) copies every edition there from the releases, about every five minutes. Only the standard library.
"""

import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path

from . import edition, noaa, publish, weather_publish

RELEASES = "https://github.com/esaueng/trailgood-data/releases/download/"
BEHIND = 3600  # s: from when on someone has to look
UNKNOWN = "unknown"
CANNOT = (OSError, HTTPException, ValueError, KeyError, TypeError, noaa.Missing)


def weather_files(body: dict) -> list[dict]:
    return [part["file"] for name in weather_publish.ENDINGS if (part := body[name])]


PLACES = {f"{publish.TAG}/{edition.INDEX}": edition.files, f"{weather_publish.TAG}/{weather_publish.INDEX}": weather_files}


def behind(served: dict, released: dict, now: float) -> str | None:
    """Whether an edition that has been out for a while is not there yet."""
    # The weather keeps the old `published` when a part of it only got too old, and `edition` is when it was built. An edition cannot
    # have been out before either.
    waiting = now - max(edition.published(released), released["edition"])
    if served["edition"] >= released["edition"] or waiting <= BEHIND:
        return None
    return f"edition {released['edition']} has been out for {waiting / 3600:.0f} hours, and phones still get {served['edition']}"


def get(url: str) -> bytes:
    """Gives up early: this has to end long before the job is stopped, or nobody hears of it."""
    return noaa.get(url, tries=2, timeout=15)


def size(url: str) -> int:
    """How large a file is there, without getting it."""
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"User-Agent": noaa.AGENT}), timeout=10) as answer:
        return int(answer.headers["Content-Length"])


def look(place: str, files, now: float, keys: Path, read, size) -> tuple[list[str], bool]:
    """What is wrong with one index and its files, and whether that is all there is to know."""
    try:
        served = edition.read(read(publish.SERVER + place), keys)
        named = files(served)
    except CANNOT as error:
        return [f"{place} cannot be used ({error})"], True

    def wrong(file: dict) -> str | None:
        try:
            there = size(f"{publish.SERVER}{place.split('/')[0]}/{file['name']}")
        except CANNOT as error:
            return f"{file['name']} cannot be downloaded ({error})"
        return None if there == file["bytes"] else f"{file['name']} has another size than the index says"

    with ThreadPoolExecutor(8) as several:
        found = [text for text in several.map(wrong, named) if text]
    try:
        late = behind(served, edition.read(read(RELEASES + place), keys), now)
    except CANNOT:
        return found, False
    return found + ([f"{place}: {late}"] if late else []), True


def state(now: float, keys: Path = publish.ROOT / "keys", read=get, size=size) -> str:
    looked = [look(place, files, now, keys, read, size) for place, files in PLACES.items()]
    found = [text for texts, _ in looked for text in texts]
    # An issue about an edition that does not arrive must not be closed because GitHub was down for a moment.
    return "; ".join(found) or ("" if all(sure for _, sure in looked) else UNKNOWN)


if __name__ == "__main__":
    print(state(time.time()))
