"""Remarks about the DNR's timber sales, without the network."""

import json
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import shapely
from made_up import line

from trailgood import papers, sources, timber
from trailgood.geometry import to_metres
from trailgood.timber import Timber, holds, lines_of, outcome, terms

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
TODAY = NOW.date()
BOX = [-84, 44, -83, 46]
TRAIL = to_metres(shapely.LineString(line((0, 0), (8046.72, 0))))  # five miles
MAP = "The DNR's map of timber sales, last changed on November 30, 2026, does not say whether logging has begun"
PAPER = (
    "SCHEDULED SALE DATE AND TIME: 2:00 p.m. (local time) on January 13, 2025. TIMBER SALE PROSPECTUS #7524 CONTACT "
    "Mosquito Machine (32-003-24) 5. Operations on the contract issued will terminate on 06/30/2028. Page 2 of 14"
)


def sale(number, west, east, south=-100, north=100, proposal=None):
    """A made-up sale, as the DNR's map has it."""
    ring = line((west, south), (east, south), (east, north), (west, north), (west, south))
    properties = {"OBJECTID": number, "SaleNumber": number, "SaleName": f" Sale {number} ", "VMSProposalID": proposal or number}
    return {"type": "Feature", "properties": properties, "geometry": {"type": "Polygon", "coordinates": [ring]}}


@pytest.fixture
def region(tmp_path):
    def make(*sales, asks=None, now=NOW, facts=()):
        if facts:  # else what an earlier call has found out stays
            shutil.rmtree(tmp_path / "timber", ignore_errors=True)
        body = {"retrieved": now.isoformat(), "changed": "2026-11-30", "features": list(sales)}
        (tmp_path / "dnr_timber.json").write_text(json.dumps(body))
        told = {f["properties"]["VMSProposalID"]: {"ends": end, "quote": "Q.", "outcome": how, "bidding": "2027-01-07", "paper": "aa"} for f, (end, how) in zip(sales, facts, strict=False)}
        made = Timber(tmp_path, BOX, now, asks or (lambda proposal, *_: told[proposal]))
        made.learn(made.near(TRAIL))
        return made

    return make


def said(made, told=()):
    return made.on(TRAIL, 5.0, told)[0]


def test_one_sale_across_a_trail(region):
    made = region(sale(3201726, 0, 1549.344), sale(3201826, 0, 900, 40, 90), facts=[("2030-06-30", "bid")])  # the second one is 40 m away
    assert said(made) == (
        f"The DNR has a timber sale across or beside this trail, along about 1.0 of its 5.0 miles. Its terms allow logging until June 30, 2030. {MAP}"
    )
    [told] = made.on(TRAIL, 5.0)[1]
    assert lines_of([told]) == [f'32-017-26 "Sale 3201726", bid: Q. {timber.PAPER}3201726']


def test_a_sale_beside_a_trail_is_not_across_it(region):
    assert "a timber sale beside this trail" in said(region(sale(3201726, 0, 1000, 20, 90), facts=[("2030-06-30", "bid")]))


def test_several_sales_have_their_own_dates_and_their_length_counts_once(region):
    sales = [sale(3201726, 0, 1549.344), sale(3201826, 0, 1549.344), sale(3201926, 3000, 3100)]
    text = said(region(*sales, facts=[("2030-06-30", "bid"), ("2027-12-31", "no bid"), ("2028-06-30", "ahead")]))
    assert text.startswith("The DNR has 3 timber sales across or beside this trail, along about 1.1 of its 5.0 miles. ")
    assert "Their terms allow logging until dates from December 31, 2027 to June 30, 2030. Nobody had bid on 2 of them yet. " in text
    same = said(region(*sales[:2], facts=[("2030-06-30", "bid")] * 2))
    assert "Their terms allow logging until June 30, 2030. The DNR's map" in same
    none = said(region(*sales[:2], facts=[("2030-06-30", "no bid")] * 2))
    assert "Nobody had bid on any of them yet. " in none


