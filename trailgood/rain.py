"""Pictures for a rain map: what the radar saw last, and what the HRRR model expects for each of the next hours.

Every picture is laid out like the app's map, in Web Mercator, and has a number for each of its points: nothing, light, moderate
or heavy, and whether that is rain, snow or a mix. The radar (MRMS) sees every 2 minutes and 1 km, the model has 3 km.
"""

import gzip
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import numpy as np

from . import grib, grids, noaa

WEST, SOUTH, EAST, NORTH = -92.5, 40.9, -81.5, 49.1  # wider than the state, so that one sees what is coming
WIDTH = 368  # points for the model, about 2.4 km each
FINER = 2  # so many times as many for the radar
HOURS = 18
OLDEST = timedelta(minutes=30)  # a radar picture older than this is left out: then the radar has a problem
NAMES = ["none", "light rain", "moderate rain", "heavy rain", "light mix", "moderate mix", "heavy mix", "light snow", "moderate snow", "heavy snow"]
UNSEEN = 255  # not known: out of reach of every radar, or missing in the source
# Water in mm an hour from which it is light, moderate and heavy: for rain as the Weather Service defines it (0.1 and 0.3 inches),
# and for snow, a tenth as heavy for its depth, about where one sees less than a half and a quarter of a mile.
RAIN, SNOW = (0.1, 2.5, 7.6), (0.1, 1.0, 2.5)
MODEL = {  # field: how the list of the HRRR names it, and what its message has to say it is
    "rate": ("PRATE:surface:{h} hour fcst:", (0, 1, 7)),
    "rain": ("CRAIN:surface:{h} hour fcst:", (0, 1, 33)),
    "freezing": ("CFRZR:surface:{h} hour fcst:", (0, 1, 34)),
    "sleet": ("CICEP:surface:{h} hour fcst:", (0, 1, 35)),
    "snow": ("CSNOW:surface:{h} hour fcst:", (0, 1, 36)),
}
RADAR = {"rate": ("PrecipRate_00.00", (209, 6, 1)), "flag": ("PrecipFlag_00.00", (209, 6, 0))}
RAIN_FLAGS, SNOW_FLAGS = (1, 2, 6, 7, 10, 91, 96), (3, 4)  # rain of every kind, also with hail; snow


def _up(lat):
    return np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))


def height(width: int) -> int:
    """So that a point is as high as it is wide."""
    return round(width * (_up(NORTH) - _up(SOUTH)) / math.radians(EAST - WEST))


def places(width: int) -> tuple[np.ndarray, np.ndarray]:
    """The longitude and the latitude of the middle of each point, the first row in the north."""
    rows = height(width)
    lon = WEST + (np.arange(width) + 0.5) * (EAST - WEST) / width
    up = _up(NORTH) - (np.arange(rows) + 0.5) * (_up(NORTH) - _up(SOUTH)) / rows
    return np.meshgrid(lon, np.degrees(2 * np.arctan(np.exp(up)) - np.pi / 2))


def nearest(grid, width: int) -> tuple[np.ndarray, np.ndarray]:
    x, y = (np.rint(v).astype(int) for v in grid.index(*places(width)))
    if x.min() < 0 or y.min() < 0 or x.max() >= grid.nx or y.max() >= grid.ny:
        raise ValueError("The map is not inside the grid")
    return x, y


def steps(rate: np.ndarray, rain: np.ndarray, snow: np.ndarray, ice: np.ndarray) -> np.ndarray:
    """The number for each point, as in NAMES. `rate` is water in mm an hour, NaN where it is missing. What falls without a type counts as rain."""
    only_snow = snow & ~rain & ~ice
    how = np.where(only_snow, np.digitize(rate, SNOW), np.digitize(rate, RAIN))
    first = np.select([only_snow, ice | (rain & snow)], [6, 3], 0)
    return np.where(np.isnan(rate), UNSEEN, np.where(how > 0, first + how, 0)).astype(np.uint8)


def newest_run(now: datetime, workers: int, back: int = 6) -> tuple[datetime, list[dict[str, noaa.Message]]]:
    """The newest run of the HRRR of which all hours are there, and the messages to get for each of them."""
    for ago in range(back):
        run = noaa.hour(now) - timedelta(hours=ago)
        file = f"hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsfcf"
        there = set(noaa.names(noaa.HRRR, file))
        urls = [f"{file}{h:02}.grib2" for h in range(1, HOURS + 1)]
        if not all(name in there and f"{name}.idx" in there for name in urls):
            continue
        with ThreadPoolExecutor(workers) as pool:
            listed = list(pool.map(lambda name: {m.what: m for m in noaa.messages(noaa.HRRR + name)}, urls))
        wanted = [{key: found.get(what.format(h=h)) for key, (what, _) in MODEL.items()} for h, found in enumerate(listed, 1)]
        if all(m is not None for hour in wanted for m in hour.values()):
            return run, wanted
    raise noaa.Missing("No run of the HRRR in the last hours is all there")


