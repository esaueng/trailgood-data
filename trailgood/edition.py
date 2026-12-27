"""One edition of the files for the app: which files belong to it, and its signed index.

Only the standard library, as the job that publishes installs nothing.
"""

import base64
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from . import ed25519

FORMAT = 1
INDEX = f"index-{FORMAT}.json"
DRAFT = "files.json"  # what a build made, before anyone signs it
BUILT = "built.json"  # when all regions were built, as Unix seconds. Written by that build, and by nothing after it
WHOLE = {"catalog": "json.gz", "closures": "json.gz", "attribution": "txt", "overview": "pmtiles"}
REGIONAL = {"trails": "json.gz", "basemap": "pmtiles", "terrain": "pmtiles"}
HEX = re.compile(r"[0-9a-f]{64}")
KEY_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def about(path: Path, stem: str, ending: str) -> dict:
    """What the index says about a file. Its name comes from its content, so what has a name never changes."""
    found = digest(path)
    return {"name": f"{stem}-{found[:16]}.{ending}", "bytes": path.stat().st_size, "sha256": found}


def manifest(out: Path, region: str) -> dict:
    """The files of a region, as its build wrote them down."""
    return json.loads((out / region / "manifest.json").read_text())


def stored(maps: Path, kind: str, region: str | None = None) -> Path:
    """Where a map is that `fetch` downloaded."""
    return (maps / region if region else maps) / f"{kind}.pmtiles"


def regions(root: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((root / "regions").glob("*.json"))]


def gather(draft: dict, areas: list[dict], app: Path, maps: Path) -> dict[str, Path]:
    """Where each file of an edition is, by the name it gets. Refuses anything that is not what the build wrote down.

    Next to `app` are the regions, which must be of the same build: a manifest changes with the data and with the time it was read.
    """

    def one(file: dict, kind: str, ending: str, region: str | None = None) -> tuple[str, Path]:
        stem = f"{kind}-{region}" if region else kind
        if set(file) != {"name", "bytes", "sha256"} or not HEX.fullmatch(file["sha256"]):
            raise ValueError(f"{stem}: the build describes this file in a way that is not known")
        if file["name"] != f"{stem}-{file['sha256'][:16]}.{ending}":  # so a name can never lead to another folder
            raise ValueError(f"{stem}: the name does not fit the content")
        path = stored(maps, kind, region) if ending == "pmtiles" else app / file["name"]
        if about(path, stem, ending) != file:
            raise ValueError(f"{stem}: this is not the file that the build used")
        return file["name"], path

    if type(draft["edition"]) is not int:
        raise ValueError("The build does not say when it was")
    if [r["id"] for r in draft["regions"]] != [a["id"] for a in areas]:
        raise ValueError("The build does not have exactly the regions in regions/")
    for r in draft["regions"]:
        path = app.parent / r["id"] / "manifest.json"
        if not path.exists() or digest(path) != r["manifest"]:
            raise ValueError(f"{r['id']} is of another build than the files for the app. Make these again.")
    found = [one(draft[kind], kind, ending) for kind, ending in WHOLE.items()]
    found += [one(r[kind], kind, ending, r["id"]) for r in draft["regions"] for kind, ending in REGIONAL.items()]
    return dict(found)


def payload(draft: dict, areas: list[dict], now: float) -> bytes:
    """`edition` is when the data was built, however much later it is published: the higher one has the newer closures."""
    body = {"format": FORMAT, "edition": draft["edition"], "published": datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    body |= {kind: draft[kind] for kind in WHOLE}
    body["regions"] = [
        {k: area[k] for k in ("id", "name", "counties", "bbox")} | {k: built[k] for k in ("hikes", *REGIONAL)}
        for area, built in zip(areas, draft["regions"], strict=True)
    ]
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def published(body: dict) -> float:
    return datetime.fromisoformat(body["published"]).timestamp()


def is_new(body: dict, last: dict | None) -> bool:
    """Whether to publish this after `last`. Not when it is the same. Anything older is refused, as phones would take it for newer."""
    if last is None or body["edition"] > last["edition"]:
        return True
    if body | {"published": last["published"]} == last:
        return False
    if body["edition"] == last["edition"]:
        raise ValueError(f"Edition {last['edition']} is out already, with other files. Build again.")
    raise ValueError(f"This was built before what is out: edition {body['edition']}, not after {last['edition']}. Start a new run instead.")


def index(body: bytes, key_id: str, seed: bytes, public: bytes) -> bytes:
    """The index as it is published. Its signature is checked against the public key that apps have."""
    signature = ed25519.sign(seed, body)
    if not ed25519.verify(public, body, signature):
        raise ValueError(f"The private key does not belong to the public key {key_id}")
    signed = {"payload": _text(body), "signatures": [{"key": key_id, "ed25519": _text(signature)}]}
    return json.dumps(signed, indent=1).encode() + b"\n"


def read(signed: bytes, keys: Path | None = None) -> dict:
    """The payload of an index. With `keys`, a folder of public keys, only if one of them signed it."""
    outer = json.loads(signed)
    body = base64.b64decode(outer["payload"], validate=True)
    if keys is not None and not any(
        KEY_ID.fullmatch(s["key"])
        and (keys / f"{s['key']}.pub").exists()
        and ed25519.verify(public_key(keys, s["key"]), body, base64.b64decode(s["ed25519"], validate=True))
        for s in outer["signatures"]
    ):
        raise ValueError(f"No key in {keys} signed this index")
    return json.loads(body)


def public_key(keys: Path, key_id: str) -> bytes:
    if not KEY_ID.fullmatch(key_id) or not (keys / f"{key_id}.pub").exists():
        raise ValueError("There is no public key with this id in keys/")
    return base64.b64decode((keys / f"{key_id}.pub").read_text().strip(), validate=True)


def files(body: dict, maps: bool = True) -> list[dict]:
    """The files an index names, or only those that are no map of a region."""
    kinds = [k for k in REGIONAL if maps or REGIONAL[k] != "pmtiles"]
    return [body[kind] for kind in WHOLE] + [r[kind] for r in body["regions"] for kind in kinds]


def _text(data: bytes) -> str:
    return base64.b64encode(data).decode()
