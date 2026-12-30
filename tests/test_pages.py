"""What an AI reads on the web pages of parks, without an AI and without the network."""

import io
import json
import re
import urllib.error
from datetime import UTC, date, datetime
from email.message import Message
from pathlib import Path

import pytest
import shapely

from trailgood import page_reader, pages, places, reader, sources
from trailgood.geometry import to_degrees
from trailgood.page_reader import checked, look, questions, quotable, read, run, settle
from trailgood.pages import LAPSED, Refused, Servers, due, fits, later, text_of, unknown, wanted
from trailgood.places import Places, listed, refuses
from trailgood.reader import Purse, Unclear

ROOT = Path(__file__).parent.parent
TODAY = date(2027, 1, 2)
URL, RULES_URL = "https://parks.example.org/pine", "https://parks.example.org/rules"
LEASH, HOURS, FEE, OPEN = "Dogs must be on a leash.", "Park hours: 8 a.m. to dusk", "Daily permits are $6 per vehicle.", "Hike five miles of trails."
CLOSED = "The North Bridge is closed for repairs."
TEXTS = [{"url": URL, "text": f"Pine Park\n{OPEN}\n{HOURS}\n{CLOSED}"}, {"url": RULES_URL, "text": f"Rules of all parks\n{LEASH}\n{FEE}\nNo dogs on the beach."}]
PLACE = {"id": "way/7", "name": "Pine Park", "area": "Oak County", "trail": "Pine Loop", "hikes": ["pine"]}


def entry(quote, page=1, rule=None, everywhere=True, **more):
    return {**({"rule": rule} if rule else {}), "page": page, "everywhere": everywhere, "quote": quote, **more}


def answer(official=(1, 2), **kinds):
    return {"official": list(official), **{k: list(kinds.get(k, ())) for k in ("walkers", "dogs", "fees", "hours", "closures")}}


FULL = answer(walkers=[entry(OPEN, rule="open")], dogs=[entry(LEASH, 2, "on a leash")], fees=[entry(FEE, 2, "each car pays")], hours=[entry(HOURS)])


def known(**more):
    return {"version": pages.VERSION, "found": "2026-12-30", "read": "", "checked": "", "next": "2027-01-02", "pages": [URL, RULES_URL], "facts": [], "questions": []} | more


def in_turn(*answers):
    left = list(answers)
    return lambda *_: json.loads(json.dumps(left.pop(0)))


# The addresses and the pages


@pytest.mark.parametrize("url", ["https://parks.example.org/a?b=1#page=2", "http://www.example.gov/x.pdf", "https://notmichigan.gov/"])
def test_an_address_that_may_be_asked_for(url):
    assert fits(url)


@pytest.mark.parametrize(
    "url",
    [
        *("https://www.michigan.gov/dnr", "https://michigan.gov./dnr", "https://www2.dnr.state.mi.us/x", "https://www.fs.usda.gov/hiawatha", "https://www.alltrails.com/trail/us"),
        *("https://en.wikipedia.org/wiki/Pine", "file:///etc/passwd", "ftp://example.org/a", "https://localhost/a", "https://127.0.0.1/a", "https://[::1]/a", "https://2130706433/"),
        *("https://user:word@example.org/", "https://example.org:8443/", "https://example.org/a b", "https://example.org/" + "a" * 300, "", "parks.example.org"),
    ],
)
def test_an_address_that_is_left_alone(url):
    assert not fits(url)


PUBLIC, PRIVATE = [(2, 1, 6, "", ("93.184.216.34", 443))], [(2, 1, 6, "", ("169.254.169.254", 443))]


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_name_that_leads_into_a_private_network_is_not_asked(monkeypatch, scheme):
    monkeypatch.setattr(pages.socket, "getaddrinfo", lambda *_, **__: PUBLIC + PRIVATE)
    monkeypatch.setattr(pages.socket, "create_connection", lambda *_: pytest.fail("connected"))
    with pytest.raises(Refused, match="no public address"):
        pages.ask(f"{scheme}://parks.example.org/")


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_name_cannot_lead_elsewhere_after_it_was_checked(monkeypatch, scheme):
    looked, asked = [PUBLIC, PRIVATE, PRIVATE], []

    def connect(address, *_):
        asked.append(address)
        raise ConnectionRefusedError

    monkeypatch.setenv(f"{scheme}_proxy", "http://10.0.0.1:3128")  # which would look the name up by itself
    monkeypatch.setattr(pages.socket, "getaddrinfo", lambda *_, **__: looked.pop(0))
    monkeypatch.setattr(pages.socket, "create_connection", connect)
    with pytest.raises(urllib.error.URLError):
        pages.ask(f"{scheme}://parks.example.org/")
    assert asked == [("93.184.216.34", {"http": 80, "https": 443}[scheme])] and len(looked) == 2


def test_the_words_of_a_page():
    page = b"<html><head><title>Pine</title><style>a{}</style></head><body><p>No&nbsp;dogs <b>here</b>.<script>var x</script></p><div>Caf\xc3\xa9 &amp; <br>more</div></body>"
    assert text_of(page, "text/html; charset=UTF-8") == "Pine\nNo dogs here.\nCaf\u00e9 &\nmore"
    assert text_of("<p>Café".encode("latin-1"), "text/html; charset=iso-8859-1") == "Café" == text_of('<meta charset="latin-1"><p>Café'.encode("latin-1"))
    assert text_of(b"<p>a", "text/html; charset=nonsense") == "a" and len(text_of(b"a" * 100_000)) == pages.LONGEST


def test_the_words_of_a_map():
    from matplotlib.figure import Figure

    figure, body = Figure(), io.BytesIO()
    figure.text(0.1, 0.5, "Dogs on a leash")
    figure.savefig(body, format="pdf")
    assert text_of(body.getvalue()) == "Dogs on a leash"


def test_words_that_a_pdf_splits_are_whole_again(monkeypatch):
    split = "Dusk, whichever comes fi rst. No pets on athletic fi elds or fl ower beds. Free Wi fi here. Stay off trails at the offi ce. Class fi 3"

    class Paper(list):
        close = get_textpage = lambda self: self
        get_text_range = lambda self: split

    monkeypatch.setattr(pytest.importorskip("pypdfium2"), "PdfDocument", lambda _: Paper([Paper()]))
    assert text_of(b"%PDF-") == "Dusk, whichever comes first. No pets on athletic fields or flower beds. Free Wi fi here. Stay off trails at the offi ce. Class fi 3"


