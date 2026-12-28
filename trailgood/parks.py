"""What the National Park Service says on the pages of its parks: which alerts are in force, and what each of them closes.

Every rule here is strict about a closure of a whole park or trail. What it does not understand becomes a note, never a fact.
"""

import re
from calendar import month_abbr, month_name
from datetime import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from .claims import plain

# Each park with the name of its outline in OpenStreetMap, and the one region with its trails. Isle Royale's outline has an office
# in Houghton in it too, which is not on the island.
PARKS = {
    "isro": ("Isle Royale National Park", "isle-royale"),
    "kewe": ("Keweenaw National Historical Park", "western-upper-peninsula"),
    "piro": ("Pictured Rocks National Lakeshore (Federal Unit)", "central-upper-peninsula"),
    "rira": ("River Raisin National Battlefield Park", "southeast-michigan"),
    "slbe": ("Sleeping Bear Dunes National Lakeshore", "grand-traverse"),
}
ISLANDS = {"isro"}  # where all islands are the whole park
MICHIGAN = ZoneInfo("America/Detroit")  # where all five are
LONGEST = 10_000  # characters of an alert. The longest so far has about 600
TEXTS = ("title", "description", "category", "start_date", "end_date", "road_closure_event_type", "road_closure_road_names")

# In a sentence, one character stands for each name that we know: the first for the park, the others for trails and roads.
PARK, FIRST, LAST = "\ue000", 0xE001, 0xF8FF
NAME = f"[{chr(FIRST)}-{chr(LAST)}]"
NAMES = rf"{NAME}(?:(?:,? and|,? or|,| &)(?: the)? {NAME})*"

MONTH = rf"({'|'.join([*month_name[1:], *month_abbr[1:], 'Sept'])})\.?"
YEAR = r"(?:st|nd|rd|th)?\b(?:,? (\d{4}))?"
DAY = rf"\b{MONTH} (\d{{1,2}}){YEAR}"
SPAN = re.compile(rf"(\bbetween )?(?:\bfrom )?{DAY}(?(1) and |(?: ?[-\u2013\u2014] ?| (?:to|through|thru|until) ))(?:{MONTH} )?(\d{{1,2}}){YEAR}", re.IGNORECASE)
START = re.compile(rf"\b(?:begin\w*|start\w*|effective|commenc\w*|as of)((?: \w+){{0,3}}?) {DAY}", re.IGNORECASE)
END = re.compile(rf"\b(?:until|till|through|thru|since|by|before|re-?open\w*|end\w*|expire\w*|lifted|finish\w*|complet\w*)((?: \w+){{0,2}}?):? {DAY}", re.IGNORECASE)
REOPEN = r"re-?open(?:s|ing)?|end(?:s|ing)?|expir\w+|lifted|finish\w*|complet\w*"
LAST = re.compile(rf"\b(?:until|till|through|thru|{REOPEN})(?: \w+){{0,2}}?:? {DAY}", re.IGNORECASE)
PLAIN = r"(?: (?:on|or|about|around|approximately|at least|by|the|be|again|to))*"  # what can be before a day and says nothing more
SEASONS = {"spring": (3, 5), "summer": (6, 8), "fall": (9, 11), "autumn": (9, 11), "winter": (12, 2), "year": (1, 12)}  # the first month and the last
SEASON = rf"(?:{'|'.join(SEASONS)})\b"
A_MONTH = rf"(?-i:\b(?:{'|'.join(x for m in [*month_name[1:], *month_abbr[1:], 'Sept'] for x in (m, m.upper()))})\b)"  # and not the word "may"
EARLY = r"\b(?:early|mid|middle|beginning|start|sometime)\b"
LONG = re.compile(  # "until late May", "through the end of spring 2027". What "next spring" is, nobody knows without the day of the alert
    rf"\b(until|till|through|thru|since|{REOPEN})((?: (?:at least|the|early|mid|middle|late|later|end|beginning|start|of|sometime|in|by|before|again))*)"
    rf"[ -](?:({A_MONTH}|{SEASON})\.?(?:,? (?:of )?(20\d\d))?|(20\d\d))\b",
    re.IGNORECASE,
)

