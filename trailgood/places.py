"""What those who run a park or preserve say on its web pages, as remarks for the hikes in it: who may walk there, dogs, fees and hours.

An AI has read the pages (page_reader.py). Here code writes the remarks from the rules that two readings share, each with the address of
its page and the day. They are for the whole place, so each names it. The access of a hike stays as it is, and `dogs` too.

The words of a page belong to those who wrote it. So a remark never has its quote, and tells the rule in our own words. Hours, prices and
parts without dogs are taken from the quote when code knows every word of it. Else the remark says less, and leaves the rest to the page.

Everything here can be missing. Closures never wait for it.
"""

import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

import shapely

from . import sources
from .geometry import to_metres
from .osm import walkable
from .pages import FORMAT, LAPSED, PUBLISHED, age, fits
from .papers import MONTHS
from .timber import _day

INSIDE = 0.5  # of a trail has to be in a place for the remarks of that place

# Land of the state and the national forests. Their websites refuse automated requests, so nobody is asked about it.
_STATE = re.compile(r"(?i)department of natural resources|\bDNR\b|^State of Michigan|michigan(?:dnr)?\.gov|dnr\.state|forest service|fs\.usda|\bUSFS\b")
_NAMES = re.compile(r"\bState (?:Park|Forest|Recreation|Game|Wildlife|Natural|Harbor)|National (?:Forest|Recreation)|\bRecreation Area$|\bWilderness$|^Belle Isle")
_COUNTY = re.compile(r"(?i)county|city|township|village|metropark")

SAYS = {
    ("walkers", "with permission"): "{} is open only with permission",
    ("walkers", "members only"): "{} is open only to members",
    ("dogs", "no"): "No dogs in {}",
    ("dogs", "on a leash"): "Dogs must be on a leash in {}",
    ("dogs", "allowed"): "Dogs are allowed in {}",
    ("dogs", "without a leash"): "Dogs may be off the leash in {}",
    ("fees", "free"): "No entry fee in {}",
    ("fees", "each car pays"): "Cars pay to get into {}",
    ("fees", "each person pays"): "Visitors pay to get into {}",
    ("hours", None): "{} has set hours, which the page gives",
    ("walkers", "open"): "{} is open to walkers",
}

