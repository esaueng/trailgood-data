"""The bytes of vector tiles: the numbers and fields that they are made of, and what a tile of the base map has in it."""

from collections.abc import Container, Iterator

import numpy as np

POINT, LINE, POLYGON = 1, 2, 3  # the types of a feature
MOVE, DRAW, CLOSE = 1, 2, 7  # what a drawing is made of


def varints(values: np.ndarray) -> bytes:
    values = values.astype(np.uint64)
    parts = (values[:, None] >> (np.arange(5, dtype=np.uint64) * np.uint64(7))).astype(np.uint64)
    more = parts[:, 1:] > 0
    used = np.c_[np.ones(len(values), dtype=bool), more]
    return ((parts & np.uint64(0x7F)) | np.c_[more, np.zeros(len(values), dtype=bool)] * np.uint64(0x80)).astype(np.uint8)[used].tobytes()


def varint(value: int) -> bytes:
    """One of them, which is much faster like this."""
    data, value = bytearray(), int(value) & (1 << 35) - 1  # no more than five bytes there either
    while value > 0x7F:
        data.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*data, value])


def field(number: int, data: bytes) -> bytes:
    return varint(number << 3 | 2) + varint(len(data)) + data


def numbers(data: bytes) -> np.ndarray:
    """All numbers in a row of them, the other way round than `varints`."""
    raw = np.frombuffer(data, dtype=np.uint8)
    ends = np.flatnonzero(raw < 0x80)
    if not len(raw):
        return raw.astype(np.uint64)
    if not len(ends) or ends[-1] != len(raw) - 1:
        raise ValueError("The last number ends too early")
    starts = np.r_[0, ends[:-1] + 1]
    places = np.arange(len(raw)) - np.repeat(starts, ends - starts + 1)
    return np.bitwise_or.reduceat((raw & 0x7F).astype(np.uint64) << (places * 7).astype(np.uint64), starts)


def _few(data: bytes) -> list[int]:
    """The same as `numbers`, and faster for a handful."""
    found, value, shift = [], 0, 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            found.append(value)
            value = shift = 0
    return found


def fields(data: bytes) -> Iterator[tuple[int, int | bytes]]:
    """What a message has in it: the number of each field, and its number or its bytes."""
    at, size = 0, len(data)

    def number() -> int:
        nonlocal at
        value = shift = 0
        while True:
            byte = data[at]
            at += 1
            value |= (byte & 0x7F) << shift
            if byte < 0x80:
                return value
            shift += 7

    while at < size:
        key = number()
        if key & 7 == 0:
            yield key >> 3, number()
            continue
        length = {1: 8, 5: 4}.get(key & 7) or number()
        if key & 7 not in (1, 2, 5) or at + length > size:
            raise ValueError("Not a vector tile")
        yield key >> 3, data[at : at + length]
        at += length


def _value(data: bytes) -> str | int | None:
    """A text or a whole number. Nothing here asks for any other value."""
    for number, value in fields(data):
        if number == 1:
            return value.decode()
        if number in (4, 5, 7):
            return value
        if number == 6:
            return value >> 1 ^ -(value & 1)
    return None


def layers(data: bytes, wanted: Container[str]) -> Iterator[tuple[str, int, list[tuple[int, dict, bytes]]]]:
    """The layers of a tile that are wanted: the name and extent of each, and the type, tags and drawing of its features."""
    for number, layer in fields(data):
        if number != 3:
            continue
        name, extent, keys, values, found = "", 4096, [], [], []
        for what, value in fields(layer):
            if what == 1:
                if (name := value.decode()) not in wanted:
                    break
            elif what == 2:
                found.append(value)
            elif what == 3:
                keys.append(value.decode())
            elif what == 4:
                values.append(_value(value))
            elif what == 5:
                extent = value
        if name not in wanted:
            continue
        features = []
        for feature in found:
            about = dict(fields(feature))
            tags = _few(about.get(2, b""))
            pairs = zip(tags[::2], tags[1::2], strict=True)
            features.append((about.get(3, 0), {keys[k]: values[v] for k, v in pairs}, about.get(4, b"")))
        yield name, extent, features


def parts(drawings: list[bytes]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """What some features draw: all points, how many of them each part has, and which feature each part is of. A ring ends where
    it begins."""
    values = numbers(b"".join(drawings))
    flat, ends = values.tolist(), np.cumsum([0, *map(len, drawings)])
    before = np.r_[0, np.cumsum(np.frombuffer(b"".join(drawings), dtype=np.uint8) < 0x80)]  # how many numbers end before a byte
    commands, sizes, of, first, closed = [], [], [], [], []
    at = points = 0
    for which, end in enumerate(before[ends[1:]].tolist()):
        first.append(points)
        while at < end:
            what, count = flat[at] & 7, flat[at] >> 3
            commands.append(at)
            at += 1
            if what == CLOSE:
                closed.append(len(sizes) - 1)
                continue
            at += 2 * count
            points += count
            if what not in (MOVE, DRAW) or at > end or what == DRAW and not sizes:
                raise ValueError("Not a drawing")
            if what == DRAW:
                sizes[-1] += count
            else:
                sizes += [1] * count
                of += [which] * count
    moves = np.delete(values, commands).astype(np.int64).reshape(-1, 2)
    places = np.cumsum((moves >> 1) ^ -(moves & 1), axis=0)
    # Each feature begins at the corner of the tile again.
    begins = np.array([*first, points])
    corners = np.r_[np.zeros((1, 2), dtype=np.int64), places][begins[:-1]]
    places -= np.repeat(corners, np.diff(begins), axis=0)
    sizes = np.array(sizes, dtype=np.int64)
    if closed:
        last = np.cumsum(sizes)[closed]
        places = np.insert(places, last, places[last - sizes[closed]], axis=0)
        sizes[closed] += 1
    return places, sizes, np.array(of, dtype=np.int64)