WORK = r"\b(?:work|repairs?|construction|project|maintenance|crews?|burns?|closures?)\b"  # what a closure waits for
CLOSING = r"\bclos(?:e|es|ed|ing|ure|ures)\b"
# The same word can be about what is near, as in "stay close" and "do not get close to bears".
NEARBY = r"\b(?:get|getting|too|very|so|as|stay|keep|kept|come|coming|up|be|is|are) close\b|\bclose[ -](?:to(?! \w+ close)|by|together|enough|up|encounters?|contact|range|proximity)\b"
PEOPLE = r"(?:(?:all|the|any|general|park) )*(?:hik|walk|foot|pedestrian|visit|public|everyone|access|entry|use\b)(?!\w* (?:vehic|motor|car))"
IS = r"(?: (?:is|are|remains?|has been|have been|will remain)\b)?(?: (?:now|currently|temporarily|fully|completely|also|still|again|officially)\b)*"
PLACE = rf"(?:{PARK}|\b(?:national )?(?:park|lakeshore|battlefield)\b)"
WHOLE = (
    rf"(?:^|.*(?:,|\bthat|:| [-\u2013\u2014]) )(?:(?:the|all|of|entire|whole) )*"
    rf"(?:{PLACE}(?:(?:'s)? grounds)?(?:,? and [^.;:]+?(?= (?:are|remain|have been)\b))?%s){IS} closed\b"
)
WHY = (  # what may follow "closed", for the closure to be one for everyone at all hours
    r"(?:,? (?:(?:due to|because|since|until|and|as (?:a result )?of|(?:after|following) (?:an?|the|last|recent|this))\b.*"
    r"|for (?:\w+ ){0,2}?(?:season|winter|spring|summer|fall|year|repairs?|maintenance|construction|restoration|replacement|safety|improvements?|work)\b.*))?"
)
FOR_ALL = rf"(?: to {PEOPLE}\w*(?: & \w+)?)?(?: annually| indefinitely| at this time)?{WHY} ?[.!:]?$"
OPEN = (
    rf"(?:{PLACE}|{NAME}|\b(?:grounds|trails?|islands?|areas?|backcountry|wilderness|beach(?:es)?|rest)\b).*"
    rf"\b(?:is|are|remains?|stays?|will (?:be|remain|stay))(?: \w+)? (?:open|accessible)\b(?! again\b)|\bopen (?:to|for) {PEOPLE}"
)
# What says that a closure is over. A closure "until it is lifted" is not.
OVER = (
    r"\b(?:lifted|rescinded|re-?opened|no longer (?:closed|in (?:effect|place|force)))\b"
    r"|\b(?:closures?|orders?|restrictions?)\b.* (?:ended|expired|over|removed|cancell?ed|terminated|withdrawn|discontinued)\b"
    rf"|\b(?:is|are) (?:(?:now|once|again|fully|all|currently) )*open(?: again| now)?(?:$| ?[.!,]| to {PEOPLE})"
)
NOT_YET = r"\b(?:until|unless|if|when|whenever|will|to be|not|once(?! again))\b"
OTHER_NAME = r"\b[A-Z][\w'-]+ (?:Trail|Loop|Path|Bridge|Beach|Island)\b"
CLAUSES = r"; | but | while | however | although "
MAYBE = (
    r"\b(?:if|unless|when|whenever|only|except\w*|may(?! \d)|might|could|possibl[ey]|depend\w*|as needed|at times|sometimes|during|subject to"
    r"|intermittent\w*|occasional\w*|periodic\w*|rolling)\b"
)
DOUBT = rf"\bopen\b|\bonce\b|{MAYBE}"
HOURS = (
    r"\b(?:(?:over)?night(?:ly)?|daily|hours?|noon|midnight|sunset|sunrise|dusk|dawn|dark|weekends?|weekdays?|holidays?|to(?:day|night|morrow)|times"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|\d+ ?[ap]\.?m)\b"
)
PART = (
    r"\b(?:sections?|segments?|portions?|parts?|partial(?:ly)?|stretch(?:es)?|half|ends?|bridges?|boardwalks?|stair\w*|steps|platforms?|between|from|beyond"
    r"|near|past|on|along|around|surrounding|adjacent|at(?! this time)|(?:north|south|east|west)\w*|miles?|feet|yards)\b"
)
FACILITY = (
    r"\b(?:centers?|centres?|offices?|headquarters|museums?|stores?|buildings?|campgrounds?|campsites?|shelters?|parking|lots?|trailheads?|restrooms?|toilets?"
    r"|docks?|ramps?|launch(?:es)?|overlooks?|access|roads?|drives?|highways?|streets?)\b"
)
# Times that nobody reads here, in the sentence of a closure without its days.
UNREAD = (
    rf"\d|{A_MONTH}|\b(?:this|next|every|each|in|in the|over the) (?:\w+ )?(?:{SEASON}|week|month)|\bfor (?:the )?(?:\w+ )?(?:spring|summer|fall|autumn)\b"
    rf"|\b(?:until|till|through|thru)\b.*\b(?:{SEASON}|seasons?|week|month)\b|\b(?:days?|weeks|months|years)\b"
    r"|\b(?:christmas|thanksgiving|easter|new year)"
)
# Wherever an alert says it: days and hours that nobody reads here, or work that may not have begun.
UNSURE = (
    rf"\b\d{{1,2}}/\d{{1,2}}\b|\b\d{{1,2}}([-.])\d{{1,2}}\1\d{{2,4}}\b|\b\d{{4}}-\d\d-\d\d\b|\b\d{{1,2}} {A_MONTH}|\d ?[ap]\.?m\b"
    rf"|{WORK}.* (?:begins?|starts?|take place|occur|planned|scheduled)\b"
)
OTHERS = r"\bclosed (?:to|for) (?:all |any )?(?:hunt\w*|trapp\w*|fishing|pets?|dogs?|boat\w*|camp\w*|swim\w*|snowmobil\w*|drones?)\b"
# What a closure is about that is no trail of ours, nor the park. A single trail has a name, and none that we know.
ELSEWHERE = rf"(?i:{FACILITY}|{OTHERS}|\b(?:trail|loop|path|bridge)\b)|\b(?:[HM]|US)-\d+"
SOON = r"(?:upcoming|planned|proposed|scheduled|future|possible|potential)"
PLANNED = rf"\b{SOON} (?:\w+ ){{0,2}}closures?\b|\bclosures? (?:is|are) {SOON}\b"
SOME = (  # wherever an alert says it: then a trail is not closed from end to end
    r"\b(?:sections?|segments?|portions?|stretch(?:es)?|half|unaffected|detours?|partial\w*|only the)\b"
    r"|\bparts? of (?:the|this|it)\b|\b(?:rest|remainder|remaining) (?:of )?(?:the )?(?:trail|path|loop|route)\b"
)
# More than the names in the same sentence, or than one place without a name.
MANY = r"\b(?:all|other|most|many|several|some)\b[^:;]*\btrails\b"
WIDE = r"\b(?:trails|backcountry|wilderness|islands?|areas?|beach(?:es)?|shore(?:line)?|coast|dunes)\b"
ROAD = r"\b(?:Road|Rd|Drive|Street|Avenue|Highway|Lane|Boulevard)$"
# All that a sentence may say, without its dates, for a trail to be closed from end to end. It is one of these, or some of it stays open.
SURE = (
    rf"^(?:please note that |(?:due to|because of|for|following|after) [^,;:]+, )?(?:the |both )?{NAMES},?(?: (?:in|within|at) (?:the )?{PARK},?)?{IS}(?: be)?"
    rf" closed{FOR_ALL}"
    rf"|^(?:the )?(?:temporary |full )?(?:closure of|closed:)(?: the)? {NAMES}(?: (?:is|has been|remains) (?:extended|in (?:effect|place|force))\b.*)?{WHY} ?[.!]?$"
    rf"|^(?:the )?{NAMES} (?:(?:temporary|full) )?closures?(?: extended)?(?: (?:is|has been|remains) (?:extended|in (?:effect|place|force))\b.*)?{WHY} ?[.!]?$"
    rf"|^(?:the )?(?:following )?trails (?:are|have been) (?:temporarily )?closed(?: to {PEOPLE}\w*)?{WHY}: {NAMES} ?[.!]?$"
)
ALL_NAMED = r"\b(?:the|this|these|those|all|both) (?:trails?|paths?|loops?|routes?|areas?|closures?(?! (?:of|on|for|along)\b))\b"  # by the sentences before
# What makes another name of a name, before or after it.
LONGER = r" (?:Trail|Loop|Path|Extension|Connector|Spur|Road|Rd|Drive|Street|Campground|Trailhead|Parking|Access|Overlook|Beach|Lake|Visitor)\b| \((?-i:[A-Z0-9])|[\w/-]"
LINKING = {"the", "a", "an", "all", "both", "of", "on", "at", "to", "and", "or", "for", "in", "along", "near", "closed", "closure", "temporary"}


