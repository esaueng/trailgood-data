"""Reads `surveys/`: lines of paths that no open map has, each file with where they are from and how good they are.

Most are followed in a survey of the ground. A file of the kind `field_report` is something else: a person at TrailGood drew it by
hand, with the help of lines that hikers sent. It must never look like the work of an agency or of OpenStreetMap, and it must not
tell anything about the hikers. As this repository is public, such a file has its own few fields, and any other one is refused.
"""

import json
import re
from pathlib import Path

from .pages import OTHERS

KIND = "field_report"
NAME = "TrailGood, with the help of hikers' GPS"  # what `sources` and `from_map` call it
ABOUT = "https://github.com/esaueng/trailgood-data#lines-that-hikers-sent"
SAME = {  # in every such file, word for word, so that nothing else can stand there
    "type": "FeatureCollection",
    "kind": KIND,
    "owner": "TrailGood",
    "title": "lines that hikers sent",
    "source": ABOUT,
    "terms": "Open Database License",
    "method": "Drawn by hand by a person over a map, with the help of lines that hikers sent. No line is here as it was sent.",
}
FIELDS = {*SAME, "dated", "accuracy", "also_shown", "corrects", "features"}
BEST, WORST = 10, 50  # m: nobody draws better than that with the help of a phone's GPS, and a map worse than the second is refused too
MICHIGAN = (-90.6, 41.6, -82.0, 48.4)  # west, south, east, north

_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_MANY = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|several)"
# What a name could tell of a line that somebody sent: its file, a day, a time, a key, an address, or how many there were.
_TELLS = re.compile(
    r"\.(?:gpx|fit|tcx|kml|kmz|geojson|json|csv|zip|txt|jpe?g|png|heic)\b|@|://"
    r"|\b\d{4}[-/. ]\d{1,2}\b|\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b|\d{1,2}:\d{2}|\d{6}"
    rf"|\b{_MONTH}\b\.?,? \d|\d(?:st|nd|rd|th)?(?: of)? {_MONTH}\b"
    r"|\b(?=[a-f-]*\d)[\da-f-]{8,}\b|\b(?=[a-z]*\d)[a-z\d]{12,}\b"
    rf"|\b{_MANY} (?:\w+ )?(?:hikers?|people|persons?|users?|walkers?|hikes?|walks?|tracks?|recordings?|submissions?|reports?|lines?|times)\b",
    re.IGNORECASE,
)
_CLOSED = re.compile(rf"(?:^|\.)(?:{'|'.join(re.escape(h) for h in OTHERS.split() if h not in ('openstreetmap.org', 'michigan.org'))})$")


def is_report(survey: dict) -> bool:
    return survey.get("kind") == KIND


def read(root: Path) -> dict[str, dict]:
    """Every file in `surveys/`, by its name. Raises a ValueError when a field report, or a hike that takes one, is not as it has to be."""
    found = {}
    for path in sorted((root / "surveys").glob("*.geojson")):
        try:
            found[path.stem] = _read(path)
        except ValueError as error:
            raise ValueError(f"surveys/{path.name}: {error}") from None
    hikes = [h for p in sorted((root / "hikes").glob("*.json")) for h in json.loads(p.read_text())["hikes"]]
    for h in hikes:
        if "drawn" in h:
            _check_hike(h, found)
    for name, survey in found.items():
        if is_report(survey) and survey["corrects"] is not None and survey["corrects"] not in {h["id"] for h in hikes}:
            raise ValueError(f"surveys/{name}.geojson: `corrects` names no hike in hikes/")
    return found


def _read(path: Path) -> dict:
    text = path.read_text()
    survey = json.loads(text)
    if "kind" not in survey:
        if str(survey.get("owner")).strip().lower() == "trailgood" or survey.get("source") == ABOUT or {"also_shown", "corrects"} & survey.keys():
            raise ValueError(f"looks like a field report, but has no `kind`: {KIND}")
        return survey
    survey = json.loads(text, object_pairs_hook=_once)
    if survey["kind"] != KIND:
        raise ValueError(f"`kind` can only be {KIND}. A survey of the ground has none")
    if not re.fullmatch(r"[a-z]+(-[a-z0-9]+)*", path.stem) or _TELLS.search(path.stem) or _TELLS.search(path.stem.replace("-", " ")):
        raise ValueError("name the file after the place, in small letters with dashes, and without a date, a number of hikers or a key")
    _check(survey)
    return survey


