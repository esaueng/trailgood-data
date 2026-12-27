"""Ed25519 signatures as RFC 8032 describes them, with only the standard library.

The job that signs installs nothing, and this way the private key is never in a file or in the arguments of a command.
Not made to hide how long it takes, so it is only for a machine that nobody else can measure. The tests hold it against
the examples in the RFC and against OpenSSL.
"""

import sys
from base64 import b64decode, b64encode
from hashlib import sha512

P = 2**255 - 19
ORDER = 2**252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, -1, P) % P
ROOT = pow(2, (P - 1) // 4, P)  # of -1


def _hash(*parts: bytes) -> int:
    return int.from_bytes(sha512(b"".join(parts)).digest(), "little")


# Points are (X, Y, Z, T) with x = X/Z, y = Y/Z and x*y = T/Z.
def _add(p, q):
    a, b = (p[1] - p[0]) * (q[1] - q[0]) % P, (p[1] + p[0]) * (q[1] + q[0]) % P
    c, d = 2 * p[3] * q[3] * D % P, 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % P, g * h % P, f * g % P, e * h % P


def _times(n: int, p):
    total = (0, 1, 1, 0)
    while n:
        if n & 1:
            total = _add(total, p)
        p, n = _add(p, p), n >> 1
    return total


def _same(p, q) -> bool:
    return (p[0] * q[2] - q[0] * p[2]) % P == 0 and (p[1] * q[2] - q[1] * p[2]) % P == 0


def _x(y: int, odd: int) -> int | None:
    if y >= P:
        return None
    square = (y * y - 1) * pow(D * y * y + 1, -1, P) % P
    x = pow(square, (P + 3) // 8, P)
    if (x * x - square) % P:
        x = x * ROOT % P
    if (x * x - square) % P or (x == 0 and odd):
        return None
    return P - x if x % 2 != odd else x


def _pack(p) -> bytes:
    inverse = pow(p[2], -1, P)
    x, y = p[0] * inverse % P, p[1] * inverse % P
    return (y | (x & 1) << 255).to_bytes(32, "little")


def _unpack(data: bytes):
    y = int.from_bytes(data, "little")
    y, odd = y & (1 << 255) - 1, y >> 255
    x = _x(y, odd)
    return None if x is None else (x, y, 1, x * y % P)


_Y = 4 * pow(5, -1, P) % P
BASE = (_x(_Y, 0), _Y, 1, _x(_Y, 0) * _Y % P)


def _expand(seed: bytes) -> tuple[int, bytes]:
    if len(seed) != 32:
        raise ValueError("A private key has 32 bytes")
    digest = sha512(seed).digest()
    return int.from_bytes(digest[:32], "little") & (1 << 254) - 8 | 1 << 254, digest[32:]


def public_key(seed: bytes) -> bytes:
    return _pack(_times(_expand(seed)[0], BASE))


def sign(seed: bytes, message: bytes) -> bytes:
    secret, prefix = _expand(seed)
    public = _pack(_times(secret, BASE))
    once = _hash(prefix, message) % ORDER
    start = _pack(_times(once, BASE))
    return start + ((once + _hash(start, public, message) * secret) % ORDER).to_bytes(32, "little")


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    key, start, end = _unpack(public), _unpack(signature[:32]), int.from_bytes(signature[32:], "little")
    if key is None or start is None or end >= ORDER:
        return False
    return _same(_times(end, BASE), _add(start, _times(_hash(signature[:32], public, message) % ORDER, key)))


if __name__ == "__main__":  # python3 -m trailgood.ed25519 < private > keys/ID.pub, both as base64 text
    print(b64encode(public_key(b64decode(sys.stdin.read().strip(), validate=True))).decode())