def expected(now: datetime, workers: int = 16) -> tuple[datetime, list[tuple[datetime, np.ndarray]]]:
    """When the model ran, and its picture for each hour that is not over."""
    run, hours = newest_run(now, workers)
    wanted = [(h, key, message) for h, hour in enumerate(hours, 1) if run + timedelta(hours=h) >= noaa.hour(now) for key, message in hour.items()]
    first = grib.read(noaa.load(wanted[0][2]))
    x, y = nearest(first.grid, WIDTH)
    rows = int(y.min()), int(y.max()) + 1

    def one(item) -> np.ndarray:
        h, key, message = item
        field = grib.read(noaa.load(message), rows)
        if field.about != MODEL[key][1] or field.run != run or field.valid != run + timedelta(hours=h) or field.grid != first.grid:
            raise ValueError(f"{message.what} is something else than its list says")
        return field.values[y - rows[0], x]

    with ThreadPoolExecutor(workers) as pool:
        got = {(h, key): values for (h, key, _), values in zip(wanted, pool.map(one, wanted), strict=True)}
    pictures = []
    for h in sorted({h for h, _ in got}):
        rain, freezing, sleet, snow = (got[h, key] > 0.5 for key in ("rain", "freezing", "sleet", "snow"))
        # Without one of the types nobody knows what falls there.
        missing = np.any([np.isnan(got[h, key]) for key in MODEL], axis=0)
        pictures.append((run + timedelta(hours=h), steps(np.where(missing, np.nan, got[h, "rate"] * 3600), rain, snow, freezing | sleet)))
    return run, pictures


def seen(now: datetime) -> tuple[datetime, np.ndarray] | None:
    """What the radar saw last, and when. None when that is too long ago to be of use."""
    times = []
    for kind, _ in RADAR.values():
        found = {}
        for at in {noaa.hour(now - timedelta(hours=ago)) for ago in (0, 1)}:
            for name in noaa.names(noaa.MRMS, f"CONUS/{kind}/{at:%Y%m%d}/MRMS_{kind}_{at:%Y%m%d-%H}"):
                if m := re.search(r"_(\d{8}-\d{6})\.grib2\.gz$", name):
                    found[datetime.strptime(m[1], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)] = name
        times.append(found)
    both = {at for at in times[0].keys() & times[1].keys() if at <= now}
    if not both or now - max(both) > OLDEST:
        return None
    at = max(both)
    fields = []
    for (_, about), found in zip(RADAR.values(), times, strict=True):
        field = grib.read(gzip.decompress(noaa.get(noaa.MRMS + found[at])))
        if field.about != about or field.valid != at:
            raise ValueError(f"{found[at]} is something else than its name says")
        x, y = nearest(field.grid, WIDTH * FINER)
        fields.append(field.values[y, x])
    rate, flag = fields
    rate = np.where((rate >= 0) & (flag >= 0), rate, np.nan)  # below 0 are its own signs for "missing" and "not reached"
    return at, steps(rate, np.isin(flag, RAIN_FLAGS), np.isin(flag, SNOW_FLAGS), np.zeros(rate.shape, bool))


def encode(run: datetime, pictures: list[tuple[datetime, np.ndarray]], radar: tuple[datetime, np.ndarray] | None) -> bytes:
    """One part for each picture: a byte for each point, row by row from the northwest."""
    parts, frames = grids.Parts(), []
    for kind, (at, picture) in [("radar", radar)] * (radar is not None) + [("forecast", p) for p in pictures]:
        rows, width = picture.shape
        frames.append({"kind": kind, "at": int(at.timestamp()), "width": width, "height": rows, "part": parts.add(picture.tobytes())})
    head = {"format": 1, "kind": "rain", "model": "HRRR", "radar": "MRMS", "run": int(run.timestamp()), "projection": "EPSG:3857"}
    head |= {"west": WEST, "south": SOUTH, "east": EAST, "north": NORTH, "names": NAMES, "unseen": UNSEEN, "frames": frames}
    return grids.pack(head, parts)


def decode(data: bytes) -> tuple[dict, list[np.ndarray]]:
    head = grids.head(data)
    return head, [np.frombuffer(grids.part(data, f["part"]), np.uint8).reshape(f["height"], f["width"]) for f in head["frames"]]


def make(now: datetime, workers: int = 16) -> tuple[bytes, datetime, datetime | None]:
    """The file, when the model ran, and when the radar saw what it shows."""
    run, pictures = expected(now, workers)
    try:
        radar = seen(now)
    except (OSError, ValueError, noaa.Missing) as error:  # the hours to come are worth having without it
        print(f"::warning title=No radar::{' '.join(str(error).split())}")
        radar = None
    return encode(run, pictures, radar), run, radar and radar[0]
