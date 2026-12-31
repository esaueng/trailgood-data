"""Publish an edition for the app: python3 -m trailgood.publish APP_DIR MAPS_DIR

All files are in one release. New ones go up first, then the index is replaced, and last of all the files go that no
index of the last two weeks names. So a phone always finds what its index names, and when anything fails before the index
is replaced, the last edition stays. Only the standard library and the `gh` command.

The private key comes from INDEX_SIGNING_KEY and is never written anywhere. Without it everything but the index goes up, and the job fails.
"""

import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from itertools import pairwise
from pathlib import Path

from . import ed25519, edition, staying

ROOT = Path(__file__).resolve().parent.parent
TAG = "app-files"
SERVER = "https://data.trailgood.app/"  # where phones get it, a few minutes later (cloudflare/)
# s: how long a phone can go on with an index after it was replaced. `published` is the time at which the upload began, so
# one hour more than the 14 days: longer than the job may take.
KEPT = 14 * 86400 + 3600
# The name says whether phones ever saw an index. A number cannot: a run can fail before its index is the live one.
COPY = re.compile(rf"index-{edition.FORMAT}-[0-9a-f]{{16}}\.json")  # was live, and was replaced
NEXT = f"index-{edition.FORMAT}-next.json"  # never live yet
OURS = re.compile(r"[a-z]+(-[a-z]+)*-[0-9a-f]{16}\.(json\.gz|pmtiles|txt)")
NOTES = (
    "Files for the TrailGood app, which finds them through index-1.json. Every other name comes from the content of the file. "
    "Trails change and close: posted signs and official notices come first."
)


class Release:
    """The release on GitHub."""

    def __init__(self, repo: str, commit: str | None = None, tag: str = TAG, title: str = "Files for the app", notes: str = NOTES):
        self.repo, self.tag = repo, tag
        found = self._gh("api", f"repos/{repo}/releases/tags/{tag}", check=False)
        # Only one that does not exist yet is made, and only for a commit.
        if found.returncode and (b"HTTP 404" not in found.stderr or commit is None):
            raise RuntimeError(found.stderr.decode())
        if found.returncode:
            more = ("--target", commit, "--latest=false", "--title", title, "--notes", notes)
            self._gh("release", "create", tag, "--repo", repo, *more)
            found = self._gh("api", f"repos/{repo}/releases/tags/{tag}")
        self.id = json.loads(found.stdout)["id"]

    def _gh(self, *command: str, check: bool = True):
        done = subprocess.run(["gh", *command], capture_output=True, check=False)
        if check and done.returncode:
            raise RuntimeError(f"gh {' '.join(command[:3])}: {done.stderr.decode()}")
        return done

    def assets(self) -> dict[str, dict]:
        pages = self._gh("api", "--paginate", "--slurp", f"repos/{self.repo}/releases/{self.id}/assets?per_page=100")
        return {a["name"]: a for page in json.loads(pages.stdout) for a in page}

    def read(self, asset: dict) -> bytes:
        return self._gh("api", "-H", "Accept: application/octet-stream", f"repos/{self.repo}/releases/assets/{asset['id']}").stdout

    def upload(self, files: dict[str, Path]) -> None:
        with tempfile.TemporaryDirectory() as folder:  # the name on GitHub is the name of the file
            for name, path in files.items():
                (Path(folder) / name).symlink_to(path.resolve())
            self._gh("release", "upload", self.tag, "--repo", self.repo, *(str(Path(folder) / name) for name in files))

    def rename(self, asset: dict, name: str) -> None:
        self._gh("api", "-X", "PATCH", f"repos/{self.repo}/releases/assets/{asset['id']}", "-f", f"name={name}")

    def delete(self, asset: dict) -> None:
        self._gh("api", "-X", "DELETE", f"repos/{self.repo}/releases/assets/{asset['id']}")


def copy_name(signed: bytes) -> str:
    return f"index-{edition.FORMAT}-{hashlib.sha256(signed).hexdigest()[:16]}.json"


def signer(keys: Path) -> tuple[str, bytes, bytes] | None:
    """The key id, private and public key, or None when there is no key. Taken out of what other commands can see."""
    secret, key_id = os.environ.pop("INDEX_SIGNING_KEY", "").strip(), os.environ.get("INDEX_SIGNING_KEY_ID", "").strip()
    if not secret:
        return None
    public = edition.public_key(keys, key_id)
    try:
        seed = base64.b64decode(secret, validate=True)
        belongs = ed25519.public_key(seed) == public
    except (binascii.Error, ValueError):
        raise ValueError("INDEX_SIGNING_KEY is not the base64 text of 32 bytes") from None
    if not belongs:
        raise ValueError(f"INDEX_SIGNING_KEY does not belong to keys/{key_id}.pub")
    return key_id, seed, public


