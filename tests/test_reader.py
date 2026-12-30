"""What an AI reads in the papers of timber sales, without an AI and without the network."""

import io
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
import shapely

from trailgood import papers, reader, sources, timber
from trailgood.papers import DAYS, between, own_part, periods, units_of, unread, wanted
from trailgood.reader import Purse, Spent, Unclear, agreed, ask, overlooked, questions, read, understood

ROOT = Path(__file__).parent.parent
RULE = "Within Payment Unit(s) 1-2, cutting, skidding, and hauling are not permitted during the period of April 15 to July 15."
LOOSE = "Within Payment Unit(s) 3, unless changed by written agreement, cutting and skidding are not permitted during the period of April 15 to July 15."
SIGN = "The Purchaser is responsible for posting and maintaining caution signs on the Pine Pathway prior to beginning operations."
END = "Operations on the contract issued will terminate on 06/30/2028."
TEXT = f"PAYMENT UNIT NUMBER PERCENT OF TOTAL SALE VALUE 1 40.0% 2 40.0 % 3 20.0% TOTAL {RULE} {LOOSE} {SIGN} {END} The pathway may be closed for a while."
SALE = {"sale": "32-003-24", "name": "Pine", "proposal": 7, "ends": "2028-06-30", "paper": "aa", "hikes": ["pine"]}


def season(quote=RULE, units=(1, 2), rule="not_allowed", first="04-15", last="07-15", work=("cutting",), **more):
    fixed = {"everywhere": True, "always": True, "can_change": False}
    return {"rule": rule, "first": first, "last": last, "work": list(work), "units": list(units), **fixed, **more, "quote": quote}


def answer(*seasons, weekdays=(), signs=(), closings=()):
    ends = [{"date": "2028-06-30", "quote": END}]
    return {"ends": ends, "seasons": list(seasons), "weekdays": list(weekdays), "signs": list(signs), "closings": list(closings)}


FULL = answer(season(), season(LOOSE, [3], can_change=True), signs=[{"trail": "Pine Pathway", "users": reader.SIGNS[0], "quote": SIGN}])


def in_turn(*answers):
    left = list(answers)
    return lambda text: left.pop(0)


def test_a_period_can_go_on_over_new_year():
    assert between("12-30", "01-02") == {"12-30", "12-31", "01-01", "01-02"}
    assert periods(between("12-30", "01-02") | between("04-15", "04-15")) == [["04-15", "04-15"], ["12-30", "01-02"]]
    assert periods(set()) == [] and periods(set(DAYS)) == [["01-01", "12-31"]]


def test_the_part_for_the_ai_has_nobody_to_call():
    text = "For more call Pat Pine at 906-555-0100 TIMBER SALE INFORMATION Pine (32-003-24) call (906) 555-0100 now Page 2 of 9 Units"
    assert own_part(text) == "Pine (32-003-24) call [number] now Units"
    with pytest.raises(ValueError, match="no part about the sale"):
        own_part("another paper")
    assert units_of(TEXT) == [1, 2, 3] and units_of("none") == [0]


def test_two_readings_that_come_to_the_same_count():
    found = read(SALE, TEXT, in_turn(FULL, FULL))
    fixed, loose = [[["04-15", "07-15"]], []], [[], [["04-15", "07-15"]]]
    assert found["closed_days"] == [fixed, fixed, loose] and found["signs"] is True and found["weekdays"] is False
    assert found["quotes"] == [RULE, LOOSE, SIGN] and found["questions"] == []


def test_two_readings_in_other_words_come_to_the_same_but_for_a_day_at_each_end():
    """The rest of the year is what "only from ... to ..." leaves. A day is fixed only when both say so."""
    only = answer(season(rule="only_allowed", first="07-15", last="04-15", can_change=True), season(LOOSE, [3]), signs=FULL["signs"])
    found = read(SALE, TEXT, in_turn(FULL, only))
    assert found["closed_days"] == [[[], [["04-16", "07-14"]]]] * 2 + [[[], [["04-15", "07-15"]]]] and not found["questions"]


@pytest.mark.parametrize("other", [answer(season()), answer(season(), season(LOOSE, [3], last="07-13")), answer(season(first=""), season(LOOSE, [3]))])
def test_two_readings_that_differ_are_a_question_and_nothing_else(other):
    found = read(SALE, TEXT, in_turn(FULL, other | {"signs": FULL["signs"]}))
    assert found["closed_days"] is None and found["signs"] is True and RULE not in found["quotes"]
    [question] = found["questions"]
    assert question.startswith("The two readings do not settle the months without cutting. One: not allowed from 04-15 to 07-15: cutting; units 1, 2; ")
    assert "Two: " in question and "can be changed" in question