_TO = r" ?(?:-to-|-|\bto\b|\buntil\b|\btill\b|\bthrough\b) ?"
_CLOCK = r"\b(?:\d{1,2}(?::[0-5]\d)? ?[ap]m|noon|midnight|dawn|dusk|sunrise|sunset|dark)\b"
_DATE = rf"\b(?:(?:{'|'.join(m[:3].lower() + (f'(?:{m[3:]})?' if m[3:] else '') for m in MONTHS)}|sept)\b\.?(?: \d{{1,2}}(?:st|nd|rd|th)?\b(?!:\d| ?[ap]m))?|(?:memorial|labor) day\b)"
_DAY = r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days?|weekdays|weekends)\b"
_HOURS = re.compile(
    rf"(?P<season>{_DATE}{_TO}{_DATE}|\b(?:spring|summer|fall|autumn|winter)\b)|(?P<days>{_DAY}(?:{_TO}{_DAY})?)"
    rf"|(?P<start>{_CLOCK}){_TO}(?P<end>{_CLOCK})(?:,? or (?P<earlier>dusk|dark|sunset),? whichever (?:comes|is) (?:first|earlier))?|(?P<always>\b24 hours(?: a day\b)?|\b24/7\b)"
)
_PASS = r"(?: (?:park|parks|vehicle|car|entry|entrance|admission|pass|passes|permit|permits|fee|fees))*"
_CAR = r"(?: (?:per|a|each|for a|for each) (?:vehicle|car))?"
_SUM = r" \$ ?(?P<{}>\d+(?:\.\d\d)?)"
# The whole quote, so that the price of a year is never one of a day: "$10 daily or annual vehicle pass", "daily permits are $6 per vehicle".
_PRICE = re.compile(
    rf"(?: the)?{_PASS}:?(?: (?:is|are))?(?:{_SUM.format('first')}{_CAR} (?:daily|(?:per|a|each) day){_CAR}{_PASS}"
    rf"| daily{_PASS}:?(?: (?:is|are))?{_SUM.format('last')}{_CAR})(?: or annual{_PASS})?[.!]?"
)
_BOTH = re.compile(r"(?: park)?(?: fees?)?:? \$ ?[\d.]+ daily or annual (?:vehicle|car) (?:pass|permit)")  # where the car is named once for both
_BARRED = {
    "in nature and farm areas": r"nature and farm areas",
    "on nature trails": r"nature trails?",
    "on beaches": r"(?:swimming )?beach(?:es)?(?: areas?)?",
    "in swimming areas": r"swimming areas?",
    "in buildings": r"buildings?",
    "on playgrounds": r"playgrounds?|play areas?|play equipment",
    "on sports fields": r"(?:sports?|athletic|ball) ?fields?",
    "in picnic shelters": r"(?:picnic )?(?:shelters?|pavilions?)",
    "on golf courses": r"golf courses?",
}
_BAN = re.compile(r"(?i)\bno (?:(?:dogs?|pets?|animals?|other|or|and|are) )+(?:allowed\b|permitted\b)?|\bnot (?:be )?(?:allowed|permitted)\b|\bprohibited\b")
_WHERE = r"(?:(?:in|on|at|or|the|any|our) )*"
_PART = rf"\b(?:{'|'.join(_BARRED.values())})\b"
# What is left after the ban: only parts, one beside the other. "Shelters on the beach" and "beaches are for dogs" are something else.
_LIST = re.compile(rf"(?:(?:other|dogs?|pets?|animals?|or|and|are|is) )*{_WHERE}{_PART}(?:(?:,|,? (?:or|and)) {_WHERE}{_PART})*(?: at any time)? ?[.!]?")
# Words that change nothing of what the others say. With any other word, such as "except" or "closed", code does not know what a quote says.
_COMMON = set("a all and are at each every for in is of on or our the".split())
_AROUND_HOURS = _COMMON | set("daily day days from grounds hours lakeshore open park parks preserve public refuge round to trails visitors year".split())
# Whole phrases that change nothing either, though a word of them could: "viewing areas" after the trails, but not alone.
_OF_ALL = re.compile(r"(?i)\ball (?:(?:\w+ ){0,2}(?:township|county|city|village) )?parks\b|\b(?:7|seven|365) days (?:a|per) (?:week|year)\b|(?<=trails), and viewing areas\b|\bare free to enter and\b")
_OR_BOATS = re.compile(r"(?i)(?<=vehicle) or boat\b")
_NOT_DOGS = re.compile(r"(?i)(?:,| and|, and) (?:bicycles|bikes|horses|running)\b")
_ONLY_FOR = re.compile(r"(?i)\bfor (?:all )?approved (?:outdoor )?activities\b")


def fetch(cache_folder: Path) -> None:
    """What was read on the pages, as it was published last."""
    body = sources.get(PUBLISHED, timeout=20, tries=2)
    _read(json.loads(body))  # so that a file that nobody can read never takes the place of the last good one
    part = cache_folder / "pages.part"
    part.write_bytes(body)
    part.replace(cache_folder / "pages.json")


def _read(state: dict) -> dict[str, dict]:
    """The rules of each place, and when they were read and last seen on their pages. Raises when the file is not like that."""
    if state["format"] != FORMAT:
        raise ValueError("what was read on official pages has another format")
    found = {}
    for number, place in state["places"].items():
        for f in place["facts"]:
            if (f["kind"], f["rule"]) not in SAYS or not f["quotes"] or not all(isinstance(q, str) and q.isprintable() for q in (*f["quotes"], *f["parts"])) or not fits(f["url"]):
                raise ValueError(f"what was read of {number} is not like the others")
            if f["but"] and not (f["but"]["quote"].isprintable() and fits(f["but"]["url"])):
                raise ValueError(f"where dogs are not allowed in {number} is not like the others")
        if place["facts"]:
            found[number] = {"facts": place["facts"], "read": date.fromisoformat(place["read"] or place["checked"]), "checked": date.fromisoformat(place["checked"])}
    return found


