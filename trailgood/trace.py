"""Turn a picture of a trail map into lines: `python -m trailgood.trace [NAME...]` turns pictures/<name>.json into <name>.geojson.

A person or an AI says what is on the picture: which roads cross where, what colour the trails are, and roughly where each
one goes. Everything that is measured comes from the picture and from OpenStreetMap, and is refused when it does not fit:

- `points` are road crossings, by the names of the roads, or by OpenStreetMap's number for one without a name, such as
  way/123. Where they are on the ground is looked up. Then each one is left out in turn. How far the others miss it, or how
  far that moves a trail, whichever is worst, is the `accuracy` of the map.
- `trails` are points along each trail, in the order it is walked. The line between them follows the `ink`, which is one
  colour for all trails or one for each. A map without an embedded picture is drawn first, `wide` pixels across.
- `misplaced` are crossings that the map draws somewhere else, each with the reason. They are measured, but not used.
- `quotes` are words of the map, such as the length of a trail. They must be in the text of the PDF. A map that is only
  good for these has no `points`.
- `pages` is for a map that goes on over several pages. Each one is placed by itself, and has at least its number, as `page`.
  What it does not say goes for all pages. Each line has the `accuracy` of its page, and the map that of the worst one.

Such a line is only as good as the drawing. The build uses it to tell which mapped paths a trail takes. It becomes a part of the
route only where a hike says to `fill` a hole with it, and then a person has to approve that.
A map that its site hands out to people only can be saved by hand as .cache/pictures/<name>, whatever kind of file it is.

Needs `pip install -e '.[maps]'` and the OpenStreetMap extract of `python -m trailgood fetch`.
"""

import hashlib
import heapq
import json
import sys
import tempfile
from datetime import UTC, datetime
from itertools import combinations, pairwise
from pathlib import Path

import numpy as np
import shapely

from .geometry import LINK, METRES_PER_MILE, miles, to_degrees, to_metres
from .sources import download

ROOT = Path(__file__).resolve().parent.parent
FEWEST = 6  # road crossings. Three always fit
WORST = 50.0  # m: a map that places its own crossings worse than this cannot tell one path from the next
SAME = 50.0  # m: two roads can cross in several places this close, as where one has two lanes. They count as one
COARSE = 10.0  # m: the most that one pixel of a picture may cover
EVEN = 0.9  # a map has the same scale in every direction, but for a poor scan
SQUEEZED = 0.8  # unless someone fitted it to a page. It takes twice as many crossings to tell that from a mistake
MISPLACED = 0.1  # share of the crossings that a map may draw somewhere else
BEYOND = 0.3  # how far trails may reach outside the crossings, as a share of their extent
ON_INK = 0.9  # share of a traced line that must be on the trail's colour. Names and roads are printed over it
STRAY = 25  # pixels: how far a given point may be from the ink


def crossings(extract: Path, box) -> dict[frozenset, list]:
    """Where in the box two different roads meet, in metres. A road goes by its name and by its number, such as way/123."""
    import osmium
    from osmium.filter import KeyFilter

    west, south, east, north = box
    meeting, places = {}, {}
    ways = osmium.FileProcessor(str(extract), osmium.osm.NODE | osmium.osm.WAY).with_locations().with_filter(KeyFilter("highway"))
    for way in ways:
        if not way.is_way():
            continue
        road = way.tags.get("name"), f"way/{way.id}"
        for n in way.nodes:
            if n.location.valid() and west < n.lon < east and south < n.lat < north:
                meeting.setdefault(n.ref, set()).add(road)
                places[n.ref] = (n.lon, n.lat)
    found = {}
    for ref, roads in meeting.items():
        # Where one piece of a road goes over into the next, nothing meets.
        pairs = {frozenset((i, j)) for a, b in combinations(roads, 2) if a[0] is None or a[0] != b[0] for i in a for j in b if i and j}
        for pair in pairs:
            found.setdefault(pair, []).append(to_metres(shapely.Point(places[ref])))
    return found


def _spots(places: list) -> np.ndarray:
    """One point for each place where two roads meet, however many lanes they have there."""
    if not places:
        return np.zeros((0, 2))
    around = shapely.get_parts(shapely.union_all([p.buffer(SAME / 2) for p in places]))
    return np.array([shapely.get_coordinates(shapely.MultiPoint([p for p in places if area.covers(p)]).centroid)[0] for area in around])