def answers(**found):
    """A server that has these pages. A tuple is an error, with where it leads to. `asked` is what was asked for."""
    asked = []

    def ask(url):
        asked.append(url)
        got = found.get(url.removeprefix("https://parks.example.org/").replace(".", "_").replace("/", "_") or "home", (404, ""))
        if isinstance(got, tuple):
            head = Message()
            head["Location"] = got[1]
            raise urllib.error.HTTPError(url, got[0], "", head, None)
        return got.encode(), "text/html"

    ask.asked = asked
    return ask


LONG = "<p>" + "Pine Park has trails. " * 20


def test_a_page_is_only_loaded_when_the_server_allows_it():
    ask = answers(robots_txt="User-agent: *\nDisallow: /private", pine=LONG, private_a=LONG)
    servers = Servers(ask, pause=0)
    assert servers.page(URL)["text"].startswith("Pine Park has trails.")
    assert servers.page("https://parks.example.org/private/a") == {"url": "https://parks.example.org/private/a", "error": "its robots.txt says no"}
    assert ask.asked == ["https://parks.example.org/robots.txt", URL]
    assert "error" in Servers(answers(robots_txt=(403, ""), pine=LONG), 0).page(URL)
    assert "error" in Servers(answers(robots_txt=(503, ""), pine=LONG), 0).page(URL)
    assert "text" in Servers(answers(pine=LONG), 0).page(URL)
    assert "text" in Servers(answers(robots_txt=(301, "/rules.txt"), rules_txt="User-agent: *\nAllow: /", pine=LONG), 0).page(URL)


def test_a_page_leads_only_to_what_may_be_asked_for():
    assert Servers(answers(pine=(302, "/new"), new=LONG), 0).page(URL)["url"] == URL
    for to in ("https://www.michigan.gov/dnr", "http://127.0.0.1/", "file:///etc/passwd"):
        ask = answers(pine=(302, to))
        assert "leads to" in Servers(ask, 0).page(URL)["error"] and to not in ask.asked
    assert "from one address to the next" in Servers(answers(pine=(302, "/pine")), 0).page(URL)["error"]
    assert "robots.txt" in Servers(answers(robots_txt="User-agent: *\nDisallow: /new", pine=(302, "/new"), new=LONG), 0).page(URL)["error"]


def test_a_page_without_words_or_with_an_error_says_so():
    assert Servers(answers(pine="<p>Loading"), 0).page(URL) == {"url": URL, "error": "only 7 letters"}
    assert Servers(answers(), 0).page(URL) == {"url": URL, "error": "HTTP 404"}
    broken = Servers(answers(pine="%PDF-1.4 nothing"), 0).page(URL)
    assert broken["error"]


# What is due


@pytest.fixture
def out(tmp_path):
    """A build with two places, one of them in two regions."""
    for region, some in {"east": [PLACE], "west": [PLACE | {"hikes": ["oak"]}, PLACE | {"id": "way/8", "name": "Elm Park", "hikes": ["elm"]}]}.items():
        (tmp_path / "out" / region).mkdir(parents=True)
        (tmp_path / "out" / region / "places.json").write_text(json.dumps(some))
    return tmp_path / "out"


def test_which_places_are_due(out):
    all_ = wanted(out)
    assert list(all_) == ["way/7", "way/8"] and all_["way/7"]["hikes"] == ["pine", "oak"]
    assert unknown(all_, {}, TODAY) == ["way/7", "way/8"] and due(all_, {}, TODAY) == []
    assert due(all_, {"way/7": known()}, TODAY) == ["way/7"] and unknown(all_, {"way/7": known()}, TODAY) == ["way/8"]
    waits = known(next="2027-01-03", read="2026-12-30")
    assert due(all_, {"way/7": waits}, TODAY) == [] and due(all_, {"way/7": waits | {"version": 0}}, TODAY) == ["way/7"]
    old = known(found="2025-12-30")
    assert unknown(all_, {"way/7": old, "way/8": known()}, TODAY) == ["way/7"] and due(all_, {"way/7": old, "way/8": known()}, TODAY) == ["way/8"]
    assert unknown(all_, {"way/7": known(pages=[]), "way/8": known(pages=[], next="2027-05-01")}, TODAY) == ["way/7"]
    assert later(TODAY, 7) == "2027-01-09" and "2027-02-01" <= later(TODAY, 30, "way/7") <= "2027-02-06"


# What two readings come to


def test_what_two_readings_agree_on():
    facts, asks = settle(FULL, FULL, TEXTS, TODAY)
    assert facts == [
        {"kind": "walkers", "rule": "open", "quotes": [OPEN], "url": URL, "parts": [], "but": None},
        {"kind": "dogs", "rule": "on a leash", "quotes": [LEASH], "url": RULES_URL, "parts": [], "but": None},
        {"kind": "fees", "rule": "each car pays", "quotes": [FEE], "url": RULES_URL, "parts": [], "but": None},
        {"kind": "hours", "rule": None, "quotes": [HOURS], "url": URL, "parts": [], "but": None},
    ]
    assert asks == []


@pytest.mark.parametrize(
    "dogs",
    [
        *([], [entry(LEASH, 2, "no")], [entry(LEASH, 2, "on a leash", everywhere=False)]),
        [entry(LEASH, 2, "on a leash"), entry("No dogs on the beach.", 2, "no")],
    ],
)
def test_what_only_one_reading_says_of_the_whole_place_is_not_told(dogs):
    for one, two in ((FULL, FULL | {"dogs": dogs}), (FULL | {"dogs": dogs}, FULL)):
        assert [f["kind"] for f in settle(one, two, TEXTS, TODAY)[0]] == ["walkers", "fees", "hours"]


def test_another_rule_in_a_part_is_told_of():
    beach = FULL | {"dogs": [*FULL["dogs"], entry("No dogs on the beach.", 2, "no", everywhere=False)]}
    assert [(f["parts"], f["but"]) for f in settle(FULL, beach, TEXTS, TODAY)[0]] == [([], None), (["no"], None), ([], None), ([], None)]
    assert settle(beach, beach, TEXTS, TODAY)[0][1]["but"] == {"quote": "No dogs on the beach.", "url": RULES_URL}
    both = FULL | {"dogs": [entry(LEASH, 2, "on a leash", False), entry("No dogs on the beach.", 2, "no", False)]}
    assert "dogs" not in [f["kind"] for f in settle(both, both, TEXTS, TODAY)[0]]


