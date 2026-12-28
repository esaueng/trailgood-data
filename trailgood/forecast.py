"""The forecast for all of Michigan, from the National Blend of Models, in one file.

The Blend has a value for every 2.5 km. Here it is taken at every 0.05 degrees of latitude and 0.07 of longitude, about 5.5 km,
and a phone interpolates between the four around a place. At 95 of 100 trails that is within 0.8 °C of the full grid, while the
forecast itself is off by more. Numbers are rounded to a step that the file states.
"""

import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
import shapely

from . import grib, grids, noaa

WEST, SOUTH, D_LON, D_LAT, NX, NY = -90.65, 41.55, 0.07, 0.05, 121, 138
TILE = 16  # cells
AROUND = 0.08  # degrees: so that every place on land has all four values around it
LEAST, MOST = 168, 186  # hours the forecast has to reach, and beyond which nothing is taken
UNKNOWN = 255
TOP = 250  # the largest number in a byte
KINDS = ("none", "rain", "snow", "mix", "ice")
WATER = (0, 0.1, 0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12.5, 15, 20, 25, 30, 40, 50, 60, 80, 100, 125, 150, 200)  # mm
SNOW = (0, 0.1, 0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12.5, 15, 20, 25, 30, 40, 50, 60, 80, 100, 150, 200)  # cm
FOG = 1000.0  # m: from this distance on one speaks of fog


@dataclass(frozen=True)
class Wanted:
    """A field of the Blend: how its list names it, what its message has to say it is, and how to get our unit."""

    pattern: str  # with {h} for the hour, or {a} and {b} for a time
    about: tuple[int, int, int]
    times: float = 1.0
    plus: float = 0.0


AT = {
    "temperature": Wanted("TMP:2 m above ground:{h} hour fcst:", (0, 0, 0), plus=-273.15),
    "feels": Wanted("APTMP:2 m above ground:{h} hour fcst:", (0, 0, 21), plus=-273.15),
    "wind": Wanted("WIND:10 m above ground:{h} hour fcst:", (0, 2, 1)),
    "gust": Wanted("GUST:10 m above ground:{h} hour fcst:", (0, 2, 22)),
    "clouds": Wanted("TCDC:surface:{h} hour fcst:", (0, 6, 1)),
    "rainy": Wanted("PTYPE:surface:{h} hour fcst:prob >=1 <2:prob fcst 1/1", (0, 1, 19)),
    "freezing": Wanted("PTYPE:surface:{h} hour fcst:prob >=3 <4:prob fcst 1/1", (0, 1, 19)),
    "snowy": Wanted("PTYPE:surface:{h} hour fcst:prob >=5 <7:prob fcst 1/1", (0, 1, 19)),
    "sleet": Wanted("PTYPE:surface:{h} hour fcst:prob >=8 <9:prob fcst 1/1", (0, 1, 19)),
}
SEEN = Wanted("VIS:surface:{h} hour fcst:", (0, 19, 0))  # not for every hour
OVER = {
    "chance": Wanted("APCP:surface:{a}-{b} hour acc fcst:prob >0.254:prob fcst 255/255", (0, 1, 8)),
    "water": Wanted("APCP:surface:{a}-{b} hour acc fcst:", (0, 1, 8)),
    "snow": Wanted("ASNOW:surface:{a}-{b} hour acc fcst:", (0, 1, 29), times=100),
}
THUNDER = Wanted("TSTM:surface:{a}-{b} hour acc fcst:probability forecast", (0, 19, 2))
HIGH = Wanted("TMAX:2 m above ground:{a}-{b} hour max fcst:", (0, 0, 4), plus=-273.15)

# How each field is rounded: a step and what 0 stands for, or the numbers themselves. And what the bytes are the difference to.
SCALES = {
    "temperature": {"step": 0.5, "zero": -60.0, "delta": ["time", "place"]},
    "feels": {"step": 0.5, "zero": -60.0, "delta": ["temperature", "time", "place"]},
    "high": {"step": 0.5, "zero": -60.0, "delta": ["time", "place"]},
    "wind": {"step": 0.5, "zero": 0.0, "delta": ["time", "place"]},
    "gust": {"step": 0.5, "zero": 0.0, "delta": ["time", "place"]},
    "clouds": {"step": 10.0, "zero": 0.0, "delta": ["place"]},
    "chance": {"step": 5.0, "zero": 0.0, "delta": ["place"]},
    "water": {"levels": list(WATER), "delta": ["place"]},
    "snow": {"levels": list(SNOW), "delta": ["place"]},
    "kind": {"names": list(KINDS), "delta": ["place"]},
    "thunder": {"step": 5.0, "zero": 0.0, "delta": ["place"]},
    "fog": {"names": ["no", "yes"], "delta": ["place"]},
}
UNITS = {"temperature": "°C", "feels": "°C", "high": "°C", "wind": "m/s", "gust": "m/s", "clouds": "%", "chance": "%"}
UNITS |= {"water": "mm", "snow": "cm", "thunder": "%"}