def test_one_paper_of_several_that_cannot_be_read(region):
    facts = {3201726: {"ends": "2030-06-30", "quote": "Q.", "outcome": "bid"}}
    text = said(region(sale(3201726, 0, 1000), sale(3201826, 2000, 3000), asks=lambda proposal, *_: facts[proposal]))
    assert "The terms of one of them allow logging until June 30, 2030. We could not read until when logging is allowed at one of them. " in text


def test_where_the_dnr_has_closed_a_trail_for_logging_nobody_wonders_whether_it_has_begun(region):
    text = region(sale(3201726, 0, 1000), facts=[("2030-06-30", "bid")]).on(TRAIL, 5.0, (), True)[0]
    assert text.endswith("Its terms allow logging until June 30, 2030")


def test_a_sale_goes_away_with_its_day_or_when_it_was_withdrawn(region):
    one = sale(3201726, 0, 1000)
    assert said(region(one, facts=[("2030-06-30", "withdrawn")])) is None
    assert said(region(one, facts=[("2026-12-28", "no bid")])) is None
    assert said(region(one, facts=[("2025-12-28", "bid")])) is None
    assert "allow logging until December 29, 2026" in said(region(one, facts=[("2026-12-29", "bid")]))


def test_a_sale_past_its_day_that_the_map_still_has_may_go_on(region):
    one, two = sale(3201726, 0, 1000), sale(3201826, 2000, 3000)
    ended = "allowed logging until June 30, 2026. It is still on the DNR's map, so the contract may go on"
    assert f"miles. Its terms {ended}" in said(region(one, facts=[("2026-06-30", "bid")]))
    both = said(region(one, two, facts=[("2026-06-30", "bid"), ("2028-06-30", "bid")]))
    assert f"The terms of one of them allow logging until June 30, 2028. The terms of one of them {ended}" in both
    all_ = said(region(one, two, facts=[("2026-06-30", "bid"), ("2026-03-31", "bid")]))
    assert "Their terms allowed logging until dates from March 31, 2026 to June 30, 2026. They are still on the DNR's map, so the contracts may go on" in all_


def test_a_paper_that_cannot_be_read_is_said_and_asked_for_again(region, tmp_path, capsys):
    def broken(*_):
        raise OSError("500")

    text = said(region(sale(3201726, 0, 1000), asks=broken))
    assert "We could not read until when logging is allowed. " in text and "32-017-26" in capsys.readouterr().out
    assert not (tmp_path / "timber").exists()
    # A copy from before counts on, however old it is.
    region(sale(3201726, 0, 1000), facts=[("2030-06-30", "bid")])
    assert "until June 30, 2030" in said(region(sale(3201726, 0, 1000), asks=broken, now=NOW + timedelta(days=90)))


def test_a_paper_is_read_again_after_a_while_and_one_without_a_bid_every_day(region):
    def asked(days, outcome):
        calls, one = [], sale(3201726, 0, 1000)
        region(one, facts=[("2030-06-30", outcome)], now=NOW - timedelta(days=days))
        region(one, asks=lambda *a: calls.append(a) or {"ends": "2030-06-30", "outcome": "bid"})
        return calls

    assert not asked(11, "bid") and asked(18, "bid") == [(3201726, "32-017-26", TODAY)]
    assert not asked(0.5, "no bid") and asked(1, "no bid") and asked(1, "ahead")


def test_a_paper_from_before_its_mark_was_kept_is_read_again(region, tmp_path):
    one = sale(3201726, 0, 1000)
    region(one, facts=[("2030-06-30", "bid")])
    kept = tmp_path / "timber" / "3201726.json"
    kept.write_text(json.dumps({k: v for k, v in json.loads(kept.read_text()).items() if k != "paper"}))
    calls = []
    region(one, asks=lambda *a: calls.append(a) or {"ends": "2030-06-30", "outcome": "bid", "paper": "aa"})
    assert calls