def _once(pairs: list[tuple]) -> dict:
    """An object of a JSON file. Of a field that is there twice, Python would keep the last and pass over the other."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a field is there twice")
    return found


# None of the messages repeats what a file says, as they end up in public logs.


def _fields(what: str, given, wanted: set[str]) -> None:
    if not isinstance(given, dict):
        raise ValueError(f"{what} is no object")
    if more := given.keys() - wanted:
        raise ValueError(f"{what} has {len(more)} field{'s' * (len(more) > 1)} that a field report must not have. Only these belong there: {', '.join(sorted(wanted))}")
    if less := wanted - given.keys():
        raise ValueError(f"{what} lacks {', '.join(sorted(less))}")


def _number(x) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool)


def _check(survey: dict) -> None:
    _fields("the file", survey, FIELDS)
    for key, value in SAME.items():
        if survey[key] != value:
            raise ValueError(f"`{key}` has to be: {value}")
    if not (isinstance(survey["dated"], str) and re.fullmatch(r"20[2-9][0-9]", survey["dated"])):
        raise ValueError('`dated` has to be a year and nothing more, such as "2026"')
    if not (_number(survey["accuracy"]) and BEST <= survey["accuracy"] <= WORST):
        raise ValueError(f"`accuracy` has to be a number of metres from {BEST} to {WORST}")
    if survey["also_shown"] is not None:
        _check_address("`also_shown`", survey["also_shown"])
    if not (survey["corrects"] is None or isinstance(survey["corrects"], str)):
        raise ValueError("`corrects` has to be the id of a hike, or null")
    if not (isinstance(survey["features"], list) and survey["features"]):
        raise ValueError("`features` has no line")
    for n, feature in enumerate(survey["features"], 1):
        _check_line(f"line {n}", feature)


def _check_address(what: str, url) -> None:
    host = re.fullmatch(r"https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:/[!-~]*)?", url, re.IGNORECASE) if isinstance(url, str) else None
    if not host:
        raise ValueError(f"{what} has to be an address that begins with https://")
    if _CLOSED.search(host[1].lower()):
        raise ValueError(f"{what} is a closed service. Nothing is taken from those, see SOURCES.md")


def _check_line(what: str, feature) -> None:
    _fields(what, feature, {"type", "properties", "geometry"})
    _fields(f"`properties` of {what}", feature["properties"], {"name"})
    _fields(f"`geometry` of {what}", feature["geometry"], {"type", "coordinates"})
    name, points = feature["properties"]["name"], feature["geometry"]["coordinates"]
    if feature["type"] != "Feature" or feature["geometry"]["type"] != "LineString":
        raise ValueError(f"{what} has to be a Feature with a LineString")
    if not (isinstance(name, str) and name.strip() and name.isprintable() and len(name) <= 100):
        raise ValueError(f"`name` of {what} has to be a short text")
    if _TELLS.search(name):
        raise ValueError(f"`name` of {what} looks like a date, a file, a key or a number of hikers. Name it after the trail")
    if not (isinstance(points, list) and all(isinstance(p, list) and len(p) == 2 and all(map(_number, p)) for p in points)):
        raise ValueError(f"every point of {what} has to be [longitude, latitude], without a height or a time")
    west, south, east, north = MICHIGAN
    if not all(west <= x <= east and south <= y <= north for x, y in points):
        raise ValueError(f"{what} is not in Michigan. The longitude comes first")
    if any(round(v, 5) != v for p in points for v in p):
        raise ValueError(f"{what} has more than 5 decimals, so it may be a line as it was sent")
    if len({tuple(p) for p in points}) < 2:
        raise ValueError(f"{what} needs two points or more")


def _check_hike(h: dict, surveys: dict[str, dict]) -> None:
    """What a hike has to say when it takes a line from a field report. Nobody else asks whose land such a line is on."""
    if h["drawn"] not in surveys:
        raise ValueError(f"{h['id']}: there is no surveys/{h['drawn']}.geojson")
    if not is_report(surveys[h["drawn"]]):
        return
    if "through" not in h:
        raise ValueError(f"{h['id']}: only a hike with `through` can take the lines of `drawn`")
    why, public = h.get("may_be_private"), h.get("public_land")
    if (why is None) == (public is None):
        raise ValueError(f"{h['id']}: takes a line that hikers helped to draw, so it needs either `may_be_private` or `public_land`")
    if public is None:
        if not (isinstance(why, str) and why.strip()):
            raise ValueError(f"{h['id']}: `may_be_private` has to say why")
        return
    if not (isinstance(public, dict) and public.keys() == {"url", "quote"} and isinstance(public["quote"], str) and public["quote"].strip()):
        raise ValueError(f"{h['id']}: `public_land` has to have the `url` of a record that shows the land as open to all, and a `quote` from it")
    _check_address(f"{h['id']}: `url` of `public_land`", public["url"])
