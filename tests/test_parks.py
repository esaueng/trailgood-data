"""What the National Park Service's alerts say, and how they are read."""

import io
import json
import time
from datetime import datetime
from pathlib import Path
from threading import Event

import pytest

from trailgood import parks, sources

NOW = datetime(2026, 12, 28, 12, tzinfo=parks.MICHIGAN)
TRAILS = {"oak trail", "elm trail", "oak trail (high trail)", "penny's trail"}


def alert(title="", text="", category="Park Closure", code="slbe", **more):
    dates = {"start_date": "", "end_date": "", "road_closure_event_type": "no", "road_closure_road_names": ""}
    return {"site_code": code, "title": title, "description": text, "category": category, "is_active": 1, **dates, **more}


def read(title, text="", code="slbe", now=NOW, **more):
    return parks.read(alert(title, text, code=code, **more), code, TRAILS, {"slide road"}, now)


@pytest.mark.parametrize(
    "text",
    [
        "The park is closed.",
        "Park Closed",
        "Sleeping Bear Dunes National Lakeshore is closed to all visitors until further notice.",
        "Due to a lapse in funding, the lakeshore is closed.",
        "The entire park is temporarily closed due to wildfire.",
        "The park grounds are closed.",
        "The park and its visitor center are closed for the season.",
        "The park will be closed December 27 - 29.",
        "From November 1, 2026 to April 15, 2027, the park is closed to the public.",
    ],
)
def test_a_park_that_is_closed(text):
    found = read(text)
    assert found.whole and not found.everyone and read("Notice", text).whole


@pytest.mark.parametrize(
    ("text", "everyone"),
    [
        ("The park visitor center is closed.", False),
        ("Visitor Centers are Closed for the Season", False),
        ("The park store is closed.", False),
        ("Campgrounds in the park are closed.", False),
        ("The parking lot at Pine Point is closed.", False),
        ("Pine Road is closed.", False),
        ("Pine Trail is closed.", False),  # which we do not have
        # About the park, but not that all of it is closed to everyone now. This is said to everyone.
        ("The park is closed to vehicles.", True),
        ("The park is closed to public vehicle traffic.", True),
        ("The park is closed at night.", True),
        ("The park is closed from 10 pm to 6 am.", True),
        ("The park is closed on December 25.", True),
        ("The park will be closed December 24 - 25.", True),
        ("The park will be closed November 26 and January 1.", True),
        ("The park will be closed starting January 5.", True),
        ("The park is closed, but trails remain open.", True),
        ("The park is not closed.", True),
        ("If winds are high, the park is closed.", True),
        ("Parts of the park are closed.", True),
        ("All islands are closed.", True),  # there is a shore too
        ("All trails and campgrounds are closed.", True),
    ],
)
def test_what_does_not_close_the_park(text, everyone):
    found = read(text)
    assert not found.whole and not found.trails and found.everyone is everyone


def test_what_stays_open_ends_a_closure_of_everything():
    assert not read("Holiday", "The park is closed. The park grounds will remain open.").whole
    assert not read("Park Closed", "Trails are accessible.").whole
    assert read("Holiday", "The park is closed. Lake Superior waters are open to navigation.").whole


def test_a_closure_that_comes_back_every_year_counts_on_its_days():
    text = "From November 1 - April 15 annually, Isle Royale and its surrounding islands are closed to all visitors. All islands reopen April 16."
    for day, shut in ((datetime(2026, 11, 1), True), (NOW, True), (datetime(2027, 4, 15, 23), True), (datetime(2027, 4, 16), False), (datetime(2026, 10, 31), False)):
        found = read("Notice", text, "isro", day.replace(tzinfo=parks.MICHIGAN))
        assert found.whole is shut and found.everyone is not shut
    assert read("All islands are closed.", code="isro").whole


