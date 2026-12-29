"""Where the DNR's timber sales allow logging along a trail, and until when.

The DNR's map of timber sales has their shapes. It drops a sale when its contract is closed, and says nothing about dates. Those are in
the paper that bidders get, one for each sale. Whether anybody has bid is in the results of that day of bidding, where a sale that
was withdrawn is missing. The months without cutting are in the papers too, in words that take an AI to read (reader.py). Nobody says
whether logging has begun, so a hike only gets a remark, and its access stays as it is.

Everything here can be missing. Closures never wait for it.
"""

import csv
import io
import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from functools import cache
from html import unescape
from math import isfinite
from pathlib import Path
from threading import Lock, Thread, get_ident
from urllib.parse import quote, unquote, urljoin

import shapely
from shapely.geometry import shape

from . import sources
from .geometry import to_metres
from .papers import DAYS, MONTHS, PAPER, PUBLISHED, SERVER, between, periods, terms, text_of
from .sources import PLACES, save

LAYER = f"{PLACES}/MichiganDNRAdministeredTimberSales/FeatureServer/0"
RESULTS = f"{SERVER}/ftp/forestry/tsreports/bidopen/"
FIELDS = "OBJECTID,SaleNumber,SaleName,VMSProposalID"

BESIDE = 30.0  # m: a sale this close to a trail is told of. Trees fall that far, and neither line is better than that
NEARBY = 0.02  # degrees around a region, more than a kilometre, in which its sales are looked for
LOGGED = re.compile(r"(?i)timber|logging")  # in what the DNR says about a closure

FRESH = 12  # days until a paper is read again, and up to 5 more, so that not all of them are due on one day
UNSURE = 20 / 24  # the same for a sale without a bid, which can get one any day
PATIENCE = 60  # seconds for all sales of a region, after which no other one is asked for
LATE = 30  # days after the bidding until a sale without a result counts as withdrawn
MOST = 2 / 3  # of the parts of sales. A rule for fewer is not told
LONGER = 365  # days for which a contract may be extended, by the DNR's own terms. After that, a sale still on the map is old paper


def fetch(cache_folder: Path) -> None:
    """The shapes of all sales, and when the DNR last changed them."""
    about = json.loads(sources.get(f"{LAYER}?f=json"))
    changed = datetime.fromtimestamp(about["editingInfo"]["dataLastEditDate"] / 1000, UTC).date().isoformat()
    features = sources.arcgis_features(LAYER, {"outFields": FIELDS}, "OBJECTID", at_once=1)
    if not features:
        raise ValueError(f"{LAYER}: no timber sales at all")
    for f in features:  # so that a map that nobody can read never takes the place of the last good one
        if area := _one(f)[2]:
            _metres(area)
    save(cache_folder / "dnr_timber.json", LAYER, features, changed=changed)


def fetch_readings(cache_folder: Path) -> None:
    """What an AI has read in the papers (reader.py), as it was published last."""
    body = sources.get(PUBLISHED, timeout=20, tries=2)
    _read(json.loads(body))  # so that a file that nobody can read never takes the place of the last good one
    (cache_folder / "timber").mkdir(parents=True, exist_ok=True)
    part = cache_folder / "timber" / "readings.part"
    part.write_bytes(body)
    part.replace(cache_folder / "timber" / "readings.json")


def _read(readings: dict) -> dict[str, dict]:
    """What two readings of each paper agree on, with the days of each payment unit as sets. Raises when the file is not like that."""
    found = {}
    if readings["format"] != 1:
        raise ValueError("the readings have another format")
    for sale, r in readings["sales"].items():
        units = r["closed_days"] and [[set().union(*(between(*p) for p in some)) for some in unit] for unit in r["closed_days"]]
        if not all(x in (True, False, None) for x in (r["weekdays"], r["signs"])) or not all(len(u) == 2 for u in units or ()):
            raise ValueError(f"the reading of {sale} is not like the others")
        found[sale] = {"paper": r["paper"], "units": units, "weekdays": r["weekdays"], "signs": r["signs"]}
    return found


def number(value: int) -> str:
    """The number of a sale as the DNR's papers have it: 3201726 is 32-017-26."""
    digits = f"{value:07d}"
    return f"{digits[:2]}-{digits[2:5]}-{digits[5:]}"


def _one(feature: dict) -> tuple[int, dict, shapely.Geometry | None]:
    p, where = feature["properties"], feature["geometry"]
    return int(p["VMSProposalID"]), {"sale": number(p["SaleNumber"]), "name": " ".join(p["SaleName"].split())}, where and shape(where)


