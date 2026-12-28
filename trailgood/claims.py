"""Check that every quoted claim is still on the page it cites."""

import html
import io
import re
from concurrent.futures import ThreadPoolExecutor

from .sources import PLACES, get

WORDS = ["half", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]


def plain(page: str) -> str:
    page = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", page)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def readable(body: bytes) -> str:
    """The text of a page, or of a PDF such as the map on a sign. A PDF that is broken counts as a page that does not open."""
    if not body.startswith(b"%PDF"):
        return plain(body.decode("utf-8", "replace"))
    from pypdf import PdfReader  # only claims need it, and not all of them

    try:
        return " ".join(" ".join(page.extract_text() for page in PdfReader(io.BytesIO(body)).pages).split())
    except Exception as e:  # a file from the internet can be wrong in any way, and pypdf has no single error for that
        raise OSError("the PDF cannot be read") from e


def description(place: dict) -> str:
    """The DNR's own text about a place. A link or bold print inside a word is not a space."""
    return plain(re.sub(r"</?(a|b|em|i|span|strong|u)\b[^>]*>", "", place["Description2"] or ""))


def record_url(record: str) -> str:
    """Where anyone can read a place record of the DNR."""
    where = f"where=ID%3D%27{record}%27&outFields=Title%2CDescription2&returnGeometry=false&f=html"
    return f"{PLACES}/DNRRecreationSearchPointsOPENDATA/FeatureServer/0/query?{where}"


def numbers(quote: str) -> set[float]:
    said = {float(n) for n in re.findall(r"\d*\.?\d+", quote)}
    return said | {float(i or 0.5) for i, word in enumerate(WORDS) if re.search(rf"\b{word}\b", quote, re.IGNORECASE)}


def adds_up(claim: dict) -> bool:
    """Whether the length is one that the quote gives, or with `sum`, what all lengths in it add up to."""
    if claim.get("sum"):
        return abs(sum(float(n) for n in re.findall(r"\d*\.?\d+", claim["quote"])) - claim["miles"]) < 1e-9
    return claim["miles"] in numbers(claim["quote"])


def check(claims: list[dict], places: dict[str, dict], maps: dict[str, dict], fetch=get) -> list[str]:
    """`places` are the DNR's place records, and `maps` the pictures of maps.

    A claim cites a place by `record`, a map by `map`, or a page by `url`. What a map says is known since it was traced.
    Some maps print a length at each stretch of a trail. The claim quotes all of them then, and says that it is their `sum`.
    """
    urls = sorted({c["url"] for c in claims if "url" in c})

    def load(url: str) -> str | None:
        try:
            return readable(fetch(url))
        except OSError:
            return None

    with ThreadPoolExecutor(4) as pool:
        pages = dict(zip(urls, pool.map(load, urls), strict=True))
    problems = []
    for c in claims:
        if not adds_up(c):
            problems.append(f"{c['miles']:g} mi is not {'the sum of' if c.get('sum') else 'in'} the quote {c['quote']!r}")
        if "record" in c:
            where, text = record_url(c["record"]), description(places[c["record"]]) if c["record"] in places else None
        elif "map" in c:
            where, text = f"the map {c['map']}", "\n".join(maps[c["map"]].get("quotes", [])) if c["map"] in maps else None
        else:
            where, text = c["url"], pages[c["url"]]
        if text is None:
            problems.append(f"could not open {where}")
        elif " ".join(c["quote"].split()) not in text:
            problems.append(f"quote no longer on {where}: {c['quote']!r}")
    return problems
