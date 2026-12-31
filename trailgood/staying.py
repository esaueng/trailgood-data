"""Which maps for the watch stay out, and which have to be made: python3 -m trailgood.staying

A phone hands about 100 MB to a watch when all of them are new, over Bluetooth or a slow Wi-Fi. So one that is out stays out, byte for
byte, while the base maps change every week. A new one is made when there is none, when the rules or the format change, when the
region has another box, and once a quarter. What is in the release counts, and not a cache, which GitHub can throw away.

So next to each map in the release is a note that says what it was made for, and has a digest of that in its name. No index names it.

Prints the places whose map is due, for $GITHUB_OUTPUT. When GitHub does not say what is out, it fails, and nothing is made. Only the
standard library, as the job that publishes installs nothing.
"""

import hashlib
import json
import os
import re
from collections.abc import Container, Iterable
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


def write_note(path: Path, purpose: dict) -> None:
    note(path).write_text(json.dumps({"for": purpose, "sha256": edition.digest(path)}))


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


def due(assets: dict[str, dict], areas: list[dict], today: date) -> list[str]:
    """The places that have no map in the release that is good today."""

    def whole(name: str) -> bool:  # GitHub does not know the digest of every old file
        asset, start = assets.get(f"{name}.pmtiles"), f"sha256:{name[-16:]}"
        return asset is not None and asset["state"] == "uploaded" and (asset.get("digest") or start).startswith(start)

    noted = [found for name, asset in assets.items() if asset["state"] == "uploaded" and (found := NOTE.fullmatch(name))]
    good = {(name[1][:-17], name[2]) for name in noted if whole(name[1])}

    def is_out(place: str) -> bool:
        stem = KIND if place == STATE else f"{KIND}-{place}"
        return any((stem, _digest(purpose)) in good for purpose in purposes(place, areas, today))

    return [place for place in places(areas) if not is_out(place)]


def notes(draft: dict, maps: Path) -> dict[str, Path]:
    """The notes that go into the release with the maps of an edition, which are all here, by the name that they get there."""
    paths = {file["name"]: stored(maps, place) for place, file in of(draft).items()}
    return {note_name(name, _digest(purpose)): note(path) for name, path in paths.items() if (purpose := made_for(path))}


def of(body: dict) -> dict[str, dict]:
    """The maps for the watch in a draft or in an index, by their place."""
    found = {r["id"]: r[KIND] for r in body["regions"] if KIND in r}
    return found | ({STATE: body[KIND]} if KIND in body else {})


def with_maps(body: dict, maps: dict[str, dict]) -> dict:
    """The same edition with these maps for the watch, in place of those that it has of the same places."""
    regions = [r | {KIND: maps[r["id"]]} if r["id"] in maps else r for r in body["regions"]]
    return body | {"regions": regions} | ({KIND: maps[STATE]} if STATE in maps else {})


def without_second(draft: dict, out: dict[str, dict], new: Iterable[str], there: Container[str]) -> dict:
    """The draft with the map that is out in place of a new one that was made for the same. `new` has the notes of the new ones, and
    `there` what is in the release."""
    purpose = {found[1]: found[2] for name in new if (found := NOTE.fullmatch(name))}
    made = {place: purpose.get(file["name"].removesuffix(".pmtiles")) for place, file in of(draft).items()}
    return with_maps(draft, {p: out[p] for p, what in made.items() if what and p in out and note_name(out[p]["name"], what) in there})


def main() -> None:
    from . import publish

    release = publish.Release(os.environ["GH_REPO"])
    print(f"due={' '.join(due(release.assets(), edition.regions(ROOT), datetime.now(UTC).date()))}")


if __name__ == "__main__":
    main()
