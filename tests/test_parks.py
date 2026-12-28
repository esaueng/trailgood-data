"""What the National Park Service's alerts say, and how they are read."""

import json
from datetime import datetime
from pathlib import Path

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
    json.dumps([alert(start_date="soon")]).encode(), json.dumps([alert(text=5)]).encode(), json.dumps([alert(text="x" * 20_000)]).encode(),
]  # fmt: skip


@pytest.fixture
def park_pages(monkeypatch):
    pages = {code: json.dumps([alert("Old", code=code)]).encode() for code in parks.PARKS}

    def get(url, timeout, tries):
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
