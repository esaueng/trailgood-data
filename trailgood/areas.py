"""The areas that alerts are for: `python -m trailgood.areas` writes weather/areas.json from the National Weather Service.

An alert names forecast zones, counties or fire weather zones, and only a few have an outline of their own. The outlines of the
areas change about once a year and take some hundred requests, so they are kept here. They have fewer points than the originals
and are a little larger, with lakes and small bays filled, so that no place in an area is ever left out.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import shapely

from . import noaa
from .appfiles import encoded

API = "https://api.weather.gov"
FILE = Path(__file__).resolve().parent.parent / "weather" / "areas.json"
NAME = re.compile(r"(forecast|county|fire)/([A-Z]{2}[CZ]\d{3})")
OFF = 0.003  # degrees, 200 to 330 m: how much larger an outline is than the original, before it gets fewer points


def name_of(url: str) -> str | None:
    """`forecast/MIZ016` for the address of an area, or None when it is not one that is known here."""
    name = url.removeprefix(f"{API}/zones/")
    return name if NAME.fullmatch(name) else None


def simple(geometry) -> list[str]:
    """The outer lines of an area as encoded polylines. Islands stay, and holes are filled."""
    geometry = shapely.make_valid(geometry)
    around = shapely.simplify(shapely.buffer(geometry, OFF, quad_segs=2), OFF * 0.6)
    if not around.covers(geometry):  # simplifying can cut a corner more than it should
        around = shapely.buffer(geometry, OFF, quad_segs=2)
    outer = [shapely.Polygon(p.exterior) for p in shapely.get_parts(around) if p.geom_type == "Polygon"]
    return [encoded(shapely.get_coordinates(p).tolist()) for p in shapely.get_parts(shapely.union_all(outer))]


def load(name: str) -> list[str]:
    if not NAME.fullmatch(name):
        raise ValueError("Not the name of an area")
    found = json.loads(noaa.get(f"{API}/zones/{name}", accept="application/geo+json"))["geometry"]
    if not found:
        raise noaa.Missing(f"{name} has no outline")
    return simple(shapely.from_geojson(json.dumps(found)))


def points(line: str) -> list[tuple[float, float]]:
    """An encoded polyline as (lon, lat)."""
    numbers, value, shift = [], 0, 0
    for c in line:
        bits = ord(c) - 63
        value |= (bits & 31) << shift
        shift += 5
        if bits < 32:
            numbers.append(~(value >> 1) if value & 1 else value >> 1)
            value = shift = 0
    lat = lon = 0
    found = []
    for a, b in zip(numbers[::2], numbers[1::2], strict=True):
        lat, lon = lat + a, lon + b
        found.append((lon / 1e5, lat / 1e5))
    return found


def shape(lines: list[str]):
    return shapely.union_all([shapely.Polygon(points(line)) for line in lines])


def kept() -> dict[str, list[str]]:
    """The areas in the repository. One that has the same outline as another only names it."""
    found = json.loads(FILE.read_text())["areas"]
    return {name: found[lines] if isinstance(lines, str) else lines for name, lines in found.items()}


def michigan(areas: dict[str, list[str]]):
    """All land of the state."""
    counties = [shape(lines) for name, lines in areas.items() if name.startswith("county/MIC")]
    if len(counties) != 83:
        raise ValueError("Michigan has 83 counties")
    return shapely.union_all(counties)


def main() -> None:
    names = []
    for kind in ("county", "forecast", "fire"):
        listed = json.loads(noaa.get(f"{API}/zones?area=MI&type={kind}", accept="application/geo+json"))["features"]
        names += sorted(f"{kind}/{zone['properties']['id']}" for zone in listed)
    with ThreadPoolExecutor(4) as pool:
        found = dict(zip(names, pool.map(load, names), strict=True))
    first = {}
    for name, lines in found.items():
        first.setdefault(json.dumps(lines), name)
    areas = {name: lines if first[json.dumps(lines)] == name else first[json.dumps(lines)] for name, lines in found.items()}
    michigan(found)
    FILE.parent.mkdir(exist_ok=True)
    FILE.write_text(json.dumps({"source": f"{API}/zones", "areas": areas}, indent=0) + "\n")
    print(f"{len(areas)} areas in {FILE.name}, {sum(isinstance(a, str) for a in areas.values())} of them the same as another")


if __name__ == "__main__":
    main()