@pytest.mark.parametrize(
    ("text", "closed"),
    [
        ("The Oak Trail is closed.", {"oak trail": False}),
        ("Oak Trail Closed Until Further Notice", {"oak trail": False}),
        ("Oak Trail Closure", {"oak trail": False}),
        ("Closure of the Oak Trail", {"oak trail": False}),
        ("The Oak Trail and Elm Trail are closed.", {"oak trail": False, "elm trail": False}),
        ("The following trails are closed: Oak Trail, Elm Trail.", {"oak trail": False, "elm trail": False}),
        ("The Oak Trail is closed to hikers.", {"oak trail": False}),
        ("Penny\u2019s Trail is closed.", {"penny's trail": False}),
        ("The Oak Trail (High Trail) is closed.", {"oak trail (high trail)": False}),
        ("A section of the Oak Trail is closed.", {"oak trail": True}),
        ("The bridge on the Oak Trail is closed.", {"oak trail": True}),
        ("The Oak Trail is closed between the lake and the dune.", {"oak trail": True}),
        ("The Oak Trail is closed. The rest of the trail remains open.", {"oak trail": True}),
        ("Oak Trail Closure. Only the eastern section will temporarily close for repairs. The rest of the trail is unaffected.", {"oak trail": True}),
        ("Oak Trail Closed. Repairs of the lower part of the trail begin soon.", {"oak trail": True}),
        ("Oak Trail Closed. Follow the detour.", {"oak trail": True}),
        ("Oak Trail Closed. Only the lower boardwalk is affected.", {"oak trail": True}),
        ("Upcoming closure of the Oak Trail. Work begins in spring.", {}),
        ("Starting January 4, the Oak Trail will be closed.", {}),
        ("Due to planned maintenance, the Oak Trail is closed.", {"oak trail": False}),
        ("Starting January 4, 2026, the Oak Trail is closed.", {"oak trail": False}),
        ("The Oak Trail will be closed beginning on December 20.", {"oak trail": False}),
        ("The Oak Trail will be closed for repairs.", {"oak trail": True}),
        ("The Oak Trail is not closed.", {}),
        ("The Oak Trail is closed to bikes.", {}),
        ("The Oak Trail trailhead is closed.", {}),
        ("Parking for the Oak Trail is closed.", {}),
        ("The Oak Trail remains open while Slide Road is closed.", {}),
        ("Slide Road is closed; use the Oak Trail instead.", {}),
        ("The Oak Trail Loop is closed.", {}),
        ("The Upper Oak Trail is closed.", {}),
        ("The oak trail sign is old. The gate is closed.", {}),
        ("Slide Road is closed.", {}),
    ],
)
def test_which_trails_a_sentence_closes(text, closed):
    found = read(text)
    assert found.trails == closed and not found.whole


@pytest.mark.parametrize(
    ("title", "text"),
    [
        ("Oak Trail Closure", "The closure of the Oak Trail has been lifted."),
        ("Oak Trail Closed", "Update: the Oak Trail has reopened."),
        ("Oak Trail Closure", "The Oak Trail is now open."),
        ("Oak Trail Closure", "The trail is open again."),
        ("Oak Trail Closure Rescinded", ""),
        ("Oak Trail Closed", "The closure has ended."),
        ("Oak Trail Closed", "The Oak Trail is no longer closed."),
        ("Park Closed", "The park has reopened."),
        ("The park is closed.", "All closures have been lifted."),
        ("Notice", "The closure of the Oak Trail ended on Friday."),
        ("Notice", "The Oak Trail closure order was terminated."),
        ("Notice", "The Oak Trail closed in May, but it has reopened."),
    ],
)
def test_a_closure_that_is_over_closes_nothing(title, text):
    found = read(title, text)
    assert not found.whole and not found.trails and (found.everyone or found.about == {"oak trail"})  # who goes there still reads it