def named(tags: dict) -> str:
    return re.sub(r" \(Federal Unit\)$", "", " ".join(tags["name"].split()))


def refuses(tags: dict) -> bool:
    """Whether a place is the state's or in a national forest, as far as its name and operator say."""
    own = f"{tags.get('operator', '')} {tags.get('website', '')}"
    return bool(_STATE.search(own)) or bool(_NAMES.search(tags["name"]) and not _COUNTY.search(f"{tags['name']} {own}"))


def _simple(quote: str) -> str:
    return " ".join(re.sub(r"[\u2010-\u2015]", "-", quote.lower()).split())


def _found(what: re.Pattern, quote: str, around: set[str]) -> list[re.Match]:
    """All that `what` finds in a quote. Nothing when there is any word or sign beside it that is not in `around`."""
    said = re.sub(r"(\d):00\b", r"\1", re.sub(r"\b([ap])\. ?m\b\.?", r"\1m", _simple(quote)))
    beside = set(re.findall(r"[^\W_]+|[^\w\s.,:;!()-]", what.sub(" ", said)))
    return [] if beside - around else list(what.finditer(said))


def _spelled(words: str) -> str:
    """A time, a day or two of them with a dash, as every remark has them: "April 1 to October 31", "7 am", "weekdays"."""
    words = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", re.sub(_TO, " to ", words)).replace(".", "")
    words = re.sub(r"(\d)([ap]m)", r"\1 \2", words)
    for m in MONTHS:
        words = re.sub(rf"\b{m[:3].lower()}[a-z]*", m, words)
    return re.sub(r"\b(?:memorial|labor) day|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day", lambda x: x[0].title(), words)


def hours(quotes: list[str], name: str = "") -> str | None:
    """The hours that quotes give, in our own words. None unless they give one time for each part of the year and of the week."""
    text, words, only = {}, name.split(), any(_ONLY_FOR.search(q) for q in quotes)
    for quote in quotes:
        quote = _ONLY_FOR.sub("", _OF_ALL.sub("", quote))
        for n in range(len(words), min(len(words), 2) - 1, -1):  # "Spring Lake Park" is no season, and "Pine Center hours" may be those of a building
            quote = re.sub(rf"(?i)\b{re.escape(' '.join(words[:n]))}(?!\w)", "", quote)
        season = days = ""
        waits = True  # for a time
        for m in _found(_HOURS, quote, _AROUND_HOURS):
            if m["season"] or m["days"]:
                if waits and (days or (season and m["season"])):
                    return None
                season, days = (_spelled(m["season"]), "") if m["season"] else (season, _spelled(m["days"]))
                waits = True
                continue
            told = "open 24 hours a day" if m["always"] else f"{_spelled(m['start'])} to {_spelled(m['end'])}" + f", or to {m['earlier']} if that is earlier" * bool(m["earlier"])
            if text.setdefault(season, {}).setdefault(days, told) != told or not waits:
                return None
            waits, days = False, ""
        if waits:
            return None
    if any(len(some) > 1 and "" in some for some in (text, *text.values())):
        return None
    return "; ".join(f"{season}{':' * (' to ' in season)} " * bool(season) + ", ".join(f"{days} {told}".strip() for days, told in some.items()) for season, some in text.items()) + ", for approved activities" * only


def price(quote: str) -> str | None:
    """What a car pays for a day, when a quote gives that and no other price. It has to name the car for that day, as "daily admission: $5" may be for each person."""
    m = _PRICE.fullmatch(" " + _simple(_OR_BOATS.sub("", quote)))
    if not m or not (re.search(r"\b(?:vehicle|car)\b", m[0].split(" or annual")[0]) or _BOTH.match(m[0])):
        return None
    return f"${(m['first'] or m['last']).removesuffix('.00')}"