SPRING, FIXED, LOOSE, NONE = ["04-15", "07-15"], [[["04-15", "07-15"]], []], [[], [["04-15", "07-15"]]], [[], []]


def reading(*units, weekdays=False, signs=False, paper="aa"):
    return {"version": 1, "paper": paper, "closed_days": list(units) if units else None, "weekdays": weekdays, "signs": signs, "questions": []}


@pytest.fixture
def told(region, tmp_path):
    """What a remark says beside the dates, when an AI has read the papers of some sales."""

    def make(*readings, **more):
        body = {"format": 1, "spent": {}, "sales": {f"32-0{17 + i}-26": r for i, r in enumerate(readings) if r}} | more
        sales = [sale(3201726 + 100 * i, 1000 * i, 1000 * i + 500) for i in range(len(readings))]
        facts = [("2030-06-30", "bid")] * len(sales)
        region(*sales, facts=facts)
        (tmp_path / "timber" / "readings.json").write_text(json.dumps(body))
        text = said(region(*sales))
        assert "until June 30, 2030. " in text and text.endswith(MAP)
        return text.split("until June 30, 2030. ")[1].removesuffix(MAP).strip()

    return make


def test_the_months_without_cutting_and_the_signs(told):
    assert told(reading(FIXED, FIXED)) == "No cutting is allowed from April 15 to July 15."
    assert told(reading(FIXED, LOOSE, signs=True)) == (
        "No cutting is allowed from April 15 to July 15, unless the DNR agrees to it. Its terms ask for signs on trails that warn of the logging."
    )
    assert told(reading([[["11-16", "07-14"]], []], weekdays=True)) == "Cutting is only allowed from July 15 to November 15. No cutting is allowed at weekends."
    assert told(reading([[["04-15", "05-14"], ["08-16", "10-15"]], []])) == "No cutting is allowed from April 15 to May 14 and from August 16 to October 15."
    assert told(reading(NONE)) == ""


def test_a_rule_for_most_parts_says_for_how_many(told):
    assert told(reading(FIXED, FIXED, NONE)) == "In 2 of its 3 parts, no cutting is allowed from April 15 to July 15."
    assert told(reading(FIXED, NONE, NONE)) == ""
    # The days that all parts share come first, also when most of them have more.
    assert told(reading(FIXED, FIXED, [[["05-01", "05-31"]], []])) == "No cutting is allowed from May 1 to May 31."


def test_the_rules_of_several_sales_count_together_and_only_when_all_were_read(told):
    signs = "The terms of one of them ask for signs on trails that warn of the logging."
    assert told(reading(FIXED, signs=True), reading(LOOSE, FIXED)) == f"No cutting is allowed from April 15 to July 15, unless the DNR agrees to it. {signs}"
    assert told(reading(FIXED, FIXED), reading(FIXED, NONE)) == "In 3 of their 4 parts, no cutting is allowed from April 15 to July 15."
    assert told(reading(FIXED, signs=True), None) == signs
    assert told(reading(FIXED, signs=True), reading()) == signs
    assert told(reading(FIXED, signs=True), reading(FIXED, signs=True, paper="old")) == signs  # the DNR has changed the paper since


@pytest.mark.parametrize("wrong", [{"format": 2}, {"sales": []}, {"sales": {"32-017-26": reading([["April"], []])}}, {"sales": {"32-017-26": {"paper": "aa"}}}, {"sales": {"32-017-26": reading(FIXED, signs="yes")}}])
def test_readings_that_look_wrong_count_for_nothing(told, wrong):
    assert told(reading(FIXED), **wrong) == ""