@pytest.mark.parametrize(
    ("title", "text", "closed"),
    [
        # Not yet, whatever the title says.
        ("Oak Trail Closure", "Starting January 4, 2027, the Oak Trail will be closed for repairs.", {}),
        ("Oak Trail Closed", "Repairs begin January 4.", {}),
        ("Oak Trail Closed", "Work will take place January 4 - 9.", {}),
        ("Notice", "The Oak Trail will be closed starting January 4, 2027; the Elm Trail will be closed starting December 20, 2026.", {"elm trail": False}),
        ("Notice", "The Oak Trail will be closed starting January 4 and the Elm Trail will be closed starting December 20.", {}),
        ("Notice", "Starting January 4, the Oak Trail will be closed; the Elm Trail will be closed too.", {}),
        ("Oak Trail Closed", "The trail will be closed starting January 4 due to repairs on Slide Road.", {}),
        ("Oak Trail Closed", "The trail will be closed January 4.", {}),
        # Not always, or nobody can tell.
        ("Notice", "Starting at 9 pm December 28, 2026, the Oak Trail will be closed for repairs.", {"oak trail": True}),
        ("Oak Trail Closed", "Dates: 1/4/27 to 1/9/27.", {"oak trail": True}),
        ("Oak Trail Closed", "Hours: 8 am to 3 pm.", {"oak trail": True}),
        ("Oak Trail Closed", "Work is scheduled for next spring.", {"oak trail": True}),
        ("Notice", "Beginning December 20, 2026, the Oak Trail will be closed if crews are working.", {"oak trail": True}),
        ("Oak Trail Closed", "The trail is closed during the deer season.", {"oak trail": True}),
        ("Notice", "The Oak Trail is closed in a manner that nobody has thought of.", {"oak trail": True}),
        ("Notice", "The Oak Trail is closed to visitors with dogs.", {"oak trail": True}),
        ("Notice", "The Oak Trail is closed for bikes.", {"oak trail": True}),
        ("Notice", "The Oak Trail is closed after heavy rain.", {"oak trail": True}),
        # Now, and all of it.
        ("Oak Trail Closed", "The storm of December 1 - 3 washed out the stairs.", {"oak trail": False}),
        ("Oak Trail Closed", "Visitor center hours change starting January 4.", {"oak trail": False}),
        ("Oak Trail Closure Extended", "The closure of the Oak Trail has been extended through January.", {"oak trail": False}),
        ("Notice", "Please note that the Oak Trail within Sleeping Bear Dunes National Lakeshore is closed until further notice.", {"oak trail": False}),
        ("Notice", "The Oak Trail is closed December 20 through January 9 for repairs.", {"oak trail": False}),
        ("Oak Trail Closed", "The Oak Trail is closed and will reopen on January 4.", {"oak trail": False}),
        ("Oak Trail Closed", "The storm damaged the stairs. Slide Road has reopened.", {"oak trail": False}),
    ],
)
def test_a_trail_is_only_closed_when_and_as_far_as_the_alert_says(title, text, closed):
    found = read(title, text)
    assert found.trails == closed and {"oak trail"} <= {*found.trails, *found.about}