def test_both_readings_have_to_take_the_same_words_for_where_dogs_are_not_allowed():
    """Only the same words count: "no dogs on the beach" is more than "no dogs on the beach boardwalk". A quote on the page of the rule comes first, else its own address goes with it."""
    trails, beach, more = ([*FULL["dogs"], entry(quote, page, "no", False)] for page, quote in ((1, "No dogs on nature trails."), (2, "No dogs on the beach."), (2, "No dogs on the beach. Dogs are prohibited on the boardwalk.")))

    def but(one, two):
        [found] = [f for f in settle(FULL | {"dogs": one}, FULL | {"dogs": two}, TEXTS, TODAY)[0] if f["kind"] == "dogs"]
        assert found["parts"] == ["no"]
        return found["but"]

    assert but(beach, beach) == {"quote": "No dogs on the beach.", "url": RULES_URL} and but(beach, more) is but(more, beach) is None
    assert but(trails, trails) == {"quote": "No dogs on nature trails.", "url": URL} and but([*trails, beach[-1]], [*beach, trails[-1]])["url"] == RULES_URL
    assert but(trails, beach) is None  # each of them only one has found


def test_a_quote_has_to_be_on_its_page_and_the_page_official():
    for wrong in (entry("Dogs must be on a leash!", 2, "on a leash"), entry(LEASH, 1, "on a leash"), entry(LEASH, 3, "on a leash"), entry("Dogs", 2, "no")):
        with pytest.raises(Unclear):
            checked(answer(dogs=[wrong]), TEXTS)
    assert checked(answer(official=[1], dogs=[entry(LEASH, 2, "on a leash")]), TEXTS)["dogs"] == []
    assert checked(answer(dogs=[entry("Dogs must be on a leash,", 2, "on a leash")]), [TEXTS[0], TEXTS[1] | {"text": "Dogs must be on a leash, always."}])["dogs"][0]["quote"] == LEASH[:-1]
    assert read(TEXTS, in_turn(answer(dogs=[entry("made up here", 2, "no")]), FULL, FULL), TODAY)[0]
    with pytest.raises(Unclear):
        read(TEXTS, lambda: answer(dogs=[entry("made up here", 2, "no")]), TODAY)


@pytest.mark.parametrize(
    ("rule", "quote", "good"),
    [
        *(("no", "Dogs, horses and other pets are prohibited.", True), ("no", "Bring your dog to the beach.", False), ("no", "Bicycles are not allowed.", False)),
        *(("no", "Pets aren't permitted here.", True), ("on a leash", "Pets allowed on a leash.", True), ("on a leash", "Dogs are welcome.", False), ("allowed", "Dogs are welcome.", True)),
        *(("allowed", "People walking dogs will enjoy it.", False), ("allowed", "Bikes are welcome.", False)),
        *(("without a leash", "Keep your dog under control (use a leash if needed).", False), ("without a leash", "Dogs may be off-leash.", True)),
        *(("free", "Parks are free to enter.", True), ("free", "No entrance fee or parking permit are required.", True), ("free", "Open to the public.", False)),
        *(("each car pays", "Park Fees: $10 Daily Vehicle Pass", True), ("each person pays", "Bring your family.", False)),
        *(("not open", "The preserve is closed to the public.", True), ("not open", "Hike our trails.", False), ("members only", "For members of the club only.", True)),
        *(("hours", "Open Dawn to Dusk.", True), ("hours", "Open every day.", False), ("hours", "Hours: 8AM-10PM", True)),
        *(("no", "No dogs. Call Sam Example.", False), ("no", "No dogs, 906-555-0100", False), ("no", "No dogs, see www.example.org", False), ("no", "No dogs " + "a" * 240, False)),
        ("no", "No dogs\x07 here.", False),
    ],
)
def test_a_quote_speaks_of_its_rule_and_of_nobody_to_call(rule, quote, good):
    assert quotable(rule, quote) is good


@pytest.mark.parametrize(
    ("quote", "told"),
    [
        *(("Pets are not allowed on trails, beaches, or lakes within the wilderness zone.", False), ("Pets are not permitted on nature trails.", False), ("No dogs in the picnic area.", False)),
        *(("Pets are not permitted on our trails.", True), ("Dogs are prohibited at Pine Park.", True), ("No Pets (Except Pine Trail)", True), ("Pets are not permitted anywhere on our property.", True)),
    ],
)
def test_a_rule_that_names_a_part_is_never_told_for_the_whole_place(quote, told):
    """Both readings took the first one, about a wilderness in Pictured Rocks, for a rule of the whole park."""
    both = answer(dogs=[entry(quote, rule="no")])
    assert bool(settle(both, both, TEXTS, TODAY)[0]) is told


def test_a_rule_that_only_holds_for_now_is_not_told():
    both = answer(walkers=[entry("The park is open currently from 8 a.m.", rule="open")], dogs=[entry("Dogs are not allowed until further notice.", rule="no")])
    assert settle(both, both, TEXTS, TODAY)[0] == []


def hours_of(one, two=None):
    quotes = [[q if isinstance(q, tuple) else (1, q) for q in some] for some in (one, two or one)]
    given = [answer(hours=[entry(q, page) for page, q in some]) for some in quotes]
    texts = [{"url": t["url"], "text": "\n".join(q for some in quotes for p, q in some if p == i)} for i, t in enumerate(TEXTS, 1)]
    return next((f["quotes"] for f in settle(*given, texts, TODAY)[0]), None)


def test_hours_are_told_in_the_words_of_the_page():
    assert hours_of(["8 a.m. to dusk"], ["Park hours: 8 a.m. to dusk"]) == ["Park hours: 8 a.m. to dusk"]
    assert hours_of(["Summer 7 a.m. - 10 p.m.", "Winter 7 a.m. - 8 p.m."]) == ["Summer 7 a.m. - 10 p.m.", "Winter 7 a.m. - 8 p.m."]
    assert hours_of(["Hours: 7 a.m. - 8 p.m.", "April to October: 6 a.m. - 10 p.m. | November to March: 7 a.m. - 8 p.m."]) == ["April to October: 6 a.m. - 10 p.m. | November to March: 7 a.m. - 8 p.m."]
    assert hours_of(["Open 7:00 a.m. - 8:00 p.m.", (2, "Hours: 7 a.m. - 8 p.m.")]) == ["Open 7:00 a.m. - 8:00 p.m."]