def test_the_last_readings_count_when_the_new_ones_fail(tmp_path, monkeypatch, capsys):
    path, now = tmp_path / "timber" / "readings.json", json.dumps({"format": 1, "sales": {"32-017-26": reading(FIXED)}}).encode()
    answers = {timber.PUBLISHED: now}
    monkeypatch.setattr(sources, "get", lambda url, **_: answers[url])
    sources.fetch_remarks(tmp_path)
    assert path.read_bytes() == now and "readings of their papers" not in capsys.readouterr().out
    for bad in (b"<html>", b'{"format": 2}', b'{"format": 1, "sales": {"a": {}}}', b"[]"):
        answers[timber.PUBLISHED] = bad
        sources.fetch_remarks(tmp_path)
        assert path.read_bytes() == now and "Keeping the last copy of the readings of their papers" in capsys.readouterr().out


def test_a_slow_server_is_not_waited_for(region, monkeypatch):
    monkeypatch.setattr(timber, "PATIENCE", 0)
    calls = []
    assert "We could not read" in said(region(sale(3201726, 0, 1000), asks=lambda *a: calls.append(a))) and not calls


def test_without_a_map_or_without_anybody_to_ask_nothing_is_downloaded(tmp_path, region):
    nothing = Timber(tmp_path / "empty", BOX, NOW, None)
    assert nothing.near(TRAIL) == [] and nothing.on(TRAIL, 5.0) == (None, []) and nothing.retrieved is None
    region(sale(3201726, 0, 1000), facts=[("2030-06-30", "bid")])
    known = Timber(tmp_path, BOX, NOW, None)
    known.learn(known.near(TRAIL))
    assert "until June 30, 2030" in said(known)


def test_a_remark_by_hand_counts_for_its_sales_until_its_day(region):
    made = region(sale(3201726, 0, 1000), sale(3201826, 2000, 3000), facts=[("2030-06-30", "bid"), ("2028-06-30", "bid")])
    assert said(made, {"32-017-26", "32-018-26"}) is None
    assert said(made, {"32-017-26"}).startswith("The DNR has one more timber sale across or beside this trail, along about 0.7 of its 5.0 miles. Its terms")
    note = {"sales": ["32-017-26"], "until": "2026-12-29"}
    assert holds(note, made) and holds({}, made)
    assert not holds(note | {"until": "2026-12-28"}, made)
    assert not holds(note | {"sales": ["32-017-26", "32-099-26"]}, made)  # its contract is closed
    assert holds(note, Timber(made.folder / "empty", BOX, NOW, None))  # without the map nobody knows


def test_only_one_paper_is_open_at_a_time(monkeypatch):
    """The build reads papers in several threads, and the library for them crashes when two are in it."""
    inside, most = [], []

    class Paper:
        def __init__(self, _):
            inside.append(self)
            most.append(len(inside))

        def __iter__(self):
            time.sleep(0.01)
            most.append(len(inside))
            return iter(())

        def close(self):
            inside.remove(self)

    monkeypatch.setattr(pytest.importorskip("pypdfium2"), "PdfDocument", Paper)
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(papers.text_of, [b""] * 8)) == [""] * 8
    assert set(most) == {1}


def test_the_library_does_not_end_while_a_paper_is_open():
    """The build does not wait for a thread that is late, and so it can end in the middle of a paper."""
    pytest.importorskip("pypdfium2")
    code = """
import atexit, threading, time, weakref, pypdfium2
from trailgood import papers

begun = threading.Event()
atexit.register(print, "the library ends")

class Paper:
    def __init__(self, _):
        self.handle = weakref.finalize(self, print, "its handle is closed")
        begun.set()

    def __iter__(self):
        time.sleep(0.3)
        return iter(())

    def close(self):
        print("the paper is closed")

pypdfium2.PdfDocument = Paper
threading.Thread(target=papers.text_of, args=(b"",), daemon=True).start()
begun.wait()
"""
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent.parent, capture_output=True, text=True, check=True, timeout=60)
    assert done.stdout.splitlines() == ["the paper is closed", "its handle is closed", "the library ends"]