@dataclass(frozen=True)
class Plan:
    """The messages to get from one run, and the hours after it that they are for."""

    run: datetime
    hours: list[int]
    spans: list[tuple[int, int]]
    thunder: list[tuple[int, int]]
    highs: list[tuple[int, int]]
    seen: list[int]
    messages: dict[tuple[str, int, int], noaa.Message]  # by field, beginning and end


def tiling(spans: set[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]] | None:
    """The spans that follow each other from start to end without a gap, as many and so as short as possible."""
    best = {start: (0, None)}
    for a, b in sorted(spans):  # by where they begin, so whatever leads to `a` is known
        if a in best and b <= end and (b not in best or best[a][0] + 1 > best[b][0]):
            best[b] = best[a][0] + 1, a
    if end not in best:
        return None
    found, at = [], end
    while at != start:
        found.append((best[at][1], at))
        at = best[at][1]
    return found[::-1]


def plan(run: datetime, listed: list[noaa.Message]) -> Plan:
    """Chooses what to get. Raises Missing when the run is not all there yet, or does not reach far enough."""
    by_name = {m.what: m for m in listed}
    spans = {(int(m[1]), int(m[2])) for name in by_name if (m := re.search(r":(\d+)-(\d+) hour (?:acc|max) fcst:", name))}
    messages = {}

    def has(key: str, wanted: Wanted, a: int, b: int) -> bool:
        found = by_name.get(wanted.pattern.format(h=b, a=a, b=b))
        if found:
            messages[key, a, b] = found
        return found is not None

    there = {h for h in range(1, MOST + 1) if all([has(key, wanted, h, h) for key, wanted in AT.items()])}
    rain = {(a, b) for a, b in spans if b <= MOST and all([has(key, wanted, a, b) for key, wanted in OVER.items()])}
    storm = {(a, b) for a, b in spans if b <= MOST and has("thunder", THUNDER, a, b)}
    # To the last time that everything has. Rain comes in sixths of a day in the end, and those begin at 0, 6, 12 and 18 UTC.
    for end in range(MOST, LEAST - 1, -1):
        over, thunder = tiling(rain, 1, end), tiling(storm, 1, end)
        if over and thunder and end in there:
            break
    else:
        raise noaa.Missing(f"The run of {run:%H} UTC is not all there")
    hours, at = [], 1
    while at <= end:
        hours.append(at)
        at = next((h for h in (at + 1, at + 2, at + 3) if h in there), end + 1)
    if hours[-1] != end or hours[:36] != list(range(1, 37)):
        raise noaa.Missing(f"The run of {run:%H} UTC has a gap")
    highs = sorted((a, b) for a, b in spans if b <= end and has("high", HIGH, a, b))
    seen = [h for h in hours if has("seen", SEEN, h, h)]
    used = {(key, h, h) for key in AT for h in hours} | {("seen", h, h) for h in seen} | {("high", a, b) for a, b in highs}
    used |= {(key, a, b) for key in OVER for a, b in over} | {("thunder", a, b) for a, b in thunder}
    return Plan(run, hours, over, thunder, highs, seen, {key: messages[key] for key in sorted(used)})


def newest(now: datetime, workers: int = 32, back: int = 8) -> Plan:
    """What to get from the newest run that is all there."""
    for ago in range(back):
        run = noaa.hour(now) - timedelta(hours=ago)
        folder = f"blend.{run:%Y%m%d/%H}/core/"
        names = [n for n in noaa.names(noaa.NBM, folder) if (m := re.search(r"\.f(\d{3})\.co\.grib2\.idx$", n)) and int(m[1]) <= MOST]
        if len(names) < 36:
            continue
        with ThreadPoolExecutor(workers) as pool:
            listed = [m for found in pool.map(lambda n: noaa.messages(noaa.NBM + n.removesuffix(".idx")), names) for m in found]
        try:
            return plan(run, listed)
        except noaa.Missing as error:
            print(f"{error}. Trying the one before.")
    raise noaa.Missing("No run of the National Blend of Models in the last hours is all there")


