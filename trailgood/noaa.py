"""Finds and downloads the open data of the National Weather Service: only the messages that are needed, not whole files.

The buckets answer over HTTPS without an account. Next to each GRIB2 file is a list of where each message begins, `.idx`.
"""

import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPException

NBM = "https://noaa-nbm-grib2-pds.s3.amazonaws.com/"  # National Blend of Models
HRRR = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com/"  # High-Resolution Rapid Refresh
MRMS = "https://noaa-mrms-pds.s3.amazonaws.com/"  # radar
# The Weather Service asks every program to name itself. This says nothing about a person.
AGENT = "weather-grid/1.0"


class Missing(RuntimeError):
    """What is needed is not there, or not yet."""


@dataclass(frozen=True)
class Message:
    """One message in a file: which one it is, in the words of the list, and its bytes."""

    url: str
    what: str  # such as "TMP:2 m above ground:3 hour fcst:"
    first: int
    last: int | None  # None for the last one in the file


def get(url: str, part: tuple[int, int | None] | None = None, tries: int = 4, timeout: float = 30, accept: str = "*/*") -> bytes:
    """A file, or some of its bytes. Tried again after an error, but not when it is not there."""
    headers = {"User-Agent": AGENT, "Accept": accept}
    if part:
        headers["Range"] = f"bytes={part[0]}-{'' if part[1] is None else part[1]}"
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as answer:
                data = answer.read()
                if part and (answer.status != 206 or (part[1] is not None and len(data) != part[1] - part[0] + 1)):
                    raise OSError(f"{url}: not the part that was asked for")
                return data
        except urllib.error.HTTPError as error:
            if error.code in (403, 404):  # a bucket says 403 for what is not there when it does not list its files
                raise Missing(f"{url}: HTTP {error.code}") from None
            if attempt == tries - 1:
                raise
        except (OSError, HTTPException):
            if attempt == tries - 1:
                raise
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


def names(bucket: str, prefix: str, after: str = "") -> list[str]:
    """The files in a bucket whose names begin like this, in the order of their names."""
    found, more = [], None
    while True:
        query = {"list-type": "2", "prefix": prefix} | ({"start-after": after} if after else {}) | ({"continuation-token": more} if more else {})
        answer = get(f"{bucket}?{urllib.parse.urlencode(query)}").decode()
        found += re.findall(r"<Key>([^<]+)</Key>", answer)
        token = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", answer)
        if not token:
            return found
        more = token[1]


def messages(url: str) -> list[Message]:
    """What is in a GRIB2 file, from the list next to it."""
    lines = [line.split(":", 3) for line in get(f"{url}.idx").decode().splitlines() if line]
    starts = [int(line[1]) for line in lines]
    if not lines or starts != sorted(set(starts)):
        raise Missing(f"{url}.idx is not a list of messages")
    return [Message(url, line[3], at, end - 1 if end else None) for line, at, end in zip(lines, starts, [*starts[1:], None], strict=True)]


def load(message: Message) -> bytes:
    return get(message.url, (message.first, message.last))


def hour(at: datetime) -> datetime:
    """The full hour before."""
    return at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