def test_the_terms_are_in_the_words_of_the_paper():
    found = terms(PAPER, "32-003-24")
    quote = "Operations on the contract issued will terminate on 06/30/2028."
    paper = found.pop("paper")
    assert found == {"ends": "2028-06-30", "quote": quote, "bidding": "2025-01-13", "prospectus": "7524"}
    assert terms(PAPER.replace("Mosquito ", "Mosquito  "), "32-003-24")["paper"] == paper != terms(PAPER + " No cutting in May.", "32-003-24")["paper"]
    for other in (PAPER.replace("06/30", "06/31"), PAPER.replace("terminate", "end"), PAPER + quote.replace("2028", "2029"), PAPER.replace("(local time)", "")):
        with pytest.raises(ValueError):
            terms(other, "32-003-24")
    with pytest.raises(ValueError):
        terms(PAPER, "32-004-24")


@pytest.fixture
def results(monkeypatch):
    """The DNR's folders with results, as pages that link to files."""
    timber._results.cache_clear()
    head = '"Sale Name","Sale #","No Bid Sale","Bidder Name"\n'
    rows = '"A","32-001-24","","Somebody"\n"B","32-002-24","NO BID SALE",""\n"C","32-003-24(2)","","Somebody"\n'
    asked = []

    def get(url, **_):
        asked.append(url)
        if url.endswith(".csv"):
            return (head + rows).encode()
        if "2025-01-January" in url:
            return b'[To Parent Directory] <A HREF="/ftp/x/2025-01-13%20Gwinn%20Office%20Prospectus%207524.csv">x</A> <A HREF="/ftp/x/2025-01-13%20Prospectus%207524.pdf">x</A>'
        error = OSError("Not Found")
        error.code = 404
        raise error

    monkeypatch.setattr(sources, "get", get)
    yield asked
    timber._results.cache_clear()


def test_the_results_tell_who_was_sold_and_never_to_whom(results):
    held, day = date(2025, 1, 13), date(2025, 6, 1)
    found = [outcome(f"32-00{n}-24", held, "7524", day) for n in (1, 2, 3, 4)]
    assert found == ["bid", "no bid", "bid", "withdrawn"]
    assert results[0].endswith("/2025%20Fiscal%20Year%20Bid%20Summaries/_Listed%20By%20Date/2025-01-January/")
    assert results[1] == "https://www2.dnr.state.mi.us/ftp/x/2025-01-13%20Gwinn%20Office%20Prospectus%207524.csv"


def test_a_sale_without_a_result_was_withdrawn_only_after_a_while(results):
    held = date(2024, 12, 10)
    assert outcome("32-001-24", held, "7524", date(2025, 1, 20)) == "bid"  # it was put off to January
    assert [outcome("32-001-24", held, "1", held + timedelta(days=n)) for n in (-1, 0, 30, 31)] == ["ahead", "no result yet", "no result yet", "withdrawn"]
    assert any("2025%20Fiscal" in url and "2024-12-December" in url for url in results)  # the state's year begins in October


@pytest.mark.parametrize("broken", ["2025-01-January/", ".csv"])
def test_a_page_about_maintenance_does_not_look_like_a_withdrawn_sale(results, monkeypatch, broken):
    get = sources.get
    monkeypatch.setattr(sources, "get", lambda url, **_: b"<html>Down for maintenance</html>" if url.endswith(broken) else get(url))
    with pytest.raises(ValueError):
        outcome("32-001-24", date(2025, 1, 13), "7524", date(2025, 6, 1))


def test_results_at_another_address_do_not_look_like_withdrawn_sales(results):
    with pytest.raises(ValueError, match="no results of any sale"):
        outcome("32-001-24", date(2024, 5, 13), "7524", date(2025, 6, 1))


def test_a_server_that_fails_does_not_look_like_a_withdrawn_sale(monkeypatch):
    timber._results.cache_clear()

    def get(url, **_):
        raise OSError("timed out")

    monkeypatch.setattr(sources, "get", get)
    with pytest.raises(OSError):
        outcome("32-001-24", date(2025, 1, 13), "7524", date(2025, 6, 1))


