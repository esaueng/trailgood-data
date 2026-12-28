"""Looking at what phones get from data.trailgood.app, with made-up answers."""

import json
import urllib.error

import pytest
from test_publish import KEY, PUBLIC

from trailgood import ed25519, edition, noaa, served

HOUR = 3600
START = 1_800_000_000
FILE = {"name": "closures-0123456789abcdef.json.gz", "bytes": 10, "sha256": "0123456789abcdef" * 4}


def index(number: int, published: str = "2027-01-15T08:00:00Z") -> bytes:
    body = {"format": 1, "edition": number, "published": published, "regions": []} | dict.fromkeys(edition.WHOLE, FILE)
    return edition.index(json.dumps(body).encode(), *KEY)


@pytest.fixture
def look(tmp_path):
    (tmp_path / "test-1.pub").write_text(edition._text(PUBLIC))

    def look(there: bytes | Exception, released: bytes | Exception, now: float = START, size=lambda url: 10) -> list[str]:
        def read(url):
            answer = there if url.startswith(served.URL) else released
            if isinstance(answer, Exception):
                raise answer
            return answer

        return served.problems(now, tmp_path, read, size)

    return look


def test_nothing_is_said_when_all_is_well(look):
    assert START == edition.published({"published": "2027-01-15T08:00:00Z"})
    assert look(index(2), index(2), START + 90 * HOUR) == []
    assert look(index(1), index(2), START + HOUR / 2) == []  # it is on its way
    assert look(index(2), noaa.Missing("HTTP 404"), START) == []  # while GitHub renames


def test_it_says_what_phones_cannot_get(look):
    [late] = look(index(1), index(2), START + 3 * HOUR)
    assert late == "edition 2 has been out for 3 hours, and phones still get 1"
    [gone] = look(noaa.Missing("HTTP 404"), index(2))
    assert "cannot be used" in gone
    signed = json.loads(index(2)) | {"signatures": [{"key": "test-1", "ed25519": edition._text(ed25519.sign(bytes(32), b"other"))}]}
    assert "cannot be used" in look(json.dumps(signed).encode(), index(2))[0]
    assert "another size" in look(index(2), index(2), size=lambda url: 9)[0]

    def missing(url):
        assert url == f"{served.URL}app-files/{FILE['name']}"
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    assert "cannot be downloaded" in look(index(2), index(2), size=missing)[0]