class Alert(NamedTuple):
    """An alert in force. Names are as `key` has them."""

    note: str
    status: str
    whole: bool  # the park is closed to everyone
    trails: dict[str, bool]  # those that it closes, and whether that may be only a part of one
    about: frozenset[str]  # other trails and roads that the alert names
    everyone: bool  # nobody can tell which trails a closure is about


def moment(text: str | None) -> datetime | None:
    """A date like "November, 01 2026 00:00:00", in Michigan. An empty one is open."""
    return datetime.strptime(text, "%B, %d %Y %H:%M:%S").replace(tzinfo=MICHIGAN) if text else None


def check(code: str, alerts) -> None:
    """Raises unless this is the list of alerts of that park, with text that can be written to a file."""
    if not isinstance(alerts, list):
        raise ValueError(f"{code}: no list of alerts")
    for a in alerts:
        if a["site_code"] != code or not all(isinstance(a[k], str | None) for k in TEXTS) or a["is_active"] not in (0, 1):
            raise ValueError(f"{code}: an alert is not as expected")
        if len("".join(a[k] or "" for k in TEXTS).encode()) > LONGEST:  # which raises for half of a character
            raise ValueError(f"{code}: an alert is far longer than any before")
        moment(a["start_date"]), moment(a["end_date"])