@pytest.fixture
def layer(monkeypatch):
    """The DNR's map, with one sale or none, and what it says about itself."""
    about, found = {"editingInfo": {"dataLastEditDate": 1796046753163}}, [sale(3201726, 0, 1000)]
    monkeypatch.setattr(sources, "get", lambda url: json.dumps(about).encode())
    monkeypatch.setattr(sources, "arcgis_features", lambda url, params, oid, at_once: found)
    return found


def test_the_last_copy_of_the_map_counts_when_the_new_one_fails(layer, tmp_path, monkeypatch, capsys):
    path = tmp_path / "dnr_timber.json"
    layer_was = layer.pop()
    sources.fetch_remarks(tmp_path)  # a map without any sale is a broken one
    assert not path.exists() and "Going on without the timber sales" in capsys.readouterr().out
    layer.append(layer_was)
    sources.fetch_remarks(tmp_path)
    kept = json.loads(path.read_text())
    assert kept["changed"] == "2026-11-30" and kept["features"] == layer
    layer.append({**layer_was, "properties": layer_was["properties"] | {"SaleNumber": None}})
    sources.fetch_remarks(tmp_path)
    assert json.loads(path.read_text()) == kept and "Keeping the last copy of the timber sales" in capsys.readouterr().out
    monkeypatch.setattr(sources, "get", lambda url: b"<html>")
    sources.fetch_remarks(tmp_path)
    assert json.loads(path.read_text()) == kept and "Keeping the last copy of the timber sales" in capsys.readouterr().out


def test_an_area_that_is_not_on_the_earth_never_gets_into_a_build(layer, tmp_path, capsys):
    broken = sale(3201826, 0, 1000)
    broken["geometry"]["coordinates"][0][1][1] = 95
    layer.append(broken)
    sources.fetch_remarks(tmp_path)
    assert not (tmp_path / "dnr_timber.json").exists() and "Going on without the timber sales" in capsys.readouterr().out


def test_a_copy_of_the_map_that_cannot_be_read_does_not_stop_a_build(region, tmp_path, capsys):
    far, broken = sale(3201826, 0, 1000), sale(3201926, 0, 1000)
    broken["geometry"]["coordinates"][0][1][1] = 95
    far["geometry"]["coordinates"] = [[[-90, 47], [-90, 95], [-89, 47], [-90, 47]]]
    made = region(sale(3201726, 0, 1000), far, facts=[("2030-06-30", "bid")])  # one in another region is not even looked at
    assert "until June 30, 2030" in said(made) and "Going on" not in capsys.readouterr().out
    made = region(sale(3201726, 0, 1000), broken)
    assert said(made) is None and made.retrieved is None and "Going on without the timber sales" in capsys.readouterr().out
    (tmp_path / "dnr_timber.json").write_text("{")
    assert Timber(tmp_path, BOX, NOW).changed is None


def test_a_sale_at_the_very_edge_of_a_region_counts(tmp_path):
    """The edges of a box in degrees are not straight in metres."""
    ring = [[-89.0046, 45.8899], [-89.0042, 45.8899], [-89.0042, 45.8902], [-89.0046, 45.8902], [-89.0046, 45.8899]]
    feature = sale(3201726, 0, 1000) | {"geometry": {"type": "Polygon", "coordinates": [ring]}}
    (tmp_path / "dnr_timber.json").write_text(json.dumps({"retrieved": NOW.isoformat(), "changed": "2026-11-30", "features": [feature]}))
    box = json.loads((Path(__file__).parent.parent / "regions/western-upper-peninsula.json").read_text())["bbox"]
    assert list(Timber(tmp_path, box, NOW).sales) == [3201726]


