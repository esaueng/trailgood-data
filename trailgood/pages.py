"""The web pages of those who run the parks and preserves that hikes lie in: which are due, and their text.

    python -m trailgood.pages OUT KNOWN FOLDER

loads the pages that are due and puts their text into FOLDER. `OUT` has the build, whose `places.json` names the places. When there is no
file `KNOWN`, it takes the published one. An AI has found the addresses (page_reader.py) and reads the text. This never runs beside its
key, as these files come from anywhere. Only the standard library and pypdfium2.

A server is asked as its robots.txt allows, for one page a second, and those that refuse automated requests are left alone.
"""

import html
import ipaddress
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

from . import sources

PUBLISHED = "https://github.com/esaueng/trailgood-data/releases/download/readings/pages.json"
FORMAT = 1
VERSION = 1  # of what the AI is asked. After a change the pages of every place are read again

AGAIN = 30  # days until somebody looks whether the quotes are still on their pages, and up to 5 more
SOON = 7  # days until a page that did not answer is asked for again
RARELY = 180  # days until a place is looked at again whose pages say nothing, or that has none
YEAR = 365  # days after which the pages of a place are searched for and read anew
LAPSED = 90  # days without a look at its page after which nothing counts that was read there

MOST = 120  # places in one run
PATIENCE = 8 * 60  # seconds after which no other page is asked for
BIGGEST = 40_000_000  # bytes of a page or map
LONGEST = 28_000  # letters of a page that are read
SHORTEST = 300  # letters. What has less is a page that needs a browser

# These refuse automated requests, or have told us so.
REFUSE = "michigan.gov fs.usda.gov dnr.state.mi.us michigandnr.com mkc.caves.org trailforks.com"
# These are not by those who run a place, whatever a search says. Nothing is ever taken from some of them.
OTHERS = (
    "alltrails.com google.com facebook.com instagram.com x.com twitter.com youtube.com wikipedia.org wikimedia.org openstreetmap.org michigan.org"
    " tripadvisor.com yelp.com hikingproject.com mtbproject.com traillink.com gaiagps.com komoot.com strava.com wikiloc.com outdooractive.com bringfido.com"
    " mapquest.com reddit.com pinterest.com onlyinyourstate.com roadtrippers.com hipcamp.com thedyrt.com"
)
_LEFT_ALONE = re.compile(rf"(?:^|\.)(?:{'|'.join(re.escape(h) for h in (*REFUSE.split(), *OTHERS.split()))})$")


def fits(url: str) -> bool:
    """Whether an address can be the page of somebody who runs a place, and may be asked for."""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or port not in (None, 80, 443) or parts.username is not None or len(url) > 300 or not re.fullmatch(r"[!-~]+", url):
        return False
    return "." in host and not re.fullmatch(r"[\d.]+", host) and not _LEFT_ALONE.search(host)


def wanted(out: Path) -> dict[str, dict]:
    """The places that hikes of all regions lie in, by their numbers in OpenStreetMap, each with these hikes. Those with the most come first."""
    found = {}
    for path in sorted(out.glob("*/places.json")):
        for place in json.loads(path.read_text()):
            found.setdefault(place["id"], {**place, "hikes": []})["hikes"] += place["hikes"]
    if not found:
        raise SystemExit(f"{out} names no place")
    return dict(sorted(found.items(), key=lambda kv: (-len(kv[1]["hikes"]), kv[0])))


def later(today: date, days: int, place: str = "") -> str:
    """The day after so many, and up to 5 more, so that not all places are due on one day."""
    return (today + timedelta(days=days + sum(place.encode()) % 6 * bool(place))).isoformat()


def age(day: str, today: date) -> int:
    """How many days ago a day was. One that never was is long ago."""
    return (today - date.fromisoformat(day)).days if day else 10_000


def unknown(places: dict[str, dict], known: dict[str, dict], today: date) -> list[str]:
    """The places whose pages somebody has to search for: those that are new, that have none, or whose last search is a year ago."""
    due = [n for n in places if n not in known or known[n]["next"] <= today.isoformat()]
    return [n for n in due if n not in known or not known[n]["pages"] or age(known[n]["found"], today) >= YEAR]


def due(places: dict[str, dict], known: dict[str, dict], today: date) -> list[str]:
    """The places whose pages are to be loaded now, the one that has waited longest first."""
    found = [n for n in places if n in known and known[n]["pages"] and (known[n]["next"] <= today.isoformat() or known[n]["version"] != VERSION)]
    return sorted(set(found) - set(unknown(places, known, today)), key=lambda n: (known[n]["next"], list(places).index(n)))