TIMES = [
    # Over, on December 28, 2026.
    ("{} is closed until December 20.", False),
    ("{} is closed until 8 am December 20, 2026.", False),
    ("{} is closed through December 9 due to high water.", False),
    ("Starting December 1, {} is closed until December 20.", False),
    ("{} is closed until spring 2026.", False),
    ("{} is closed until 2026.", False),
    ("{} is closed through early 2026.", False),
    ("{} is closed through mid-December 2026.", False),
    ("{} is closed until the beginning of December.", False),
    ("{} is closed for repairs. It is expected to reopen in November 2026.", False),
    ("{} is closed through November.", False),
    ("{} is closed for repairs. It is expected to reopen December 20.", False),
    ("{} is closed for repairs. Expected reopening: December 20.", False),
    ("{} is closed. December 1 - 9, 2026.", False),
    # Not yet.
    ("{} is closed for maintenance 1/4/27\u20131/9/27.", False),
    ("{} is closed for maintenance 01-04-27.", False),
    ("{} is closed for maintenance 4 January 2027.", False),
    ("{} is closed for maintenance in January.", False),
    ("{} is closed for repairs JANUARY 4.", False),
    ("{} is closed for repairs next week.", False),
    ("{} is closed for repairs in the spring.", False),
    ("{} is closed for repairs starting next month.", False),
    ("In January, {} is closed for repairs.", False),
    ("{} is closed. Dates: January 4 - 9.", False),
    ("{} is closed. Dates: 1/4/27 - 1/9/27.", False),
    ("{} is closed. Maintenance will take place in January.", False),
    # Only at some hours, or for some of the day.
    ("{} is closed until 8 am December 28, 2026.", False),
    ("{} is closed until 8:00 am on December 28, 2026.", False),
    ("{} is closed until noon on December 29.", False),
    ("{} is closed until December 29 at noon.", False),
    ("{} is closed 5 days a week.", False),
    # Nobody can tell, without the day of the alert.
    ("{} is closed until next spring.", False),
    ("{} is closed through the end of the week.", False),
    ("{} is closed until the end of the season.", False),
    ("{} is closed for repairs for two weeks.", False),
    ("{} is closed until New Year's Day.", False),
    ("{} is closed. Hours: 8 am - 4 pm.", False),
    # Now.
    ("{} is closed until January 4.", True),
    ("{} is closed until at least January 4, 2027.", True),
    ("{} is closed through January 9 due to high water.", True),
    ("Starting on or about December 20, {} is closed until January 20.", True),
    ("{} is closed until May 1.", True),
    ("{} is closed until late May.", True),
    ("{} is closed until spring 2027.", True),
    ("{} is closed until early 2027.", True),
    ("{} is closed through mid-January.", True),
    ("{} is closed until the end of December.", True),
    ("{} is closed through the end of the year.", True),
    ("{} is closed for repairs. It is expected to reopen in early May.", True),
    ("{} is closed until 2027.", True),
    ("{} is closed for the winter.", True),
    ("{} has been closed since December.", True),
    ("{} is closed for repairs. Expected reopening: January 4.", True),
    ("{} is closed. December 20, 2026 - January 9, 2027.", True),
]


@pytest.mark.parametrize(("text", "closed"), TIMES)
def test_a_time_that_is_over_or_not_yet_or_not_understood_closes_nothing_for_sure(text, closed):
    park, trail = (read("Notice", text.format(name) if text.startswith("{}") else text.format(name.replace("The", "the"))) for name in ("The park", "The Oak Trail"))
    assert park.whole is closed and park.everyone is not closed
    assert (trail.trails == {"oak trail": False}) is closed and (trail.trails or trail.about == {"oak trail"})


def test_an_end_without_a_year_is_over_for_three_months():
    for day, shut in ((datetime(2026, 11, 1), True), (datetime(2027, 5, 1), True), (datetime(2027, 5, 2), False), (datetime(2027, 8, 1), False)):
        assert read("The park is closed until May 1.", now=day.replace(tzinfo=parks.MICHIGAN)).whole is shut


