"""What changed since the published data: python -m trailgood.changes OLD_DIR NEW_DIR REPORT.md

Both hold a folder for each region. A region that is not published yet has nothing to compare with.

Prints `changed=` and `hold=` for the workflow. Only the standard library, and source text is quoted, never read
as instructions or formatting.
"""

import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

# Below this share of the closures listed before, a broken download is likelier than that many reopened trails.
FEWEST = 0.5
# Days. Every source is read at least once a week, so its server has not answered for long.
STALE = 10
ACCESS = ("status", "closed_miles", "reasons", "notes", "season", "sections_placed", "barred")
ROUTE = ("name", "place", "shape", "trail_miles", "walk_miles", "circuit_miles", "confidence", "issues", "sources", "may_be_private")


def quoted(value) -> str:
    """Source text as code, so that it cannot mention anyone, link or format."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return "`" + " ".join(text.replace("`", "'").split()) + "`"


def _sections(closures: dict) -> dict[str, Counter]:
    found: dict[str, Counter] = {}
    for f in closures["features"]:
        p = f["properties"]
        key = (p["kind"], p["status"], p["miles"], json.dumps(f["geometry"], sort_keys=True))
        found.setdefault(p["hike"], Counter())[key] += 1
    return found


def compare(old: dict, new: dict, old_closures: dict, new_closures: dict) -> tuple[str, str | None]:
    """A Markdown list of what changed, empty for nothing, and why not to publish it, if so."""
    before, after = ({h["id"]: h for h in data["hikes"]} for data in (old, new))
    were, are = _sections(old_closures), _sections(new_closures)
    access, routes = [], []
    for i in sorted(before.keys() | after.keys()):
        a, b = before.get(i), after.get(i)
        if a is None or b is None:
            routes.append(f"- {quoted((a or b)['name'])}: {'added' if a is None else 'removed'}")
            continue
        found = [
            f"  - {k}: {quoted(a['access'].get(k))} → {quoted(b['access'].get(k))}"
            for k in ACCESS
            if a["access"].get(k) != b["access"].get(k)
        ]
        gone, came = were.get(i, Counter()) - are.get(i, Counter()), are.get(i, Counter()) - were.get(i, Counter())
        for word, sections in (("no longer listed", gone), ("newly listed", came)):
            found += [f"  - {word}: {kind}, {miles} mi, {quoted(said)}" for kind, said, miles, _ in sorted(sections.elements())]
        if closure := bool(found):
            access += [f"- {quoted(b['name'])}", *found]
        found = [f"  - {k}: {quoted(a.get(k))} → {quoted(b.get(k))}" for k in ROUTE if a.get(k) != b.get(k)]
        if not found and not closure and a["digest"] != b["digest"]:
            found = ["  - the line is drawn differently"]
        if found:
            routes += [f"- {quoted(b['name'])}", *found]
    seen = old.get("unassigned", [])
    routes += [f"- new official trail that no hike uses: {quoted(n)}" for n in new.get("unassigned", []) if n not in seen]
    text = []
    if access:
        text += ["## Closures", "", *access, ""]
    if routes:
        text += ["## Routes and labels", "", *routes, ""]
    was, now = (data.get("listed", {}).get("dnr_closures") for data in (old, new))
    hold = None
    if was and now is not None and now < FEWEST * was:
        hold = f"The DNR listed {was} closures in the state before and lists {now} now."
    return "\n".join(text), hold


def stale(hikes: Path) -> dict[str, str]:
    """The sources whose copy is much older than the closures it was built with, and the dates of these copies."""
    dates = json.loads(hikes.read_text()).get("retrieved", {}) if hikes.exists() else {}
    if "dnr_closures" not in dates:
        return {}
    now = datetime.fromisoformat(dates["dnr_closures"])
    return {name: day[:10] for name, day in dates.items() if (now - datetime.fromisoformat(day)).days >= STALE}


def lost(old: Path, new: Path) -> set[str]:
    """The sources that the published data has and the new one lacks. What they closed is open again only because they are missing."""
    before, now = (json.loads(p.read_text()).get("retrieved", {}) if p.exists() else {} for p in (old, new))
    return before.keys() - now.keys()


def _region(old: Path, new: Path) -> tuple[str, str | None]:
    def read(folder: Path, name: str) -> dict | None:
        return json.loads((folder / name).read_text()) if (folder / name).exists() else None

    names = ("hikes.json", "closures.geojson")
    (a, a_closures), (b, b_closures) = ([read(folder, n) for n in names] for folder in (old, new))
    if a is None and a_closures is None:
        return "", None
    nothing = {"features": []}
    text, hold = compare(a or {"hikes": []}, b, a_closures or nothing, b_closures)
    if a is None or a_closures is None:
        # A run that failed while it replaced the files. This one repairs them.
        text = "The published files were incomplete, so what changed is not known.\n"
    return text, hold


def main(old: Path, new: Path, report: Path) -> None:
    found = {p.name: _region(old / p.name, p) for p in sorted(new.iterdir()) if (p / "hikes.json").exists()}
    if not found:
        raise SystemExit(f"{new} holds no region")
    text = "\n".join(f"# {name}\n\n{said}" for name, (said, _) in found.items() if said)
    late, away = {}, set()
    for name in found:
        was, now = (stale(folder / name / "hikes.json") for folder in (old, new))
        late |= {source: day for source, day in now.items() if source not in was}
        away |= lost(*(folder / name / "hikes.json" for folder in (old, new)))
    # Like any change, this is said until it is published. A hold repeats it, as `publish_anyway` can end one at any time.
    if late or away:
        said = [f"- {quoted(s)} could not be read since {day}" for s, day in sorted(late.items())]
        missing = {"dnr_timber": "The remarks about logging"}
        said += [f"- {quoted(s)} could not be read, and there is no copy of it. {missing.get(s, 'Its closures')} are missing" for s in sorted(away)]
        text = "\n".join(["# Old copies\n", *said, "", text])
    hold = next((why for _, why in found.values() if why), None)
    top = f"**Not published.** {hold} Check the DNR's list, then run the workflow by hand with `publish_anyway`.\n\n" if hold else ""
    report.write_text(top + text)
    print(f"changed={str(bool(text)).lower()}\nhold={str(bool(hold)).lower()}")


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:4]))