def test_a_rule_with_several_periods_allows_all_of_them():
    """Limited to 07/15 to 09/14 and 12/01 to 03/31: only the rest of the year is closed."""
    both = [season(rule="only_allowed", first="07-15", last="09-14", units=[]), season(rule="only_allowed", first="12-01", last="03-31", units=[])]
    [(firm, days), *_] = understood(answer(*both), TEXT)["closed_days"]
    assert firm == days and periods(days) == [["04-01", "07-14"], ["09-15", "11-30"]]
    more = season(first="04-15", last="10-31", units=[])
    assert periods(understood(answer(*both, more), TEXT)["closed_days"][0][0]) == [["04-01", "11-30"]]
    assert understood(answer(*both, season(first="06-01", last="05-31", units=[])), TEXT)["closed_days"] is None  # no day is left


def test_a_rule_without_days_says_nothing_of_any_day():
    """Limited to July 1 to September 30 or when the ground is frozen: nobody can tell on which days it is not."""
    frozen = season(rule="only_allowed", first="", last="", units=[])
    summer = season(rule="only_allowed", first="07-01", last="09-30", units=[])
    assert understood(answer(frozen, summer), TEXT)["closed_days"] == [(set(), set())] * 3
    for depends in ({"always": False}, {"everywhere": False}, {"can_change": True}):  # it allows more all the same
        assert understood(answer(frozen | depends, summer), TEXT)["closed_days"] == [(set(), set())] * 3
        [(firm, days), *_] = understood(answer(summer, frozen | depends | {"first": "12-01", "last": "03-31"}), TEXT)["closed_days"]
        assert firm == days and periods(days) == [["04-01", "06-30"], ["10-01", "11-30"]]
    spring = between("04-15", "07-15")
    assert understood(answer(frozen, season(units=[2])), TEXT)["closed_days"] == [(set(), set()), (spring, spring), (set(), set())]
    assert understood(answer(season(last="Labor Day")), TEXT)["closed_days"] is None


def test_a_rule_for_a_part_or_for_some_years_or_for_trucks_is_not_told():
    some = [season(everywhere=False), season(always=False), season(work=["hauling"]), season(work=["hauling"], first="")]
    assert understood(answer(*some), TEXT)["closed_days"] == [(set(), set())] * 3


def test_a_quote_or_a_unit_that_is_not_in_the_paper_makes_an_answer_worthless():
    for wrong in (season(RULE.replace("April", "May")), season("Within Payment"), season(units=[1, 4])):
        with pytest.raises(Unclear):
            understood(answer(wrong), TEXT)
    assert read(SALE, TEXT, in_turn(answer(season(units=[4])), FULL, FULL))["questions"] == []
    found = read(SALE, TEXT, lambda text: answer(season(units=[4])))
    assert found["closed_days"] is None and found["questions"] == ["No two readings were usable: the sale has no unit 4"]


def test_a_period_that_no_reading_speaks_of_is_a_question():
    text = TEXT + " No work from 9/15 - 12/1. Of 1/6 to 1/3 of the stand. From December 15th through March 1, not in 7/15 to 4/15."
    assert overlooked([FULL, FULL], text) == ["9/15 - 12/1", "December 15th through March 1"]
    found = read(SALE, text, in_turn(FULL, FULL))
    assert found["closed_days"] is None and len(found["questions"]) == 1
    assert found["questions"][0].startswith("No reading speaks of 9/15 - 12/1, December 15th through March 1: ")
    assert "No work from 9/15 - 12/1. Of 1/6" in found["questions"][0]


def test_another_end_and_a_trail_that_may_be_closed_are_questions():
    closing = {"trail": "pathway", "quote": "The pathway may be closed for a while."}
    other = answer(season(), season(LOOSE, [3], can_change=True), signs=FULL["signs"], closings=[closing])
    other["ends"].append({"date": "2027-12-31", "quote": SIGN})
    found = read(SALE, TEXT, in_turn(FULL, other))
    assert found["closed_days"] and [q.split(":")[0] for q in found["questions"]] == [
        "The terms end on 2028-06-30, but the paper also gives 2027-12-31",
        "It speaks of closing a trail",
    ]


