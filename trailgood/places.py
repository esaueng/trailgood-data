"""What those who run a park or preserve say on its web pages, as remarks for the hikes in it: who may walk there, dogs, fees and hours.

An AI has read the pages (page_reader.py). Here code writes the remarks from the rules that two readings share, each with a quote, its
address and the day. They are for the whole place, so each names it. The access of a hike stays as it is, and `dogs` too.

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
    ("hours", None): "Hours of {}",
    ("walkers", "open"): "{} is open to walkers",
}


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


def _quoted(*words: str) -> str:
    """Quotes at the end of a sentence, which ends with the last one if that ends one."""
    said = ", ".join('"' + w.replace('"', "'") + '"' for w in words)
    return said + "." * (not said.endswith('."'))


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
        hours = [q for f in known["facts"] if f["kind"] == "hours" for q in f["quotes"]]
        for f in sorted(known["facts"], key=lambda f: order.index((f["kind"], f["rule"]))):
            if f["rule"] == "open" and (limited or (f["quotes"][0] in hours and not f["parts"])):  # the hours say so already
                continue
            # That one of the readings found more is no fact, so the remark only says that there may be more.
            parts = f" Other {'hours may hold in a part of it' if f['kind'] == 'hours' else 'rules may hold in a part of it or for some visitors'}." if f["parts"] else ""
            if but := f["but"]:  # a leash is not enough there
                parts = f" But not everywhere: {_quoted(but['quote'])}" + f" ({but['url']})" * (but["url"] != f["url"])
            text.append(f"{SAYS[f['kind'], f['rule']].format(named(place['tags']))}: {_quoted(*f['quotes'])}{parts} An AI read this on {_day(known['read'].isoformat())}: {f['url']}")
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
