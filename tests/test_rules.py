import io
import json
import os
import sys
import time
import zipfile
from http.client import IncompleteRead
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest
import shapely

from trailgood import claims, sources
from trailgood.build import along, claim_issue, closure_kind, digest, label, told_closed, undrawn
from trailgood.elevation import climb
from trailgood.pack import DATA, MAPS, pack, verify


@pytest.fixture(autouse=True)
def no_parks(monkeypatch):
    """Nothing here may ask the pages of the parks. Those have tests of their own."""
    monkeypatch.setattr(sources, "fetch_alerts", lambda _: None)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        ("Open", None),
        (None, None),
        ("-1", None),
        ("Temporarily Closed Due To Timber Harvest", "closed"),
        ("Temporarily Open Reroute", "reroute"),
        ("Some wording added next year", "closed"),
    ],
)
def test_unknown_status_wording_counts_as_closed(status, kind):
    assert closure_kind(status) == kind


@pytest.mark.parametrize(
    ("text", "closed"),
    [
        ("The trail is closed until May.", True),
        ("A portion of the pathway remains temporarily closed due to storm damage.", True),
        ("The bridge on the north loop is closed!", True),
        ("This area is closed to all visitors in winter.", True),
        ("The trail is closed to hunting.", False),
        ("The trail is closed to all motor vehicles.", False),
        ("The trail is closed to snowmobiles but open to hikers.", False),
        ("The loop is closed to all use.", True),
        ("The park office is closed on Mondays.", False),
        ("Trail closed: the dam broke.", True),
        ("The trail passes a closed campground.", False),
        ("The trail is close to the road.", False),
        ("The trail closes immediately due to flooding.", True),
        ("The trail is closed due to flooding, but the park inspects the bridge annually.", True),
        ("The trail closes each winter, and is closed now because of a storm.", True),
        ("The trail is closed in winter.", True),
        ("Due to flooding, the trail closes at 5 PM today.", True),
        ("The trail closes annually, but is also closed this week for bridge repairs.", True),
        ("The trail is closed for repairs and closes each winter.", True),
        ("The trail closes each winter for deer.", True),
        ("The path comes close to the river.", False),
        ("The trail has direct access to town and close proximity to the lake.", False),
        ("The trail is closed, and every visitor must turn back close to the dam.", True),
    ],
)
def test_what_a_description_says_about_a_closure(text, closed):
    assert told_closed(f"A flat walk. {text} Bring water.") == ([text] if closed else [], [])


@pytest.mark.parametrize("text", ["For safety, this trail closes each winter season.", "The path is closed every spring.", "The north loops close annually."])
def test_what_a_description_says_about_a_closure_every_year(text):
    assert told_closed(f"A flat walk. {text} Bring water.") == ([], [text])


def test_a_closure_without_a_line_is_noticed():
    def feature(status, name="A", geometry=None):
        return {"properties": {"Hiking": "Hiking", "HikingName": name, "OpenClosedStatusNonmotor": status}, "geometry": geometry}

    empty = {"type": "LineString", "coordinates": []}
    line = {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}
    found = undrawn([feature("Temporarily Closed"), feature("Closed", "B", empty), feature("Closed", "C", line), feature("-1", "D")])
    assert [p["HikingName"] for p in found] == ["A", "B"]
    with pytest.raises(RuntimeError):
        undrawn([feature("Temporarily Closed", None)])


def test_labels():
    assert label([], 2, 0.95, False) == "sources_agree"
    assert label([], 2, 0.89, False) == "unverified"
    assert label([], 1, None, False) == "unverified"
    assert label(["conflict"], 2, 1.0, False) == "needs_review"
    assert label(["conflict"], 2, 1.0, True) == "checked"


def claim(miles, measures="total", hikes=("a",)):
    return {"miles": miles, "measures": measures, "hikes": list(hikes), "url": "https://example.org"}