def in_force(alert: dict, now: datetime) -> bool:
    start, end = moment(alert["start_date"]), moment(alert["end_date"])
    return bool(alert["is_active"]) and (start is None or start <= now) and (end is None or now <= end)


def key(name: str) -> str:
    """A name without what is only another way to write it."""
    return " ".join(name.replace("\u2019", "'").split()).casefold()


def is_road(name: str) -> bool:
    return bool(re.search(ROAD, name, re.IGNORECASE))


def words(text: str | None) -> str:
    """The plain text, on one line."""
    return " ".join(re.sub(r"[\ue000-\uf8ff]", "", plain(text or "").replace("\u2019", "'")).split())


def note_of(alert: dict) -> str:
    title, text = (" ".join(plain(alert[k] or "").split()) for k in ("title", "description"))
    return "National Park Service: " + " ".join(x for x in (title if re.search(r"[.!?:]$", title) or not text else f"{title}.", text) if x)


def days(text: str, now: datetime, alone: bool = False) -> list[tuple[bool, bool]]:
    """Whether today is one of the days of each time that a text gives, such as "From November 1 - April 15 annually", and whether that is yet to come.

    Of "starting January 4" without a year, it is the one that is nearest to today. With `alone`, "closed January 4" counts too when it is
    yet to come.
    """

    def day(month: str, number: str) -> tuple[int, int]:
        return [m.casefold() for m in month_abbr].index(month[:3].casefold()), int(number)

    today, found = (now.year, now.month, now.day), []
    for _, month, first, year, month_too, last, year_too in SPAN.findall(text):
        start, end = day(month, first), day(month_too or month, last)
        turn = int(end < start)  # 1 when it goes over New Year
        if year or year_too:
            begun = int(year) if year else int(year_too) - turn
        else:  # every year, so the one that began last
            begun = now.year - int(today[1:] < start)
        inside = (begun, *start) <= today <= (int(year_too) if year_too else begun + turn, *end)
        found.append((inside, (begun, *start) > today or not (year or year_too or inside)))  # a yearly one comes again

    def nearest(month: str, number: str, year: str) -> tuple[int, int, int]:
        start = day(month, number)
        return int(year) if year else min((now.year + k for k in (0, -1, 1)), key=lambda y: abs(y * 12 + start[0] - now.year * 12 - now.month)), *start

    text = SPAN.sub(" ", text)
    found += [((begun := nearest(*x)) <= today, begun > today) for _, *x in START.findall(text)]
    if alone:
        found += [(False, True) for x in re.findall(DAY, END.sub(" ", START.sub(" ", text)), re.IGNORECASE) if nearest(*x) > today]
    return found


def ended(text: str, now: datetime) -> list[bool]:
    """Whether each time that a text gives as the end, such as "until January 4" or "through May 2027", is over.

    Without a year it is over for three months, and then it is the next one.
    """
    text, found = START.sub(" ", SPAN.sub(" ", text)), []
    months = [m.casefold() for m in month_abbr]
    ends = [(months.index(month[:3].casefold()), int(number), year, 0) for month, number, year in LAST.findall(text)]
    for word, part, name, year, alone in LONG.findall(LAST.sub(" ", text)):
        first, last = SEASONS.get(name.casefold() or "year") or [months.index(name[:3].casefold())] * 2
        if word.casefold() == "since":
            continue
        # Over from its first day, unless its end is meant. Nobody can tell when "early May" is over.
        to_the_end = re.search(r"\b(?:late|later|end)\b", part, re.IGNORECASE) or word.casefold() in ("through", "thru") and not re.search(EARLY, part, re.IGNORECASE)
        ends.append((last, 31, year or alone, 0) if to_the_end else (first, 0, year or alone, (last - first) % 12))
    for month, number, year, more in ends:
        ago = (now.year - int(year) if year else int((month, number) > (now.month, now.day))) * 12 + now.month - month
        found.append((ago, now.day) > (0, number) and (bool(year) or ago <= 3 + more))
    return found