def places() -> tuple[np.ndarray, np.ndarray]:
    """The longitude and the latitude of every point of our grid, the first row in the south."""
    return np.meshgrid(WEST + D_LON * np.arange(NX), SOUTH + D_LAT * np.arange(NY))


def near(land) -> np.ndarray:
    """Which points of our grid are on this land or close to it."""
    return shapely.contains_xy(shapely.buffer(land, AROUND), *places())


def take(grid: grib.Lambert) -> tuple[np.ndarray, np.ndarray]:
    """The column and the row in the Blend nearest to each point of our grid."""
    x, y = (np.rint(v).astype(int) for v in grid.index(*places()))
    if x.min() < 0 or y.min() < 0 or x.max() >= grid.nx or y.max() >= grid.ny:
        raise ValueError("Our grid is not inside that of the Blend")
    return x, y


def fetch(what: Plan, workers: int = 32) -> dict[tuple[str, int, int], np.ndarray]:
    """Every field of the plan on our grid, in our units."""
    wanted = AT | OVER | {"thunder": THUNDER, "high": HIGH, "seen": SEEN}
    first = grib.read(noaa.load(next(iter(what.messages.values()))))
    x, y = take(first.grid)
    rows = int(y.min()), int(y.max()) + 1

    def one(item) -> np.ndarray:
        (key, a, b), message = item
        field, w = grib.read(noaa.load(message), rows), wanted[key]
        if field.about != w.about or field.run != what.run or field.valid != what.run + timedelta(hours=b) or field.grid != first.grid:
            raise ValueError(f"{message.what} is something else than its list says")
        return field.values[y - rows[0], x] * w.times + w.plus

    with ThreadPoolExecutor(workers) as pool:
        return dict(zip(what.messages, pool.map(one, what.messages.items()), strict=True))


def kind_of(types: list[np.ndarray], temperature: np.ndarray, chance: np.ndarray, snow: np.ndarray) -> np.ndarray:
    """What falls if anything does. `types` are the chances of rain, freezing rain, snow and sleet, in that order.

    Where the Blend gives no type although something may fall, the temperature decides, and near freezing it stays open.
    """
    rain, freezing, snowy, sleet = types
    total = rain + freezing + snowy + sleet
    share = lambda part: part / np.maximum(total, 1e-9)  # noqa: E731
    by_type = np.select([share(freezing + sleet) >= 0.25, share(snowy) >= 0.75, share(rain) >= 0.75], [4, 2, 1], 3)
    by_degrees = np.select([temperature <= 0, temperature >= 3], [2, 1], 3)
    kind = np.where(total >= 1, by_type, by_degrees)
    kind = np.where((kind == 1) & (snow >= 0.5), 3, kind)  # cm: snow that stays is more than rain alone
    return np.where(chance >= SCALES["chance"]["step"] / 2, kind, 0)


def rounded(name: str, values: np.ndarray) -> np.ndarray:
    """As the numbers in the file."""
    scale = SCALES[name]
    if "names" in scale:
        return values.astype(np.int16)
    if "levels" in scale:
        levels = np.array(scale["levels"])
        above = np.clip(np.searchsorted(levels, values), 1, len(levels) - 1)
        return np.where(values - levels[above - 1] < levels[above] - values, above - 1, above).astype(np.int16)
    # Half a step more, and then down: NumPy would round halves to the even number.
    return np.clip(np.floor((values - scale["zero"]) / scale["step"] + 0.5), 0, TOP).astype(np.int16)


