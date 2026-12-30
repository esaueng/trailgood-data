"""The papers of the DNR's timber sales, one for each, and what code can read in them.

    python -m trailgood.papers OUT READINGS FOLDER

downloads those that the AI has not read yet (reader.py), as text into FOLDER. `OUT` has the build, whose `timber.json` names the sales
along hikes. When there is no file `READINGS`, it takes the published one. Only the standard library and pypdfium2.
"""

import atexit
import hashlib
import json
import re
import sys
import urllib.error
import weakref
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import cache
from pathlib import Path
from threading import Lock

from . import sources

SERVER = "https://www2.dnr.state.mi.us"
PAPER = f"{SERVER}/VMSOnlineBidding/Home/ViewReport?ProposalId="
PUBLISHED = "https://github.com/esaueng/trailgood-data/releases/download/readings/readings.json"
VERSION = 1  # of what the AI is asked. After a change every paper is read again

MONTHS = "January February March April May June July August September October November December".split()
DAYS = [f"{m:02d}-{d:02d}" for m in range(1, 13) for d in range(1, 32) if d <= (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[m - 1]]
ENDS = re.compile(r"Operations on the contract issued will terminate on (\d\d)/(\d\d)/(\d{4})\.")
HELD = re.compile(r"\(local time\) on ([A-Z][a-z]+) (\d{1,2}), (\d{4})")
NUMBER = re.compile(r"TIMBER SALE PROSPECTUS #\s*(\d+)")
UNITS = re.compile(r"PAYMENT UNIT NUMBER PERCENT OF TOTAL SALE VALUE ((?:\d{1,3} \d+\.\d+ ?% ?)+)")
PHONE = re.compile(r"\(?\b\d{3}\)?[ .-]{1,2}\d{3}[ .-]\d{4}\b")


_PDF = Lock()  # pypdfium2 can only do one thing at a time. With two threads in it, the whole build crashes now and then


@cache
def _wait_at_the_end() -> None:
    """The library ends with the program, which does not wait for its threads. What is registered last comes first, so this has to follow the import."""
    weakref.finalize(_PDF, int)  # does nothing, but the first one of a program registers the end of them all, and papers have some
    atexit.register(_PDF.acquire, timeout=10)


def text_of(paper: bytes) -> str:
    import pypdfium2  # only this needs it

    with _PDF:
        _wait_at_the_end()
        pdf = pypdfium2.PdfDocument(paper)
        try:
            return " ".join(" ".join(page.get_textpage().get_text_range() for page in pdf).split())
        finally:
            pdf.close()


def terms(text: str, sale: str) -> dict:
    """Until when a paper allows logging, in its own words, and on which day the bidding was. Raises when it is not clear.

    `paper` is another one when the DNR changes the paper. With another pypdfium2 it could be too, so all jobs need the same.
    """
    ends, held, prospectus = {m.group(0): m for m in ENDS.finditer(text)}, HELD.search(text), NUMBER.search(text)
    if len(ends) != 1 or not held or not prospectus or sale not in text:
        raise ValueError(f"the paper of {sale} is not like the others")
    [(said, end)] = ends.items()
    last, bidding = date(int(end[3]), int(end[1]), int(end[2])), date(int(held[3]), MONTHS.index(held[1]) + 1, int(held[2]))
    mark = hashlib.sha256(re.sub(r"\W", "", text).encode()).hexdigest()[:16]
    return {"ends": last.isoformat(), "quote": said, "bidding": bidding.isoformat(), "prospectus": prospectus[1], "paper": mark}


def own_part(text: str) -> str:
    """The part about the sale itself. What is before it names the people to call."""
    _, found, part = text.partition("TIMBER SALE INFORMATION ")
    if not found:
        raise ValueError("the paper has no part about the sale")
    return re.sub(r" Page \d+ of \d+ ", " ", PHONE.sub("[number]", part))


def units_of(text: str) -> list[int]:
    """The payment units of a sale, which are the parts that it is cut in. Or one for all of it when the paper lists none."""
    listed = UNITS.search(text)
    return [int(n) for n in re.findall(r"(\d{1,3}) \d+\.\d+ ?%", listed[1])] if listed else [0]


def between(first: str, last: str) -> set[str]:
    """The days of a period that comes every year, with its first and last day. It can go on over New Year."""
    a, b = DAYS.index(first), DAYS.index(last)
    return set(DAYS[a : b + 1]) if a <= b else set(DAYS[a:] + DAYS[: b + 1])


def periods(days: set[str]) -> list[list[str]]:
    """Days of the year as such periods."""
    if len(days) == len(DAYS):
        return [[DAYS[0], DAYS[-1]]]
    inside, found = [d in days for d in DAYS], []
    for i in range(len(DAYS)):
        if inside[i] and not inside[i - 1]:
            j = i
            while inside[(j + 1) % len(DAYS)]:
                j = (j + 1) % len(DAYS)
            found.append([DAYS[i], DAYS[j]])
    return found


def wanted(out: Path) -> dict[str, dict]:
    """The sales along the hikes of all regions, by their numbers, each with these hikes."""
    found = {}
    for path in sorted(out.glob("*/timber.json")):
        for sale in json.loads(path.read_text()):
            found.setdefault(sale["sale"], {**sale, "hikes": []})["hikes"] += sale["hikes"]
    if not found:
        raise SystemExit(f"{out} names no timber sale")
    return found


def unread(sales: dict[str, dict], read: dict[str, dict]) -> list[str]:
    """The sales whose paper is new or has changed since it was read."""
    return [n for n, s in sales.items() if (r := read.get(n)) is None or r["paper"] != s["paper"] or r["version"] != VERSION]


def main(out: Path, readings: Path, folder: Path) -> int:
    if not readings.exists():
        try:
            body = sources.get(PUBLISHED)
        except urllib.error.HTTPError as error:
            if error.code != 404:  # else all papers would be read again, and paid for
                raise
            body = json.dumps({"format": 1, "spent": {}, "sales": {}}).encode()
        readings.write_bytes(body)
    sales = wanted(out)
    new = unread(sales, json.loads(readings.read_text())["sales"])
    folder.mkdir(parents=True, exist_ok=True)

    def one(number: str) -> int:
        try:
            text = text_of(sources.get(f"{PAPER}{sales[number]['proposal']}", timeout=30, tries=2))
            if terms(text, number)["paper"] != sales[number]["paper"]:
                raise ValueError("it has changed since the build read it, which will read it again within some days")
            part = own_part(text)
        except Exception as error:  # whatever is wrong with that server or paper. The next run tries again
            print(f"::warning title=A paper was not loaded::{number}: {' '.join(repr(error).split())}")
            return 0
        (folder / f"{number}.part").write_text(part)  # never half of one, when the time is up
        (folder / f"{number}.part").replace(folder / f"{number}.txt")
        return 1

    with ThreadPoolExecutor(3) as pool:
        print(f"{len(sales)} sales along hikes, {len(new)} papers to read, {sum(pool.map(one, new))} loaded")
    return 0


if __name__ == "__main__":
    sys.exit(main(*map(Path, sys.argv[1:4])))