def fitted(points: list[dict], found: dict[frozenset, list]):
    """The fits from the picture to metres on the ground, with all the points and without each one, and how far each one is off."""
    if len(points) < FEWEST:
        raise ValueError(f"{len(points)} road crossings, and it takes {FEWEST}")
    page = np.array([[*p["at"], 1] for p in points], dtype=float)
    ground, clear = np.zeros((len(points), 2)), np.zeros(len(points), dtype=bool)
    spots = [_spots(found.get(frozenset(p["roads"]), [])) for p in points]
    for i, (p, places) in enumerate(zip(points, spots, strict=True)):
        if not len(places):
            raise ValueError(f"{' and '.join(p['roads'])} do not meet here")
        if len(places) == 1:
            ground[i], clear[i] = places[0], True

    def fit(use):
        if np.linalg.matrix_rank(page[use]) < 3:
            raise ValueError("The road crossings are all on one line")
        return np.linalg.lstsq(page[use], ground[use], rcond=None)[0]

    # Where two roads meet more than once, it is the place nearest to where the clear ones put it. It is tested like the rest.
    for i in np.nonzero(~clear)[0]:
        away = np.hypot(*(np.array(spots[i]) - page[i] @ fit(clear)).T)
        ground[i] = spots[i][int(away.argmin())]
    alone = [~np.eye(len(points), dtype=bool)[i] for i in range(len(points))]
    without = [fit(others) for others in alone]
    # A place that is given twice would vouch for itself.
    for i, j in combinations(range(len(points)), 2):
        if np.hypot(*(ground[i] - ground[j])) < SAME:
            raise ValueError(f"{', and '.join(' and '.join(points[k]['roads']) for k in (i, j))} are one place")
    miss = [float(np.hypot(*(page[i] @ others - ground[i]))) for i, others in enumerate(without)]
    if (worst := max(miss)) > WORST:
        roads = " and ".join(points[int(np.argmax(miss))]["roads"])
        raise ValueError(f"The other crossings place {roads} {worst:.0f} m from where it is")
    best = fit(np.ones(len(points), dtype=bool))
    across, along = np.linalg.svd(best[:2], compute_uv=False)
    if along < (EVEN if len(points) < 2 * FEWEST else SQUEEZED) * across:
        raise ValueError(f"These crossings squeeze the picture to {along / across:.0%} in one direction")
    known = shapely.convex_hull(shapely.MultiPoint(page[:, :2]))
    middle, extent = shapely.get_coordinates(known.centroid)[0], 1 + 2 * BEYOND
    known = shapely.transform(known, lambda c: middle + (c - middle) * extent)
    return best, without, miss, known


def scale(fit) -> tuple[float, int]:
    """How many metres a pixel covers, and how many pixels LINK is: the widest a line may be, and the longest gap in it."""
    metres, hair = float(np.sqrt(abs(np.linalg.det(fit[:2])))), 1e-6  # as no computed scale is exact
    if metres > COARSE + hair:
        raise ValueError(f"A pixel covers {metres:.0f} m, which is too much to tell one path from the next")
    return metres, int(LINK / metres + hair)


def on_ground(points, fit) -> np.ndarray:
    return np.c_[points, np.ones(len(points))] @ fit


def inked(picture, colour, within: int, dash: int = 0) -> np.ndarray:
    """Which pixels have the colour of the trails. With `dash`, gaps up to that many pixels between dashes are filled."""
    from PIL import Image, ImageFilter

    pixels = np.asarray(picture.convert("RGB"), dtype=np.int16)
    ink = np.abs(pixels - np.array(colour, dtype=np.int16)).max(axis=2) <= within
    if dash:
        size = dash // 2 * 2 + 1
        grown = Image.fromarray(ink.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(size))
        ink = np.asarray(grown.filter(ImageFilter.MinFilter(size))) > 0
    return ink


def _shrunk(ink: np.ndarray, times: int):
    """The ink with one more pixel off all around, again and again. Beyond the picture there is none.

    By turns, a corner that touches counts as a side. So a slanting line loses about as much as an upright one.
    """
    for step in range(times):
        out = np.pad(ink, 1)
        ink = ink & out[:-2, 1:-1] & out[2:, 1:-1] & out[1:-1, :-2] & out[1:-1, 2:]
        if step % 2:
            ink &= out[:-2, :-2] & out[:-2, 2:] & out[2:, :-2] & out[2:, 2:]
        yield ink