@pytest.mark.parametrize(
    "quotes",
    [
        *(["The park is open currently from 8 a.m. - 5:30 p.m."], ["Open January 1, 2027 from 9 a.m. to 5 p.m."], ["Open 7 a.m. - 8 p.m.", "Gates: 9 a.m. - 5 p.m."]),
        *(["Dawn to dusk", (2, "6 a.m. - 10 p.m.")], ["Every day"], ["8 a.m. to 9 p.m. in the picnic area"]),
    ],
)
def test_hours_that_nobody_can_be_sure_of_are_not_told(quotes):
    assert hours_of(quotes) is None


def test_hours_that_only_one_reading_took_are_not_told():
    assert hours_of(["Dawn to dusk"], ["8 a.m. to 9 p.m."]) is None


def test_a_closure_is_a_question_and_never_a_remark():
    shut = FULL | {"closures": [entry(CLOSED, what="bridge")]}
    facts, asks = settle(shut, shut, TEXTS, TODAY)
    assert len(facts) == 4 and asks == [f"It may be closed: {CLOSED} ({URL})"]
    assert settle(shut, FULL, TEXTS, TODAY)[1] == []
    old = FULL | {"closures": [entry("In 1992 the preserve was closed.", what="all")]}
    assert settle(old, old, TEXTS, TODAY)[1] == []
    call = FULL | {"closures": [entry("The bridge is closed. Contact Sam Example.", what="bridge")]}
    assert "Example" not in settle(call, call, TEXTS, TODAY)[1][0]
    golf = FULL | {"closures": [entry("The golf course beside the trail is closed.", what="golf")]}
    assert settle(golf, golf, TEXTS, TODAY)[1] == []


def test_a_place_that_is_closed_for_a_while_is_never_told_as_its_rule():
    quote = "The entire preserve is closed for bridge repairs."
    for rule in ("not open", "with permission"):
        shut = answer(walkers=[entry(quote, rule=rule)], closures=[entry(quote, what="all")])
        facts, asks = settle(shut, shut, [{"url": URL, "text": quote}], TODAY)
        assert facts == [] and asks == [f"It is {rule}: {quote} ({URL})", f"It may be closed: {quote} ({URL})"]
    for words in ("The preserve is closed on weekdays.", "The preserve is not open on weekdays.", "It isn't always open."):
        week = answer(walkers=[entry(f"{words} Entry on weekends is by permission only.", rule="with permission")])
        facts, [question] = settle(week, week, TEXTS, TODAY)
        assert facts == [] and question.startswith(f"It is with permission: {words}")
    always = answer(walkers=[entry("The preserve is not open to the public.", rule="not open")])
    facts, [question] = settle(always, always, TEXTS, TODAY)
    assert facts == [] and question.startswith("It is not open: ")
    half = answer(walkers=[entry("Our trails are open. The bridge is closed until May.", rule="open")])
    assert settle(half, half, TEXTS, TODAY)[0] == []


@pytest.mark.parametrize("number", ["906-555-0100", "9065550100", "(906) 555-0100", "906.555.0100", "906 555 0100", "906\u2013555\u20130100", "555-0100", "5550100", "555 0100"])
def test_no_telephone_number_is_written_down(number):
    shut = FULL | {"closures": [entry(f"The bridge is closed. Updates at {number}.", what="bridge")]}
    assert settle(shut, shut, TEXTS, TODAY)[1] == [f"It may be closed: The bridge is closed. Updates at [number]. ({URL})"]
    assert not quotable("no", f"No dogs. Rules at {number}.") and quotable("hours", "Open 2026-2027 from 8:00 a.m. to 10:00 p.m., 1,200 acres")


def test_a_place_that_is_not_for_everybody_is_told_and_asked_about():
    texts = [{"url": URL, "text": "The trails are open to members only."}]
    members = answer(walkers=[entry("The trails are open to members only.", rule="members only")])
    facts, [question] = settle(members, members, texts, TODAY)
    assert facts[0]["rule"] == "members only" and question.startswith("It is members only: ")


# From one run to the next


def fact(**more):
    return {"kind": "dogs", "rule": "on a leash", "quotes": [LEASH], "url": RULES_URL, "parts": [], "but": None} | more


def nobody(*_):
    raise AssertionError("nobody has to read this")


def test_nothing_is_read_while_every_quote_is_still_there():
    before = known(facts=[fact()], read="2026-12-01", checked="2026-12-01")
    after = look(PLACE, before, TEXTS, nobody, TODAY)
    assert after["checked"] == "2027-01-02" and after["read"] == "2026-12-01" and after["facts"] == [fact()] and after["next"] > "2027-01-31"


def test_when_a_quote_is_gone_its_rule_is_too_and_all_is_read_anew():
    before = known(facts=[fact(quotes=["Dogs may run free."]), fact(kind="hours", rule=None, quotes=[HOURS], url=URL)], read="2026-12-01", checked="2026-12-01")
    after = look(PLACE, before, TEXTS, in_turn(FULL, FULL), TODAY)
    assert [f["rule"] for f in after["facts"]] == ["open", "on a leash", "each car pays", None] and after["read"] == after["checked"] == "2027-01-02"
    after = look(PLACE, before, TEXTS, lambda _: answer(dogs=[entry("made up here", 2, "no")]), TODAY)
    assert [f["kind"] for f in after["facts"]] == ["hours"] and after["read"] == "" and after["next"] > "2027-01-02"


def test_it_is_all_read_anew_after_a_year_or_when_the_ai_is_asked_something_else():
    for old in ({"read": "2026-01-01"}, {"version": 0, "read": "2026-12-01"}, {"read": ""}):
        after = look(PLACE, known(facts=[fact()], checked="2026-12-01", **old), TEXTS, in_turn(FULL, FULL), TODAY)
        assert len(after["facts"]) == 4 and after["version"] == pages.VERSION