def barred(quote: str) -> str | None:
    """The parts of a place that a quote bars dogs from: "on beaches or in buildings". None unless it is one ban and only names parts."""
    rest, bans = _BAN.subn(" ", _NOT_DOGS.sub("", quote))
    if bans != 1 or not _LIST.fullmatch(rest := _simple(rest)):
        return None
    where = {m.start(): told for told, words in reversed(_BARRED.items()) for m in re.finditer(rf"\b(?:{words})\b", rest)}
    found = list(dict.fromkeys(told for _, told in sorted(where.items())))
    return " or ".join(x for x in (", ".join(found[:-1]), found[-1]) if x)


class Places:
    """The parks and preserves of a region that are open to walkers, as OpenStreetMap has them, and what is known of their rules."""

    def __init__(self, folder: Path, parks: list[dict], today: date):
        self.today, self.known, path = today, {}, folder / "pages.json"
        try:
            self.known = {n: p for n, p in _read(json.loads(path.read_text())).items() if age(p["checked"].isoformat(), today) <= LAPSED} if path.exists() else {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            print(f"Going on without what was read on official pages: {error!r}")
        self.parks = [p for p in parks if walkable(p["tags"])]
        self.areas = shapely.make_valid(to_metres(shapely.from_wkt([p["area"] for p in self.parks]))) if self.parks else []
        self.tree = shapely.STRtree(self.areas)

    def of(self, line) -> dict | None:
        """The smallest place that has at least half of a trail in it."""
        near = [int(i) for i in self.tree.query(line, predicate="intersects")]
        inside = [i for i in near if shapely.intersection(line, self.areas[i]).length >= INSIDE * line.length]
        return self.parks[min(inside, key=lambda i: (self.areas[i].area, self.parks[i]["id"]))] if inside else None

    def says(self, place: dict | None, limited: bool = False) -> list[str]:
        """The remarks for a hike in a place. `limited` when an agency has closed a part of it: then nobody hears that all is open."""
        known = self.known.get(place["id"]) if place else None
        if not known:
            return []
        text, order = [], list(SAYS)
        of_hours = [q for f in known["facts"] if f["kind"] == "hours" for q in f["quotes"]]
        for f in sorted(known["facts"], key=lambda f: order.index((f["kind"], f["rule"]))):
            if f["rule"] == "open" and (limited or (f["quotes"][0] in of_hours and not f["parts"])):  # the hours say so already
                continue
            name = named(place["tags"])
            told = SAYS[f["kind"], f["rule"]].format(name)
            if f["kind"] == "hours" and (when := hours(f["quotes"], name)):
                told = f"Hours of {name}: {when}"
            if f["rule"] == "each car pays" and (dollars := price(f["quotes"][0])):
                told = f"Cars pay {dollars} a day to get into {name}"
            # That one of the readings found more is no fact, so the remark only says that there may be more.
            parts = f" Other {'hours may hold in a part of it' if f['kind'] == 'hours' else 'rules may hold in a part of it or for some visitors'}." if f["parts"] else ""
            if but := f["but"]:  # a leash is not enough there
                where = barred(but["quote"])
                parts = f" But dogs are not allowed {where} there" if where else " But dogs are not allowed everywhere there, and the page says where"
                parts += f" ({but['url']})" * (but["url"] != f["url"]) + "."
            text.append(f"{told}.{parts} An AI read this on {_day(known['read'].isoformat())}: {f['url']}")
        return text


def listed(hikes: list[dict]) -> list[dict]:
    """The places whose pages are worth reading (pages.py), each with its hikes. Not a part of the open data."""
    found = {}
    for h in hikes:
        if (place := h.get("_place")) and not refuses(place["tags"]):
            found.setdefault(place["id"], (place["tags"], []))[1].append(h)
    return [
        {
            "id": number,
            "name": named(tags),
            "area": Counter(h["place"] for h in some).most_common(1)[0][0],
            "trail": max(some, key=lambda h: h["trail_miles"])["name"],
            **{k: tags[k] for k in ("operator", "website") if k in tags},
            "hikes": [h["id"] for h in some],
        }
        for number, (tags, some) in sorted(found.items())
    ]