def _depth(ink: np.ndarray, most: int = 40) -> np.ndarray:
    """How many pixels each one is from the edge of the ink, up to `most`."""
    depth = ink.astype(np.int16)
    for left in _shrunk(ink, most - 1):
        if not left.any():
            break
        depth += left
    return depth


def _lines_of(ink: np.ndarray, widest: int) -> np.ndarray:
    """The ink without the areas that are wider than `widest` pixels. A trail could be anywhere in one, or on its edge."""
    steps, odd = divmod(widest, 2)
    core = ink
    for core in _shrunk(ink, steps):
        if not core.any():
            return ink
    if odd:  # one more pixel, off one side only, and on again
        out = np.pad(core, ((0, 1), (0, 1)))
        out = np.pad(out[:-1, :-1] & out[1:, :-1] & out[:-1, 1:] & out[1:, 1:], ((1, 0), (1, 0)))
        core = out[1:, 1:] | out[:-1, 1:] | out[1:, :-1] | out[:-1, :-1]
    room = steps + 1
    clear = np.pad(~core, room, constant_values=True)
    for grown in _shrunk(clear, steps):
        clear = grown
    return ink & clear[room:-room, room:-room]


def _onto(ink: np.ndarray, point) -> tuple[int, int]:
    """The pixel of the ink nearest to a point, as row and column."""
    x, y = (int(round(v)) for v in point)
    top, left = max(0, y - STRAY), max(0, x - STRAY)
    rows, columns = np.nonzero(ink[top : y + STRAY + 1, left : x + STRAY + 1])
    away = np.hypot(rows + top - y, columns + left - x)
    if not len(away) or away.min() > STRAY:
        raise ValueError(f"No trail within {STRAY} pixels of {x}, {y}")
    best = int(away.argmin())
    return int(rows[best]) + top, int(columns[best]) + left


def _leg(ink: np.ndarray, a: tuple[int, int], b: tuple[int, int]) -> list[tuple[int, int]]:
    """The way from one pixel to another that stays on the ink where it can, and in its middle."""
    room = 60 + max(abs(a[0] - b[0]), abs(a[1] - b[1])) // 2
    top, left = max(0, min(a[0], b[0]) - room), max(0, min(a[1], b[1]) - room)
    part = ink[top : max(a[0], b[0]) + room + 1, left : max(a[1], b[1]) + room + 1]
    depth = _depth(part)
    cost = np.where(part, 1 + 4 / np.maximum(depth, 1), 20.0)
    (height, width), start, end = part.shape, (a[0] - top, a[1] - left), (b[0] - top, b[1] - left)
    best, came, queue = np.full(part.shape, np.inf), {}, [(0.0, start)]
    best[start] = 0
    while queue:
        so_far, at = heapq.heappop(queue)
        if at == end:
            break
        if so_far > best[at]:
            continue
        for down in (-1, 0, 1):
            for right in (-1, 0, 1):
                to = (at[0] + down, at[1] + right)
                if (down or right) and 0 <= to[0] < height and 0 <= to[1] < width:
                    total = so_far + cost[to] * (1.4142 if down and right else 1)
                    if total < best[to]:
                        best[to], came[to] = total, at
                        heapq.heappush(queue, (total, to))
    way = [end]
    while way[-1] != start:
        way.append(came[way[-1]])
    return [(row + top, column + left) for row, column in reversed(way)]


def follow(ink: np.ndarray, thin: np.ndarray, points: list, metres: float, most: int) -> tuple[np.ndarray, float]:
    """The line of ink along these points, in pixels, and the share of it that is on the ink where that is `thin`.

    It may leave that for `most` pixels at a time.
    """
    stops = [_onto(ink, p) for p in points]
    way = [stops[0]]
    for a, b in pairwise(stops):
        way += _leg(ink, a, b)[1:]
    rows, columns = np.array(way).T
    on = thin[rows, columns]
    missing, longest = 0, 0
    for step in on:
        missing = 0 if step else missing + 1
        longest = max(longest, missing)
    share = float(on.mean())
    if share < ON_INK or longest > most:
        raise ValueError(f"{share:.0%} of the line is on the trail's colour, with a gap of {longest * metres:.0f} m near {points[0]}")
    line = np.c_[columns, rows].astype(float)
    # The way goes from pixel to pixel, so it is longer than the line it follows. The mean over a few of them is not.
    reach = 4
    if len(line) > 4 * reach:
        padded = np.r_[np.repeat(line[:1], reach, axis=0), line, np.repeat(line[-1:], reach, axis=0)]
        smooth = np.c_[[np.convolve(padded[:, i], np.ones(2 * reach + 1) / (2 * reach + 1), "valid") for i in (0, 1)]].T
        line = np.r_[line[:1], smooth[1:-1], line[-1:]]
    return shapely.get_coordinates(shapely.simplify(shapely.LineString(line), 0.7)), share