def test_published_lengths():
    assert claim_issue(claim(10), 9.77) is None
    assert claim_issue(claim(1), 1.23) is None  # "1-mile" is rounded
    assert claim_issue(claim(14), 11.6, 6.9) is not None
    assert claim_issue(claim(6.6), 11.6, 6.9) is None  # the page gives the circuit
    assert claim_issue(claim(6.6) | {"sum": True}, 11.6, 6.9) is not None  # all stretches together are no circuit
    assert claim_issue(claim(6.6) | {"sum": True}, 6.9, 5) is None
    assert claim_issue(claim(6.3, "longest_loop"), 6.35, 3.5) is not None
    assert claim_issue(claim(6.3, "longest_loop"), 6.35, None) is not None


def test_a_review_stops_counting_when_route_or_access_changes():
    access = {"status": "no_closure_listed", "closed_miles": 0.0, "notes": []}
    line = shapely.multilinestrings([[(-83.4, 45.0), (-83.5, 45.1)]])
    same = shapely.multilinestrings([[(-83.5, 45.1), (-83.4, 45.0)]])
    moved = shapely.multilinestrings([[(-83.4, 45.0), (-83.5, 45.11)]])
    assert digest(line, access) == digest(same, access)
    assert digest(line, access) != digest(moved, access)
    assert digest(line, access) != digest(line, {**access, "status": "closed"})


def test_a_review_stops_counting_when_a_closed_section_moves():
    access = {"status": "partly_closed", "closed_miles": 0.3, "notes": []}
    line = shapely.multilinestrings([[(-83.4, 45.0), (-83.5, 45.1)]])
    here, there = (shapely.multilinestrings([g]) for g in ([(-83.4, 45.0), (-83.41, 45.01)], [(-83.49, 45.09), (-83.5, 45.1)]))
    section = {"kind": "closed", "status": "Temporarily Closed", "geometry": here}
    changes = [{"geometry": there}, {"kind": "reroute"}, {"status": "Permanently Closed"}]
    marks = {digest(line, access, [{**section, **change}]) for change in [{}, *changes]}
    assert len(marks | {digest(line, access, [])}) == 5


def lines(*coords):
    return shapely.multilinestrings(list(coords))


# The last trail leaves the second one at a very narrow angle.
CROSSROADS = lines(
    [(0, 0), (100, 0)], [(100, 0), (300, 0)], [(100, 0), (100, 200)], [(300, 0), (304, 0)], [(100, 0), (300, 20)]
)


@pytest.mark.parametrize(
    ("line", "length"),
    [
        ([(100, 0), (300, 0)], 200),  # one whole piece, without the trails it meets
        ([(150, 0), (190, 0)], 40),  # part of a piece
        ([(300, 0), (304, 0)], 4),  # very short
    ],
)
def test_a_closure_is_placed_on_the_route(line, length):
    assert along(CROSSROADS, shapely.LineString(line)).length == pytest.approx(length, abs=0.5)


def test_all_of_a_closure_is_placed():
    # On the route for 90 m, then 5 m beside it for 10 m.
    veers = shapely.LineString([(100, 0), (190, 0), (190, -5), (200, -5)])
    assert along(CROSSROADS, veers).covers(shapely.LineString([(100, 0), (199, 0)]))
    # The last 20 m are on another piece of trail than the rest.
    past = shapely.LineString([(80, -8), (300, -8)])
    assert along(CROSSROADS, past).buffer(0.01).covers(shapely.LineString([(80, 0), (300, 0)]))
    # The last 10 m are nowhere near it.
    assert along(CROSSROADS, shapely.LineString([(110, 0), (100, 0), (100, -60)])) is None


def test_a_closure_between_two_trails_closes_both():
    pair = lines([(0, 10), (100, 10)], [(-50, -10.4), (150, -10.4)])
    found = along(pair, shapely.LineString([(0, 0), (100, 0)]))
    assert found.length == pytest.approx(200, abs=0.5)


def test_a_closure_is_not_placed_when_a_trail_is_just_too_far():
    assert along(lines([(0, 24.9), (100, 24.9)]), shapely.LineString([(0, 0), (100, 0)])) is not None
    # Pieces of trail with gaps, whose middles are 25.3 m from any of them.
    pieces = lines(*[[(x, 24.5), (x + 1, 24.5)] for x in range(0, 105, 13)])
    assert along(pieces, shapely.LineString([(0, 0), (105, 0)])) is None