def test_a_page_that_does_not_answer_is_asked_for_again_and_searched_for_after_a_while():
    down = [TEXTS[0], {"url": RULES_URL, "error": "HTTP 503"}]
    after = look(PLACE, known(facts=[fact()], read="2026-12-01", checked="2026-12-01"), down, nobody, TODAY)
    assert after["facts"] == [fact()] and after["checked"] == "2026-12-01" and after["next"] == "2027-01-09"
    after = look(PLACE, known(facts=[fact()], read="2026-10-01", checked="2026-10-01"), down, nobody, TODAY)
    assert after["facts"] == [] == after["pages"] and unknown({"way/7": PLACE}, {"way/7": after}, TODAY) == ["way/7"]
    after = look(PLACE, known(), [{"url": URL, "error": "HTTP 403"}], nobody, TODAY)
    assert after["next"] > "2027-06-30" and after["read"] == ""


def test_a_run_reads_what_was_loaded_and_searches_for_the_next(out, monkeypatch):
    kept, state = [], {"format": 1, "spent": {}, "places": {"way/7": known()}}
    monkeypatch.setattr(page_reader, "_reading", lambda place, texts, key, purse: json.loads(json.dumps(FULL)))
    monkeypatch.setattr(page_reader, "reply_to", lambda *_: {"right_place": True, "pages": ["https://elm.example.org/a", "https://www.alltrails.com/x", "https://elm.example.org/a"]})
    purse = Purse(state["spent"], "2027-01", lambda: kept.append(len(state["places"])), page_reader.LIMIT)
    assert run(wanted(out), state, [{"id": "way/7", "pages": TEXTS}, {"id": "way/9", "pages": TEXTS}], "sk", purse, TODAY) == (1, 1, 0)
    pine, elm = state["places"]["way/7"], state["places"]["way/8"]
    assert pine["name"] == "Pine Park" and len(pine["facts"]) == 4 and pine["model"] == reader.MODEL and kept == [1, 2]
    assert elm["pages"] == ["https://elm.example.org/a"] and elm["facts"] == [] and due(wanted(out), state["places"], TODAY) == ["way/8"]


def test_nobody_searches_before_the_month_whose_money_it_is(out):
    state = {"format": 1, "spent": {}, "places": {}}
    assert run(wanted(out), state, [], "sk", Purse({}, "2026-12"), date(2026, 12, 31)) == (0, 0, 0) and not state["places"]


def test_a_rule_is_gone_with_its_quote_also_when_nothing_can_be_read(out, monkeypatch, capsys):
    before = known(facts=[fact(quotes=["Dogs may run free."])], read="2026-12-01", checked="2026-12-01")
    state = {"format": 1, "spent": {}, "places": {"way/7": before, "way/8": known(next="2027-02-01")}}

    def fails(*_):
        raise RuntimeError("the server of the model answered 500")

    monkeypatch.setattr(page_reader, "_reading", fails)
    assert run(wanted(out), state, [{"id": "way/7", "pages": TEXTS}], "sk", Purse({}, "2027-01"), TODAY) == (0, 0, 1)
    assert state["places"]["way/7"]["facts"] == [] and due(wanted(out), state["places"], TODAY) == ["way/7"]
    assert "::warning title=The pages of a place were not read::way/7" in capsys.readouterr().out


def test_a_rule_is_gone_with_the_quote_of_its_exception():
    beach = fact(parts=["no"], but={"quote": "No dogs on the beach.", "url": RULES_URL})
    assert page_reader.without_gone(known(facts=[beach]), TEXTS)["facts"] == [beach]
    assert page_reader.without_gone(known(facts=[beach]), [TEXTS[0], TEXTS[1] | {"text": LEASH}])["facts"] == []
    assert page_reader.without_gone(known(facts=[beach | {"but": beach["but"] | {"url": URL}}]), TEXTS)["facts"] == []


def test_the_website_in_openstreetmap_is_taken_when_a_search_finds_none(monkeypatch):
    monkeypatch.setattr(page_reader, "reply_to", lambda *_: {"right_place": False, "pages": ["https://other.example.org/"]})
    assert page_reader._search(PLACE | {"website": "www.example.org/pine"}, "sk", None) == ["https://www.example.org/pine"]
    assert page_reader._search(PLACE | {"website": "https://www.michigan.gov/x"}, "sk", None) == [] == page_reader._search(PLACE, "sk", None)


def test_a_search_is_paid_for_with_its_results(monkeypatch):
    sent, spent = [], {}
    output = [{"type": "web_search_call"}, {"type": "web_search_call"}, {"type": "message", "content": [{"type": "output_text", "text": '{"right_place": true, "pages": []}'}]}]

    def send(request):
        sent.append((json.loads(request.data), spent["2027-01"]))
        return {"status": "completed", "usage": {"input_tokens": 10_000, "output_tokens": 100}, "output": output}

    monkeypatch.setattr(reader, "_send", send)
    page_reader._search(PLACE, "sk", Purse(spent, "2027-01"))
    [(asked, held)] = sent
    assert asked["store"] is False and asked["model"] == reader.MODEL and asked["max_tool_calls"] == 5 and held > 0.45
    assert spent["2027-01"] == pytest.approx(0.02 + 0.02 + 0.001)


def test_both_readers_together_stay_within_a_hundred_dollars():
    assert reader.LIMIT + page_reader.LIMIT == 100


def test_a_run_that_is_lost_with_its_machine_stays_paid_for(out, tmp_path, monkeypatch):
    path, now = tmp_path / "pages.json", f"{datetime.now(UTC):%Y-%m}"
    spent = lambda: json.loads(path.read_text())["spent"]  # noqa: E731
    path.write_text(json.dumps({"format": 1, "spent": {now: 65.0}, "places": {}}))
    assert page_reader.main("reserve", out, path) == 0 and spent() == {now: 75.0}
    lost = path.read_bytes()  # this copy is kept before the key is there
    monkeypatch.setattr(page_reader, "BEGIN", date.max)
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    (tmp_path / "loaded").mkdir()
    assert page_reader.main("read", out, path, tmp_path / "loaded") == 0 and spent() == {now: 65.0}
    assert "held" not in json.loads(path.read_text())
    path.write_bytes(lost)
    assert page_reader.main("reserve", out, path) == 0 and spent() == {now: 80.0}
    assert page_reader.main("read", out, path, tmp_path / "loaded") == 0 and spent() == {now: 75.0}


