"""Publishing the files for the app, with a made-up GitHub."""

import base64
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from trailgood import ed25519, edition, publish

SEED = bytes(range(32))
PUBLIC = ed25519.public_key(SEED)
KEY = ("test-1", SEED, PUBLIC)
AREAS = [{"id": "east", "name": "East", "counties": ["C"], "bbox": [-84, 44, -83, 46]}]
DAY = 86400
START = 1_800_000_000


class GitHub:
    """Keeps the assets of a release, and what was done to them. `broken` names the step that fails."""

    def __init__(self):
        self.files, self.done, self.broken, self.next = {}, [], None, 1

    def _do(self, step, name):
        if self.broken and self.broken in f"{step} {name}":
            raise RuntimeError(f"GitHub is down: {step} {name}")
        self.done.append((step, name))

    def assets(self):
        return {name: dict(asset) for name, asset in self.files.items()}

    def read(self, asset):
        return next(a["data"] for a in self.files.values() if a["id"] == asset["id"])

    def upload(self, files):
        for name, path in files.items():
            assert name not in self.files, "GitHub refuses a name that is there"
            self._do("upload", name)
            data = path.read_bytes()
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            self.files[name] = {"id": self.next, "name": name, "size": len(data), "state": "uploaded", "digest": digest, "data": data}
            self.next += 1

    def _name(self, asset):
        return next(name for name, a in self.files.items() if a["id"] == asset["id"])

    def rename(self, asset, name):
        assert name not in self.files
        self._do("rename", name)
        self.files[name] = self.files.pop(self._name(asset)) | {"name": name}

    def delete(self, asset):
        name = self._name(asset)
        self._do("delete", name)
        del self.files[name]


@pytest.fixture
def made(tmp_path):
    """An edition in which some files have other content."""
    app, maps = tmp_path / "app", tmp_path / "maps"
    (maps / "east").mkdir(parents=True)
    app.mkdir()

    def make(**content):
        def one(kind, ending, region=None):
            data = content.get(kind, kind).encode()
            stem = f"{kind}-{region}" if region else kind
            path = edition.stored(maps, kind, region) if ending == "pmtiles" else app / "new"
            path.write_bytes(data)
            file = edition.about(path, stem, ending)
            if ending != "pmtiles":
                path.replace(app / file["name"])
            return file

        draft = {kind: one(kind, ending) for kind, ending in edition.WHOLE.items()}
        draft["regions"] = [{"id": "east", "hikes": 1} | {k: one(k, e, "east") for k, e in edition.REGIONAL.items()}]
        return draft, edition.gather(draft, AREAS, app, maps)

    return make


def current(github):
    return edition.read(github.files[edition.INDEX]["data"])


def complete(github):
    """Whether a phone finds everything that the index names."""
    return all(f["name"] in github.files for f in edition.files(current(github)))


def test_new_files_then_the_index_then_old_files(made, capsys):
    github = GitHub()
    publish.publish(github, *made(), AREAS, KEY, START)
    assert complete(github) and len(github.files) == 8
    github.done.clear()
    draft, files = made(closures="a bridge is out")
    publish.publish(github, draft, files, AREAS, KEY, START + 60)
    assert [step for step, _ in github.done] == ["upload", "upload", "rename", "rename"]  # the maps and trails stay
    assert github.done[0][1] == draft["closures"]["name"] and github.done[-1][1] == edition.INDEX
    assert current(github)["edition"] == START + 60 and current(github)["published"] == "2027-01-15T08:01:00Z"
    # Three weeks later nobody can still have the first index. The second was the newest until now.
    github.done.clear()
    publish.publish(github, *made(closures="open again"), AREAS, KEY, START + 21 * DAY)
    deleted = [name for step, name in github.done if step == "delete"]
    assert [n.rsplit("-", 1)[0] for n in deleted] == ["closures", "index-1"] and github.done[-3][1] == edition.INDEX
    assert complete(github) and draft["closures"]["name"] in github.files


def test_an_index_works_for_two_weeks_after_it_was_replaced(made):
    github = GitHub()
    first, files = made()
    publish.publish(github, first, files, AREAS, KEY, START)
    publish.publish(github, *made(closures="b"), AREAS, KEY, START + 30 * DAY)
    publish.publish(github, *made(closures="c"), AREAS, KEY, START + 43 * DAY)
    assert first["closures"]["name"] in github.files
    publish.publish(github, *made(closures="d"), AREAS, KEY, START + 45 * DAY)
    assert first["closures"]["name"] not in github.files and complete(github)


@pytest.mark.parametrize("step", ["upload closures", "upload index", "rename index-1-", "rename index-1.json"])
def test_when_anything_fails_the_last_edition_stays(made, step):
    github = GitHub()
    publish.publish(github, *made(), AREAS, KEY, START)
    before = current(github)
    github.broken = step
    with pytest.raises(RuntimeError, match="GitHub is down"):
        publish.publish(github, *made(closures="b"), AREAS, KEY, START + 60)
    assert not any(s == "delete" for s, _ in github.done)
    if step != "rename index-1.json":
        assert current(github) == before and complete(github)
    # The next run puts everything right, even when the old index could not get its name back.
    github.broken = None
    publish.publish(github, *made(closures="b"), AREAS, KEY, START + 120)
    assert current(github)["edition"] == START + 120 and complete(github)


def test_a_failed_change_of_names_is_undone(made):
    github = GitHub()
    publish.publish(github, *made(), AREAS, KEY, START)
    before, rename, failed = current(github), github.rename, []

    def once(asset, name):
        if name == edition.INDEX and not failed:
            failed.append(name)
            raise RuntimeError("GitHub is down")
        rename(asset, name)

    github.rename = once
    with pytest.raises(RuntimeError):
        publish.publish(github, *made(closures="b"), AREAS, KEY, START + 60)
    assert current(github) == before and complete(github)


