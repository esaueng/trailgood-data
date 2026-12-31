"""Which maps for the watch stay out, and which have to be made: python3 -m trailgood.staying [upload]

A phone hands about 100 MB to a watch when all of them are new, over Bluetooth or a slow Wi-Fi. So one that is out stays out, byte for
byte, while the base maps change every week. A new one is made when there is none, when the rules or the format change, when the
region has another box, and once a quarter. What is in the release counts, and not a cache, which GitHub can throw away.

So next to each map in the release is a note that says what it was made for, and has a digest of that in its name. No index names it.

Prints the places whose map is due, for $GITHUB_OUTPUT. When GitHub does not say what is out, it fails, and nothing is made. With
`upload` it puts those that were made into the release. The next edition names them: an index never names a map that is not there yet,
and none ever waits for one. Only the standard library, as the jobs that write to the release install nothing.
"""

import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import edition
from .files import CACHE, ROOT

# Counted up when the maps come out otherwise. Every watch then gets all of them again, so not for a trifle.
VERSION = 1
KIND, STATE = "watch", "state"  # what an edition calls these maps, and the place that the one of all Michigan is of
SOON = timedelta(days=30)  # a map made this short before a new quarter is already that of the new one
NOTE = re.compile(r"(watch(?:-[a-z]+)*-[0-9a-f]{16})\.([0-9a-f]{16})\.json")


def quarter(day: date) -> str:
    return f"{day.year}-{(day.month + 2) // 3}"


def purposes(place: str, areas: list[dict], today: date) -> list[dict]:
    """What a map can be made for to be good today, first of all what a new one is made for."""
    boxes = {area["id"]: area["bbox"] for area in areas}
    about = {"version": VERSION, "box": sorted(boxes.values()) if place == STATE else boxes[place]}
    return [about | {"quarter": q} for q in dict.fromkeys(quarter(day) for day in (today + SOON, today))]


def places(areas: list[dict]) -> list[str]:
    return [*(area["id"] for area in areas), STATE]


def stored(maps: Path, place: str) -> Path:
    return edition.stored(maps, KIND, None if place == STATE else place)


def note(path: Path) -> Path:
    """What is written down about a map, next to it."""
    return path.with_suffix(".json")


def _told(purpose: dict, digest: str) -> str:
    return json.dumps({"for": purpose, "sha256": digest})


def write_note(path: Path, purpose: dict) -> None:
    note(path).write_text(_told(purpose, edition.digest(path)))


def _digest(purpose: dict) -> str:
    return hashlib.sha256(json.dumps(purpose, sort_keys=True).encode()).hexdigest()[:16]


def note_name(name: str, made_for: str) -> str:
    return f"{name.removesuffix('.pmtiles')}.{made_for}.json"


def made_for(path: Path) -> dict | None:
    """What a map was made for, or None when it is not there, not whole, or nobody knows."""
    try:
        about = json.loads(note(path).read_text())
        return about["for"] if about["sha256"] == edition.digest(path) else None
    except (OSError, ValueError, KeyError, TypeError):  # half a note
        return None


def fitting(maps: Path = CACHE, root: Path = ROOT, today: date | None = None) -> set[str]:
    """The places whose map is here, whole, and good today."""
    areas, today = edition.regions(root), today or datetime.now(UTC).date()
    return {place for place in places(areas) if made_for(stored(maps, place)) in purposes(place, areas, today)}


def noted(names: Iterable[str]) -> dict[str, set[str]]:
    """What the maps in the release were made for, by their names without the ending. The name of a note says all of it. So one whose
    upload broke off counts as well, and its map is not made again. `upload` puts it right."""
    found: dict[str, set[str]] = {}
    for one in filter(None, map(NOTE.fullmatch, names)):
        found.setdefault(one[1], set()).add(one[2])
    return found


def stem(place: str) -> str:
    return KIND if place == STATE else f"{KIND}-{place}"