class _Text(HTMLParser):
    """The words of a page, with a new line where a new part of it begins."""

    NONE = {"script", "style", "noscript", "svg", "template"}
    PARTS = set("p div li br h1 h2 h3 h4 h5 h6 tr section article header footer nav ul ol td th dt dd title option".split())

    def __init__(self):
        super().__init__()
        self.words, self.inside = [], 0

    def handle_starttag(self, tag, attrs):
        self.inside += tag in self.NONE
        self.words += ["\n"] if tag in self.PARTS else []

    def handle_endtag(self, tag):
        self.inside -= tag in self.NONE and self.inside > 0
        self.words += ["\n"] if tag in self.PARTS else []

    def handle_data(self, data):
        self.words += [] if self.inside else [data]


MICHIGAN = ZoneInfo("America/Detroit")  # whose days the remarks give
_PDF = Lock()  # pypdfium2 can only do one thing at a time
_SPLIT = re.compile(r"(?<!\b[Ww]i )(?<!\b[Hh]i )(?<!\b[Ss]ci )\b(ffi|ffl|fi|fl) (?=[a-z]{2})")  # "whichever comes fi rst", where a PDF has one sign for two letters


def text_of(body: bytes, kind: str = "", part: str = "") -> str:
    """The text of a web page or a PDF file. `kind` is its Content-Type, and `part` what follows # in its address."""
    if body.startswith(b"%PDF-"):
        import pypdfium2  # only this needs it

        with _PDF:
            pdf = pypdfium2.PdfDocument(body)
            try:
                asked = re.match(r"page=(\d+)", part)
                first = max(int(asked[1]) - 2, 0) if asked and len(pdf) > 12 else 0
                text = "\n".join(pdf[i].get_textpage().get_text_range() for i in range(first, min(len(pdf), first + (4 if first else 12))))
                text = _SPLIT.sub(r"\1", text)
            finally:
                pdf.close()
    else:
        named = re.search(r"charset=[\"']?([\w-]+)", kind) or re.search(r"<meta[^>]{0,200}charset=[\"']?([\w-]+)", body[:2000].decode("ascii", "replace"), re.IGNORECASE)
        try:
            page = body.decode(named[1] if named else "utf-8", "replace")
        except LookupError:
            page = body.decode("utf-8", "replace")
        reader = _Text()
        reader.feed(page)
        reader.close()
        text = html.unescape("".join(reader.words))
    lines = (" ".join(line.split()) for line in text.replace("\u200b", "").splitlines())
    return "\n".join(line for line in lines if line)[:LONGEST]


class _Stay(urllib.request.HTTPRedirectHandler):
    """Where a page leads to has to be looked at first."""

    def redirect_request(self, *_) -> None:
        return None


class Refused(RuntimeError):
    """A server does not want to be asked by a program, or nobody may ask it."""