def layers(what: Plan, fields: dict) -> dict[str, tuple[list[tuple[int, int]], np.ndarray]]:
    """The fields of the file: the hours each is for, and its rounded numbers by time, row and column."""
    # Looked at before anything is made of them: what falls and whether there is fog come out as something even without a value.
    for (name, a, b), values in fields.items():
        if name != "seen" and not np.isfinite(values).all():
            raise ValueError(f"{name}, hours {a} to {b}: the Blend has no value for a part of Michigan")
    seen = [h for h in what.seen if np.isfinite(fields["seen", h, h]).all()]
    at = [(h, h) for h in what.hours]
    made = {name: (at, np.stack([fields[name, h, h] for h in what.hours])) for name in ("temperature", "feels", "wind", "gust", "clouds")}
    if what.highs:
        made["high"] = what.highs, np.stack([fields["high", a, b] for a, b in what.highs])
    made |= {name: (what.spans, np.stack([fields[name, a, b] for a, b in what.spans])) for name in OVER}
    kinds = []
    for a, b in what.spans:
        inside = [h for h in what.hours if a <= h <= b]
        mean = lambda name: np.mean([fields[name, h, h] for h in inside], axis=0)  # noqa: B023, E731
        types = [mean(name) for name in ("rainy", "freezing", "snowy", "sleet")]
        kinds.append(kind_of(types, mean("temperature"), fields["chance", a, b], fields["snow", a, b]))
    made["kind"] = what.spans, np.stack(kinds)
    made["thunder"] = what.thunder, np.stack([fields["thunder", a, b] for a, b in what.thunder])
    if seen:
        made["fog"] = [(h, h) for h in seen], np.stack([fields["seen", h, h] < FOG for h in seen])
    return {name: (times, rounded(name, made[name][1])) for name in SCALES if name in made for times in [made[name][0]]}


def encode(run: datetime, made: dict, known: np.ndarray) -> bytes:
    """All of it in tiles of 16 by 16 points, each a part of its own with every field and every time.

    A tile begins with a 1 for each of its points that has values, or else a 0, row by row from the southwest. Then come the
    fields in the order of the head, each with its times, each of those with a byte for each point that has values. Bytes are
    differences, as SCALES says: to the temperature, then to the time before, then to the point before, all modulo 256.
    """
    parts, tiles = grids.Parts(), []
    for top in range(0, NY, TILE):
        for left in range(0, NX, TILE):
            window = np.s_[top : top + TILE, left : left + TILE]
            here = known[window]
            if not here.any():
                tiles.append(None)
                continue
            content = [here.astype(np.uint8).tobytes()]
            for name, (_, values) in made.items():
                numbers = values[:, *window][:, here]
                for to in SCALES[name]["delta"]:
                    if to == "temperature":
                        numbers = numbers - made[to][1][:, *window][:, here]
                    else:
                        numbers = np.diff(numbers, axis=0 if to == "time" else 1, prepend=0)
                content.append((numbers & 255).astype(np.uint8).tobytes())
            tiles.append(parts.add(b"".join(content)))
    fields = [
        {"name": name, **({"unit": UNITS[name]} if name in UNITS else {}), **SCALES[name]} | {"from": [a for a, _ in times], "to": [b for _, b in times]}
        for name, (times, _) in made.items()
    ]
    head = {"format": 1, "kind": "forecast", "model": "National Blend of Models", "run": int(run.timestamp())}
    head |= {"west": WEST, "south": SOUTH, "d_lon": D_LON, "d_lat": D_LAT, "nx": NX, "ny": NY, "tile": TILE, "fields": fields, "tiles": tiles}
    return grids.pack(head, parts)


def decode(data: bytes) -> tuple[dict, dict[str, np.ndarray]]:
    """The head and every field by time, row and column, with NaN where nothing is known. A phone reads only one tile."""
    head = grids.head(data)
    nx, ny, tile = head["nx"], head["ny"], head["tile"]
    found = {f["name"]: np.full((len(f["from"]), ny, nx), np.nan) for f in head["fields"]}
    across = math.ceil(nx / tile)
    for number, where in enumerate(head["tiles"]):
        if where is None:
            continue
        top, left = number // across * tile, number % across * tile
        high, wide = min(tile, ny - top), min(tile, nx - left)
        content = np.frombuffer(grids.part(data, where), np.uint8)
        here, at, raw = content[: high * wide].reshape(high, wide).astype(bool), high * wide, {}
        for f in head["fields"]:
            size = len(f["from"]) * here.sum()
            numbers = content[at : at + size].reshape(len(f["from"]), -1).astype(np.int64)
            at += size
            for to in reversed(f["delta"]):
                numbers = numbers + raw[to] if to == "temperature" else np.cumsum(numbers, axis=0 if to == "time" else 1)
            raw[f["name"]] = numbers = numbers & 255
            values = np.array(f["levels"])[numbers] if "levels" in f else numbers if "names" in f else f["zero"] + f["step"] * numbers
            found[f["name"]][:, top : top + high, left : left + wide][:, here] = values
        if at != len(content):
            raise ValueError("The file has more or less in it than it says")
    return head, found


def make(now: datetime, land, workers: int = 32) -> tuple[bytes, Plan]:
    what = newest(now, workers)
    return encode(what.run, layers(what, fetch(what, workers)), near(land)), what