def test_the_steps_from_the_build_to_the_file(out, tmp_path, monkeypatch, capsys):
    path, folder = tmp_path / "pages.json", tmp_path / "loaded"

    def get(url, **_):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(sources, "get", get)
    monkeypatch.setattr(page_reader, "BEGIN", date.min)
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    monkeypatch.setattr(page_reader, "reply_to", lambda *_: {"right_place": True, "pages": [URL, RULES_URL]})
    monkeypatch.setattr(page_reader, "_reading", lambda *_: json.loads(json.dumps(FULL)))
    monkeypatch.setattr(pages.Servers, "page", lambda self, url: next(t for t in TEXTS if t["url"] == url))
    assert pages.main(out, path, folder) == 0 and not list(folder.iterdir())
    assert page_reader.main("read", out, path, folder) == 0
    assert pages.main(out, path, folder) == 0 and {f.name for f in folder.iterdir()} == {"way-7.json", "way-8.json"}
    assert page_reader.main("read", out, path, folder) == 0
    state = json.loads(path.read_text())
    assert [len(p["facts"]) for p in state["places"].values()] == [4, 4] and "2 places looked at, 0 searched for, 0 failed, 0 to search for" in capsys.readouterr().out
    assert places._read(state)


def test_what_was_read_before_is_not_paid_for_twice_when_the_release_does_not_answer(tmp_path, monkeypatch):
    def get(url, **_):
        raise urllib.error.HTTPError(url, 502, "Bad Gateway", {}, None)

    monkeypatch.setattr(sources, "get", get)
    with pytest.raises(urllib.error.HTTPError):
        pages.start(tmp_path / "pages.json")
    assert not (tmp_path / "pages.json").exists()


def test_a_question_is_asked_once_and_cannot_call_anybody(out, tmp_path):
    odd = {"questions": ["Close `it` @somebody 906-555-0100\n# Title"]}
    text = questions(wanted(out), {}, {"way/7": odd, "way/8": {"questions": []}, "way/9": odd})
    assert "- `Close 'it' @somebody [number] # Title`" in text and text.count("###") == 1 and "`pine`, `oak`" in text
    assert questions(wanted(out), {"way/7": odd}, {"way/7": odd}) is None
    (tmp_path / "after").write_text(json.dumps({"places": {"way/7": odd}}))
    to = tmp_path / "questions.md"
    assert page_reader.main("questions", out, tmp_path / "after", tmp_path / "after", to) == 0 and not to.exists()
    assert page_reader.main("questions", out, tmp_path / "missing", tmp_path / "after", to) == 0 and to.exists()


# The remarks


def park(number, west, east, name="Pine Park", **tags):
    area = to_degrees(shapely.box(500_000 + west, 400_000, 500_000 + east, 401_000))
    return {"id": f"way/{number}", "tags": {"name": name, "leisure": "park", **tags}, "area": shapely.to_wkt(area, rounding_precision=8)}


def trail(west, east):
    return shapely.MultiLineString([[(500_000 + west, 400_500), (500_000 + east, 400_500)]])


def made(folder, facts=(), checked="2027-01-02", parks=None):
    state = {"format": 1, "spent": {}, "places": {"way/7": known(facts=list(facts), read="2026-12-30", checked=checked)}}
    (folder / "pages.json").write_text(json.dumps(state))
    return Places(folder, parks or [park(7, 0, 1000)], TODAY)


def test_the_remarks_have_our_words_an_address_and_a_day(tmp_path):
    some = [fact(kind="walkers", rule="open", quotes=[OPEN], url=URL), fact(parts=["without a leash"]), fact(kind="hours", rule=None, quotes=["Summer: 8 a.m. - 9 p.m.", "Winter: 8 a.m. - 5 p.m."], parts=["other"], url=URL)]
    some += [fact(kind="fees", rule="each car pays", quotes=[FEE])]
    found, day = made(tmp_path, some), "An AI read this on December 30, 2026"
    assert found.says(found.of(trail(100, 900))) == [
        f"Dogs must be on a leash in Pine Park. Other rules may hold in a part of it or for some visitors. {day}: {RULES_URL}",
        f"Cars pay $6 a day to get into Pine Park. {day}: {RULES_URL}",
        f"Hours of Pine Park: summer 8 am to 9 pm; winter 8 am to 5 pm. Other hours may hold in a part of it. {day}: {URL}",
        f"Pine Park is open to walkers. {day}: {URL}",
    ]
    assert len(found.says(found.of(trail(100, 900)), limited=True)) == 3  # a part of the trail is closed
    for parts, more in (([], []), (["with permission"], ["Pine Park is open to walkers"])):
        once = made(tmp_path, [fact(kind=k, rule=r, quotes=["Trails are open from dawn to dusk."], parts=p) for k, r, p in (("walkers", "open", parts), ("hours", None, []))])
        assert [x.split(". An AI")[0].split(". Other")[0] for x in once.says(once.of(trail(100, 900)))] == ["Hours of Pine Park: dawn to dusk", *more]
    assert found.says(None) == []


def test_a_remark_never_has_the_words_of_a_page(tmp_path):
    """Also when code cannot tell all that they say. Then it says less."""
    for kind, rules in (page_reader.RULES | {"hours": (None,)}).items():
        for rule in (r for r in rules if r != "not open"):
            for quote in ("Our merry meadow gives 9 joys, says $5 Joe", "Except on Mondays: dawn to dusk $6 daily"):
                found = made(tmp_path, [fact(kind=kind, rule=rule, quotes=[quote], but={"quote": f"{quote} no dogs on beaches", "url": URL})])
                [told] = found.says(found.of(trail(100, 900)))
                assert not re.search(r"merry|joy|Joe|Except|Monday|dawn|\$|beach|\"", told) and told.startswith(places.SAYS[kind, rule].format("Pine Park") + ". But dogs")