def whole(asset: dict | None, size: int, digest: str) -> bool:
    """Whether a file is on GitHub as it should be. GitHub does not know the digest of every old file."""
    if asset is None or asset["state"] != "uploaded" or asset["size"] != size:
        return False
    return asset.get("digest") in (None, f"sha256:{digest}")


def add(release, files: dict[str, Path], sums: dict[str, tuple[int, str]]) -> None:
    """Uploads what is not there yet, and makes sure that all of it has arrived."""
    there = release.assets()
    missing = {name: path for name, path in files.items() if not whole(there.get(name), *sums[name])}
    for name in missing.keys() & there.keys():  # an upload that broke off: nobody can use it, and it is in the way
        release.delete(there[name])
    if missing:
        release.upload(missing)
        there = release.assets()
    if lost := [name for name in files if not whole(there.get(name), *sums[name])]:
        raise RuntimeError(f"Not uploaded as they should be: {', '.join(lost)}")
    print(f"Uploaded {len(missing)} files, {sum(sums[n][0] for n in missing) / 1e6:.1f} MB. {len(files) - len(missing)} were there.")


def past(release, there: dict[str, dict]) -> tuple[dict[str, dict], dict[str, bytes]]:
    """The payload of every index that is or was live, by its name, the last one first. And each as it was signed. Changes nothing."""
    names = {n: a for n, a in there.items() if (n == edition.INDEX or COPY.fullmatch(n)) and a["state"] == "uploaded"}
    signed = {name: release.read(asset) for name, asset in names.items()}
    found = {name: edition.read(data) for name, data in signed.items()}
    return dict(sorted(found.items(), key=lambda item: item[1]["edition"], reverse=True)), signed


def repair(release, indexes: dict[str, dict]) -> None:
    """Puts right what a run that broke off left behind."""
    there = release.assets()
    for name, asset in there.items():
        if name == NEXT or (name == edition.INDEX or COPY.fullmatch(name)) and asset["state"] != "uploaded":
            release.delete(asset)  # nobody ever read it, or can
    if indexes and edition.INDEX not in indexes:  # the last live one had made room for its successor
        last = next(iter(indexes))
        release.rename(there[last], edition.INDEX)
        indexes[edition.INDEX] = indexes.pop(last)


def replace_index(release, signed: bytes) -> str | None:
    """GitHub cannot replace a file in one step. So the new one goes up under another name first, and only names change.

    Returns the name that the old one has now.
    """
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / NEXT
        path.write_bytes(signed)
        add(release, {NEXT: path}, {NEXT: (len(signed), hashlib.sha256(signed).hexdigest())})
    there = release.assets()
    old = there.get(edition.INDEX)
    aside = copy_name(release.read(old)) if old else None
    try:
        if old:
            release.rename(old, aside)
        release.rename(there[NEXT], edition.INDEX)
    except RuntimeError:
        # GitHub may have done it all the same. If this fails too, the next run puts the old one back.
        if old and edition.INDEX not in release.assets():
            release.rename(old, edition.INDEX)
        raise
    return aside


def unused(names, indexes: dict[str, dict], needed: set[str], now: float) -> list[str]:
    """The files that no index names that was live at any time in the last two weeks. All of `indexes` were live once."""
    order = sorted(indexes, key=lambda name: indexes[name]["edition"], reverse=True)
    # Each was live until the next one was published. When that was built says nothing about it.
    kept = {edition.INDEX} | {old for new, old in pairwise(order) if edition.published(indexes[new]) >= now - KEPT}
    named = needed | {f["name"] for name in kept & indexes.keys() for f in edition.files(indexes[name])}

    def is_unused(name: str) -> bool:
        if note := staying.NOTE.fullmatch(name):  # goes with its map
            return f"{note[1]}.pmtiles" not in named
        return bool(COPY.fullmatch(name) and name not in kept or OURS.fullmatch(name) and name not in named)

    # The notes last, so that no map is there without its note.
    return sorted(filter(is_unused, names), key=lambda name: (staying.NOTE.fullmatch(name) is not None, name))


def add_optional(release, draft: dict, files: dict[str, Path]) -> set[str]:
    """Uploads the files that a region can be without, before all others and apart from them: neither a cache that lost them nor an
    upload that fails may keep the closures from going out. Gives the names of those that are there now, also from before."""
    sums = {r[kind]["name"]: (r[kind]["bytes"], r[kind]["sha256"]) for r in draft["regions"] for kind in edition.OPTIONAL if kind in r}
    if not sums:
        return set()
    try:
        add(release, {name: path for name, path in files.items() if name in sums}, sums)
    except RuntimeError as error:
        print(f"::warning title=Not everything was uploaded::{' '.join(str(error).split())}")
    there = release.assets()
    arrived = {name for name in sums if whole(there.get(name), *sums[name])}
    if lost := sorted(sums.keys() - arrived):
        print(f"::warning title=Published without some files::{', '.join(lost)}")
    return arrived


