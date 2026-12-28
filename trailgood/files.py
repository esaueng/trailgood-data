"""Where files are, and how they are written. It needs nothing but Python, so that the weather can use it without the rest."""

import os
import secrets
import shutil
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE, OUT = ROOT / ".cache", ROOT / "out"
TEST_KEY = "throwaway"


def squeezed(data: bytes) -> bytes:
    """As gzip, with nothing in it about when, where or from what it was made."""
    deflate = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    head = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"
    return head + deflate.compress(data) + deflate.flush() + struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF)


def number(value: int) -> str:
    """One number of the Encoded Polyline Algorithm Format."""
    value = ~(value << 1) if value < 0 else value << 1
    text = ""
    while value >= 0x20:
        text += chr((0x20 | value & 0x1F) + 63)
        value >>= 5
    return text + chr(value + 63)


def encoded(points) -> str:
    """Points as (lon, lat) in the Encoded Polyline Algorithm Format with 5 decimals, which puts the latitude first."""
    text, before = "", (0, 0)
    for lon, lat in points:
        here = round(lat * 1e5), round(lon * 1e5)
        text += number(here[0] - before[0]) + number(here[1] - before[1])
        before = here
    return text


def place(path: Path, target: Path) -> None:
    """The same file under another name, without using the space twice where that is possible."""
    if target.exists():
        return
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)
    try:
        os.link(path, part)
    except OSError:
        shutil.copyfile(path, part)
    part.replace(target)


def throwaway(folder: Path) -> bytes:
    """A private key that is made once and belongs to this computer, so that a later edition has the same one."""
    secret = folder / f"{TEST_KEY}.key"
    if not secret.exists():
        with os.fdopen(os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(secrets.token_bytes(32))
    return secret.read_bytes()