def left_over(ink: np.ndarray, lines: list[np.ndarray], frame, width: float, metres: float) -> float:
    """Miles of the trail's colour inside the frame that no line follows. Some of it can be something else."""
    from PIL import Image, ImageDraw

    size = ink.shape[1], ink.shape[0]
    inside, done = Image.new("1", size), Image.new("1", size)
    ImageDraw.Draw(inside).polygon([tuple(p) for p in frame], fill=1)
    pen = ImageDraw.Draw(done)
    for line in lines:
        pen.line([tuple(p) for p in line], fill=1, width=int(2.5 * width), joint="curve")
    rest = ink & np.asarray(inside) & ~np.asarray(done)
    # As many pixels a metre as the lines that were followed have.
    traced = sum(shapely.LineString(line).length for line in lines) * metres
    return float(rest.sum() / (ink & np.asarray(done)).sum()) * traced / METRES_PER_MILE


def picture_of(path: Path, page: int = 0, wide: int = 0):
    """The picture itself, or the one that fills a page of a PDF, or that page drawn `wide` pixels across."""
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 400_000_000
    if path.read_bytes()[:5] != b"%PDF-":
        return Image.open(path)
    if wide:
        from pypdfium2 import PdfDocument

        sheet = PdfDocument(path)[page]
        return sheet.render(scale=wide / sheet.get_width()).to_pil()
    from pypdf import PdfReader

    images = [i.image for i in PdfReader(path).pages[page].images if i.image is not None]
    if not images:
        raise ValueError(f"Page {page + 1} of {path.name} has no picture on it")
    return max(images, key=lambda i: i.size[0] * i.size[1])


def said(path: Path, quotes: list[str], page: int = 0) -> list[str]:
    """The quotes, which must all be in the text of a page of a PDF.

    Two programs read it. The first gives up on a page with too much drawn on it, and finds no text there.
    """
    from pypdf import PdfReader
    from pypdfium2 import PdfDocument

    missing = quotes
    for text in (lambda: PdfReader(path).pages[page].extract_text(), lambda: PdfDocument(path)[page].get_textpage().get_text_bounded()):
        if missing:
            words = " ".join(text().split())
            missing = [q for q in missing if q not in words]
    if missing:
        raise ValueError(f"{path.name} does not say {missing[0]!r}")
    return quotes


def off(misplaced: list[dict], fit, found: dict[frozenset, list]) -> list[dict]:
    """The crossings that a map draws somewhere else, and by how many metres."""
    away = []
    for p in misplaced:
        spots = _spots(found.get(frozenset(p["roads"]), []))
        if not len(spots):
            raise ValueError(f"{' and '.join(p['roads'])} do not meet here")
        away.append(p | {"miss": round(float(np.hypot(*(spots - on_ground([p["at"]], fit)).T).min()), 1)})
    return away