def without_days(text: str) -> str:
    """The text without the days that are read here, but with what else is said of them, as in "starting at 9 pm December 28"."""

    def rest(m) -> str:
        return " " if re.fullmatch(PLAIN, m[1], re.IGNORECASE) else m[1]

    return re.sub(r" (?=[.,;:!])", "", " ".join(LONG.sub(" ", END.sub(rest, START.sub(rest, SPAN.sub(" ", text)))).split())).removeprefix(", ")


def marked(text: str, park: str, names: list[str]) -> str:
    """The text with a character for each name, the longest first, so that no name is found in a longer one."""
    park = key(park)
    short = re.sub(r" national .*", "", park)
    for name in sorted({*names, park, short}, key=len, reverse=True):
        mark = PARK if name in (park, short) and name not in names else chr(FIRST + names.index(name))

        def put(m, mark=mark) -> str:
            before = re.search(r"([\w'-]+) $", m.string[: m.start()])
            longer = mark != PARK and before and before[1][0].isupper() and before[1].casefold() not in LINKING
            return m[0] if longer or m[0][0].islower() else mark

        text = re.sub(rf"(?<![\w-]){re.escape(name)}(?!{LONGER if mark != PARK else '[\\w-]'})", put, text, flags=re.IGNORECASE)
    return text


def closed_in(clause: str) -> str:
    """The marks of the trails that a part of a sentence says are closed."""
    direct = re.search(rf"^(.*?)({NAMES})(?:, [^,;:]+,)?((?:(?!{NAME}|[,;:]).)*?)(?: will be)?{IS} closed\b(?! to (?!{PEOPLE}))", clause, re.IGNORECASE)
    if direct:
        before, names, between = direct.groups()
        near = re.split(r", |\band |\bthat ", before)[-1]
        no = re.search(rf"{FACILITY}|\b(?:not|never|longer|open|reopen\w*|may|might|could|was|were)\b", f"{near} {between}", re.IGNORECASE)
        return "" if no else names
    turned = re.search(rf"^(.*?)\b(?:clos(?:ure|ures|ing)(?: of| on| along|:)|closed(?: on| along|:))(?: the)? ({NAMES})|^(.*?)({NAMES}) closures?\b", clause, re.IGNORECASE)
    if turned and not re.search(FACILITY, turned[1] or turned[3] or "", re.IGNORECASE):
        return turned[2] or turned[4]
    return ""


def not_now(sentences: list[str], now: datetime) -> tuple[set[str], tuple[int, int], bool]:
    """What these sentences say is no longer closed, or not yet: the marks of names, where the last one without a name is, and whether it is the park."""
    marks, last, park = set(), (-1, 0), False
    for i, s in enumerate(sentences):
        every = [today for today, _ in days(s, now, alone=True)]
        for k, clause in enumerate(re.split(CLAUSES, s)):
            said, names, closing = re.search(OVER, clause, re.IGNORECASE), re.findall(NAME, clause), re.search(CLOSING, clause, re.IGNORECASE)
            over = said and not re.search(NOT_YET, clause[: said.start()], re.IGNORECASE)
            bare = len(re.findall(r"\w+", re.sub(DAY, " ", without_days(clause), flags=re.IGNORECASE))) <= 2  # "Dates: January 4 - 9"
            bare &= not re.search(r"\bre-?open|\bend", clause, re.IGNORECASE)
            when = days(clause, now, alone=bool(closing or bare))
            past = any(ended(clause, now) or ([] if when else ended(s, now)))
            if closing:
                # A day in one part of a sentence is for the other parts too, when they have none. With two names, nobody knows whose it is.
                in_time = (all if len({*names}) > 1 else any)(today for today, _ in when) if when else all(every)
                over = over or past or not in_time or re.search(PLANNED, clause, re.IGNORECASE)
            elif when and bare:
                over = over or not any(today for today, _ in when)
            elif past or when and all(later for _, later in when):
                over = over or re.search(rf"{WORK}|\bre-?open", clause, re.IGNORECASE)
            if not over:
                continue
            # A name can be only the reason: "the trail will be closed starting January 4 for work on Slide Road".
            marks |= {*names}
            of_park = bool(re.search(PLACE, clause, re.IGNORECASE))
            park |= of_park
            if re.search(ALL_NAMED, clause, re.IGNORECASE) or not (names or of_park or re.search(rf"(?i:{FACILITY})|{OTHER_NAME}", clause)):
                last = i, k
    return marks, last, park