def test_where_a_leash_is_not_enough_the_remark_says_so(tmp_path):
    beach = {"quote": "No dogs on the beach.", "url": RULES_URL}
    for but, words in (
        (beach, "But dogs are not allowed on beaches there."),
        (beach | {"url": URL}, f"But dogs are not allowed on beaches there ({URL})."),
        (beach | {"quote": "No dogs on the beach in summer."}, "But dogs are not allowed everywhere there, and the page says where."),
        (None, "Other rules may hold in a part of it or for some visitors."),
    ):
        found = made(tmp_path, [fact(parts=["no", "without a leash"], but=but)])
        assert found.says(found.of(trail(100, 900)))[0].startswith(f"Dogs must be on a leash in Pine Park. {words} An AI")


@pytest.mark.parametrize(
    ("quotes", "told"),
    [
        (["Park Hours: 6 a.m. – 10 p.m."], "6 am to 10 pm"),
        (["PARK HOURS ARE FROM 6:00 AM TO 10:30 PM"], "6 am to 10:30 pm"),
        (["Open year-round, dawn-to-dark daily"], "dawn to dark"),
        (["Pine Marsh is open 7 days a week from sunrise until sunset."], "sunrise to sunset"),
        (["All Oak Township parks are open from dawn to dusk."], "dawn to dusk"),
        (["The grounds, trails, and viewing areas are open 24 hours a day, every day of the year."], "open 24 hours a day"),
        (["Parks are free to enter and are open from 8 a.m. to 8 p.m. or dusk, whichever comes first, every day."], "8 am to 8 pm, or to dusk if that is earlier"),
        (["Nov. 1st - March 31: 7am-8pm", "April 1 - October 31: Weekdays: 6 a.m. - 10 p.m. Weekends: 6 a.m. - 11 p.m."], "November 1 to March 31: 7 am to 8 pm; April 1 to October 31: weekdays 6 am to 10 pm, weekends 6 am to 11 pm"),
        (["Memorial Day through Labor Day 8 am - 9 pm"], "Memorial Day to Labor Day: 8 am to 9 pm"),
        (["Open October - April 8 am - 5 pm"], "October to April: 8 am to 5 pm"),
        (["Monday - Friday: 8 am - noon"], "Monday to Friday 8 am to noon"),
        (["The refuge is open daily from dawn to dusk for all approved outdoor activities."], "dawn to dusk, for approved activities"),
        (["Park open 24 hours a day for approved activities."], "open 24 hours a day, for approved activities"),
        # What is not all told would be wrong, so none of it is.
        (["Viewing areas are open 24 hours a day"], None),
        (["Day use area: 6 am - 10 pm"], None),
        (["Free daily from 8 am to 10 am"], None),
        (["Marsh Center: 8 am to 5 pm"], None),
        (["Open dawn to dusk except on holidays"], None),
        (["Closed from dusk to dawn"], None),
        (["The park is not open from dusk to dawn"], None),
        (["Trails 6 a.m. - 10 p.m., boat ramp 24 hours"], None),
        (["Open from 6 to 10 pm"], None),
        (["Open until dusk"], None),
        (["Hours: 6 a.m. - 10 p.m.*"], None),
        # A time that nobody can place, or two for the same days.
        (["7 am - 8 pm April 1 - October 31"], None),
        (["7 am - 8 pm April 1 - October 31, 9 am - 5 pm November 1 - March 31"], None),
        (["April 1 - October 31, November 1 - March 31: 7 am - 8 pm"], None),
        (["Saturday, Sunday: 7 am - 8 pm"], None),
        (["Summer: weekends"], None),
        (["7 am - 8 pm", "8 am - 8 pm"], None),
        (["7 am - 8 pm", "Winter: 8 am - 8 pm"], None),
        (["Summer: 7 am - 8 pm, weekends 8 am - 8 pm"], None),
        (["Summer: 7 am - 8 pm", "Summer: 8 am - 8 pm"], None),
        (["Summer: 7 am - 8 pm, 9 pm - 10 pm"], None),
    ],
)
def test_hours_in_our_own_words(quotes, told):
    assert places.hours(quotes, "Pine Marsh Preserve") == told


@pytest.mark.parametrize("quote", ["Spring Lake Park is open year-round from dawn to dusk.", "Spring Lake is open from dawn to dusk", "Park hours: dawn to dusk"])
def test_a_name_is_neither_a_season_nor_a_time(quote):
    assert places.hours([quote], "Spring Lake Park") == "dawn to dusk"
    assert places.hours([quote.replace("Spring", "Sunset")], "Sunset Lake Park") == "dawn to dusk"
    assert places.hours(["Spring: 8 am - 5 pm"], "Spring Lake Park") == "spring 8 am to 5 pm"


@pytest.mark.parametrize(
    ("quote", "told"),
    [
        ("Park Fees: $10 Daily or Annual Vehicle Pass", "$10"),
        ("Daily Permits are $6.00 per vehicle", "$6"),
        ("$7.50 per car per day", "$7.50"),
        ("Park Fees: $10 Daily Vehicle or Boat Pass OR Annual Passes", "$10"),
        ("Daily vehicle pass: $9", "$9"),
        ("Daily vehicle passes or $35 annual vehicle passes.", None),
        ("Daily $35 annual pass", None),
        ("Annual vehicle pass $35, daily pass", None),
        ("Boat permit: $5 daily", None),
        ("Annual vehicle pass: $35. Daily passes at the park entrance.", None),
        ("Annual vehicle pass: $35. Daily.", None),
        ("Daily passes at the park entrance. Annual pass: $35", None),
        ("Daily vehicle pass. $35 annual", None),
        ("Daily fee. Annual: $35", None),
        ("Vehicle passes are $35. Each day", None),
        ("Entrance fee is $5 per vehicle per day.", "$5"),
        ("The daily vehicle fee is $8.", "$8"),
        ("Daily admission: $5.", None),
        ("Daily admission: $5 or annual vehicle pass.", None),
        ("$5 per day or annual vehicle pass", None),
        ("$5 daily admission or annual vehicle pass", None),
        ("$5 daily or annual pass", None),
        ("Admission $5 daily or annual vehicle pass", None),
        ("Daily vehicle fee: $5 or annual pass", "$5"),
        ("Park fees: $5 daily", None),
        ("Daily or annual vehicle passes: $35", None),
        ("Vehicles daily annual: $35", None),
        ("Vehicle permit: $30", None),
        ("Private Vehicle $25.00 This pass is for seven days", None),
        ("$5 daily, $30 annual", None),
        ("Residents: $5 daily", None),
        ("$5 daily per vehicle on weekends", None),
        ("$1,000 daily per vehicle", None),
    ],
)
def test_what_a_car_pays_for_a_day(quote, told):
    assert places.price(quote) == told