def test_a_closure_that_is_not_on_the_route_is_not_placed():
    assert along(CROSSROADS, shapely.LineString([(100, 60), (300, 60)])) is None
    assert along(CROSSROADS, shapely.LineString([(250, 0), (900, 0)])) is None  # mostly somewhere else


def test_climb_ignores_wobble_and_counts_hills():
    assert climb([100 + (i % 2) * 0.5 for i in range(200)]) == 0
    hill = [100 + min(i, 100 - i) for i in range(101)]
    assert climb(hill + hill) == pytest.approx(100, abs=6)
    assert climb([200 - i for i in range(100)]) == 0


def test_short_answer_from_a_source_is_an_error():
    def fake(url):
        if "returnCountOnly" in url:
            return json.dumps({"count": 3}).encode()
        return json.dumps({"features": [{"properties": {"ID": 1}}, {"properties": {"ID": 2}}]}).encode()

    with pytest.raises(sources.SourceError, match="expected 3"):
        sources.arcgis_features("https://example.org/0", {}, "ID", fetch=fake)
    with pytest.raises(sources.SourceError):
        sources.arcgis_features("https://example.org/0", {}, "ID", fetch=lambda _: b'{"error": {"code": 500}}')


def test_a_busy_server_is_asked_again(monkeypatch):
    waited, asked, busy = [], [], b'{"error": {"code": 429}}'
    monkeypatch.setattr(sources.time, "sleep", waited.append)
    answers = iter([busy, b'{"count": 1}', busy, busy, b'{"features": [{"properties": {"ID": 1}}]}'])

    def fake(url):
        asked.append(url)
        return next(answers)

    assert sources.arcgis_features("https://example.org/0", {"outFields": "ID"}, "ID", fetch=fake) == [{"properties": {"ID": 1}}]
    assert waited == [sources.BUSY] * 3 and "outFields=ID&" in asked[-1]
    with pytest.raises(sources.SourceError):  # but not for ever
        sources.arcgis_features("https://example.org/0", {}, "ID", fetch=lambda _: busy)