def _metres(area) -> shapely.Geometry:
    made = shapely.make_valid(to_metres(area))
    if not all(map(isfinite, made.bounds)):
        raise ValueError("the area of a sale is not on the earth")
    return made


@cache
def _results(year: int, month: int) -> dict[str, str] | None:
    """The files with the results of all bidding in a month, by the number of the prospectus, or nothing when it has no folder.

    The state's year begins in October.
    """
    folder = f"{year + (month >= 10)} Fiscal Year Bid Summaries/_Listed By Date/{year}-{month:02d}-{MONTHS[month - 1]}/"
    try:
        page = sources.get(RESULTS + quote(folder), timeout=20, tries=2).decode("utf-8", "replace")
    except OSError as error:
        if getattr(error, "code", None) == 404:  # nothing was sold in that month so far
            return None
        raise
    if "[To Parent Directory]" not in page:  # such as "Down for maintenance"
        raise ValueError(f"the results of {year}-{month:02d} are not a list of files")
    found = {}
    for link in re.findall(r'(?i)<a href="([^"]+\.csv)"', page):
        if m := re.search(r"Prospectus (\d+)[^/]*$", unquote(link)):
            found[m[1]] = urljoin(RESULTS + quote(folder), unescape(link))
    return found


def outcome(sale: str, bidding: date, prospectus: str, today: date) -> str:
    """`bid`, `no bid`, `ahead` before the bidding, `no result yet`, or `withdrawn`. Who has bid is nobody's business here.

    The day of the bidding can be put off, so the two months after it count too. Raises when the server does not say.
    """
    if bidding > today:
        return "ahead"
    lists = []
    for year, month in (divmod(bidding.year * 12 + bidding.month - 1 + n, 12) for n in range(3)):
        if (year, month + 1) > (today.year, today.month):
            break
        lists.append(files := _results(year, month + 1))
        if not files or not (url := files.get(prospectus)):
            continue
        rows = csv.DictReader(io.StringIO(sources.get(url, timeout=20, tries=2).decode("utf-8", "replace")))
        if not {"Sale #", "No Bid Sale", "Bidder Name"} <= set(rows.fieldnames or ()):
            raise ValueError(f"{url} has no results")
        rows = [r for r in rows if sale in (r["Sale #"] or "")]
        if not rows:
            return "withdrawn"
        return "bid" if any((r["Bidder Name"] or "").strip() and not (r["No Bid Sale"] or "").strip() for r in rows) else "no bid"
    if (today - bidding).days <= LATE:
        return "no result yet"
    if not any(lists):  # rather another address than months without any sale
        raise ValueError(f"there are no results of any sale since {bidding}")
    return "withdrawn"


def ask(proposal: int, sale: str, today: date) -> dict:
    """What the DNR's server says about a sale."""
    paper = sources.get(f"{PAPER}{proposal}", timeout=20, tries=2)
    found = terms(text_of(paper), sale)
    return found | {"outcome": outcome(sale, date.fromisoformat(found["bidding"]), found["prospectus"], today)}


def _day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def _date(day: str) -> str:
    return f"{MONTHS[int(day[:2]) - 1]} {int(day[3:])}"


def quiet(units: list[list[set[str]]], whose: str) -> str | None:
    """When nothing is cut, in all units of some sales or at least in two of three. Each has the days without cutting, and more that the DNR can allow."""
    either = [firm | loose for firm, loose in units]
    days = set.intersection(*either) or {d for d in DAYS if sum(d in e for e in either) >= MOST * len(units)}
    these = [i for i, e in enumerate(either) if days <= e]
    if not days or len(days) == len(DAYS) or len(these) < MOST * len(units):
        return None
    when = periods(days)
    if len(when) == 1 and len(days) > len(DAYS) / 2:  # the rest of the year is the shorter way to say it
        [[first, last]] = periods(set(DAYS) - days)
        said = f"cutting is only allowed from {_date(first)} to {_date(last)}"
    else:
        said = f"no cutting is allowed {' and '.join(f'from {_date(first)} to {_date(last)}' for first, last in when)}"
    said += "" if all(days <= units[i][0] for i in these) else ", unless the DNR agrees to it"
    return said[0].upper() + said[1:] if len(these) == len(units) else f"In {len(these)} of {whose} {len(units)} parts, {said}"


def _times(days: list[str]) -> str:
    first, last = min(days), max(days)
    return _day(first) if first == last else f"dates from {_day(first)} to {_day(last)}"