@pytest.mark.parametrize(
    ("quote", "told"),
    [
        ("Pets are not permitted in the nature and farm areas, on beaches or in buildings at any time.", "in nature and farm areas, on beaches or in buildings"),
        ("Pets, bicycles and running are not permitted on the nature trails.", "on nature trails"),
        ("No pets in or on play areas, play equipment or sports fields", "on playgrounds or on sports fields"),
        ("Dogs are prohibited in the swimming area", "in swimming areas"),
        # Code does not know all of what these say.
        ("Pets are not allowed on trails, beaches, or lakes within the wilderness zone.", None),
        ("No dogs on beaches except in winter", None),
        ("No pets within 20’ of athletic fields during events.", None),
        ("Dogs are allowed on beaches, not in buildings", None),
        ("Dogs are allowed on beaches. No dogs in buildings", None),
        ("No dogs on beaches, allowed in buildings", None),
        ("No dogs on beaches. Dogs are not allowed in buildings", None),
        ("No dogs running on beaches", None),
        ("Dogs are not permitted in picnic shelters on the beach.", None),
        ("Dogs on the beach are not allowed in buildings", None),
        ("No dogs in buildings, beaches are for dogs", None),
        ("No dogs in buildings. Dogs on beaches", None),
        ("No dogs in the park on beaches", None),
        ("Dogs are not permitted in picnic shelters or on the beach.", "in picnic shelters or on beaches"),
        ("No dogs", None),
    ],
)
def test_where_dogs_are_barred(quote, told):
    assert places.barred(quote) == told


def test_every_rule_has_words():
    assert set(places.SAYS) == {(kind, rule) for kind, rules in page_reader.RULES.items() for rule in rules} - {("walkers", "not open")} | {("hours", None)}
    assert set(page_reader.SPEAKS) == {rule for rules in page_reader.RULES.values() for rule in rules} | {"hours"}


def test_a_trail_belongs_to_the_smallest_place_that_has_half_of_it(tmp_path):
    found = made(tmp_path, parks=[park(1, 0, 5000, "Oak"), park(2, 0, 1000, "Pine"), park(3, 0, 300, "Elm"), park(4, 0, 900, "Shut", access="private")])
    assert found.of(trail(100, 900))["id"] == "way/2" and found.of(trail(700, 1900))["id"] == "way/1" and found.of(trail(4900, 9000)) is None
    assert Places(tmp_path, [], TODAY).of(trail(0, 1)) is None


def test_what_nobody_has_looked_at_for_long_is_not_told(tmp_path):
    assert made(tmp_path, [fact()], later(TODAY, -LAPSED)).known and not made(tmp_path, [fact()], later(TODAY, -LAPSED - 1)).known


@pytest.mark.parametrize("wrong", [fact(rule="maybe"), fact(quotes=[]), fact(quotes=["a\nb"]), fact(but=["a\nb"]), fact(url="javascript:x"), {"kind": "dogs"}])
def test_a_file_that_looks_wrong_counts_for_nothing(tmp_path, wrong, capsys):
    assert made(tmp_path, [wrong]).known == {} and "Going on without what was read on official pages" in capsys.readouterr().out


def test_the_last_copy_counts_when_the_new_one_fails(tmp_path, monkeypatch):
    made(tmp_path, [fact()])
    before = (tmp_path / "pages.json").read_bytes()
    for body in (b"<html>", b'{"format": 2, "places": {}}', b'{"format": 1, "places": {"way/7": {"facts": [{}]}}}'):
        monkeypatch.setattr(sources, "get", lambda url, body=body, **_: body)
        with pytest.raises((ValueError, KeyError)):
            places.fetch(tmp_path)
        assert (tmp_path / "pages.json").read_bytes() == before
    monkeypatch.setattr(sources, "get", lambda url, **_: b'{"format": 1, "places": {}}')
    places.fetch(tmp_path)
    assert Places(tmp_path, [], TODAY).known == {}


def test_the_land_of_the_state_and_the_forest_service_is_left_alone():
    for tags in ({"name": "Pine", "operator": "Michigan Department of Natural Resources"}, {"name": "Pine State Park"}, {"name": "Hiawatha National Forest"}, {"name": "Sylvania Wilderness"}, {"name": "Pine", "website": "https://www.michigan.gov/x"}):
        assert refuses(tags)
    for tags in ({"name": "Pine Park", "operator": "Oak County"}, {"name": "Pine Recreation Area", "operator": "Oak Township"}, {"name": "Pine Lakeshore", "operator": "National Park Service"}):
        assert not refuses(tags)


def test_the_places_for_the_ai():
    pine, forest = park(7, 0, 1, "Pine Park (Federal Unit)", operator="Oak County", dog="no"), park(8, 0, 1, "Pine State Forest")
    hikes = [{"id": i, "name": i.upper(), "place": where, "trail_miles": n, "_place": p} for i, where, n, p in (("a", "Oak County", 1, pine), ("b", "Elm County", 3, pine), ("c", "Oak County", 2, pine), ("d", "Oak County", 2, forest), ("e", "Oak County", 2, None))]
    assert listed([*hikes, {"id": "f"}]) == [{"id": "way/7", "name": "Pine Park", "area": "Oak County", "trail": "B", "operator": "Oak County", "hikes": ["a", "b", "c"]}]


def test_the_daily_check_loads_pages_without_the_key():
    daily = (ROOT / ".github/workflows/daily.yml").read_text()
    jobs = dict(re.findall(r"^  (\w+):\n(.*?)(?=^  \w+:\n|\Z)", daily.split("\njobs:\n")[1], re.M | re.S))
    assert "trailgood.pages out pages.json loaded" in jobs["load_places"] and "secrets" not in jobs["load_places"] and "write" not in jobs["load_places"].split("steps:")[0]
    assert "pip install" not in jobs["read_places"] and ".cache/pages.json" in jobs["build"]
    assert all("github.event_name != 'pull_request' && github.ref == 'refs/heads/main'" in jobs[name] for name in ("load_places", "read_places", "publish_places"))