def traced(picture, plan: dict, found: dict[frozenset, list]) -> tuple[list[tuple[str, object]], dict]:
    """The trails of a picture in longitude and latitude, by name, and how good they are."""
    fit, without, miss, known = fitted(plan["points"], found)
    metres, most = scale(fit)
    misplaced = off(plan.get("misplaced", []), fit, found)
    if len(misplaced) > MISPLACED * (len(plan["points"]) + len(misplaced)):
        raise ValueError(f"The map draws {len(misplaced)} crossings somewhere else, which is too many to trust the others")
    lines, shares, rest = [], [], 0.0
    colours = {name: plan["ink"] if "colour" in plan["ink"] else plan["ink"][name] for name in plan["trails"]}
    for colour in [c for i, c in enumerate(colours.values()) if c not in [*colours.values()][:i]]:
        ink = inked(picture, **colour)
        thin, drawn = _lines_of(ink, most), []
        for name in [n for n in plan["trails"] if colours[n] == colour]:
            for points in plan["trails"][name]:
                line, share = follow(ink, thin, points, metres, most)
                if not known.covers(shapely.LineString(line)):
                    raise ValueError(f"{name} is too far outside the road crossings")
                drawn.append(line)
                lines.append((name, line))
                shares.append(share)
        depth = _depth(ink)
        width = 2 * float(np.median([depth[int(y), int(x)] for line in drawn for x, y in line if ink[int(y), int(x)]]))
        rest += left_over(ink, drawn, plan["frame"], width, metres)
    every = np.vstack([line for _, line in lines])
    sway = max(float(np.hypot(*(on_ground(every, other) - on_ground(every, fit)).T).max()) for other in without)
    if sway > WORST:
        raise ValueError(f"One road crossing more or less moves a trail by {sway:.0f} m")
    about = {
        "accuracy": round(max(sway, *miss), 1),
        "metres_per_pixel": round(metres, 2),
        "on_ink": round(min(shares), 3),
        "not_traced_miles": round(rest, 2),
        "points": [p | {"miss": round(m, 1)} for p, m in zip(plan["points"], miss, strict=True)],
    }
    if misplaced:
        about["misplaced"] = misplaced
    ground = [(name, shapely.set_precision(to_degrees(shapely.LineString(on_ground(line, fit))), 0.000001)) for name, line in lines]
    return ground, about


def read(path: Path, plan: dict, found: dict[frozenset, list]) -> tuple[list[tuple[dict, object]], dict]:
    """The trails of a map on all its pages, each with its name, how good they are, and what the map says."""
    lines, pages = [], []
    for part in plan.get("pages", [{}]):
        part, about = plan | part, {}
        page = part.get("page", 0)
        if "trails" in part and "points" not in part:
            raise ValueError(f"Page {page + 1} has trails, but no road crossings to place it by")
        if "points" in part:
            drawn, about = traced(picture_of(path, page, part.get("wide", 0)), part, found)
            good = {"accuracy": about["accuracy"]} if "pages" in plan else {}
            lines += [({"name": name} | good, line) for name, line in drawn]
        if "quotes" in part:
            about["quotes"] = said(path, part["quotes"], page)
        pages.append(about)
    if "pages" not in plan:
        return lines, pages[0]
    whole = {}
    if placed := [about for about in pages if "accuracy" in about]:
        whole["accuracy"] = max(about["accuracy"] for about in placed)
        whole["not_traced_miles"] = round(sum(about["not_traced_miles"] for about in placed), 2)
    if quotes := [q for about in pages for q in about.pop("quotes", [])]:
        whole["quotes"] = quotes
    return lines, whole | {"pages": [{"page": part["page"]} | about for part, about in zip(plan["pages"], pages, strict=True)]}


def main(names: list[str]) -> None:
    for name in names or sorted(p.stem for p in (ROOT / "pictures").glob("*.json")):
        plan = json.loads((ROOT / "pictures" / f"{name}.json").read_text())
        with tempfile.TemporaryDirectory() as folder:
            path = ROOT / ".cache" / "pictures" / name
            if not path.exists():
                path = Path(folder) / "picture"
                download(plan["source"], path)
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            if checksum != plan["sha256"]:
                raise SystemExit(f"{name} is another picture now ({checksum}). Look at it, and mark it again.")
            placed = any("points" in part for part in [plan, *plan.get("pages", [])])
            lines, about = read(path, plan, crossings(ROOT / ".cache" / "osm.pbf", plan["box"]) if placed else {})
        head = {k: plan[k] for k in ("owner", "title", "dated", "source", "terms")} | about
        head |= {"retrieved": datetime.now(UTC).isoformat(timespec="seconds"), "sha256": checksum}
        body = ",\n".join(
            json.dumps({"type": "Feature", "properties": p, "geometry": shapely.geometry.mapping(g)}) for p, g in lines
        )
        text = json.dumps({"type": "FeatureCollection", **head}, indent=1)[:-2]
        (ROOT / "pictures" / f"{name}.geojson").write_text(f'{text},\n "features": [\n{body}\n]}}\n')
        placed = f"within {about['accuracy']} m, {about['not_traced_miles']} mi of its colour left over" if lines else "not placed"
        print(f"{name}: {placed}, {len(about.get('quotes', []))} quotes")
        for trail in dict.fromkeys(p["name"] for p, _ in lines):
            print(f"  {trail}: {miles(to_metres(shapely.MultiLineString([g for p, g in lines if p['name'] == trail]))):.2f} mi")


if __name__ == "__main__":
    main(sys.argv[1:])