class Timber:
    """The sales of a region. `asks` finds out about one, or nobody does, and only what is known from earlier counts."""

    def __init__(self, folder: Path, box: list[float], now: datetime, asks: Callable[[int, str, date], dict] | None = None):
        self.folder, self.now, self.today, self.asks = folder / "timber", now, now.date(), asks
        self.retrieved, self.changed, self.sales, self.facts, self.of, shapes = None, None, {}, {}, [], []
        self.numbers = set()  # of all sales on the map, wherever they are
        path, (west, south, east, north) = folder / "dnr_timber.json", box
        try:
            layer = json.loads(path.read_text()) if path.exists() else None
            for f in layer["features"] if layer else ():
                proposal, sale, area = _one(f)
                self.numbers.add(sale["sale"])
                if area and (b := area.bounds)[0] < east + NEARBY and b[2] > west - NEARBY and b[1] < north + NEARBY and b[3] > south - NEARBY:
                    shapes.append(_metres(area))
                    self.sales[proposal] = sale
                    self.of.append(proposal)
            self.retrieved, self.changed = (layer["retrieved"], layer["changed"]) if layer else (None, None)
        except Exception as error:  # a copy that nobody can read must not stop the closures
            print(f"Going on without the timber sales: {error!r}")
            self.sales, self.of, shapes = {}, [], []
        self.tree = shapely.STRtree(shapes)
        try:
            self.read = _read(json.loads((self.folder / "readings.json").read_text()))
        except Exception:  # nobody has read anything yet, or in another way
            self.read = {}

    def near(self, line) -> list[int]:
        """The sales that a trail crosses or passes."""
        return sorted({self.of[i] for i in self.tree.query(line, predicate="dwithin", distance=BESIDE)})

    def _known(self, proposal: int) -> tuple[dict | None, bool]:
        """What was found out before, and whether that is still good."""
        try:
            fact = json.loads((self.folder / f"{proposal}.json").read_text())
            days = (self.now - datetime.fromisoformat(fact["read"])) / timedelta(days=1)
            if fact["outcome"] == "ahead" and fact["bidding"] <= self.today.isoformat():
                return fact | {"outcome": "no result yet"}, False
            settled = fact["outcome"] in ("bid", "withdrawn")
            return fact, "paper" in fact and days < (FRESH + proposal % 6 if settled else UNSURE)
        except (OSError, ValueError, KeyError, TypeError):
            return None, False

    def learn(self, proposals) -> None:
        """Finds out what is not known yet, or for too long. What cannot be read now, or not in time, stays as it was."""
        until, left, lock, found = time.monotonic() + PATIENCE, [], Lock(), {}
        for proposal in sorted(set(proposals) - self.facts.keys()):
            self.facts[proposal], good = self._known(proposal)
            left += [] if good or not self.asks else [proposal]

        def work() -> None:
            while time.monotonic() < until:
                with lock:
                    if not left:
                        return
                    proposal = left.pop(0)
                sale, fact = self.sales[proposal]["sale"], self.facts[proposal]
                try:
                    fact = self.asks(proposal, sale, self.today) | {"sale": sale, "read": self.now.isoformat(timespec="seconds")}
                    self.folder.mkdir(parents=True, exist_ok=True)
                    part = self.folder / f"{proposal}.{os.getpid()}-{get_ident()}.part"  # another region can be at the same sale
                    part.write_text(json.dumps(fact))
                    part.replace(self.folder / f"{proposal}.json")
                    found[proposal] = fact
                except Exception as error:  # whatever is wrong with that server or paper
                    print(f"{'Keeping' if fact else 'Going on without'} the terms of the timber sale {sale}: {error!r}")

        # Nobody can stop a thread that waits for a server, but nothing has to wait for one like these.
        workers = [Thread(target=work, daemon=True) for _ in range(3)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(max(until - time.monotonic(), 0))
        self.facts |= dict(found)  # what comes later is for the next build

    def on(self, line, total: float, told=frozenset(), begun: bool = False) -> tuple[str | None, list[dict]]:
        """What to say about logging along a trail of `total` miles, and the sales that it is about.

        `told` are the numbers of those that a remark by hand speaks of. `begun` when the DNR has closed the trail for logging already.
        """
        found, today = [], self.today.isoformat()
        for proposal in self.near(line):
            sale, fact = self.sales[proposal], self.facts.get(proposal) or {}
            end, result = fact.get("ends"), fact.get("outcome")
            if sale["sale"] in told or result == "withdrawn":
                continue
            if end and end < today and (result != "bid" or end < (self.today - timedelta(days=LONGER)).isoformat()):
                continue
            found.append({**sale, "proposal": proposal, "ends": end, "quote": fact.get("quote"), "outcome": result, "paper": fact.get("paper")})
        if not found:
            return None, []
        open_, over = [s for s in found if not s["ends"] or s["ends"] >= today], [s for s in found if s["ends"] and s["ends"] < today]
        mine = {s["proposal"] for s in found}
        areas = shapely.union_all([self.tree.geometries[i] for i in range(len(self.of)) if self.of[i] in mine])
        along = shapely.intersection(line, areas.buffer(BESIDE)).length / line.length * total
        where = "across or beside" if shapely.intersects(line, areas) else "beside"
        length = f", along about {along:.1f} of its {total:.1f} miles" if 0.05 <= along < 0.95 * total else ", along all of it" if along >= 0.95 * total else ""
        more, many = " more" if told else "", len(found) > 1
        text = [f"The DNR has {f'{len(found)}{more}' if many else f'one{more}' if more else 'a'} timber sale{'s' * many} {where} this trail{length}"]

        def of_them(some: int) -> str:
            return f"{'one' if some == 1 else some} of them"

        def whose(some: int) -> str:
            return "Its terms" if not many else "Their terms" if some == len(found) else f"The terms of {of_them(some)}"

        if dated := [s["ends"] for s in open_ if s["ends"]]:
            text.append(f"{whose(len(dated))} allow logging until {_times(dated)}")
        if unread := len(open_) - len(dated):
            text.append("We could not read until when logging is allowed" + (f" at {of_them(unread)}" if many else ""))
        if over:
            still = "They are" if len(over) > 1 else "It is"
            ended = _times([s["ends"] for s in over])
            text.append(f"{whose(len(over))} allowed logging until {ended}. {still} still on the DNR's map, so the contract{'s' * (len(over) > 1)} may go on")
        text += self._rules(open_, "its" if not many else "their")
        if waiting := sum(s["outcome"] in ("no bid", "ahead") for s in open_):
            text.append(f"Nobody had bid on {'it' if not many else 'any of them' if waiting == len(found) else of_them(waiting)} yet")
        if not begun:
            text.append(f"The DNR's map of timber sales, last changed on {_day(self.changed)}, does not say whether logging has begun")
        return ". ".join(text), found


    def _rules(self, sales: list[dict], whose: str) -> list[str]:
        """The months and weekends without cutting, when the papers of all these sales were read, and the signs that some ask for."""
        read = [r if (r := self.read.get(s["sale"])) and r["paper"] == s["paper"] else {} for s in sales]
        text = []
        if sales and all(r.get("units") for r in read):
            text += [said] if (said := quiet([u for r in read for u in r["units"]], whose)) else []
        if sales and all(r.get("weekdays") for r in read):
            text.append("No cutting is allowed at weekends")
        if signs := sum(bool(r.get("signs")) for r in read):
            of = "Its terms" if len(sales) == 1 and whose == "its" else "Their terms" if signs == len(sales) else f"The terms of {'one' if signs == 1 else signs} of them"
            text.append(f"{of} ask for signs on trails that warn of the logging")
        return text


def holds(note: dict, timber: Timber) -> bool:
    """Whether a remark by hand about timber sales is still true: until its day, and while all its `sales` are on the DNR's map."""
    if note.get("until", "9999") < timber.today.isoformat():
        return False
    return timber.changed is None or set(note.get("sales", ())) <= timber.numbers


def lines_of(sales: list[dict]) -> list[str]:
    """The sales for the report, each with what its paper says and where that is."""
    return [f"{s['sale']} \"{s['name']}\", {s['outcome'] or 'result not known'}: {s['quote'] or 'terms not read'} {PAPER}{s['proposal']}" for s in sales]


def open_sales(hikes: list[dict], today: str) -> list[dict]:
    """The sales whose papers are worth reading (papers.py), each with its hikes. Not a part of the open data."""
    found = {}
    for h in hikes:
        for s in h.get("_timber", ()):
            if s["paper"] and s["ends"] >= today:
                found.setdefault(s["sale"], {k: s[k] for k in ("sale", "name", "proposal", "ends", "paper")} | {"hikes": []})["hikes"].append(h["id"])
    return sorted(found.values(), key=lambda s: s["sale"])