@pytest.mark.parametrize("part", ["", "early ", "mid-", "late ", "the end of ", "the beginning of "])
@pytest.mark.parametrize("text", ["The park is closed until {}.", "The park is closed through {}.", "The park is closed for repairs. It will reopen in {}."])
def test_a_closure_lasts_at_most_until_its_end_on_any_day(text, part):
    for name, first, last in (("May", (5, 1), (5, 31)), ("spring", (3, 1), (6, 21)), ("December", (12, 1), (12, 31)), ("", (1, 1), (12, 31))):
        for months in range(24):
            now = datetime(2026 + months // 12, months % 12 + 1, 28, tzinfo=parks.MICHIGAN)
            dated = read(text.format(part + f"{name} 2027".strip()), now=now)
            begins, ends = datetime(2027, *first, tzinfo=parks.MICHIGAN), datetime(2027, *last, 23, tzinfo=parks.MICHIGAN)
            assert dated.whole or now >= begins, (name, now)
            assert not dated.whole or now <= ends, (name, now)
            assert dated.whole or dated.everyone


def test_a_park_is_only_closed_when_the_alert_says():
    for text in ("The park will be closed starting January 4.", "The park will be closed starting January 4, 2027, due to repairs on Slide Road.",
                 "Starting at 9 pm December 28, the park will be closed.", "The park will be closed January 4.",  "The park is closed at night.", "The park is closed during storms.", "The park is closed December 1 - 3.",
                 "The park is closed to visitors with dogs.", "The park is closed for camping.", "The park is closed after dark."):
        assert not read("Park Closed", text).whole and read("Park Closed", text).everyone
    assert read("Park Closed", "The park will be closed starting December 20.").whole


def test_what_is_over_elsewhere_or_later_does_not_open_a_trail():
    for text in (
        "The Elm Trail has reopened. The Oak Trail is closed.",
        "The Oak Trail is closed, but the Elm Trail has reopened.",
        "Pine Trail has reopened. The Oak Trail is closed.",
        "The visitor center is open again. The Oak Trail is closed.",
        "The Oak Trail is closed until the order is lifted.",
        "The Oak Trail is closed. It will be reopened in May.",
        "The park reopened on December 1 after the storm. The Oak Trail is still closed.",
        "Most of the trails have reopened. The Oak Trail is closed.",
        "The Oak Trail is closed until fallen trees are removed.",
        "The boardwalk was removed. The Oak Trail is closed.",
    ):
        assert read("Notice", text).trails == {"oak trail": False}, text
    assert read("Notice", "The park is closed until the evacuation order is lifted.").whole


def test_a_closure_counts_under_any_heading():
    for category in ("Danger", "Caution", "Information"):
        found = read("Prescribed burn", "All trails east of the river are closed.", category=category)
        assert found.everyone and not found.whole and not found.trails
        assert read("Fire", "The park is closed.", category=category).whole
        road = read("Road work", "Slide Road is closed.", category=category)
        assert road.about == {"slide road"} and not road.everyone
        center = read("Holiday", "The visitor center will be closed on Monday.", category=category)
        assert not (center.whole or center.trails or center.about or center.everyone)  # only the report has it
        assert read("Bears", "Do not get close to bears. Stay close together. Bears are close.", category=category) is None
        for soon in ("The Oak Trail will temporarily close in May.", "The Oak Trail closes in May.", "We must soon close the Oak Trail."):
            assert read("Notice", soon, category=category).about == {"oak trail"}
    assert not read("Dogs", "The beach is closed to dogs.", category="Information").everyone


@pytest.mark.parametrize(
    ("text", "shut", "about", "everyone"),
    [
        ("The bridge of the Oak Trail is out. The trail is closed beyond it.", set(), {"oak trail"}, False),
        ("The lower loop of the Oak Trail has reopened. The upper loop remains closed.", set(), {"oak trail"}, False),
        ("The Elm Trail is a good choice. All trails east of the river are closed.", set(), {"elm trail"}, True),
        ("The Oak Trail and all other trails east of the river are closed.", {"oak trail"}, set(), True),
        ("The Oak Trail is closed. The backcountry is closed too.", {"oak trail"}, set(), True),
        ("Trails close on December 1.", set(), set(), True),
        ("Areas may be closed to hikers.", set(), set(), True),
    ],
)
def test_who_is_told_of_a_closure_without_a_place(text, shut, about, everyone):
    found = read("Notice", text)
    assert (found.trails.keys(), found.about, found.everyone, found.whole) == (shut, about, everyone, False)


def test_an_alert_that_closes_nothing_is_left_out():
    assert read("Hunting", "Wear orange.", category="Information") is None
    assert read("The Oak Trail is closed.", category="Danger").trails == {"oak trail": False}


def test_a_note_is_the_plain_text_of_the_park():
    text = "<p>The Oak&nbsp;Trail\n\nis closed.</p><script>x()</script> See <a href='x'>this</a> &amp; that."
    assert parks.note_of(alert("Oak  Trail Closed", text)) == "National Park Service: Oak Trail Closed. The Oak Trail is closed. See this & that."
    long = "word " * 1900
    assert parks.note_of(alert("Long!", long)) == f"National Park Service: Long! {long.strip()}"


BROKEN = [
    OSError("timed out"), b"<html>", b"{}", b"[1]", b'[{"title": "x"}]', json.dumps([alert(code="piro")]).encode(),
    json.dumps([alert(start_date="soon")]).encode(), json.dumps([alert("The park is closed. \ud800")]).encode(), json.dumps([alert(text=5)]).encode(), json.dumps([alert(text="x" * 20_000)]).encode(),
]  # fmt: skip


@pytest.fixture
def park_pages(monkeypatch):
    pages = {code: json.dumps([alert("Old", code=code)]).encode() for code in parks.PARKS}

    def get(url, timeout, tries, most):
        found = pages[next(code for code in parks.PARKS if url == f"https://www.nps.gov/{code}/park-alerts-{code}.json")]
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(sources, "get", get)
    return pages


@pytest.mark.parametrize("broken", BROKEN)
def test_a_park_that_does_not_answer_keeps_its_last_copy(tmp_path, park_pages, broken):
    def kept():
        return json.loads((tmp_path / "nps_alerts.json").read_text())["parks"]

    page, park_pages["slbe"] = park_pages["slbe"], broken
    sources.fetch_alerts(tmp_path)
    assert kept().keys() == parks.PARKS.keys() - {"slbe"}  # nothing to go on with
    park_pages["slbe"] = page
    sources.fetch_alerts(tmp_path)
    old = kept()
    old["slbe"]["retrieved"] = "2026-01-01"
    (tmp_path / "nps_alerts.json").write_text(json.dumps({"parks": old}))
    park_pages |= {"slbe": broken, "piro": b"[]"}
    sources.fetch_alerts(tmp_path)
    assert kept()["slbe"] == old["slbe"] and kept()["piro"]["alerts"] == [] and kept()["isro"]["retrieved"] > "2026-01-01"
    (tmp_path / "nps_alerts.json").write_text("broken")
    sources.fetch_alerts(tmp_path)
    assert kept().keys() == parks.PARKS.keys() - {"slbe"}


def test_nothing_waits_for_a_park_that_never_ends_its_answer(tmp_path, monkeypatch, park_pages):
    quick, never = sources.get, Event()

    def get(url, **more):
        if "piro" in url:
            never.wait(30)  # as if one byte came in now and then
        return quick(url, **more)

    monkeypatch.setattr(sources, "get", get)
    began = time.monotonic()
    sources.fetch_alerts(tmp_path, seconds=0.2)
    assert time.monotonic() - began < 5
    assert json.loads((tmp_path / "nps_alerts.json").read_text())["parks"].keys() == parks.PARKS.keys() - {"piro"}
    never.set()


def test_an_answer_can_be_cut_off(monkeypatch):
    monkeypatch.setattr(sources.urllib.request, "urlopen", lambda *_, **__: io.BytesIO(b"x" * 100))
    assert sources.get("https://example.org", most=10) == b"x" * 10


@pytest.mark.parametrize("quick", [True, False])
def test_the_alerts_are_read_with_the_closures(tmp_path, monkeypatch, park_pages, quick):
    monkeypatch.setattr(sources, "arcgis_features", lambda *_: [{"properties": {"ID": "a", "Description2": "Flat."}}])
    monkeypatch.setattr(sources, "download", lambda *_: None)
    park_pages |= dict.fromkeys(parks.PARKS, OSError("timed out"))
    sources.fetch_all(tmp_path, quick)
    assert (tmp_path / "dnr_closures.json").exists() and json.loads((tmp_path / "nps_alerts.json").read_text()) == {"parks": {}}
    park_pages["isro"] = b"[]"
    sources.fetch_all(tmp_path, quick)
    assert json.loads((tmp_path / "nps_alerts.json").read_text())["parks"].keys() == {"isro"}


def test_the_daily_check_keeps_the_copies_between_runs():
    steps = (Path(__file__).parent.parent / ".github/workflows/daily.yml").read_text()
    assert "path: .cache/nps_alerts.json" in steps.split("run: python -m trailgood fetch\n")[0]
