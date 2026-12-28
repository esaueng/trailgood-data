"""Whether phones can get what is published: python3 -m trailgood.served

Prints what is wrong at data.trailgood.app, or nothing. A job at Cloudflare (cloudflare/) copies every edition there from the
releases, about every five minutes. Only the standard library.
"""

import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import edition, noaa, publish

URL = "https://data.trailgood.app/"
RELEASES = "https://github.com/esaueng/trailgood-data/releases/download/"
BEHIND = 3600  # s: from when on someone has to look


def behind(served: dict, released: dict, now: float) -> str | None:
    """Whether an edition that has been out for a while is not there yet."""
    waiting = now - edition.published(released)
    if served["edition"] >= released["edition"] or waiting <= BEHIND:
        return None
    return f"edition {released['edition']} has been out for {waiting / 3600:.0f} hours, and phones still get {served['edition']}"


def size(url: str) -> int:
    """How large a file is there, without getting it."""
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"User-Agent": noaa.AGENT}), timeout=30) as answer:
        return int(answer.headers["Content-Length"])


def problems(now: float, keys: Path = publish.ROOT / "keys", read=noaa.get, size=size) -> list[str]:
    place = f"{publish.TAG}/{edition.INDEX}"
    try:
        served = edition.read(read(URL + place), keys)
    except (OSError, ValueError, KeyError, noaa.Missing) as error:
        return [f"the index cannot be used ({error})"]
    found = []
    for file in edition.files(served):
        try:
            if size(f"{URL}{publish.TAG}/{file['name']}") != file["bytes"]:
                found.append(f"{file['name']} has another size than the index says")
        except (OSError, TypeError) as error:
            found.append(f"{file['name']} cannot be downloaded ({error})")
    try:
        found += filter(None, [behind(served, edition.read(read(RELEASES + place), keys), now)])
    except (OSError, ValueError, KeyError, noaa.Missing) as error:  # that is not what this is about
        print(f"The release cannot be read: {error}", file=sys.stderr)
    return found


if __name__ == "__main__":
    print("; ".join(problems(time.time())))
