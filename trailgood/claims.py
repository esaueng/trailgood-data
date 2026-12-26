"""Check that every quoted claim is still on the page it cites."""

import html
import re
from concurrent.futures import ThreadPoolExecutor

from .sources import get


def plain(page: str) -> str:
    page = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", page)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def check(claims: list[dict], fetch=get) -> list[str]:
    urls = sorted({c["url"] for c in claims})

    def load(url: str) -> str | None:
        try:
            return plain(fetch(url).decode("utf-8", "replace"))
        except OSError:
            return None

    with ThreadPoolExecutor(4) as pool:
        pages = dict(zip(urls, pool.map(load, urls), strict=True))
    problems = []
    for c in claims:
        if f"{c['miles']:g}" not in c["quote"]:
            problems.append(f"{c['miles']:g} mi is not in the quote {c['quote']!r}")
        if pages[c["url"]] is None:
            problems.append(f"could not open {c['url']}")
        elif " ".join(c["quote"].split()) not in pages[c["url"]]:
            problems.append(f"quote no longer on {c['url']}: {c['quote']!r}")
    return problems