def test_a_remark_by_hand_stays_while_its_sale_is_anywhere_on_the_map(region):
    """Trails go on beyond the box of their region."""
    made = region(sale(3201726, 200_000, 201_000))
    assert not made.sales and holds({"sales": ["32-017-26"], "until": "2026-12-29"}, made) and not holds({"sales": ["32-018-26"], "until": "2026-12-29"}, made)


def test_python_ends_although_the_map_never_does(tmp_path):
    """The threads of a pool would keep it from that."""
    code = """if True:
        import json, sys, time
        from pathlib import Path
        from trailgood import sources
        def get(url, **_):
            if "query" not in url:
                return b'{"editingInfo": {"dataLastEditDate": 1796046753163}}'
            if "returnCountOnly" in url:
                return b'{"count": 5000}'
            time.sleep(60)
        sources.get = get
        sources.arcgis_features.__defaults__ = tuple(get if callable(d) else d for d in sources.arcgis_features.__defaults__)
        sources.fetch_remarks(Path(sys.argv[1]), seconds=0.5)
    """
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=30, cwd=Path(__file__).parent.parent)
    assert done.returncode == 0 and "no answer in 0.5 s" in done.stdout


def test_nothing_waits_for_a_map_that_never_ends(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sources, "get", lambda url: time.sleep(5))
    began = time.monotonic()
    sources.fetch_remarks(tmp_path, seconds=0.1)
    assert time.monotonic() - began < 2 and "no answer in 0.1 s" in capsys.readouterr().out


def test_nothing_waits_for_a_paper_that_never_ends(region, tmp_path, monkeypatch):
    monkeypatch.setattr(timber, "PATIENCE", 0.3)
    began, slow, quick = time.monotonic(), sale(3201726, 0, 1000), sale(3201826, 2000, 3000)

    def asks(proposal, *_):
        time.sleep(5 if proposal == 3201726 else 0)
        return {"ends": "2030-06-30", "quote": "Q.", "outcome": "bid"}

    made = region(slow, quick, asks=asks)
    assert time.monotonic() - began < 2 and made.facts[3201726] is None and made.facts[3201826]["outcome"] == "bid"
    assert "We could not read until when logging is allowed at one of them" in said(made)


def test_a_bidding_without_a_result_so_far_is_not_one_without_a_bid(region):
    assert "bid" not in said(region(sale(3201726, 0, 1000), facts=[("2030-06-30", "no result yet")]))
    assert "Nobody had bid on it yet" in said(region(sale(3201726, 0, 1000), facts=[("2030-06-30", "ahead")]))


def test_from_the_day_of_the_bidding_on_an_older_answer_is_not_told(region, monkeypatch):
    one, before = sale(3201726, 0, 1000), NOW.replace(year=2027, month=1, day=6)
    assert "Nobody had bid on it yet" in said(region(one, facts=[("2030-06-30", "ahead")], now=before))
    calls = []

    def fails(*asked):
        calls.append(asked)
        raise OSError("timed out")

    assert "bid" not in said(region(one, asks=fails, now=before + timedelta(hours=14))) and calls  # it is the 7th, after 14 hours


def test_the_daily_check_keeps_the_copies_between_runs():
    steps = (Path(__file__).parent.parent / ".github/workflows/daily.yml").read_text()
    before = steps.split("run: python -m trailgood fetch\n")[0]
    assert ".cache/dnr_timber.json\n            .cache/timber\n" in before


def test_every_remark_by_hand_about_logging_has_its_sales_and_a_day():
    """Or it would stay for good, beside the one that is made every day."""
    for path in sorted((Path(__file__).parent.parent / "claims").glob("*.json")):
        for note in json.loads(path.read_text()).get("left_out", []):
            if "timber" in note.get("remark", ""):
                assert note["sales"] and date.fromisoformat(note["until"]), note["hike"]
                assert all(re.fullmatch(r"\d\d-\d{3}-\d\d", s) for s in note["sales"]), note["hike"]