def read(alert: dict, code: str, trails: set[str], roads: set[str], now: datetime) -> Alert | None:
    """What an alert closes now, or None when it is about no closure. `trails` and `roads` are those of the park, as `key` has them."""
    park = re.sub(r" \(.*", "", PARKS[code][0])
    texts = [words(t) for x in (alert["title"], alert["description"]) for t in re.split(r"\n\s*\n", x or "")]
    known = [n for n in sorted(trails | roads) if " " in n and n in key(" ".join(texts))]
    sentences = [s for t in texts for s in re.split(r"(?<=[.!?])\s+", marked(t, park, known))]
    closing = [(i, s) for i, s in enumerate(sentences) if re.search(CLOSING, re.sub(NEARBY, " ", s, flags=re.IGNORECASE), re.IGNORECASE)]
    is_open = any(re.search(OPEN, s, re.IGNORECASE) for s in sentences)
    whole, doubt, shut = False, False, set()
    untold = any(re.search(UNSURE, s, re.IGNORECASE) for s in sentences)
    partly = is_open or untold or any(re.search(SOME, s, re.IGNORECASE) for s in sentences)
    over, last, free = not_now(sentences, now)
    islands = r"|all (?:of )?(?:the )?(?:park )?islands" if code in ISLANDS else ""
    for i, s in closing:
        rest = without_days(s)
        dated = re.search(UNREAD, rest, re.IGNORECASE)
        later = re.search(r"\bwill be closed\b", rest, re.IGNORECASE) and not days(s, now)
        unsure = bool(dated or later or re.search(rf"{HOURS}|{MAYBE}|{PART}", rest, re.IGNORECASE))
        rest = re.sub(r"\bwill be closed\b", "is closed", rest, flags=re.IGNORECASE) if not later else rest
        if re.search(WHOLE % islands, rest, re.IGNORECASE):
            hours = dated or later or re.search(rf"{HOURS}|{DOUBT}", rest, re.IGNORECASE) or not re.search((WHOLE % islands) + FOR_ALL, rest, re.IGNORECASE)
            if hours or is_open or untold or free or last > (-1, 0):
                doubt = True
            else:
                whole = True
        for k, clause in enumerate(re.split(CLAUSES, rest)):
            names = {*re.findall(NAME, closed_in(clause))} - over if (i, k) >= last else set()  # what is said later counts
            shut |= names
            partly |= bool(names) and not re.search(SURE, clause.strip(" ,"), re.IGNORECASE)
        partly |= unsure
    whole &= not doubt
    named, shut = ({known[ord(c) - FIRST] for c in marks} for marks in (re.findall(NAME, " ".join(sentences)), shut))
    shut &= trails
    others = [s for _, s in closing if not re.search(OTHERS, s, re.IGNORECASE)]
    wide = any(re.search(WIDE, s, re.IGNORECASE) and not re.search(NAME, s) for s in others) and not alert["road_closure_road_names"]
    wide |= any(re.search(MANY, s, re.IGNORECASE) for s in others)
    told = any(re.search(NAME, s) for _, s in closing)
    on_road = (alert["road_closure_event_type"] or "no") != "no" or bool(alert["road_closure_road_names"])
    if not (closing or on_road or "closure" in (alert["category"] or "").casefold()):
        return None
    given = {key(n) for n in re.split(r"[,;]", words(alert["road_closure_road_names"])) if n.strip()}
    elsewhere = bool(given) or bool(closing) and all(re.search(ELSEWHERE, s) for _, s in closing)
    return Alert(
        note=note_of(alert),
        status="Park Closure" if alert["category"] == "Park Closure" else "Closed",
        whole=whole,
        trails={} if whole else dict.fromkeys(sorted(shut), partly),
        about=frozenset((named | given) - shut),
        everyone=not whole and (doubt or wide or not (told or elsewhere)),
    )
