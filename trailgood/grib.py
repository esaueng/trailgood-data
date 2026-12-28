"""Reads the GRIB2 files of the National Weather Service, with NumPy alone and Pillow for those packed as PNG.

It knows what NBM, HRRR and MRMS use and refuses everything else: one field in each message, on a Lambert or a latitude and
longitude grid, packed in the simple or the complex way or as PNG. ecCodes reads them all, but is 130 MB of compiled code
for the few ways of packing needed here. The tests hold this against what ecCodes reads from the same messages.
"""

import io
import math
import struct
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np

UNITS = {0: 60, 1: 3600, 2: 86400, 10: 3 * 3600, 11: 6 * 3600, 12: 12 * 3600, 13: 1}  # s, by the code for a unit of time

SNAKE = 0x50  # every second row runs back from east to west, as NBM has it


class GribError(ValueError):
    """The message is damaged, or is of a kind that is not known here."""


@dataclass(frozen=True)
class Lambert:
    """A Lambert conformal grid, whose rows go from south to north. Distances are in metres."""

    nx: int
    ny: int
    lat: float  # of the first point, as `lon`
    lon: float
    turn: float  # the longitude that runs straight up
    dx: float
    dy: float
    first: float  # the two latitudes at which distances are true
    second: float
    radius: float

    def _shape(self):
        a, b = math.radians(self.first), math.radians(self.second)
        up = lambda lat: math.tan(math.pi / 4 + lat / 2)  # noqa: E731
        n = math.sin(a) if abs(a - b) < 1e-9 else math.log(math.cos(a) / math.cos(b)) / math.log(up(b) / up(a))
        return n, self.radius * math.cos(a) * up(a) ** n / n

    def _plane(self, lon, lat):
        n, f = self._shape()
        rho = f / np.tan(np.pi / 4 + np.radians(lat) / 2) ** n
        angle = n * np.radians((np.asarray(lon) - self.turn + 180) % 360 - 180)
        return rho * np.sin(angle), -rho * np.cos(angle)

    def index(self, lon, lat):
        """Where places are on the grid, as (column, row) with fractions."""
        (x, y), (x0, y0) = self._plane(lon, lat), self._plane(self.lon, self.lat)
        return (x - x0) / self.dx, (y - y0) / self.dy


@dataclass(frozen=True)
class LatLon:
    """A grid of latitudes and longitudes, whose rows go from north to south."""

    nx: int
    ny: int
    lat: float
    lon: float
    dx: float
    dy: float

    def index(self, lon, lat):
        return ((np.asarray(lon) - self.lon + 180) % 360 - 180) / self.dx, (self.lat - np.asarray(lat)) / self.dy


@dataclass(frozen=True)
class Field:
    """One message. `values` has a row for each row of the grid that was asked for, and NaN where nothing is known."""

    about: tuple[int, int, int]  # discipline, category and number, which say what it is
    run: datetime
    valid: datetime  # for an amount, the end of its time
    grid: Lambert | LatLon
    values: np.ndarray


def _signed(value: int, bits: int) -> int:
    """GRIB has a sign and a size, not a two's complement."""
    top = 1 << (bits - 1)
    return -(value & (top - 1)) if value & top else value


def _u32(data: bytes, at: int) -> int:
    return int.from_bytes(data[at : at + 4], "big")


def _degrees(data: bytes, at: int) -> float:
    return _signed(_u32(data, at), 32) / 1e6


def _time(data: bytes, at: int) -> datetime:
    return datetime(*struct.unpack(">HBBBBB", data[at : at + 7]), tzinfo=UTC)


def _grid(s: bytes) -> Lambert | LatLon:
    template = struct.unpack(">H", s[12:14])[0]
    nx, ny = _u32(s, 30), _u32(s, 34)
    if s[5] != 0 or _u32(s, 6) != nx * ny or s[10] != 0:
        raise GribError("A grid of a kind that is not known")
    if template == 30:
        shape, scale, size = s[14], s[15], _u32(s, 16)
        radius = {0: 6367470.0, 6: 6371229.0}.get(shape, size / 10**scale if shape == 1 else None)
        if radius is None or s[64] not in (0x40, SNAKE) or s[63] != 0:
            raise GribError("A Lambert grid of a kind that is not known")
        first, second = _degrees(s, 65), _degrees(s, 69)
        return Lambert(nx, ny, _degrees(s, 38), _degrees(s, 42), _degrees(s, 51), _u32(s, 55) / 1e3, _u32(s, 59) / 1e3, first, second, radius)
    if template == 0:
        if s[71] != 0 or (_u32(s, 38) not in (0, 0xFFFFFFFF) and (_u32(s, 38), _u32(s, 42)) != (1, 1_000_000)):
            raise GribError("A grid of latitudes of a kind that is not known")
        return LatLon(nx, ny, _degrees(s, 46), _degrees(s, 50), _u32(s, 63) / 1e6, _u32(s, 67) / 1e6)
    raise GribError(f"Grid template {template} is not known")


