"""The remarks by hand that end soon: python -m trailgood.ending CLAIMS_DIR TOLD.json ISSUE.md

A remark in `claims/` with a day in `until` goes away after it, also when what it tells of lasts longer. So a person is asked
two weeks before to look again. TOLD.json has the issues that did so, from `gh issue list --json body`: nothing is asked twice.

Writes ISSUE.md when there is something to ask. Only the standard library.
"""

import json
import re
import sys
from datetime import date, datetime, timedelta
from itertools import groupby
from pathlib import Path

from .changes import quoted
from .pages import MICHIGAN

SOON = 14  # days
MOST = 60_000  # bytes in one issue. GitHub allows 65,536 characters


def mark(note: dict) -> str:
    """What an issue holds for each remark in it. Another day is another question."""
    return f"<!-- {note['hike']} until {note['until']} -->"


def soon(claims: Path, today: date) -> list[dict]:
    """The remarks that end within two weeks, or ended without being asked about, each with its file."""
    last, found = (today + timedelta(days=SOON)).isoformat(), []
    for path in sorted(claims.glob("*.json")):
        for note in json.loads(path.read_text()).get("left_out", []):
            if "remark" in note and "until" in note and date.fromisoformat(note["until"]).isoformat() <= last:
                found.append(note | {"file": f"claims/{path.name}"})
    return found


def ask(notes: list[dict], today: date) -> str:
    """The issue. Hikes with the same remark until the same day are asked about together. What does not fit is asked about by the
    next run, as only a remark that can be read here has its mark here."""
    shown, lines = False, ["These remarks were written by hand. After its day each goes away, also when what it tells of lasts longer.", ""]
    lines += ["- **Still true:** give it a later `until` in its file, and the date of today where it says when we looked.", "- **Over:** there is nothing to do.", ""]

    def same(note: dict) -> tuple:
        return note["until"], note["file"], note["remark"]

    for (until, file, remark), group in groupby(sorted(notes, key=lambda n: (*same(n), n["hike"])), same):
        group, day = list(group), date.fromisoformat(until)
        part = [f"## {'Ended on' if day < today else 'Until'} {day:%B} {day.day}, {day.year}", ""]
        part += [f"{', '.join(quoted(n['hike']) for n in group)} in `{file}`", "", quoted(remark), ""]
        # The remark itself is shown as code, where a link does not work.
        part += [f"- <{url}>" for url in dict.fromkeys(u.rstrip(".,;:)") for u in re.findall(r"https?://[^\s\"'<>`]+", remark))]
        if any(n.get("sales") for n in group):
            part.append("- After that day the remark that is made from the DNR's map of timber sales takes its place.")
        part += [*(mark(n) for n in group), ""]
        if len("\n".join(lines + part).encode()) <= MOST:
            lines, shown = lines + part, True
    if not shown:  # an issue that asks nothing would come back with every run
        raise SystemExit(f"Too long for an issue: {', '.join(n['hike'] for n in notes)}")
    return "\n".join(lines)


def main(claims: Path, told: Path, issue: Path, today: date | None = None) -> int:
    today = today or datetime.now(MICHIGAN).date()
    before = "\n".join(i["body"] or "" for i in json.loads(told.read_text()))
    if notes := [n for n in soon(claims, today) if mark(n) not in before]:
        issue.write_text(ask(notes, today))
    print(f"{len(notes)} remarks to ask about")
    return 0


if __name__ == "__main__":
    sys.exit(main(*map(Path, sys.argv[1:4])))