def test_the_number_of_an_edition_only_grows(made):
    github = GitHub()
    publish.publish(github, *made(), AREAS, KEY, START)
    publish.publish(github, *made(), AREAS, KEY, START - 500)  # a clock that is wrong
    assert current(github)["edition"] == START + 1


def test_a_broken_upload_is_made_again(made):
    github = GitHub()
    draft, files = made()
    publish.publish(github, draft, files, AREAS, KEY, START)
    name = draft["overview"]["name"]
    for damage in ({"state": "starter"}, {"size": 1}, {"digest": "sha256:0"}):
        github.files[name] |= damage
        publish.publish(github, draft, files, AREAS, KEY, START + 60)
        assert publish.whole(github.files[name], draft["overview"]["bytes"], draft["overview"]["sha256"])


def test_an_incomplete_upload_is_never_announced(made):
    github = GitHub()
    upload = github.upload

    def lossy(files):
        upload(files)
        for name in files:
            github.files[name]["size"] -= 1

    github.upload = lossy
    with pytest.raises(RuntimeError, match="Not uploaded"):
        publish.publish(github, *made(), AREAS, KEY, START)
    assert edition.INDEX not in github.files


def test_without_a_key_only_the_index_is_left_out(made, capsys):
    github = GitHub()
    publish.publish(github, *made(), AREAS, None, START)
    assert len(github.files) == 7 and edition.INDEX not in github.files
    assert "::warning title=No index for the app::" in capsys.readouterr().out
    publish.publish(github, *made(closures="b"), AREAS, None, START + 60)
    assert len(github.files) == 7  # what no index ever named does not pile up
    # Nor does a missing key take anything away from phones that have an index, however long it lasts.
    publish.publish(github, *made(closures="c"), AREAS, KEY, START + 120)
    publish.publish(github, *made(closures="d"), AREAS, None, START + 90 * DAY)
    assert current(github)["edition"] == START + 120 and complete(github)


def test_files_of_others_are_left_alone(made):
    github = GitHub()
    github.files["notes.txt"] = {"id": 99, "name": "notes.txt", "size": 1, "state": "uploaded", "data": b"x"}
    github.files["index-2.json"] = {"id": 98, "name": "index-2.json", "size": 1, "state": "uploaded", "data": b"x"}
    publish.publish(github, *made(), AREAS, KEY, START)
    assert {"notes.txt", "index-2.json"} <= set(github.files)


def test_only_what_the_build_wrote_down_is_published(made, tmp_path):
    draft, _ = made()
    app, maps = tmp_path / "app", tmp_path / "maps"

    def refused(change, why):
        other = json.loads(json.dumps(draft))
        change(other)
        with pytest.raises(ValueError, match=why):
            edition.gather(other, AREAS, app, maps)

    refused(lambda d: d["catalog"].update(name="../../regions/east.json"), "name")
    refused(lambda d: d["catalog"].update(sha256="../" * 21 + "x"), "not known")
    refused(lambda d: d["regions"][0].update(id="../east"), "regions")
    refused(lambda d: d["regions"].clear(), "regions")
    refused(lambda d: d["closures"].update(bytes=1), "not the file")
    edition.stored(maps, "terrain", "east").write_text("another map")
    refused(lambda d: None, "terrain-east: this is not the file")


@pytest.fixture
def keys(tmp_path):
    (tmp_path / "test-1.pub").write_text(base64.b64encode(PUBLIC).decode() + "\n")
    return tmp_path


def test_the_key_is_checked_and_taken_away(keys, monkeypatch):
    def given(secret, key_id="test-1"):
        monkeypatch.setenv("INDEX_SIGNING_KEY", secret)
        monkeypatch.setenv("INDEX_SIGNING_KEY_ID", key_id)
        return publish.signer(keys)

    assert given("") is None and given("  \n") is None
    assert given(base64.b64encode(SEED).decode() + "\n") == KEY
    assert "INDEX_SIGNING_KEY" not in publish.os.environ
    for secret, key_id, why in [
        (base64.b64encode(bytes(32)).decode(), "test-1", "does not belong"),
        (base64.b64encode(SEED[:31]).decode(), "test-1", "base64 text of 32"),
        ("secret*words", "test-1", "base64 text of 32"),
        (base64.b64encode(SEED).decode(), "", "no public key"),
        (base64.b64encode(SEED).decode(), "../test-1", "no public key"),
    ]:
        with pytest.raises(ValueError, match=why) as error:
            given(secret, key_id)
        assert secret not in str(error.value) and "INDEX_SIGNING_KEY" not in publish.os.environ


def test_a_signature_of_another_key_is_not_published():
    with pytest.raises(ValueError, match="does not belong"):
        edition.index(b"{}", "test-1", bytes(32), PUBLIC)


def test_the_publishing_job_needs_only_the_standard_library():
    code = "import sys, trailgood.publish; print(*sorted({m.split('.')[0] for m in sys.modules} - set(sys.stdlib_module_names)))"
    # -S leaves out everything that was installed.
    done = subprocess.run([sys.executable, "-S", "-c", code], cwd=Path(__file__).parent.parent, capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["__main__", "trailgood"] or done.stdout.split() == ["trailgood"]


def test_the_throwaway_key_is_not_one_that_apps_trust():
    keys = Path(__file__).parent.parent / "keys"
    for path in keys.glob("*.pub"):
        assert edition.KEY_ID.fullmatch(path.stem) and path.stem != "throwaway"
        assert len(edition.public_key(keys, path.stem)) == 32
