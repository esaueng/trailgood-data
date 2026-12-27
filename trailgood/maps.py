"""Take the trails out of official map sheets: `python -m trailgood.maps [SHEET...]` writes maps/<sheet>.geojson.

A PDF map drawn from survey data keeps its trails as lines, in a layer of their own, and says where on earth the page
lies. So nothing is traced or guessed here. The sheets change every few years, which is why the result is kept in git
and is not part of the daily work. Needs `pip install -e '.[maps]'`.
"""

import hashlib
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import shapely
from pyproj import Transformer

from .sources import download

ROOT = Path(__file__).resolve().parent.parent
NPS = "https://www.nps.gov/npgallery/GetAsset/"
PUBLIC = (
    "The National Park Service maps are government produced and are in the public domain. Anyone may, without restriction "
    "under U.S. copyright laws: Reproduce the work in print or digital form; Create derivative works"
)
SHEETS = {  # who made it, where it is, its terms, and the layers that hold trails
    "isle-royale": ("National Park Service", NPS + "04c7d59d-3a6d-44e7-aa70-850cbbe00b85", PUBLIC, {"Trails (generalized)"}),
    "pictured-rocks": ("National Park Service", NPS + "d8a6f628-fd8a-4f04-8f63-8812220f9526", PUBLIC, {"Trails"}),
    "sleeping-bear": ("National Park Service", NPS + "480ece0a-3901-4981-add3-1b1f4c70a099", PUBLIC, {"Trails", "Heritage Trail"}),
}
POINT = 0.0254 / 72  # m of paper in one unit of a page
FIT = 1.0  # m: how well the page must fit the ground it names


def placed(page):
    """From points on the page to longitude and latitude, and the metres on the ground that a point on the page covers."""

    def size(view) -> float:
        west, south, east, north = map(float, view["/BBox"])
        return abs((east - west) * (north - south))

    view = max((v.get_object() for v in page["/VP"] if "/Measure" in v.get_object()), key=size)
    measure, (x0, y0, x1, y1) = view["/Measure"].get_object(), map(float, view["/BBox"])
    system = measure["/GCS"].get_object()
    there = Transformer.from_crs(4326, int(system["/EPSG"]) if "/EPSG" in system else str(system["/WKT"]), always_xy=True)
    ground = np.array([float(v) for v in measure["/GPTS"]]).reshape(-1, 2)
    share = np.array([float(v) for v in measure["/LPTS"]]).reshape(-1, 2)
    corners = np.c_[x0 + share[:, 0] * (x1 - x0), y0 + share[:, 1] * (y1 - y0), np.ones(len(share))]
    known = np.c_[there.transform(ground[:, 1], ground[:, 0])]
    fit, *_ = np.linalg.lstsq(corners, known, rcond=None)
    if (off := np.hypot(*(corners @ fit - known).T).max()) > FIT:
        raise ValueError(f"The page does not fit the ground it names: {off:.1f} m off")

    def to_degrees(points):
        return np.c_[there.transform(*(np.c_[points, np.ones(len(points))] @ fit).T, direction="INVERSE")]

    return to_degrees, float(np.sqrt(abs(np.linalg.det(fit[:2]))))


def _then(a: list[float], b: list[float]) -> list[float]:
    """The change of coordinates `a`, followed by `b`."""
    (p, q, r, s, t, u), (v, w, x, y, z, k) = a, b
    return [p * v + q * x, p * w + q * y, r * v + s * x, r * w + s * y, t * v + u * x + z, t * w + u * y + k]


def drawn(page, reader, layers: set[str]) -> list:
    """Every line the page strokes in these layers, as points on the page."""
    from pypdf.generic import ContentStream

    found = []

    def name(resources, key) -> str | None:
        layer = resources.get("/Properties", {}).get_object().get(key) if "/Properties" in resources else None
        return None if layer is None else layer.get_object().get("/Name")

    def walk(stream, resources, matrix, inside):
        stack, marks, lines = [], [], []
        for given, operator in ContentStream(stream, reader).operations:
            op = operator.decode("latin1")
            if op == "q":
                stack.append(matrix)
            elif op == "Q":
                matrix = stack.pop()
            elif op == "cm":
                matrix = _then([float(v) for v in given], matrix)
            elif op in ("BDC", "BMC"):
                marks.append(name(resources, given[1]) if op == "BDC" and given[0] == "/OC" else None)
            elif op == "EMC":
                marks.pop()
            elif op == "m":
                lines.append([tuple(map(float, given))])
            elif op == "l":
                lines[-1].append(tuple(map(float, given)))
            elif op in ("c", "v", "y"):
                points = np.array(given, dtype=float).reshape(-1, 2)
                start = np.array(lines[-1][-1])
                a, b, end = points if op == "c" else (start, *points) if op == "v" else (points[0], points[1], points[1])
                for t in np.linspace(0, 1, 9)[1:]:
                    at = (1 - t) ** 3 * start + 3 * (1 - t) ** 2 * t * a + 3 * (1 - t) * t**2 * b + t**3 * end
                    lines[-1].append(tuple(at))
            elif op == "h" and lines:
                lines[-1].append(lines[-1][0])
            elif op in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"):
                if op in ("S", "s") and layers & {*inside, *marks}:
                    turn = np.array(matrix[:4]).reshape(2, 2)
                    found.extend(np.array(line) @ turn + matrix[4:] for line in lines if len(line) > 1)
                lines = []
            elif op == "Do":
                form = resources["/XObject"].get_object()[given[0]].get_object()
                if form["/Subtype"] == "/Form":
                    own = {form["/OC"].get_object().get("/Name")} if "/OC" in form else set()
                    moved = _then([float(v) for v in form.get("/Matrix", [1, 0, 0, 1, 0, 0])], matrix)
                    walk(form, form.get("/Resources", resources).get_object(), moved, {*inside, *marks, *own})

    walk(page.get_contents(), page["/Resources"].get_object(), [1, 0, 0, 1, 0, 0], set())
    return found


def sheet(path: Path, layers: set[str]) -> tuple[list, int]:
    """The trails of a map in longitude and latitude, and its scale."""
    from pypdf import PdfReader

    reader = PdfReader(path)
    to_degrees, metres = placed(reader.pages[0])
    lines = [shapely.linestrings(to_degrees(points)) for points in drawn(reader.pages[0], reader, layers)]
    lines = [g for g in shapely.set_precision(np.array(lines, dtype=object), 0.000001) if not g.is_empty]
    if not lines:
        raise ValueError(f"{path.name} has nothing in {sorted(layers)}")
    return lines, round(metres / POINT)


def main(names: list[str]) -> None:
    for name in names or SHEETS:
        owner, url, terms, layers = SHEETS[name]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "map.pdf"
            download(url, path)
            lines, scale = sheet(path, layers)
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        about = {"owner": owner, "source": url, "terms": terms, "layers": sorted(layers), "scale": scale}
        about |= {"retrieved": datetime.now(UTC).isoformat(timespec="seconds"), "sha256": checksum}
        body = ",\n".join(json.dumps({"type": "Feature", "properties": {}, "geometry": shapely.geometry.mapping(g)}) for g in lines)
        head = json.dumps({"type": "FeatureCollection", **about}, indent=1)[:-2]
        (ROOT / "maps").mkdir(exist_ok=True)
        (ROOT / "maps" / f"{name}.geojson").write_text(f'{head},\n "features": [\n{body}\n]}}\n')
        print(f"{name}: {len(lines)} lines at 1:{scale}")


if __name__ == "__main__":
    main(sys.argv[1:])