def test_an_answer_that_breaks_off_is_asked_for_in_halves():
    asked, everything = [], [{"properties": {"ID": i, "name": "Trail – é" * 5}} for i in range(4300)]

    def server(most):
        def fake(url):
            query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            if "returnCountOnly" in query:
                return json.dumps({"count": len(everything)}).encode()
            offset, size = int(query["resultOffset"]), int(query["resultRecordCount"])
            asked.append((offset, size))
            found = everything[offset : offset + size]
            answer = json.dumps({"features": found}, ensure_ascii=False).encode()
            return answer if len(found) <= most else answer[: len(answer) * 3 // 4]

        return fake

    for most in (2000, 1100, 700, 130):
        asked.clear()
        assert sources.arcgis_features("https://example.org/0", {}, "ID", fetch=server(most)) == everything
        assert min(size for _, size in asked) >= max(most // 3, sources.FEWEST)
    with pytest.raises(sources.SourceError, match="no whole answer"):  # but not for ever
        sources.arcgis_features("https://example.org/0", {}, "ID", fetch=server(20))
    asked.clear()
    answers = iter([b'{"count": 9}', b'{"error": {}}'])
    with pytest.raises(sources.SourceError):  # an error is no answer that breaks off
        sources.arcgis_features("https://example.org/0", {}, "ID", fetch=lambda url: asked.append(url) or next(answers))
    assert len(asked) == 2


def test_a_server_that_sends_only_rubbish_is_left_alone_soon():
    asked, held = [], Event()

    def fake(url):
        if "returnCountOnly" in url:
            return b'{"count": 200000}'
        asked.append(url)
        if "resultOffset=0&resultRecordCount=2000&" in url:
            held.wait(0.3)  # the first page, whose error is seen first, takes longest
        return b"<html>"

    with pytest.raises(sources.SourceError, match="no whole answer"):
        sources.arcgis_features("https://example.org/0", {}, "ID", fetch=fake)
    assert any("resultOffset=0&" in url for url in asked) and len(asked) <= 4 * 5  # and not some for each of the 100 pages


@pytest.mark.parametrize("quick", [True, False])
def test_closures_do_not_wait_for_descriptions(tmp_path, monkeypatch, quick):
    answers = {}

    def answer(url, params, oid):
        found = answers["places" if "Points" in url else "other"]
        if isinstance(found, Exception):
            raise found
        return found

    def read(name):
        return json.loads((tmp_path / f"{name}.json").read_text())["features"]

    monkeypatch.setattr(sources, "arcgis_features", answer)
    monkeypatch.setattr(sources, "download", lambda *_: None)
    def places(count, field="Description2", text="Flat."):
        return [{"properties": {"ID": str(i), field: text}} for i in range(count)]

    broken = [OSError("timed out"), IncompleteRead(b"{"), sources.SourceError("error 500"), ValueError("no JSON"), KeyError("count")]
    broken += [[], places(10, "Description3"), places(10, text=None), places(10, text="<p>&nbsp;</p>"), places(10, text="<p>&#8203;-</p>")]
    for failure in broken:  # with no earlier copy there is nothing to go on with
        answers.update(places=failure, other=[])
        with pytest.raises((OSError, IncompleteRead, sources.SourceError, ValueError, KeyError)):
            sources.fetch_all(tmp_path, quick)
    answers.update(places=places(10), other=[])
    sources.fetch_all(tmp_path, quick)
    for i, failure in enumerate([*broken, places(5)] if quick else broken):
        answers.update(places=failure, other=[i])
        sources.fetch_all(tmp_path, quick)
        assert (read("dnr_places"), read("dnr_closures")) == (places(10), [i])
    answers.update(places=places(6), other=OSError("timed out"))
    with pytest.raises(OSError, match="timed out"):
        sources.fetch_all(tmp_path, quick)
    assert read("dnr_places") == places(6)
    answers.update(places=places(2), other=[])
    sources.fetch_all(tmp_path, quick)
    assert len(read("dnr_places")) == (6 if quick else 2)  # the full download believes a real drop


@pytest.mark.parametrize("quick", [True, False])
def test_closures_do_not_wait_for_the_map_of_a_whole_route(tmp_path, monkeypatch, quick):
    down = set()

    def answer(url, params, oid):
        if url in down:
            raise OSError("timed out")
        return [{"properties": {"ID": "a", "Description2": "Flat."}}]

    monkeypatch.setattr(sources, "arcgis_features", answer)
    monkeypatch.setattr(sources, "download", lambda *_: None)
    route = tmp_path / "dnr_iron_belle.json"
    down.add(f"{sources.DNR}/7")
    sources.fetch_all(tmp_path, quick)
    assert (tmp_path / "dnr_closures.json").exists() and not route.exists()
    down.clear()
    sources.fetch_all(tmp_path, quick)
    before = route.read_text()
    down.add(f"{sources.DNR}/7")
    sources.fetch_all(tmp_path, quick)
    assert route.read_text() == before
    down.add(f"{sources.DNR}/0")
    with pytest.raises(OSError, match="timed out"):
        sources.fetch_all(tmp_path, quick)


@pytest.mark.parametrize("quick", [True, False])
def test_closures_do_not_wait_for_the_forest_service(tmp_path, monkeypatch, quick):
    down, closed = {sources.USFS}, ["old"]

    def answer(url, params, oid):
        if url in down:
            raise OSError("timed out")
        return [{"properties": {"ID": "a", "Description2": "Flat.", "closed": closed[0]}}]

    monkeypatch.setattr(sources, "arcgis_features", answer)
    monkeypatch.setattr(sources, "download", lambda *_: None)
    with pytest.raises(OSError, match="timed out") as error:  # nothing to go on with, and the error says for what
        sources.fetch_all(tmp_path, quick)
    assert error.value.__notes__ == [f"While downloading usfs_trails from {sources.USFS}"]
    down.clear()
    sources.fetch_all(tmp_path, quick)
    before = (tmp_path / "usfs_trails.json").read_text()
    down.add(sources.USFS)
    closed[0] = "new"
    sources.fetch_all(tmp_path, quick)
    assert (tmp_path / "usfs_trails.json").read_text() == before
    assert "new" in (tmp_path / "dnr_closures.json").read_text()


def test_an_answer_that_breaks_off_is_asked_for_again(monkeypatch):
    class Reply(io.BytesIO):
        def read(self):
            return replies.pop(0)() if len(replies) > 1 else b"all"

    def broken():
        raise IncompleteRead(b"a")

    replies = [broken, None]
    monkeypatch.setattr(sources.urllib.request, "urlopen", lambda *_, **__: Reply())
    monkeypatch.setattr(sources.time, "sleep", lambda _: None)
    assert sources.get("https://example.org") == b"all"


def test_a_claim_can_cite_a_pdf():
    pytest.importorskip("pypdf")
    text = b"BT /F 12 Tf 9 9 Td (#10 - Point Loop = 1.9 miles) Tj ET"
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 50]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>"
    font = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"
    parts = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>", page]
    parts += [b"<</Length %d>>stream\n%s\nendstream" % (len(text), text), font]
    body, places = b"%PDF-1.4\n", []
    for i, part in enumerate(parts, 1):
        places.append(len(body))
        body += b"%d 0 obj%s endobj\n" % (i, part)
    table = b"".join(b"%010d 00000 n \n" % at for at in places)
    body += b"xref\n0 6\n0000000000 65535 f \n%strailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (table, len(body))
    good = {"url": "u", "miles": 1.9, "quote": "Point Loop = 1.9 miles"}
    assert claims.check([good], {}, {}, fetch=lambda _: body) == []
    assert claims.check([{**good, "quote": "Point Loop is 1.9 miles"}], {}, {}, fetch=lambda _: body)
    for broken in (b"%PDF-1.7", b"%PDF-1.4\n%%EOF", body[: len(body) // 2], body.replace(b"/Pages", b"/Font")):
        assert claims.check([good], {}, {}, fetch=lambda _, broken=broken: broken) == ["could not open u"]


def test_claims_need_their_exact_quote():
    page = b"<script>10 miles</script><p>has 10&nbsp;miles of <b>trail</b></p>"
    good = {"miles": 10, "url": "u", "quote": "has 10 miles of trail"}
    assert claims.check([good], {}, {}, fetch=lambda _: page) == []
    assert claims.check([{**good, "quote": "has 10 miles of path"}], {}, {}, fetch=lambda _: page)
    assert claims.check([{**good, "miles": 12}], {}, {}, fetch=lambda _: page)


def test_a_claim_can_cite_a_dnr_record():
    places = {"d": {"Description2": "The <b>half-mile</b> Dune Trail &amp; the .75-mile Bog Trail. All nine miles are open."}}

    def check(**claim):
        return claims.check([{"record": "d", **claim}], places, {}, fetch=None)

    assert check(miles=0.5, quote="The half-mile Dune Trail") == []
    assert check(miles=0.75, quote="Trail & the .75-mile Bog") == []
    assert check(miles=9, quote="All nine miles") == []
    assert check(miles=1, quote="All nine miles")
    assert check(miles=9, quote="All nine miles are closed")
    assert claims.check([{"record": "gone", "miles": 9, "quote": "All nine miles"}], places, {}, fetch=None)


def test_a_claim_can_cite_a_map():
    maps = {"park": {"quotes": ["DUNE TRAIL - .5 MILES", "BOG TRAIL - 3 MILES"]}, "other": {}}
    good = {"map": "park", "miles": 0.5, "quote": "DUNE TRAIL - .5 MILES"}
    assert claims.check([good], {}, maps, fetch=None) == []
    assert claims.check([{**good, "miles": 5}], {}, maps, fetch=None)
    assert claims.check([{**good, "quote": "FEN TRAIL - .5 MILES"}], {}, maps, fetch=None)
    assert claims.check([{**good, "map": "other"}], {}, maps, fetch=None)
    assert claims.check([{**good, "map": "gone"}], {}, maps, fetch=None) == ["could not open the map gone"]
    # One quote does not go on in the next one.
    assert claims.check([{**good, "miles": 3, "quote": ".5 MILES BOG TRAIL - 3 MILES"}], {}, maps, fetch=None)


def test_a_claim_can_add_up_the_stretches_on_a_map():
    maps = {"park": {"quotes": ["0.4 mi. 0.7 mi. .4 mi. 1 mi."]}}
    good = {"map": "park", "miles": 2.5, "sum": True, "quote": "0.4 mi. 0.7 mi. .4 mi. 1 mi."}
    assert claims.check([good], {}, maps, fetch=None) == []
    # The same length twice counts twice.
    assert claims.check([{**good, "miles": 2.1}], {}, maps, fetch=None) == ["2.1 mi is not the sum of the quote '0.4 mi. 0.7 mi. .4 mi. 1 mi.'"]
    assert claims.check([{**good, "quote": "0.4 mi. 0.7 mi. 1.4 mi."}], {}, maps, fetch=None)
    assert claims.check([{**good, "miles": 2.504}], {}, maps, fetch=None)
    # What a quote adds up to is not what it says, nor the other way round.
    assert claims.check([{k: v for k, v in good.items() if k != "sum"}], {}, maps, fetch=None)
    assert claims.check([{**good, "miles": 0.7}], {}, maps, fetch=None)


def test_the_same_data_gives_the_same_pack_at_any_time(tmp_path, monkeypatch):
    maps, out = tmp_path / "maps", tmp_path / "out"
    maps.mkdir(), out.mkdir()
    files = [*(maps / name for name in MAPS), *(out / name for name in DATA)]
    for path in files:
        path.write_text("some of it is empty" * 500 if path.name != "hikes.geojson" else "")
    (out / "hikes.json").write_text('{"region": "r"}')
    first = pack("r", maps, out).read_bytes()
    for path in files:
        os.utime(path, (2_000_000_000, 2_000_000_000))
    monkeypatch.setattr(time, "time", lambda: 2_000_000_000.0)
    monkeypatch.setattr(sys, "platform", "linux" if sys.platform == "win32" else "win32")
    made = pack("r", maps, out)
    assert made.read_bytes() == first
    verify(made)
    with zipfile.ZipFile(made) as z:
        assert z.testzip() is None and z.read("hikes.geojson") == b""
        assert {i.filename: i.compress_type for i in z.infolist() if i.filename in (*MAPS, *DATA)} == {
            **dict.fromkeys(MAPS, zipfile.ZIP_STORED),
            **dict.fromkeys(DATA, zipfile.ZIP_DEFLATED),
        }


def test_damaged_pack_is_caught(tmp_path):
    for d in ("cache", "out"):
        (tmp_path / d).mkdir()
    for name in ("out/hikes.json", "out/hikes.geojson", "out/closures.geojson", "cache/basemap.pmtiles", "cache/terrain.pmtiles"):
        (tmp_path / name).write_bytes(b"x" * 100)
    (tmp_path / "out/hikes.json").write_text('{"region": "r"}')
    with pytest.raises(ValueError, match="not other"):  # the maps of one region with the hikes of another
        pack("other", tmp_path / "cache", tmp_path / "out")
    made = pack("r", tmp_path / "cache", tmp_path / "out")
    verify(made)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(made) as a, zipfile.ZipFile(bad, "w") as b:
        for n in a.namelist():
            b.writestr(n, b"y" * 100 if n == "basemap.pmtiles" else a.read(n))
    with pytest.raises(ValueError, match="basemap"):
        verify(bad)


def test_a_download_that_breaks_off_is_tried_again(tmp_path, monkeypatch):
    class Reply(io.BytesIO):
        headers = {"Content-Length": "6"}

    replies = [OSError("timed out"), Reply(b"abc"), Reply(b"abcdef")]

    def urlopen(request, timeout):
        if isinstance(reply := replies.pop(0), Exception):
            raise reply
        return reply

    monkeypatch.setattr(sources.urllib.request, "urlopen", urlopen)
    sources.download("https://example.org/a", tmp_path / "a", waits=(0, 0))
    assert (tmp_path / "a").read_bytes() == b"abcdef"
    replies[:] = [Reply(b"abc")] * 1
    with pytest.raises(OSError, match="expected 6 bytes, got 3") as error:
        sources.download("https://example.org/b", tmp_path / "b", waits=())
    assert error.value.__notes__ == ["While downloading https://example.org/b"]
    assert not (tmp_path / "b").exists()
