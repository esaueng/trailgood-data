import json
import re
from datetime import date
from pathlib import Path

import pytest

from trailgood import ending

ROOT = Path(__file__).parent.parent
TODAY = date(2027, 6, 16)  # two weeks before the end of June


def note(hike="pine-loop", until="2027-06-30", remark="Closed for work: https://example.org/pine.", **more):
    return {"hike": hike, "why": "-", "remark": remark, "until": until} | more


@pytest.fixture
def issue(tmp_path):
    """Writes the claims and the issues there were, and gives what is asked now, or None."""

    def run(*notes, told=(), today=TODAY):
        (tmp_path / "claims").mkdir(exist_ok=True)
        (tmp_path / "claims/r.json").write_text(json.dumps({"claims": [], "left_out": list(notes)}))
        (tmp_path / "told.json").write_text(json.dumps([{"body": b} for b in told]))
        (to := tmp_path / "issue.md").unlink(missing_ok=True)
        assert ending.main(tmp_path / "claims", tmp_path / "told.json", to, today) == 0
        return to.read_text() if to.exists() else None

    return run


def test_a_remark_is_asked_about_two_weeks_before_its_last_day(issue):
    assert issue(note(), today=date(2027, 6, 15)) is None
    text = issue(note())
    assert "## Until June 30, 2027\n\n`pine-loop` in `claims/r.json`\n" in text
    assert "`Closed for work: https://example.org/pine.`" in text and "\n- <https://example.org/pine>\n" in text


def test_nothing_is_asked_twice_but_a_new_day_is_a_new_question(issue):
    first = issue(note())
    assert issue(note(), told=["Another", first, None]) is None
    assert issue(note(until="2027-07-31"), told=[first], today=date(2027, 7, 17)).count("<!-- pine-loop until 2027-07-31 -->") == 1
    # A longer id that ends or begins the same is another hike.
    both = issue(note(), note("old-pine-loop"), note("pine-loop-north"), told=[first])
    assert re.findall(r"<!-- (\S+) until", both) == ["old-pine-loop", "pine-loop-north"]


def test_one_that_ended_while_nobody_was_asked_is_still_named(issue):
    assert "## Ended on June 30, 2027" in issue(note(), today=date(2027, 9, 1))
    assert "## Until June 30, 2027" in issue(note(), today=date(2027, 6, 30))  # it is there all of its last day


def test_what_has_no_remark_or_no_day_is_not_asked_about(issue):
    without = note()
    del without["remark"]
    forever = note()
    del forever["until"]
    assert issue(without, forever) is None


def test_hikes_with_the_same_remark_are_together(issue):
    text = issue(note("b"), note("a"), note("c", remark="Logging", sales=["32-003-24"]))
    assert "`a`, `b` in `claims/r.json`" in text and text.count("## Until") == 2 and text.count("Closed for work") == 1
    assert text.count("map of timber sales takes its place") == 1 and "`Logging`\n\n- After that day" in text


def test_a_remark_can_neither_mention_nor_format(issue):
    text = issue(note(remark="Ask @somebody `now`\n# Title, see https://maps/**updated**"))
    assert "`Ask @somebody 'now' # Title, see https://maps/**updated**`" in text and "\n- <https://maps/**updated**>\n" in text


def test_what_does_not_fit_is_asked_about_by_the_next_run(issue):
    """A mark for a remark that was cut off would hide it for good."""
    notes, told = [note(f"hike-{n:03}", remark=f"Remark {n:03}: " + "é" * 300) for n in range(161)], []
    while text := issue(*notes, told=told):
        assert len(text.encode()) <= 60_000
        asked = re.findall(r"<!-- hike-(\d+) until", text)
        assert asked == re.findall(r"`Remark (\d+): é{300}`", text) == re.findall(r"^`hike-(\d+)` in", text, re.M)
        told.append(text)
    assert len(told) == 2 and len(re.findall("<!--", "".join(told))) == 161


def test_one_that_never_fits_holds_up_no_other(issue):
    long = note("a", remark="Map: https://example.org/" + "x" * 30_000)
    text = issue(long, note("b"))
    assert "`b` in" in text and "<!-- b until" in text and "<!-- a" not in text
    with pytest.raises(SystemExit, match="Too long for an issue: a"):  # and opens no empty issue
        issue(long, note("b"), told=[text])


def test_a_day_that_cannot_be_read_stops_it(issue):
    with pytest.raises(ValueError):
        issue(note(until="June 2027"))


def test_every_remark_by_hand_with_an_end_has_a_day():
    """`holds` compares them as text, so `2027-6-30` would end on another day."""
    for path in (ROOT / "claims").glob("*.json"):
        for n in json.loads(path.read_text()).get("left_out", []):
            assert "until" not in n or date.fromisoformat(n["until"]).isoformat() == n["until"], n["hike"]


def test_no_remark_by_hand_has_the_words_of_a_page():
    """Hikers get facts in our own words. The quotes that prove them stay in `why`."""
    for path in (ROOT / "claims").glob("*.json"):
        for n in json.loads(path.read_text()).get("left_out", []):
            assert not re.search('["\u201c\u201d]', n.get("remark", "")), n["hike"]


def test_the_daily_check_asks_and_nothing_waits_for_it():
    jobs = dict(re.findall(r"^  (\w+):\n(.*?)(?=^  \w+:\n|\Z)", (ROOT / ".github/workflows/daily.yml").read_text().split("\njobs:\n")[1], re.M | re.S))
    job = jobs["ending"]
    assert "python3 -m trailgood.ending claims told.json ending.md" in job and "--state all" in job and "needs:" not in job and "--body-file ending.md" in job
    assert "github.event_name != 'pull_request' && github.ref == 'refs/heads/main'" in job and "contents: write" not in job and "secrets." not in job
    assert not any(re.search(r"needs:.*\bending\b", other) for other in jobs.values())