def standing(draft: dict, indexes: dict[str, dict], signed: dict[str, bytes], there: dict[str, dict], keys: Path) -> dict[str, dict]:
    """The maps for the watch that an edition can name, by their place: that of the last index that names one, or a new one of the
    build. Only those that the release has already, with the right digest, and a new one only with its note. The next index vouches for
    them, so of the old ones only those count that a key in `keys` signed.

    Asks GitHub for nothing, as the closures would wait for the answer. Whatever is wrong here costs only these maps."""

    def good(name: str, body: dict) -> dict[str, dict]:
        found = {}
        for place, file in staying.of(body).items():
            try:
                edition.check(file, staying.stem(place), edition.OPTIONAL[staying.KIND])
                asset = there.get(file["name"])
                if whole(asset, file["bytes"], file["sha256"]) and asset.get("digest") is not None:
                    found[place] = file
            except Exception as error:
                print(f"::warning title=A map for the watch is left out::{name}, {place}: {' '.join(repr(error).split())}")
        return found

    out: dict[str, dict] = {}
    for name, body in indexes.items():
        try:
            more = {place: file for place, file in good(name, body).items() if place not in out}
            if more and edition.read(signed[name], keys) == body:
                out |= more
        except Exception as error:  # an older one may do
            print(f"::warning title=An index was not asked for maps for the watch::{name}: {' '.join(str(error).split())}")
    return out | staying.not_second(good("the build", draft), out, there)


def publish(release, draft: dict, files: dict[str, Path], areas: list[dict], key, now: float, keys: Path = ROOT / "keys") -> None:
    there = release.assets()
    indexes, signed = past(release, there)
    small = standing(draft, indexes, signed, there, keys)
    draft = staying.with_maps(draft, {})  # nothing waits for them, or is uploaded for them
    last = next(iter(indexes.values()), None)
    if last and last["edition"] == draft["edition"]:  # the same job once more, of an edition that went out without some of these
        draft = edition.without_lost(draft, {f["name"] for f in edition.files(last)})
        draft = staying.with_maps(draft, staying.of(last))
    try:
        new = edition.is_new(json.loads(edition.payload(draft, areas, now)), last)
    except ValueError as error:
        print(f"::error title=Nothing was published for the app::{error}")
        raise SystemExit(1) from None
    if new or edition.INDEX not in indexes:
        repair(release, indexes)
    if not new:
        print(f"Edition {draft['edition']} is out already.")
        return
    draft = edition.without_lost(draft, add_optional(release, draft, files))
    draft = staying.with_maps(draft, small)
    body = edition.payload(draft, areas, now)
    sums = {f["name"]: (f["bytes"], f["sha256"]) for f in edition.files(draft)}
    add(release, {name: path for name, path in files.items() if name in sums}, sums)
    if key:
        key_id, seed, public = key
        if aside := replace_index(release, edition.index(body, key_id, seed, public)):
            indexes[aside] = indexes[edition.INDEX]
        indexes[edition.INDEX] = json.loads(body)
        print(f"Edition {draft['edition']} is out, signed with {key_id}.")
    else:
        print("::error title=No index for the app::INDEX_SIGNING_KEY is not set, so the index was not replaced. Phones keep the edition they have.")
    there = release.assets()
    gone = unused(there, indexes, set(sums), now)
    try:
        for name in gone:
            release.delete(there[name])
        print(f"Deleted {len(gone)} files that are no longer used.")
    except RuntimeError as error:  # everything is out. The next run tries again.
        print(f"::warning title=Old files were not deleted::{' '.join(str(error).split())}")
    if not key:  # phones got nothing new, so this must not look as if they had
        raise SystemExit(1)


def main(app: Path, maps: Path) -> None:
    key = signer(ROOT / "keys")  # first, so that a wrong key stops everything and no other command sees it
    areas = edition.regions(ROOT)
    draft = json.loads((app / edition.DRAFT).read_text())
    # The maps for the watch are not here: an edition names those that are in the release, and `staying` uploads new ones later.
    files = edition.gather(staying.with_maps(draft, {}), areas, app, maps)
    release = Release(os.environ["GH_REPO"], os.environ.get("GITHUB_SHA", "main"))
    publish(release, draft, files, areas, key, time.time())


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:3]))