def is_whole(asset: dict | None, name: str) -> bool:
    """Whether a map is in the release with the digest that its name has. One that GitHub gives no digest for could be anything."""
    return asset is not None and asset["state"] == "uploaded" and (asset.get("digest") or "").startswith(f"sha256:{name[-16:]}")


def due(assets: dict[str, dict], areas: list[dict], today: date) -> list[str]:
    """The places that have no map in the release that is good today."""
    good = {(name[:-17], what) for name, made in noted(assets).items() if is_whole(assets.get(f"{name}.pmtiles"), name) for what in made}

    def is_out(place: str) -> bool:
        return any((stem(place), _digest(purpose)) in good for purpose in purposes(place, areas, today))

    return [place for place in places(areas) if not is_out(place)]


def upload(release, areas: list[dict], maps: Path, today: date) -> None:
    """Uploads the maps that are due and here, each with its note, so that the next edition can name them. And the notes whose upload
    broke off, for which no map is needed. Only after an edition is out: nothing of this may keep closures waiting."""
    from . import publish

    there = release.assets()
    small, notes = {}, {}
    for place in due(there, areas, today):
        path, purpose = stored(maps, place), made_for(stored(maps, place))
        if purpose not in purposes(place, areas, today):
            print(f"::warning title=A map for the watch is missing::{place}: there is no good one here")
        elif edition.tells_place(path):
            print(f"::warning title=A map for the watch is missing::{place}: it names a folder of the computer that it was made on")
        else:
            name = edition.about(path, stem(place), "pmtiles")["name"]
            small[name], notes[note_name(name, _digest(purpose))] = path, note(path)
    known = {_digest(purpose): purpose for place in places(areas) for purpose in purposes(place, areas, today)}
    with tempfile.TemporaryDirectory() as folder:
        for name, made in noted(n for n, a in there.items() if a["state"] != "uploaded").items():
            asset = there.get(f"{name}.pmtiles")
            for what in made & known.keys() if is_whole(asset, name) else ():
                path = Path(folder) / note_name(name, what)
                path.write_text(_told(known[what], asset["digest"].removeprefix("sha256:")))
                notes[path.name] = path
        # A map is never there without its note, wherever this is cut off. Else it stays due, and another one may take its place.
        for files in filter(None, (notes, small)):
            publish.add(release, files, {name: (path.stat().st_size, edition.digest(path)) for name, path in files.items()})


def of(body: dict) -> dict[str, dict]:
    """The maps for the watch in a draft or in an index, by their place."""
    found = {r["id"]: r[KIND] for r in body["regions"] if KIND in r}
    return found | ({STATE: body[KIND]} if KIND in body else {})


def with_maps(body: dict, maps: dict[str, dict]) -> dict:
    """The same edition with these maps for the watch, and no others."""

    def one(its: dict, place: str) -> dict:
        return {k: v for k, v in its.items() if k != KIND} | ({KIND: maps[place]} if place in maps else {})

    return one(body, STATE) | {"regions": [one(r, r["id"]) for r in body["regions"]]}


def not_second(new: dict[str, dict], out: dict[str, dict], assets: dict[str, dict]) -> dict[str, dict]:
    """The new maps that have their note, without those that were made for the same as the one that is out. In doubt that one stays."""
    whole = noted(name for name, asset in assets.items() if asset["state"] == "uploaded")
    made = noted(assets)

    def what(file: dict, notes: dict[str, set[str]]) -> set[str]:
        return notes.get(file["name"].removesuffix(".pmtiles"), set())

    return {p: file for p, file in new.items() if what(file, whole) - (what(out[p], made) if p in out else set())}


def main(arguments: list[str]) -> None:
    from . import publish

    release, areas, today = publish.Release(os.environ["GH_REPO"]), edition.regions(ROOT), datetime.now(UTC).date()
    if arguments == ["upload"]:
        upload(release, areas, CACHE, today)
    else:
        print(f"due={' '.join(due(release.assets(), areas, today))}")


if __name__ == "__main__":
    main(sys.argv[1:])