def _connect(address: tuple[str, int], *rest) -> socket.socket:
    """A connection to a machine on the public internet. Its name is only looked up here, so that it cannot lead elsewhere a moment later."""
    host, port = address
    found = [a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not found or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise Refused(f"{host} is no public address")
    for number in found:
        try:
            return socket.create_connection((number, port), *rest)
        except OSError as error:
            problem = error
    raise problem


def _guarded(kind: type) -> type:
    class Guarded(kind):
        def __init__(self, *args, **more):
            super().__init__(*args, **more)
            self._create_connection = _connect  # what connect() of http.client calls

    return Guarded


class _Http(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(_guarded(HTTPConnection), request)


class _Https(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(_guarded(HTTPSConnection), request)


def ask(url: str) -> tuple[bytes, str]:
    """One answer, and its Content-Type. A redirect is an HTTPError."""
    request = urllib.request.Request(url, headers={**sources.AGENT, "Accept": "text/html,application/pdf,*/*;q=0.5"})
    with urllib.request.build_opener(_Stay, _Http, _Https, urllib.request.ProxyHandler({})).open(request, timeout=30) as r:
        body = r.read(BIGGEST + 1)
        if len(body) > BIGGEST:
            raise ValueError("it is too large")
        return body, r.headers.get("Content-Type", "")


class Servers:
    """Loads pages one by one from each server, and only what its robots.txt allows."""

    def __init__(self, asks=ask, pause: float = 1.0):
        self.asks, self.pause, self.rules, self.locks, self.lock = asks, pause, {}, defaultdict(Lock), Lock()

    def _lock(self, host: str) -> Lock:
        with self.lock:
            return self.locks[host]

    def _follow(self, url: str, leads: int = 5) -> tuple[bytes, str]:
        """An answer, wherever it is, as long as each step of the way there is allowed."""
        for _ in range(leads):
            if not fits(url):
                raise Refused(f"it leads to {url[:200]}")
            host = urllib.parse.urlsplit(url).netloc.lower()
            with self._lock(host):
                pause = self._allowed(url)
                try:
                    return self.asks(url)
                except urllib.error.HTTPError as error:
                    if error.code not in (301, 302, 303, 307, 308) or not error.headers.get("Location"):
                        raise
                    url = urllib.parse.quote(urllib.parse.urldefrag(urllib.parse.urljoin(url, error.headers["Location"]))[0], safe="%/:=&?~#+!$,;'@()*[]")
                finally:
                    time.sleep(pause)
        raise Refused("it leads from one address to the next")

    def _allowed(self, url: str) -> float:
        """How long to wait after this page, as the server wants it. Raises when it wants no program to have it."""
        parts = urllib.parse.urlsplit(url)
        home = f"{parts.scheme}://{parts.netloc}"
        if home not in self.rules:
            rules = urllib.robotparser.RobotFileParser()
            try:
                rules.parse(self._robots(f"{home}/robots.txt").decode("utf-8", "replace").splitlines())
            except urllib.error.HTTPError as error:
                rules.parse([] if error.code in (404, 410) else ["User-agent: *", "Disallow: /"])
            self.rules[home] = rules
        rules, agent = self.rules[home], sources.AGENT["User-Agent"]
        wait = float(rules.crawl_delay(agent) or 0)
        if not rules.can_fetch(agent, url) or wait > 30:
            raise Refused("its robots.txt says no")
        return max(self.pause, wait * bool(self.pause))

    def _robots(self, url: str) -> bytes:
        """What a server allows. Many send one to another address of their own for it."""
        for _ in range(4):
            try:
                return self.asks(url)[0]
            except urllib.error.HTTPError as error:
                url = urllib.parse.urljoin(url, error.headers.get("Location") or "") if error.code in (301, 302, 303, 307, 308) else ""
                if not fits(url):
                    raise
        return b"User-agent: *\nDisallow: /"

    def page(self, address: str) -> dict:
        """The text of a page, or why there is none."""
        url, part = urllib.parse.urldefrag(address)
        try:
            text = text_of(*self._follow(url), part)
            return {"url": address, "text": text} if len(text) >= SHORTEST else {"url": address, "error": f"only {len(text)} letters"}
        except urllib.error.HTTPError as error:
            return {"url": address, "error": f"HTTP {error.code}"}
        except (OSError, HTTPException, ValueError, RuntimeError) as error:  # a PDF that is broken is a RuntimeError
            return {"url": address, "error": " ".join(str(error).split())[:200] or repr(error)}


def start(path: Path) -> None:
    """The published file, when there is no newer one."""
    if path.exists():
        return
    try:
        body = sources.get(PUBLISHED)
    except urllib.error.HTTPError as error:
        if error.code != 404:  # else all places would be read again, and paid for
            raise
        body = json.dumps({"format": FORMAT, "spent": {}, "places": {}}).encode()
    path.write_bytes(body)


def main(out: Path, path: Path, folder: Path) -> int:
    start(path)
    places, known, today = wanted(out), json.loads(path.read_text())["places"], datetime.now(MICHIGAN).date()
    now, servers, until = due(places, known, today)[:MOST], Servers(), time.monotonic() + PATIENCE
    folder.mkdir(parents=True, exist_ok=True)

    def one(number: str) -> int:
        found = []
        for url in known[number]["pages"]:
            if time.monotonic() > until:
                return 0  # the next run has time for it
            found.append(servers.page(url))
        for page in found:
            if "error" in page:
                print(f"{number}: {page['url']}: {page['error']}")
        part = folder / f"{number.replace('/', '-')}.part"  # never half of one, when the time is up
        part.write_text(json.dumps({"id": number, "pages": found}, ensure_ascii=False))
        part.replace(part.with_suffix(".json"))
        return 1

    with ThreadPoolExecutor(12) as pool:
        print(f"{len(places)} places, {len(now)} due, {sum(pool.map(one, now))} loaded")
    return 0


if __name__ == "__main__":
    sys.exit(main(*map(Path, sys.argv[1:4])))