def _valid(s: bytes, run: datetime) -> datetime:
    """When it is for. A field over a time says when that ends, at a place that depends on the template."""
    template = struct.unpack(">H", s[7:9])[0]
    ends = {8: 34, 9: 47, 10: 35, 11: 37, 12: 36}  # over a time: as it is, as a chance, as a percentile, of an ensemble
    if template in ends:
        return _time(s, ends[template])
    if template not in (0, 1, 2, 5, 6) or s[17] not in UNITS:
        raise GribError(f"Product template {template} is not known")
    return run + timedelta(seconds=UNITS[s[17]] * _signed(_u32(s, 18), 32))


def _run_of_bits(data: bytes, at: int, width: int, count: int) -> tuple[np.ndarray, int]:
    """`count` numbers of the same width, and the byte after them."""
    end = at + (width * count + 7) // 8
    if end > len(data):
        raise GribError("The message ends too early")
    if width == 0 or count == 0:
        return np.zeros(count, np.int64), end
    bits = np.unpackbits(np.frombuffer(data, np.uint8, end - at, at))[: width * count].reshape(count, width)
    return bits @ (1 << np.arange(width - 1, -1, -1, dtype=np.int64)), end


def _each_with_width(data: bytes, at: int, first_bit: np.ndarray, width: np.ndarray) -> np.ndarray:
    """Numbers that begin at any bit, each with its own width of at most 25 bits."""
    raw = np.frombuffer(data, np.uint8, offset=at)
    needed = int(((first_bit + width).max(initial=0) + 7) // 8)
    if needed > len(raw):
        raise GribError("The message ends too early")
    raw = np.concatenate([raw[:needed], np.zeros(4, np.uint8)]).astype(np.uint32)
    words = raw[:-3] << 24 | raw[1:-2] << 16 | raw[2:-1] << 8 | raw[3:]  # the four bytes from each byte on
    bit = (first_bit & 7).astype(np.uint32)
    return (((words[first_bit >> 3] << bit).astype(np.uint64)) >> (32 - width).astype(np.uint64)).astype(np.int64)


def _complex(s5: bytes, s7: bytes, template: int, most: int) -> tuple[np.ndarray, np.ndarray | None]:
    """The first `most` numbers in templates 5.2 and 5.3, and which of them are missing."""
    bits, managed, groups = s5[19], s5[22], _u32(s5, 31)
    width_from, width_bits = s5[35], s5[36]
    length_from, length_step, last_length, length_bits = _u32(s5, 37), s5[41], _u32(s5, 42), s5[46]
    if s5[21] != 1 or managed not in (0, 1):
        raise GribError("Packed in a way that is not known")
    at, first, least, order = 5, [], 0, 0
    if template == 3:
        order, size = s5[47], s5[48]
        if order not in (1, 2) or not 1 <= size <= 8:
            raise GribError("Packed in a way that is not known")
        told = [_signed(int.from_bytes(s7[at + size * i : at + size * (i + 1)], "big"), 8 * size) for i in range(order + 1)]
        # The first ones are said without a sign, but every program writes and reads them like this.
        first, least, at = told[:-1], told[-1], at + size * (order + 1)
    base, at = _run_of_bits(s7, at, bits, groups)
    width, at = _run_of_bits(s7, at, width_bits, groups)
    length, at = _run_of_bits(s7, at, length_bits, groups)
    width, length = width + width_from, length * length_step + length_from
    length[-1] = last_length
    if width.max() > 25:
        raise GribError("Packed in a way that is not known")
    starts = np.concatenate([[0], np.cumsum(length * width)])
    # Only as many groups as are needed. Those for the rows north of them are never looked at.
    used = min(groups, int(np.searchsorted(np.cumsum(length), most)) + 1)
    base, width, length, starts = base[:used], width[:used], length[:used], starts[:used]
    each = np.arange(length.sum()) - np.repeat(np.cumsum(length) - length, length)
    widths = np.repeat(width, length)
    values = _each_with_width(s7, at, np.repeat(starts, length) + each * widths, widths)
    missing = None
    if managed:
        missing = np.where(widths > 0, values == (1 << widths) - 1, np.repeat(base, length) == (1 << bits) - 1)
    values = (values + np.repeat(base, length))[:most]
    if missing is not None:
        missing = missing[:most]
    if order:
        there = values if missing is None else values[~missing]
        there = there + least
        there[:order] = first[: len(there)]
        if order == 1:
            there = np.cumsum(there)
        elif len(there) > 2:
            steps = np.concatenate([[there[1] - there[0]], there[2:]])
            there = np.concatenate([there[:1], there[0] + np.cumsum(np.cumsum(steps))])
        if missing is None:
            values = there
        else:
            values[~missing] = there
    return values, missing


def _png(s7: bytes, count: int, bits: int) -> np.ndarray:
    from PIL import Image

    if bits not in (8, 16):
        raise GribError("Packed in a way that is not known")
    Image.MAX_IMAGE_PIXELS = max(Image.MAX_IMAGE_PIXELS or 0, 50_000_000)  # the radar of the whole country has 24.5 million
    with Image.open(io.BytesIO(s7[5:]), formats=["PNG"]) as image:
        values = np.asarray(image).astype(np.int64).ravel()
    if len(values) != count:
        raise GribError("The picture has another size than the grid")
    return values


def read(message: bytes, rows: tuple[int, int] | None = None) -> Field:
    """One message. `rows` are the first row that is needed, and the one after the last."""
    if message[:4] != b"GRIB" or message[7] != 2 or len(message) != int.from_bytes(message[8:16], "big") or message[-4:] != b"7777":
        raise GribError("Not one whole GRIB2 message")
    parts, at = {}, 16
    while at < len(message) - 4:
        size, number = _u32(message, at), message[at + 4]
        if size < 5 or at + size > len(message) - 4 or number in parts:
            raise GribError("More than one field, or damaged")
        parts[number] = message[at : at + size]
        at += size
    if not {1, 3, 4, 5, 6, 7} <= parts.keys():
        raise GribError("A part of the message is missing")
    grid, s4, s5, s6, s7 = _grid(parts[3]), parts[4], parts[5], parts[6], parts[7]
    top, end = rows or (0, grid.ny)
    if not 0 <= top < end <= grid.ny:
        raise GribError("The grid does not have these rows")
    count, template = _u32(s5, 5), struct.unpack(">H", s5[9:11])[0]
    reference, scale, decimals = struct.unpack(">f", s5[11:15])[0], *(_signed(int.from_bytes(s5[i : i + 2], "big"), 16) for i in (15, 17))
    bits, most = s5[19], end * grid.nx
    there = None
    if s6[5] == 0:
        there = np.unpackbits(np.frombuffer(s6, np.uint8, offset=6))[: grid.nx * grid.ny].astype(bool)
        if len(there) != grid.nx * grid.ny or there.sum() != count:
            raise GribError("The map of what is known does not fit")
        there = there[:most]
        most = int(there.sum())
    elif s6[5] != 255 or count != grid.nx * grid.ny:
        raise GribError("Not a value for each point")
    missing = None
    if bits == 0 and template in (0, 41):
        values = np.zeros(most)
    elif template == 0:
        values = _run_of_bits(s7, 5, bits, most)[0]
    elif template in (2, 3):
        values, missing = _complex(s5, s7, template, most)
    elif template == 41:
        values = _png(s7, count, bits)[:most]
    else:
        raise GribError(f"Packing template {template} is not known")
    values = (reference + values * 2.0**scale) / 10.0**decimals
    if missing is not None:
        values[missing] = np.nan
    if there is not None:
        whole = np.full(end * grid.nx, np.nan)
        whole[there] = values
        values = whole
    run = _time(parts[1], 12)
    about = (message[6], s4[9], s4[10])
    values = values.reshape(end, grid.nx)
    if struct.unpack(">H", parts[3][12:14])[0] == 30 and parts[3][64] == SNAKE:
        values[1::2] = values[1::2, ::-1].copy()
    return Field(about, run, _valid(s4, run), grid, values[top:].astype(np.float32))
