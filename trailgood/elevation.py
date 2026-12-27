"""Ground height from a PMTiles archive of Terrarium-encoded tiles."""

import io
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import shapely
from PIL import Image
from pmtiles.reader import MmapSource, Reader

from .geometry import to_degrees

FEET = 3.28084
STEP = 20.0  # m between samples
SMOOTH = 5  # samples averaged, to ride over single-cell noise
CELLS = 512  # along each side of a tile
RISE = 2.0  # m: smaller ups and downs are not counted as climbing


class Terrain:
    def __init__(self, path: Path):
        self._file = path.open("rb")
        self._reader = Reader(MmapSource(self._file))
        self.zoom = self._reader.header()["max_zoom"]
        self._tile = lru_cache(maxsize=512)(self._load)

    def _load(self, x: int, y: int):
        data = self._reader.get(self.zoom, x, y)
        if data is None:
            return None
        rgb = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), dtype=np.float64)
        return rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768

    def height(self, lon: float, lat: float) -> float | None:
        n = 2**self.zoom
        x = (lon + 180) / 360 * n
        y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
        tile = self._tile(int(x), int(y))
        if tile is None:
            return None
        size = tile.shape[0]
        px, py = (x % 1) * size - 0.5, (y % 1) * size - 0.5
        i, j = (min(max(int(math.floor(v)), 0), size - 2) for v in (px, py))
        fx, fy = min(max(px - i, 0), 1), min(max(py - j, 0), 1)
        top = tile[j, i] * (1 - fx) + tile[j, i + 1] * fx
        bottom = tile[j + 1, i] * (1 - fx) + tile[j + 1, i + 1] * fx
        return float(top * (1 - fy) + bottom * fy)

    def heights(self, lon, lat) -> np.ndarray:
        """Of many places at once, NaN where there is no tile. Unlike `height` also right between the middles of two tiles' last cells."""
        n = 2**self.zoom * CELLS
        x = (lon + 180) / 360 * n - 0.5
        y = (1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2 * n - 0.5
        i, j = np.floor(x).astype(int), np.floor(y).astype(int)
        top, bottom = (self._cells(i, r) * (1 - x + i) + self._cells(i + 1, r) * (x - i) for r in (j, j + 1))
        return top * (1 - y + j) + bottom * (y - j)

    def _cells(self, i, j) -> np.ndarray:
        found = np.full(len(i), np.nan)
        tiles, which = np.unique(np.column_stack([i // CELLS, j // CELLS]), axis=0, return_inverse=True)
        order = np.argsort(which, kind="stable")
        for tile, here in zip(tiles, np.split(order, np.cumsum(np.bincount(which))[:-1]) if len(tiles) else [], strict=True):
            if (cells := self._tile(*tile.tolist())) is not None:
                if cells.shape != (CELLS, CELLS):
                    raise ValueError(f"A tile has {cells.shape} cells")
                found[here] = cells[j[here] % CELLS, i[here] % CELLS]
        return found

    def close(self) -> None:
        self._file.close()

    def along(self, line) -> list[float] | None:
        points = shapely.line_interpolate_point(line, np.arange(0, line.length + STEP, STEP))
        heights = [self.height(p.x, p.y) for p in to_degrees(points)]
        return None if any(h is None for h in heights) else heights


def climb(heights: list[float]) -> float:
    """Metres gained along the way, ignoring wobbles smaller than RISE."""
    if len(heights) < 2:
        return 0.0
    half = SMOOTH // 2
    smooth = [float(np.mean(heights[max(0, i - half) : i + half + 1])) for i in range(len(heights))]
    gained, low, high, rising = 0.0, smooth[0], smooth[0], False
    for h in smooth[1:]:
        if rising:
            if h > high:
                high = h
            elif high - h >= RISE:
                gained += high - low
                low, rising = h, False
        elif h < low:
            low = h
        elif h - low >= RISE:
            high, rising = h, True
    return gained + (high - low if rising else 0.0)
