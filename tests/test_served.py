"""Looking at what phones get from data.trailgood.app, with made-up answers."""

import json
import urllib.error
from http.client import IncompleteRead

import pytest
from test_publish import KEY, PUBLIC

from trailgood import edition, noaa, publish, served

HOUR = 3600
START = 1_800_000_000
FILE = {"name": "closures-0123456789abcdef.json.gz", "bytes": 10, "sha256": "0123456789abcdef" * 4}
RAIN = {"name": "rain-0123456789abcdef.grid", "bytes": 10, "sha256": "0123456789abcdef" * 4}
TRAILS, WEATHER = served.PLACES
GONE = noaa.Missing("HTTP 404")


def index(number: int, key=KEY) -> bytes:
    body = {"format": 1, "edition": number, "published": "2027-01-15T08:00:00Z", "regions": []} | dict.fromkeys(edition.WHOLE, FILE)
    return edition.index(json.dumps(body).encode(), *key)


def weather(number: int, rain: dict | None = RAIN) -> bytes:
    body = {"format": 1, "kind": "weather", "edition": number, "published": "2027-01-15T08:00:00Z", "forecast": None, "alerts": None}
    return edition.index(json.dumps(body | {"rain": rain and {"file": rain, "made": START}}).encode(), *KEY)


@pytest.fixture
def state(tmp_path):
    (tmp_path / "test-1.pub").write_text(edition._text(PUBLIC))

    def state(now: float = START, size=lambda url: 10, **answers) -> str:
        """`there` and `released` are the index of the trails, `rain` and `made` that of the weather."""
        known = {
            publish.SERVER + TRAILS: answers.get("there", index(2)),
            served.RELEASES + TRAILS: answers.get("released", index(2)),
            publish.SERVER + WEATHER: answers.get("rain", weather(2)),
            served.RELEASES + WEATHER: answers.get("made", weather(2)),
        }

        def read(url):
            if isinstance(known[url], Exception):
                raise known[url]
            return known[url]

        return served.state(now, tmp_path, read, size)

    return state


def test_nothing_is_said_when_all_is_well(state):
    assert START == edition.published({"published": "2027-01-15T08:00:00Z"})
    assert state(START + 90 * HOUR) == ""
    assert state(START + HOUR / 2, there=index(1)) == ""  # it is on its way
    assert state(rain=weather(3, None), made=weather(3, None)) == ""  # too old to go out, which `late` tells


def test_weather_that_only_got_too_old_is_not_late_at_once(state):
    # Its `published` is that of the edition before, hours ago. Its number says when it was built.
    now = START + 7 * HOUR
    assert state(now + 300, rain=weather(START), made=weather(now, None)) == ""
    assert "has been out for 2 hours" in state(now + 2 * HOUR, rain=weather(START), made=weather(now, None))


def test_it_says_what_phones_cannot_get(state):
    assert state(START + 3 * HOUR, there=index(1)) == f"{TRAILS}: edition 2 has been out for 3 hours, and phones still get 1"
    assert state(START + 3 * HOUR, rain=weather(1)) == f"{WEATHER}: edition 2 has been out for 3 hours, and phones still get 1"
    assert state(there=GONE).startswith(f"{TRAILS} cannot be used")
    assert state(rain=GONE).startswith(f"{WEATHER} cannot be used")
    altered = json.loads(index(2)) | {"signatures": json.loads(index(3))["signatures"]}
    assert "cannot be used" in state(there=json.dumps(altered).encode())
    assert "another size" in state(size=lambda url: 9)


@pytest.mark.parametrize("file", [f"app-files/{FILE['name']}", f"weather/{RAIN['name']}"])
def test_it_misses_a_file_of_the_trails_and_of_the_weather(state, file):
    def size(url):
        if url == publish.SERVER + file:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return 10

    assert f"{file.split('/')[1]} cannot be downloaded" in state(size=size)


def test_it_misses_a_map_for_the_watch(state):
    def of(kind: str) -> dict:
        return {"name": f"{kind}-0123456789abcdef.pmtiles", "bytes": 10, "sha256": "0123456789abcdef" * 4}

    region = {"id": "east", "watch": of("watch-east")} | dict.fromkeys(edition.REGIONAL, FILE)
    body = {"format": 1, "edition": 2, "published": "2027-01-15T08:00:00Z", "regions": [region], "watch": of("watch")} | dict.fromkeys(edition.WHOLE, FILE)
    both = dict.fromkeys(("there", "released"), edition.index(json.dumps(body).encode(), *KEY))
    assert state(**both) == ""
    for lost in ("watch", "watch-east"):
        assert state(**both, size=lambda url, lost=lost: 9 if f"/{lost}-0" in url else 10) == f"{lost}-0123456789abcdef.pmtiles has another size than the index says"


def test_it_never_calls_that_well_which_it_cannot_know(state):
    assert state(START + 3 * HOUR, there=index(1), released=GONE) == served.UNKNOWN
    assert state(made=GONE) == served.UNKNOWN
    assert state(released=IncompleteRead(b"half")) == served.UNKNOWN
    assert "cannot be used" in state(there=IncompleteRead(b"half"))
    # What it does know, it says all the same.
    assert "another size" in state(released=GONE, size=lambda url: 9)
