"""The form in which grids go to a phone: a few that can be read piece by piece, so that a watch never holds all of them.

    TGWX | length of the head, 4 bytes, lowest first | head | parts

The head is JSON and each part is bytes, all as gzip. The head says where each part begins, counted from the first, and how
long it is, as [offset, length]. SOURCES.md and README.md say what is in them.
"""

import gzip
import json
import struct

from .appfiles import squeezed

MAGIC = b"TGWX"


class Parts:
    """Collects the parts and says where each one is."""

    def __init__(self):
        self.data, self.size = [], 0

    def add(self, content: bytes) -> list[int]:
        packed = squeezed(content)
        self.data.append(packed)
        self.size += len(packed)
        return [self.size - len(packed), len(packed)]


def pack(head: dict, parts: Parts) -> bytes:
    text = squeezed(json.dumps(head, ensure_ascii=False, separators=(",", ":")).encode())
    return MAGIC + struct.pack("<I", len(text)) + text + b"".join(parts.data)


def head(data: bytes) -> dict:
    size = struct.unpack("<I", data[4:8])[0]
    if data[:4] != MAGIC or len(data) < 8 + size:
        raise ValueError("Not a file with grids")
    return json.loads(gzip.decompress(data[8 : 8 + size]))


def part(data: bytes, where: list[int]) -> bytes:
    start = 8 + struct.unpack("<I", data[4:8])[0] + where[0]
    if start + where[1] > len(data):
        raise ValueError("The file ends too early")
    return gzip.decompress(data[start : start + where[1]])