def reply(cost_in=1000, cost_out=100, status="completed", body=FULL):
    said = [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": json.dumps(body)}]}]
    return json.dumps({"status": status, "usage": {"input_tokens": cost_in, "output_tokens": cost_out}, "output": said}).encode()


@pytest.fixture
def server(monkeypatch):
    """The server of the model, with an answer or an error for each request."""
    asked, answers = [], []

    def send(request):
        asked.append(request)
        now = answers.pop(0)
        if isinstance(now, Exception):
            raise now
        return json.loads(now)

    monkeypatch.setattr(reader, "_send", send)
    monkeypatch.setattr(reader.time, "sleep", lambda seconds: None)
    return asked, answers


def refused(code):
    return urllib.error.HTTPError(reader.URL, code, "no", {}, io.BytesIO(b"key sk-secret"))


def test_a_request_and_what_it_costs(server):
    asked, answers = server
    answers += [refused(503), OSError("gone"), reply()]
    purse = Purse({"2026-11": 99.0}, "2026-12")
    assert ask("a paper", "sk-secret", purse) == FULL
    body = json.loads(asked[2].data)
    assert body["model"] == "gpt-6.2-sol" and body["store"] is False and "a paper" in body["input"] and "sk-secret" not in asked[2].data.decode()
    assert {r.full_url for r in asked} == {"https://api.openai.com/v1/responses"}
    # The one that broke off may have cost all that it could.
    assert purse.spent["2026-12"] == pytest.approx(0.003 + 0.2, abs=0.02)
    answers.append(refused(401))
    with pytest.raises(RuntimeError) as error:
        ask("a paper", "sk-secret", purse)
    assert "401" in str(error.value) and "secret" not in str(error.value) and not answers
    answers.append(reply(status="incomplete"))
    with pytest.raises(Unclear):
        ask("a paper", "sk-secret", purse)


def test_nothing_is_asked_when_the_money_of_the_month_could_run_out(server):
    asked, answers = server
    with pytest.raises(Spent):
        ask("a paper", "sk", Purse({"2026-12": reader.LIMIT - 0.1}, "2026-12"))
    assert not asked
    answers.append(reply())
    ask("a paper", "sk", Purse({"2026-12": reader.LIMIT - 0.1}, "2027-01"))
    purse = Purse({}, "2026-12", limit=1.0)
    purse.hold(0.6)
    with pytest.raises(Spent):  # what others that wait for an answer may cost counts too
        purse.hold(0.6)
    purse = Purse({"2026-12": 50.0}, "2026-12", limit=100)
    purse.hold(reader.RUN)
    with pytest.raises(Spent, match=r"\$60.00"):  # one run cannot take it all
        purse.hold(0.1)


def test_what_a_request_can_cost_is_written_down_before_it_is_sent(monkeypatch):
    """A run that is cut off must not look cheaper than it was."""
    kept, spent = [], {}
    purse = Purse(spent, "2026-12", lambda: kept.append(spent["2026-12"]))

    def send(request):
        assert kept[-1] > 0.2
        raise KeyboardInterrupt

    monkeypatch.setattr(reader, "_send", send)
    with pytest.raises(KeyboardInterrupt):
        ask("a paper", "sk", purse)
    assert kept[0] == kept[-1] == spent["2026-12"] > 0.2


def test_what_a_run_can_spend_is_written_down_before_it_begins():
    state = {"spent": {"2026-12": 13.5}}
    reader.reserve(state, "2026-12", 20)
    assert state["spent"] == {"2026-12": 20.0}
    once = json.loads(json.dumps(state))
    assert reader.release(state, "2026-12")
    assert state == {"spent": {"2026-12": 13.5}}
    reader.reserve(once, "2027-01", 20)  # the run before was lost with its machine
    assert once["spent"] == {"2026-12": 20.0, "2027-01": 10.0}
    assert reader.release(once, "2027-01") and reader.release(once, "2027-01")
    assert once == {"spent": {"2026-12": 20.0, "2027-01": 0.0}}


def test_nothing_is_read_with_money_that_was_reserved_for_another_month(out, tmp_path, monkeypatch, capsys):
    """Midnight can come between the two steps. What is spent then would be in no copy if the machine is lost."""
    path = tmp_path / "readings.json"
    path.write_text(json.dumps({"spent": {"2020-01": 12.0}, "held": {"month": "2020-01", "cost": 10.0}, "sales": {}}))
    monkeypatch.setattr(reader, "run", lambda *_: pytest.fail("read"))
    assert reader.main("read", out, path, tmp_path) == 0 and json.loads(path.read_text())["spent"] == {"2020-01": 2.0}
    assert "Another month has begun" in capsys.readouterr().out


def test_the_key_goes_nowhere_else():
    seen = []

    class Server(BaseHTTPRequestHandler):
        def do_POST(self):
            self.do_GET()

        def do_GET(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Server) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        with pytest.raises(urllib.error.HTTPError, match="302"):
            reader._send(urllib.request.Request(f"http://127.0.0.1:{server.server_port}/first", b"{}", {"Authorization": "Bearer sk"}))
        server.shutdown()
    assert seen == ["/first"]


@pytest.mark.parametrize("who", ["after contacting Sam Example at [number].", "prior to operations. Contact: Sam Example.", "and call Mr. Sam Example. The trail stays open.", "for Sam Example. E-mail the club."])
def test_nobody_to_call_is_named_in_what_is_published(who):
    sign = f"Post caution signs on the foot trail {who}"
    text = f"{TEXT} {sign} No work from 9/15 - 12/1. Call Sam Example."
    said = answer(*FULL["seasons"], signs=[{"trail": "foot trail", "users": reader.SIGNS[0], "quote": sign}], closings=[{"trail": "a", "quote": sign}])
    made = json.dumps([read(SALE, text, in_turn(said, said)), read(SALE, text, in_turn(said, FULL)), read(SALE, TEXT, lambda text: said)])
    assert "Example" not in made and "somebody to call" in made and RULE in made


@pytest.fixture
def out(tmp_path):
    """A build with two sales, one of them in two regions."""
    for region, sales in {"east": [SALE], "west": [SALE | {"hikes": ["oak"]}, SALE | {"sale": "32-004-24", "proposal": 8}]}.items():
        (tmp_path / "out" / region).mkdir(parents=True)
        (tmp_path / "out" / region / "timber.json").write_text(json.dumps(sales))
    return tmp_path / "out"


def test_only_new_papers_are_loaded_and_read(out, tmp_path, monkeypatch, capsys):
    path, folder, loaded = tmp_path / "readings.json", tmp_path / "papers", []

    def get(url, **_):
        if url == papers.PUBLISHED:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        loaded.append(url)
        return b"paper"

    monkeypatch.setattr(sources, "get", get)
    monkeypatch.setattr(papers, "text_of", lambda paper: f"TIMBER SALE INFORMATION {TEXT}")
    monkeypatch.setattr(papers, "terms", lambda text, sale: {"paper": wanted(out)[sale]["paper"]})
    monkeypatch.setattr(reader, "ask", lambda text, key, purse: FULL if text == TEXT else None)
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    assert wanted(out)["32-003-24"]["hikes"] == ["pine", "oak"]
    assert papers.main(out, path, folder) == 0 and len(loaded) == 2
    assert reader.main("read", out, path, folder) == 0
    made = json.loads(path.read_text())
    assert made["format"] == 1 and set(made["sales"]) == {"32-003-24", "32-004-24"} and made["sales"]["32-003-24"]["model"] == reader.MODEL
    papers.main(out, path, folder)
    assert len(loaded) == 2 and "0 papers to read" in capsys.readouterr().out
    (out / "west" / "timber.json").write_text(json.dumps([SALE | {"paper": "bb"}]))  # the paper has changed, and the other sale is gone
    (out / "east" / "timber.json").write_text("[]")
    for old in folder.iterdir():
        old.unlink()
    papers.main(out, path, folder)
    assert [f.name for f in folder.iterdir()] == ["32-003-24.txt"] and unread(wanted(out), made["sales"]) == ["32-003-24"]
    reader.main("read", out, path, folder)
    made = json.loads(path.read_text())
    assert {n: r["paper"] for n, r in made["sales"].items()} == {"32-003-24": "bb", "32-004-24": "aa"}  # perhaps the DNR's server was down
    made["sales"]["32-004-24"]["ends"] = "2026-12-28"
    path.write_text(json.dumps(made))
    reader.main("read", out, path, folder)
    assert list(json.loads(path.read_text())["sales"]) == ["32-003-24"]


def test_what_was_read_before_is_not_paid_for_twice_when_the_release_does_not_answer(out, tmp_path, monkeypatch):
    def get(url, **_):
        raise urllib.error.HTTPError(url, 502, "Bad Gateway", {}, None)

    monkeypatch.setattr(sources, "get", get)
    with pytest.raises(urllib.error.HTTPError):
        papers.main(out, tmp_path / "readings.json", tmp_path / "papers")
    assert not (tmp_path / "readings.json").exists()


def test_a_paper_that_has_changed_since_the_build_waits(out, tmp_path, monkeypatch, capsys):
    """Else its reading would count for the old one, with the old dates."""
    path, folder = tmp_path / "readings.json", tmp_path / "papers"
    path.write_text('{"format": 1, "spent": {}, "sales": {}}')
    monkeypatch.setattr(sources, "get", lambda url, **_: b"paper")
    monkeypatch.setattr(papers, "text_of", lambda paper: f"TIMBER SALE INFORMATION {TEXT}")
    monkeypatch.setattr(papers, "terms", lambda text, sale: {"paper": "aa" if sale == "32-003-24" else "bb"})
    assert papers.main(out, path, folder) == 0 and [f.name for f in folder.iterdir()] == ["32-003-24.txt"]
    assert "::warning title=A paper was not loaded::32-004-24: ValueError('it has changed" in capsys.readouterr().out


def test_one_odd_paper_does_not_keep_the_others_from_being_loaded(out, tmp_path, monkeypatch, capsys):
    path, folder = tmp_path / "readings.json", tmp_path / "papers"
    path.write_text('{"format": 1, "spent": {}, "sales": {}}')
    monkeypatch.setattr(sources, "get", lambda url, **_: url.encode())
    monkeypatch.setattr(papers, "text_of", lambda paper: TEXT if paper.endswith(b"=8") else f"TIMBER SALE INFORMATION {TEXT}")
    monkeypatch.setattr(papers, "terms", lambda text, sale: {"paper": "aa"})
    assert papers.main(out, path, folder) == 0 and [f.name for f in folder.iterdir()] == ["32-003-24.txt"]
    assert "::warning title=A paper was not loaded::32-004-24" in capsys.readouterr().out


def test_a_reading_is_written_down_as_soon_as_it_is_done(out, tmp_path, monkeypatch):
    """The other one may hang until the job is cut off."""
    path, folder, seen = tmp_path / "readings.json", tmp_path / "papers", []
    path.write_text('{"format": 1, "spent": {}, "sales": {}}')
    folder.mkdir()
    for number in ("32-003-24", "32-004-24"):
        (folder / f"{number}.txt").write_text(f"{TEXT} {number}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk")

    def slow(text, key, purse):
        until = time.monotonic() + 5
        while "32-004-24" in text and not seen and time.monotonic() < until:
            seen.extend(json.loads(path.read_text())["sales"])
            time.sleep(0.01)
        return FULL

    monkeypatch.setattr(reader, "ask", slow)
    assert reader.main("read", out, path, folder) == 0 and seen == ["32-003-24"] and len(json.loads(path.read_text())["sales"]) == 2


def test_all_jobs_read_papers_with_the_same_library():
    pinned = re.search(r'"pypdfium2==([\d.]+)"', (ROOT / "pyproject.toml").read_text())[1]
    assert f'echo "pypdfium2=={pinned} --hash=' in (ROOT / ".github/workflows/daily.yml").read_text()


def test_the_job_fails_only_when_no_paper_can_be_read(out, tmp_path, monkeypatch, capsys):
    path, folder = tmp_path / "readings.json", tmp_path / "papers"
    path.write_text('{"format": 1, "spent": {"2026-01": 2.5}, "sales": {}}')
    folder.mkdir()
    for number in ("32-003-24", "32-004-24"):
        (folder / f"{number}.txt").write_text(f"{TEXT} {number}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk")

    def fails(text, key, purse):
        purse.add(0.5)
        if "32-004-24" in text or everything:
            raise RuntimeError("the server of the model answered 500")
        return FULL

    monkeypatch.setattr(reader, "ask", fails)
    everything = True
    assert reader.main("read", out, path, folder) == 1
    made = json.loads(path.read_text())
    assert not made["sales"] and made["spent"]["2026-01"] == 2.5 and sum(made["spent"].values()) == 3.5
    everything = False
    assert reader.main("read", out, path, folder) == 0 and list(json.loads(path.read_text())["sales"]) == ["32-003-24"]
    assert "::warning title=A paper was not read::32-004-24" in capsys.readouterr().out


def test_a_question_is_asked_once_and_cannot_call_anybody(out, tmp_path):
    sales = wanted(out)
    odd = {"proposal": 7, "questions": ["Close `it` @somebody 906-555-0100\n# Title"]}
    text = questions(sales, {}, {"32-003-24": odd, "32-004-24": {"proposal": 8, "questions": []}, "99-999-99": odd})
    assert "- `Close 'it' @somebody [number] # Title`" in text and text.count("###") == 1 and "`oak`, `pine`" in text
    assert questions(sales, {"32-003-24": odd}, {"32-003-24": odd}) is None
    for name, body in {"before": {}, "after": {"32-003-24": odd}}.items():
        (tmp_path / name).write_text(json.dumps({"sales": body}))
    to = tmp_path / "questions.md"
    assert reader.main("questions", out, tmp_path / "after", tmp_path / "after", to) == 0 and not to.exists()
    assert reader.main("questions", out, tmp_path / "missing", tmp_path / "after", to) == 0 and to.exists()


def test_nothing_installed_runs_beside_the_key():
    code = "import sys, trailgood.pages, trailgood.papers, trailgood.page_reader, trailgood.reader; print(*sorted({m.split('.')[0] for m in sys.modules} - set(sys.stdlib_module_names)))"  # _sysconfigdata… is of Python itself, which does not list it
    done = subprocess.run([sys.executable, "-S", "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert {m for m in done.stdout.split() if not m.startswith("_sysconfigdata_")} <= {"__main__", "trailgood"}
    daily = (ROOT / ".github/workflows/daily.yml").read_text()
    jobs = dict(re.findall(r"^  (\w+):\n(.*?)(?=^  \w+:\n|\Z)", daily.split("\njobs:\n")[1], re.M | re.S))
    runs = {"read": "python3 -m trailgood.reader read out readings.json papers", "read_places": "python3 -m trailgood.page_reader read out pages.json loaded"}
    assert [name for name, job in jobs.items() if "OPENAI_API_KEY" in job] == list(runs) and daily.count("secrets.OPENAI_API_KEY") == len(runs)
    for name, command in runs.items():
        job = jobs[name]
        assert "    environment: ai\n    permissions:\n      contents: read\n    steps:" in job
        [step] = [s for s in job.split("\n      - ") if "secrets.OPENAI_API_KEY" in s]
        assert step.split("\n        run: ")[1].split("\n")[0] == command
        assert "github.event_name != 'pull_request' && github.ref == 'refs/heads/main'" in job
        # What the run can spend is kept before the key is there, for when the machine is lost.
        held, kept, reads = (job.index(x) for x in (command.replace(" read out ", " reserve out ").rsplit(" ", 1)[0], "-held\n", "secrets.OPENAI_API_KEY"))
        assert held < kept < reads and "actions/cache/save@" in job[held:kept]
        sure = job[kept:reads]
        assert "actions/cache/restore@" in sure and "-held\n          lookup-only: true\n          fail-on-cache-miss: true\n" in sure and "restore-keys" not in sure
        # A job that is cut off does not keep what it has spent, but one whose step is cut off does.
        limits = [int(n) for n in re.findall(r"^        timeout-minutes: (\d+)", job, re.M)]
        assert len(limits) == 3 and sum(limits) + 10 <= int(re.search(r"^    timeout-minutes: (\d+)", job, re.M)[1])
    for name in ("app", "publish", "publish_app", "alarm"):  # closures never wait for the AI
        assert not re.search(r"needs:.*(?:read|load)", jobs[name])


def test_what_the_build_writes_is_what_the_reader_wants():
    sale = {"sale": "32-003-24", "name": "Pine", "proposal": 7, "ends": "2026-12-29", "quote": "Q.", "outcome": "bid", "paper": "aa"}
    hikes = [{"id": "pine", "_timber": [sale, sale | {"sale": "a", "paper": None}, sale | {"sale": "b", "ends": "2026-12-28"}]}, {"id": "oak", "_timber": [sale]}, {"id": "elm"}]
    assert timber.open_sales(hikes, "2026-12-29") == [{k: sale[k] for k in ("sale", "name", "proposal", "ends", "paper")} | {"hikes": ["pine", "oak"]}]


def test_agreed_takes_no_day_that_only_one_reading_closes():
    a = [(between("04-15", "07-15"),) * 2]
    assert agreed(a, [(set(), between("04-15", "07-15"))]) == [[[], [["04-15", "07-15"]]]]
    assert agreed(a, [(set(), set())]) is None and agreed(a, [(set(), between("04-17", "07-15"))]) is None and agreed(a, None) is None


