"""Publishing the files for the app, with a made-up GitHub."""

import base64
import copy
import gzip
import hashlib
import json
import re
import subprocess
import sys
from datetime import date
from itertools import count, product
from pathlib import Path

import pytest

from trailgood import ed25519, edition, publish, staying
from trailgood.files import squeezed as files_squeezed

SEED = bytes(range(32))
PUBLIC = ed25519.public_key(SEED)
KEY = ("test-1", SEED, PUBLIC)
AREAS = [{"id": "east", "name": "East", "counties": ["C"], "bbox": [-84, 44, -83, 46]}]
DAY, HOUR = 86400, 3600
START = 1_800_000_000


class GitHub:
    """Keeps the assets of a release, and what was done to them. `broken` names the step that fails."""

    def __init__(self):
        self.files, self.done, self.broken, self.next = {}, [], None, 1

    def _do(self, step, name):
        if self.broken and self.broken in f"{step} {name}":
            if step == "upload":  # what GitHub keeps of an upload that broke off
                self.files[name] = {"id": self.next, "name": name, "size": 0, "state": "starter", "digest": None, "data": b""}
                self.next += 1
            raise RuntimeError(f"GitHub is down: {step} {name}")
        self.done.append((step, name))

    def assets(self):
        return {name: dict(asset) for name, asset in self.files.items()}

    def read(self, asset):
        if asset["state"] != "uploaded":
            raise RuntimeError("HTTP 404")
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

    def make(lines=False, watch=None, **content):
        """`watch` is the day on which new maps for the watch were made, and `small` what is in them. Without it there are none, as in
        most runs."""

        def one(kind, ending, region=None):
            data = content.get("small" if kind == "watch" else kind, kind).encode()
            stem = f"{kind}-{region}" if region else kind
            path = edition.stored(maps, kind, region) if ending == "pmtiles" else app / "new"
            path.write_bytes(data)
            file = edition.about(path, stem, ending)
            if ending != "pmtiles":
                path.replace(app / file["name"])
            return file

        draft = {"edition": START} | {kind: one(kind, ending) for kind, ending in edition.WHOLE.items()}
        manifest = tmp_path / "east" / "manifest.json"
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_text("{}")
        kinds = edition.REGIONAL | ({"contours": "pmtiles"} if lines else {}) | ({"watch": "pmtiles"} if watch else {})
        draft["regions"] = [{"id": "east", "hikes": 1, "manifest": edition.digest(manifest)} | {k: one(k, e, "east") for k, e in kinds.items()}]
        if watch:
            draft["watch"] = one("watch", "pmtiles")
            for place in ("east", staying.STATE):
                staying.write_note(staying.stored(maps, place), staying.purposes(place, AREAS, watch)[0])
        return draft, edition.gather(staying.with_maps(draft, {}), AREAS, app, maps)

    return make


def published(github, draft, files, areas, key, now, built=None, **more):
    """Published at `now`. Built then too, unless `built` says when."""
    publish.publish(github, draft | {"edition": now if built is None else built}, files, areas, key, now, **more)


def current(github):
    return edition.read(github.files[edition.INDEX]["data"])


def complete(github):
    """Whether a phone finds everything that the index names."""
    return all(f["name"] in github.files for f in edition.files(current(github)))


def test_new_files_then_the_index_then_old_files(made, capsys):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START)
    assert complete(github) and len(github.files) == 8
    github.done.clear()
    draft, files = made(closures="a bridge is out")
    published(github, draft, files, AREAS, KEY, START + 60)
    assert [step for step, _ in github.done] == ["upload", "upload", "rename", "rename"]  # the maps and trails stay
    assert github.done[0][1] == draft["closures"]["name"] and github.done[-1][1] == edition.INDEX
    assert current(github)["edition"] == START + 60 and current(github)["published"] == "2027-01-15T08:01:00Z"
    # Three weeks later nobody can still have the first index. The second was the newest until now.
    github.done.clear()
    published(github, *made(closures="open again"), AREAS, KEY, START + 21 * DAY)
    deleted = [name for step, name in github.done if step == "delete"]
    assert [n.rsplit("-", 1)[0] for n in deleted] == ["closures", "index-1"] and github.done[-3][1] == edition.INDEX
    assert complete(github) and draft["closures"]["name"] in github.files


def test_an_index_works_for_two_weeks_after_it_was_replaced(made):
    github = GitHub()
    first, files = made()
    published(github, first, files, AREAS, KEY, START)
    published(github, *made(closures="b"), AREAS, KEY, START + 30 * DAY)
    published(github, *made(closures="c"), AREAS, KEY, START + 43 * DAY)
    assert first["closures"]["name"] in github.files
    published(github, *made(closures="d"), AREAS, KEY, START + 45 * DAY)
    assert first["closures"]["name"] not in github.files and complete(github)


@pytest.mark.parametrize("step", ["upload closures", "upload index", "rename index-1-", "rename index-1.json"])
def test_when_anything_fails_the_last_edition_stays(made, step):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START)
    before = current(github)
    github.broken = step
    with pytest.raises(RuntimeError, match="GitHub is down"):
        published(github, *made(closures="b"), AREAS, KEY, START + 60)
    assert not any(s == "delete" for s, _ in github.done)
    if step != "rename index-1.json":
        assert current(github) == before and complete(github)
    assert not any(s == "delete" for s, _ in github.done)
    # The next run puts everything right, even when the old index could not get its name back.
    github.broken = None
    published(github, *made(closures="b"), AREAS, KEY, START + 120)
    assert current(github)["edition"] == START + 120 and complete(github)


INDEX_STEPS = ("upload", "rename away", "rename in")


class Unreliable(GitHub):
    """One step of a run fails: before GitHub did it, or after. `gone` when nothing works for the rest of the run."""

    def __init__(self):
        super().__init__()
        self.now, self.step, self.live, self.went = START, None, None, {}

    def fail(self, step, after=False, gone=False):
        self.step, self.after, self.gone, self.down = step, after, gone, False

    def _run(self, kind, action):
        if self.down:
            raise RuntimeError("GitHub is down")
        if kind != self.step:
            return action()
        self.step, self.down = None, self.gone
        if self.after:
            action()
        raise RuntimeError("GitHub is down")

    down = False

    def upload(self, files):
        kind = "upload" if any(n.startswith("index-") for n in files) else "upload files"
        if kind == self.step and not self.after:
            self.broken = next(iter(files))
        try:
            self._run(kind, lambda: super(Unreliable, self).upload(files))
        except RuntimeError:
            if self.broken:
                with pytest.raises(RuntimeError):
                    super().upload(files)
            raise
        finally:
            self.broken = None
            self.look()

    def rename(self, asset, name):
        self._run("rename in" if name == edition.INDEX else "rename away", lambda: super(Unreliable, self).rename(asset, name))
        self.look()

    def delete(self, asset):
        self._run("delete", lambda: super(Unreliable, self).delete(asset))
        self.look()

    def look(self):
        """The rule: every file of an index stays while it is live and for 14 days after. Changes end 25 minutes into a run."""
        asset, at = self.files.get(edition.INDEX), self.now + 1500
        live = asset["data"] if asset and asset["state"] == "uploaded" else None
        if live != self.live:
            if self.live:
                self.went[self.live] = at
            self.went.pop(live, None)
            self.live = live
        for data in [*([live] if live else []), *(d for d, when in self.went.items() if at < when + 14 * DAY)]:
            lost = [f["name"] for f in edition.files(edition.read(data)) if f["name"] not in self.files]
            assert not lost, f"{edition.read(data)['edition']} was live and lost {lost}"


WAYS = [(step, after, gone) for step in ("upload files", *INDEX_STEPS, "delete") for after in (False, True) for gone in (False, True)]


@pytest.mark.parametrize("wait", [HOUR, 15 * DAY])
@pytest.mark.parametrize("first", WAYS, ids=lambda w: f"{w[0]}{' done' * w[1]}{' gone' * w[2]}")
def test_no_phone_loses_a_file_whatever_fails(made, monkeypatch, first, wait):
    monkeypatch.setattr(edition, "index", lambda body, *_: json.dumps({"payload": edition._text(body), "signatures": []}).encode())
    editions = [made(closures=f"closures {n}", trails=f"trails {n}") for n in range(5)]

    def run(github, n, now, failure=None):
        github.now, github.down = now, False
        github.fail(*(failure or (None,)))
        try:
            published(github, editions[n][0], editions[n][1], AREAS, KEY, now, built=now - HOUR)
        except RuntimeError:
            assert failure

    for second in [None, *WAYS]:  # one failed run, and two in a row
        for between in (HOUR, 15 * DAY) if second else (0,):
            github = Unreliable()
            run(github, 0, START)
            run(github, 1, START + 20 * DAY)
            now = START + 40 * DAY
            run(github, 2, now, first)
            if second:
                now += between
                run(github, 3, now, second)
            now += wait
            run(github, 4, now)
            assert current(github)["edition"] == now - HOUR and complete(github)
            assert publish.NEXT not in github.files and all(a["state"] == "uploaded" for a in github.files.values())
            run(github, 4, now + 15 * DAY)
            assert len(github.files) == 9, "nothing piles up"  # its seven files, the index, and the one before


def test_the_two_weeks_begin_when_the_new_index_is_live(made):
    """Not when the new data was built, nor when its upload began. The old index was live until that was done."""
    github = GitHub()
    first, files = made()
    published(github, first, files, AREAS, KEY, START)
    published(github, *made(closures="b"), AREAS, KEY, START + DAY + HOUR, built=START + DAY)  # live 25 minutes later
    published(github, *made(closures="c"), AREAS, KEY, START + 15 * DAY + HOUR + 20 * 60)
    assert first["closures"]["name"] in github.files


def test_an_index_that_was_never_live_does_not_count(made):
    """A is live, B fails before it is, and C comes 15 days later: a phone may have read A a minute ago."""
    github = GitHub()
    a, files = made(closures="a")
    published(github, a, files, AREAS, KEY, START)
    github.broken = "rename index-1-"
    with pytest.raises(RuntimeError):
        published(github, *made(closures="b"), AREAS, KEY, START + 60)
    github.broken = None
    published(github, *made(closures="c"), AREAS, KEY, START + 15 * DAY)
    assert a["closures"]["name"] in github.files
    assert sum(name.startswith("index-") for name in github.files) == 2  # C and A


@pytest.mark.parametrize("name", [edition.INDEX, publish.NEXT, "index-1-0123456789abcdef.json"])
@pytest.mark.parametrize("before", [False, True])
def test_an_index_whose_upload_broke_off_stops_nothing(made, name, before):
    github = GitHub()
    if before:
        published(github, *made(), AREAS, KEY, START)
        if name == edition.INDEX:
            github.rename(github.files[name], "index-1-aaaaaaaaaaaaaaaa.json")
    github.files[name] = {"id": 99, "name": name, "size": 0, "state": "starter", "digest": None, "data": b""}
    published(github, *made(closures="b"), AREAS, KEY, START + 60)
    assert current(github)["edition"] == START + 60 and complete(github)
    assert all(a["state"] == "uploaded" for a in github.files.values()) and len(github.files) == (10 if before else 8)


def test_a_failed_change_of_names_is_undone(made):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START)
    before, rename, failed = current(github), github.rename, []

    def once(asset, name):
        if name == edition.INDEX and not failed:
            failed.append(name)
            raise RuntimeError("GitHub is down")
        rename(asset, name)

    github.rename = once
    with pytest.raises(RuntimeError):
        published(github, *made(closures="b"), AREAS, KEY, START + 60)
    assert current(github) == before and complete(github)


def test_an_older_run_never_replaces_a_newer_one(made, capsys):
    """Only the last job of an old run is started again: its closures are old, whatever the time is now."""
    github = GitHub()
    old = made(closures="old")
    published(github, *old, AREAS, KEY, START)
    published(github, *made(closures="new"), AREAS, KEY, START + DAY)
    before = github.assets()
    github.files[publish.NEXT] = {"id": 99, "name": publish.NEXT, "size": 0, "state": "starter", "digest": None, "data": b""}
    github.done.clear()
    for key in (KEY, None):
        with pytest.raises(SystemExit) as end:
            published(github, *old, AREAS, key, START + 2 * DAY, built=START)
        assert end.value.code == 1 and "This was built before what is out" in capsys.readouterr().out
    assert github.done == [] and {n: a for n, a in github.assets().items() if n != publish.NEXT} == before


def test_the_same_run_published_twice_changes_nothing(made, capsys):
    github = GitHub()
    edition_a = made(closures="a")
    published(github, *edition_a, AREAS, KEY, START + 60, built=START)
    github.done.clear()
    before = github.assets()
    published(github, *edition_a, AREAS, KEY, START + DAY, built=START)
    assert github.done == [] and github.assets() == before and "is out already" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # the same number for something else
        published(github, *made(closures="b"), AREAS, KEY, START + DAY, built=START)
    assert github.done == [] and "with other files" in capsys.readouterr().out


@pytest.mark.parametrize("step", ["upload closures", "upload index", "rename index-1-", "rename index-1.json"])
def test_a_run_that_failed_can_be_started_again(made, step):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START)
    late = made(closures="late")
    github.broken = step
    with pytest.raises(RuntimeError):
        published(github, *late, AREAS, KEY, START + DAY + 60, built=START + DAY)
    github.broken = None
    published(github, *late, AREAS, KEY, START + 3 * DAY, built=START + DAY)
    assert current(github)["edition"] == START + DAY and complete(github)
    assert current(github)["published"] == "2027-01-18T08:00:00Z"


def test_the_last_index_comes_back_when_the_same_run_is_started_again(made):
    github = GitHub()
    only = made()
    published(github, *only, AREAS, KEY, START)
    github.rename(github.files[edition.INDEX], "index-1-0123456789abcdef.json")  # and its successor never came
    published(github, *only, AREAS, KEY, START + DAY, built=START)
    assert current(github)["edition"] == START and complete(github)


def test_a_broken_upload_is_made_again(made):
    github = GitHub()
    draft, files = made()
    published(github, draft, files, AREAS, KEY, START)
    name = draft["overview"]["name"]
    for n, damage in enumerate(({"state": "starter"}, {"size": 1}, {"digest": "sha256:0"})):
        github.files[name] |= damage
        published(github, draft, files, AREAS, KEY, START + 60 * (n + 1))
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
        published(github, *made(), AREAS, KEY, START)
    assert edition.INDEX not in github.files


def test_without_a_key_only_the_index_is_left_out(made, capsys):
    github = GitHub()

    def without(edition, now):
        with pytest.raises(SystemExit) as end:  # so that the alarm stays
            published(github, *edition, AREAS, None, now)
        assert end.value.code == 1

    without(made(), START)
    assert len(github.files) == 7 and edition.INDEX not in github.files
    assert "::error title=No index for the app::" in capsys.readouterr().out
    without(made(closures="b"), START + 60)
    assert len(github.files) == 7  # what no index ever named does not pile up
    # Nor does a missing key take anything away from phones that have an index, however long it lasts.
    published(github, *made(closures="c"), AREAS, KEY, START + 120)
    without(made(closures="d"), START + 90 * DAY)
    assert current(github)["edition"] == START + 120 and complete(github)


def test_files_of_others_are_left_alone(made):
    github = GitHub()
    github.files["notes.txt"] = {"id": 99, "name": "notes.txt", "size": 1, "state": "uploaded", "data": b"x"}
    github.files["index-2.json"] = {"id": 98, "name": "index-2.json", "size": 1, "state": "uploaded", "data": b"x"}
    published(github, *made(), AREAS, KEY, START)
    assert {"notes.txt", "index-2.json"} <= set(github.files)


def test_height_lines_come_to_an_index_without_them(made):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START)
    before = current(github)
    assert "contours" not in before["regions"][0]
    github.done.clear()
    draft, files = made(lines=True)
    published(github, draft, files, AREAS, KEY, START + 60)
    # Only the new file goes up, before the index, and what was there is as it was: an app that does not know it misses nothing.
    lines = draft["regions"][0]["contours"]["name"]
    assert lines.startswith("contours-east-") and publish.OURS.fullmatch(lines)
    assert [name for step, name in github.done if step == "upload"] == [lines, publish.NEXT] and complete(github)
    after = current(github)
    assert [list(r) for r in after["regions"]] == [[*before["regions"][0], "contours"]]
    assert [{k: v for k, v in r.items() if k != "contours"} for r in after["regions"]] == before["regions"]
    assert {k: after[k] for k in edition.WHOLE} == {k: before[k] for k in edition.WHOLE} and after["format"] == before["format"]
    # The next edition without them, as something went wrong there: phones may still go by the last one.
    published(github, *made(closures="a bridge is out"), AREAS, KEY, START + 120)
    assert complete(github) and lines in github.files
    published(github, *made(closures="and another"), AREAS, KEY, START + 21 * DAY)
    published(github, *made(closures="open again"), AREAS, KEY, START + 42 * DAY)
    assert complete(github) and lines not in github.files


@pytest.mark.parametrize("left", [None, "half of"])
def test_closures_go_out_when_the_height_lines_got_lost(made, tmp_path, capsys, left):
    """Between the job that makes the files and the one that publishes them they are only in a cache."""
    github = GitHub()
    maps = tmp_path / "maps"

    def lost(**content):
        draft, _ = made(lines=True, **content)
        path = edition.stored(maps, "contours", "east")
        path.write_text(left) if left else path.unlink()
        return draft, edition.gather(draft, AREAS, tmp_path / "app", maps)

    # Not on GitHub either: the index goes out without them.
    draft, files = lost(closures="a bridge is out")
    name = draft["regions"][0]["contours"]["name"]
    assert name not in files
    published(github, draft, files, AREAS, KEY, START)
    assert "contours" not in current(github)["regions"][0] and current(github)["closures"] == draft["closures"] and complete(github)
    assert f"Published without some files::{name}" in capsys.readouterr().out
    # There from an earlier edition: nothing is missing.
    published(github, *made(lines=True, closures="a bridge is out"), AREAS, KEY, START + 60)
    draft, files = lost(closures="open again")
    published(github, draft, files, AREAS, KEY, START + 120)
    assert current(github)["regions"][0]["contours"] == draft["regions"][0]["contours"] and complete(github)
    # Half an upload on GitHub is not the file.
    github.files[name]["state"] = "starter"
    published(github, *lost(closures="shut"), AREAS, KEY, START + 180)
    assert "contours" not in current(github)["regions"][0]
    # A map that no region can do without still stops everything.
    draft, _ = made()
    edition.stored(maps, "terrain", "east").unlink()
    with pytest.raises(FileNotFoundError):
        edition.gather(draft, AREAS, tmp_path / "app", maps)


def test_closures_go_out_when_the_height_lines_cannot_be_uploaded(made, capsys):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START)
    github.broken = "upload contours"
    draft, files = made(lines=True, closures="a bridge is out")
    published(github, draft, files, AREAS, KEY, START + 60)
    assert current(github)["closures"] == draft["closures"] and "contours" not in current(github)["regions"][0] and complete(github)
    assert "Published without some files::contours-east" in capsys.readouterr().out
    # The same job once more finds that this edition is out. It changes nothing, and it isn't a failure.
    github.broken = None
    github.done.clear()
    published(github, draft, files, AREAS, KEY, START + 90, built=START + 60)
    assert not github.done and "is out already" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # other closures under the same number still are one
        published(github, *made(lines=True, closures="something else"), AREAS, KEY, START + 90, built=START + 60)
    # The next run puts them right, also with what the broken upload left.
    draft, files = made(lines=True, closures="open again")
    published(github, draft, files, AREAS, KEY, START + 120)
    assert current(github)["regions"][0]["contours"] == draft["regions"][0]["contours"] and complete(github)
    # Any other file still stops it, and the last index stays.
    github.broken = "upload closures"
    with pytest.raises(RuntimeError):
        published(github, *made(lines=True, closures="shut"), AREAS, KEY, START + 180)
    assert current(github)["edition"] == START + 120 and complete(github)


WINTER, SPRING = date(2027, 1, 15), date(2027, 4, 2)


@pytest.fixture
def known(tmp_path):
    """The folder of public keys that the publishing job trusts."""
    (tmp_path / "trusted").mkdir()
    (tmp_path / "trusted" / "test-1.pub").write_text(base64.b64encode(PUBLIC).decode())
    return {"keys": tmp_path / "trusted"}


def on_the_watch(github):
    return staying.of(current(github))


@pytest.fixture
def small(tmp_path):
    """The job after an edition: uploads the maps for the watch that are due and here."""
    return lambda github, day: staying.upload(github, AREAS, tmp_path / "maps", day)


@pytest.fixture
def watched(made, known, small):
    """A release with an edition that names the maps for the watch of a day."""

    def make(day=WINTER, content="winter", github=None):
        github = github or GitHub()
        published(github, *made(), AREAS, KEY, START, **known)
        made(watch=day, small=content)
        small(github, day)
        published(github, *made(watch=day, small=content), AREAS, KEY, START + HOUR, **known)
        assert set(on_the_watch(github)) == {"east", staying.STATE}
        github.done.clear()
        return github

    return make


def test_new_maps_for_the_watch_go_up_after_an_edition_and_the_next_one_names_them(made, known, small):
    github = GitHub()
    draft, files = made(watch=WINTER)
    names = {f["name"] for f in staying.of(draft).values()}
    assert len(names) == 2 and all(publish.OURS.fullmatch(n) for n in names) and not names & files.keys()
    published(github, draft, files, AREAS, KEY, START, **known)
    before = current(github)
    assert on_the_watch(github) == {} and complete(github) and not any("watch" in name for _, name in github.done)
    github.done.clear()
    small(github, WINTER)  # each with its note, and nothing else is touched
    notes = {n for n in github.files if staying.NOTE.fullmatch(n)}
    assert github.done == [("upload", n) for n in github.files if n in names | notes] and len(notes) == 2 and current(github) == before
    # The same job once more, and a run that fails, take nothing away.
    published(github, draft, files, AREAS, KEY, START + 60, built=START, **known)
    github.broken = "upload index"
    with pytest.raises(RuntimeError):
        published(github, *made(watch=WINTER, closures="b"), AREAS, KEY, START + DAY, **known)
    github.broken = None
    assert names | notes < github.files.keys()
    github.done.clear()
    published(github, *made(watch=WINTER, closures="b"), AREAS, KEY, START + 2 * DAY, **known)
    assert staying.of(draft) == on_the_watch(github) and complete(github) and not (names | notes) & {name for _, name in github.done}
    after = current(github)
    assert list(after) == [*list(before)[:-1], "watch", "regions"] and list(after["regions"][0]) == [*before["regions"][0], "watch"]
    assert {k: after[k] for k in edition.WHOLE if k != "closures"} == {k: before[k] for k in edition.WHOLE if k != "closures"}
    # Nothing is made in the next runs, and the caches are empty. The base map is a new one every week.
    for n in range(1, 40):
        github.done.clear()
        published(github, *made(closures=f"closures {n}", basemap=f"base map {n}"), AREAS, KEY, START + (n + 1) * 3 * DAY, **known)
        small(github, WINTER)
        assert staying.of(current(github)) == staying.of(after) and complete(github)
        assert not (names | notes) & {name for _, name in github.done}


def test_the_closures_wait_for_no_answer_of_github_about_the_watch(made, known, watched):
    """An edition asks exactly what it asked before there were such maps, so nothing about them can hang or fail."""

    class Asked(GitHub):
        asked = ()

        def __getattribute__(self, name):
            if name in ("assets", "read", "upload", "rename", "delete"):
                self.asked = (*self.asked, name)
            return super().__getattribute__(name)

    with_maps, without = watched(github=Asked()), Asked()
    published(without, *made(), AREAS, KEY, START, **known)
    published(without, *made(), AREAS, KEY, START + HOUR, **known)
    asked = []
    for github, watch in ((with_maps, SPRING), (without, None)):
        github.asked = ()
        published(github, *made(watch=watch, small="spring", closures="a bridge is out"), AREAS, KEY, START + DAY, **known)
        asked.append(github.asked)
    before = "assets read read assets assets upload assets"  # the last indexes, what a broken run left, and the closures
    index = "assets upload assets assets read rename rename"
    assert asked[0] == asked[1] == tuple(f"{before} {index} assets".split())
    assert len(on_the_watch(with_maps)) == 2 and on_the_watch(without) == {}


def test_a_new_quarter_replaces_the_maps_and_the_old_ones_go_after_two_weeks(made, known, small, watched):
    github = watched()
    old, before = {n for n in github.files if n.startswith("watch-")}, on_the_watch(github)
    draft, files = made(watch=SPRING, small="spring", closures="b")
    published(github, draft, files, AREAS, KEY, START + 77 * DAY, **known)
    assert on_the_watch(github) == before  # until the new ones are there
    small(github, SPRING)
    published(github, *made(watch=SPRING, small="spring", closures="c"), AREAS, KEY, START + 80 * DAY, **known)
    new = {n for n in github.files if n.startswith("watch-")} - old
    assert len(old) == len(new) == 4 and on_the_watch(github) == staying.of(draft)
    published(github, *made(closures="d"), AREAS, KEY, START + 90 * DAY, **known)
    assert old | new < github.files.keys()  # a phone may still go by the last index that named them
    published(github, *made(closures="e"), AREAS, KEY, START + 105 * DAY, **known)
    assert not old & github.files.keys() and new < github.files.keys() and complete(github)


def test_a_map_that_did_not_change_in_a_quarter_stays_and_counts_for_the_new_one(made, small, watched):
    github = watched()
    before = on_the_watch(github)
    assert staying.due(github.assets(), AREAS, WINTER) == [] and staying.due(github.assets(), AREAS, SPRING) == ["east", "state"]
    made(watch=SPRING, small="winter")
    small(github, SPRING)
    assert [step for step, name in github.done if staying.NOTE.fullmatch(name)] == ["upload"] * 2 == [step for step, _ in github.done]
    assert on_the_watch(github) == before and staying.due(github.assets(), AREAS, SPRING) == []


@pytest.mark.parametrize("state", ["uploaded", "starter"])
def test_a_second_map_for_the_same_quarter_never_replaces_one_that_is_out(made, known, small, watched, state):
    """When a map was made again all the same, such as from a newer base map after GitHub gave a wrong answer."""
    github = watched()
    before = on_the_watch(github)
    second = made(watch=WINTER, small="second", closures="b")
    small(github, WINTER)
    assert github.done == []
    # Not even when it is in the release, as GitHub gave a wrong answer to that job too.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(staying, "due", lambda *_: ["east", "state"])
        small(github, WINTER)
    assert len(github.done) == 4 and all(f["name"] in github.files for f in staying.of(second[0]).values())
    for file in before.values():  # the name of its note says it, whatever became of the note
        github.files[next(n for n in github.files if n.startswith(file["name"].removesuffix("pmtiles")) and n.endswith("json"))]["state"] = state
    published(github, *second, AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == before and complete(github)


def test_some_new_maps_and_some_old_ones_go_out_together(made, known, small, watched, tmp_path):
    """The run that made them was cut off: each place has its old map or its new one."""
    github = watched()
    before = on_the_watch(github)
    new = staying.of(made(watch=SPRING, small="spring")[0])
    staying.note(staying.stored(tmp_path / "maps", "state")).unlink()
    small(github, SPRING)
    published(github, *made(watch=SPRING, small="spring", closures="b"), AREAS, KEY, START + 80 * DAY, **known)
    assert on_the_watch(github) == {"east": new["east"], "state": before["state"]} and complete(github)
    assert staying.due(github.assets(), AREAS, SPRING) == ["state"]


@pytest.mark.parametrize("broken", ["upload watch-", "upload watch-east", "lost", "tells"])
def test_closures_go_out_whatever_is_wrong_with_the_maps_for_the_watch(made, known, small, watched, tmp_path, monkeypatch, capsys, broken):
    github = watched()
    before = on_the_watch(github)
    draft, files = made(watch=SPRING, small="spring", closures="a bridge is out")
    new = staying.of(draft)
    if broken == "lost":  # the cache between the jobs
        for place in ("east", "state"):
            staying.stored(tmp_path / "maps", place).unlink()
        small(github, SPRING)
        assert github.done == [] and "there is no good one here" in capsys.readouterr().out
    elif broken == "tells":
        with monkeypatch.context() as patch:
            patch.setattr(edition, "tells_place", lambda path: True)
            small(github, SPRING)
        assert github.done == [] and "names a folder" in capsys.readouterr().out
    else:
        github.broken = broken
        with pytest.raises(RuntimeError, match="GitHub is down"):  # stops this job alone
            small(github, SPRING)
        github.broken = None
    published(github, draft, files, AREAS, KEY, START + 80 * DAY, **known)
    assert current(github)["closures"] == draft["closures"] and complete(github)
    assert all(file in (before[place], new[place]) for place, file in on_the_watch(github).items()) and len(on_the_watch(github)) == 2
    # The next run puts it right, also with what the broken upload left.
    made(watch=SPRING, small="spring")
    small(github, SPRING)
    published(github, *made(watch=SPRING, small="spring", closures="open again"), AREAS, KEY, START + 81 * DAY, **known)
    assert on_the_watch(github) == new and staying.due(github.assets(), AREAS, SPRING) == [] and complete(github)
    assert all(a["state"] == "uploaded" for a in github.files.values())


@pytest.mark.parametrize("nonsense", [{}, {"name": "x"}, "x", None])
def test_closures_go_out_when_nobody_can_read_what_the_build_says_about_the_watch(made, known, watched, nonsense):
    github = watched()
    before = on_the_watch(github)
    draft, files = made(closures="a bridge is out")
    for _ in range(2):  # the same job once more, too
        published(github, draft | {"watch": nonsense}, files, AREAS, KEY, START + DAY, **known)
        assert current(github)["closures"] == draft["closures"] and on_the_watch(github) == before and complete(github)


def not_of_the_state(github, maps):
    """What must never be named as the map for the watch of all Michigan, although all of it is in the release."""
    live, state = github.files[edition.INDEX], maps["state"]
    index = {"name": edition.INDEX, "bytes": live["size"], "sha256": live["digest"].removeprefix("sha256:")}
    form = [state | {"more": 1}, {k: state[k] for k in ("name", "sha256")}, state | {"sha256": state["sha256"].upper()}]
    return [index, current(github)["catalog"], maps["east"], *form]


@pytest.mark.parametrize("n", range(6))
def test_only_a_map_of_its_place_is_named_as_a_map_for_the_watch(made, known, small, watched, capsys, n):
    """An edition could name the index that it then replaced."""
    github = GitHub()
    published(github, *made(), AREAS, KEY, START, **known)
    maps = staying.of(made(watch=WINTER, small="winter")[0])
    small(github, WINTER)
    draft, files = made(closures="a bridge is out")
    draft = staying.with_maps(draft, maps | {"state": not_of_the_state(github, maps)[n]})
    published(github, draft, files, AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == {"east": maps["east"]} and current(github)["closures"] == draft["closures"] and complete(github)
    assert "A map for the watch is left out::the build, state" in capsys.readouterr().out
    # The same in an old index, also in one that we signed.
    github = watched()
    signed = edition.index(json.dumps(current(github) | {"watch": not_of_the_state(github, maps)[n]}).encode(), *KEY)
    github.files = {name: a for name, a in github.files.items() if not publish.COPY.fullmatch(name)}
    github.files[edition.INDEX] |= {"data": signed, "size": len(signed)}
    published(github, *made(closures="b"), AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == {"east": maps["east"]} and complete(github)
    assert "A map for the watch is left out::index-1.json, state" in capsys.readouterr().out


def test_maps_that_no_edition_can_name_are_made_again(made, known, small, watched):
    """The cache was lost after they were uploaded. They would count as good for a quarter, and never go out."""
    github = watched()
    before = on_the_watch(github)
    made(watch=SPRING, small="spring")
    small(github, SPRING)
    assert staying.due(github.assets(), AREAS, SPRING) == []
    published(github, *made(closures="b"), AREAS, KEY, START + 80 * DAY, **known)
    assert on_the_watch(github) == before and staying.due(github.assets(), AREAS, SPRING) == ["east", "state"]


def test_only_a_map_with_the_right_digest_is_named_again(made, known, small, watched):
    github = watched()
    before = on_the_watch(github)
    good = github.files[before["east"]["name"]]["digest"]
    for wrong in (None, "sha256:" + "0" * 64):  # GitHub does not know it, or somebody else's file has the same size
        github.files[before["east"]["name"]]["digest"] = wrong
        assert staying.due(github.assets(), AREAS, WINTER) == ["east"]
        published(github, *made(watch=WINTER, small="winter", closures=str(wrong)), AREAS, KEY, START + DAY + (wrong is not None), **known)
        assert on_the_watch(github) == {"state": before["state"]} and complete(github)
    github.files[before["east"]["name"]]["digest"] = good
    published(github, *made(closures="c"), AREAS, KEY, START + 2 * DAY, **known)
    assert on_the_watch(github) == before  # from an older index
    del github.files[before["state"]["name"]]
    published(github, *made(closures="d"), AREAS, KEY, START + 3 * DAY, **known)
    assert on_the_watch(github) == {"east": before["east"]} and complete(github)


@pytest.mark.parametrize("cached", [True, False])
def test_a_note_whose_upload_broke_off_is_put_right_without_a_new_map(made, known, small, watched, tmp_path, cached):
    """That of a map which did not change in a new quarter. A new map is never there before its note."""
    github = watched(content="as ever")
    before = on_the_watch(github)
    made(watch=SPRING, small="as ever")
    path = staying.note(staying.stored(tmp_path / "maps", "state"))
    told, name = path.read_bytes(), staying.note_name(before["state"]["name"], staying._digest(json.loads(path.read_text())["for"]))
    github.broken = f"upload {name}"
    with pytest.raises(RuntimeError):
        small(github, SPRING)
    github.broken = None
    assert github.files[name]["state"] == "starter"
    # It is not due, and another map for the same quarter does not take its place.
    assert staying.due(github.assets(), AREAS, SPRING) == []
    second = "as ever" if cached else "second"
    published(github, *made(watch=SPRING, small=second, closures="b"), AREAS, KEY, START + 80 * DAY, **known)
    assert on_the_watch(github) == before
    github.done.clear()
    small(github, SPRING)
    assert github.done == [("delete", name), ("upload", name)] and github.files[name]["data"] == told
    small(github, SPRING)
    assert len(github.done) == 2
    published(github, *made(watch=SPRING, small=second, closures="c"), AREAS, KEY, START + 81 * DAY, **known)
    assert on_the_watch(github) == before and complete(github)


@pytest.mark.parametrize("left", [None, "starter"])
def test_a_new_map_for_the_watch_is_only_named_with_its_note(made, known, small, left):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START, **known)
    new = staying.of(made(watch=WINTER)[0])
    small(github, WINTER)
    name = next(n for n in github.files if staying.NOTE.fullmatch(n) and n.startswith("watch-east"))
    if left:
        github.files[name] |= {"state": left, "size": 0, "digest": None}
    else:
        del github.files[name]
    published(github, *made(watch=WINTER, closures="b"), AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == {"state": new["state"]} and complete(github)
    small(github, WINTER)
    published(github, *made(watch=WINTER, closures="c"), AREAS, KEY, START + 2 * DAY, **known)
    assert on_the_watch(github) == new and complete(github)


class CutOff(GitHub):
    """Ends a job in its call number `at` that changes something. `way` says what is left of that call: any of the files of an upload can
    be missing, half there or whole, as they go up at the same time, and a file is deleted or not."""

    at, way = None, 0

    def _cut(self, ways):
        if self.at is None:
            return None
        self.at -= 1
        if self.at >= 0:
            return None
        self.at = None
        if self.way >= len(ways):
            raise StopIteration
        return ways[self.way]

    def upload(self, files):
        left = self._cut(list(product(("missing", "starter", "whole"), repeat=len(files))))
        if left is None:
            return super().upload(files)
        for (name, path), state in zip(files.items(), left, strict=True):
            if state != "missing":
                super().upload({name: path})
            if state == "starter":
                self.files[name] |= {"state": "starter", "size": 0, "digest": None, "data": b""}
        raise KeyboardInterrupt

    def delete(self, asset):
        done = self._cut([False, True])
        if done is not False:
            super().delete(asset)
        if done is not None:
            raise KeyboardInterrupt


def test_no_map_for_the_watch_is_without_its_note_wherever_a_job_is_cut_off(made, known, small, watched, monkeypatch):
    """Else it stays due, and after a lost cache another map of the same quarter takes its place."""
    monkeypatch.setattr(ed25519, "sign", lambda *_: b"signed")  # only to save time
    monkeypatch.setattr(ed25519, "verify", lambda *_: True)
    spring = {staying._digest(staying.purposes(place, AREAS, SPRING)[0]) for place in ("east", "state")}

    def noted(github):
        """The maps that are there and what each was made for, going only by whole notes."""
        whole = [n for n, a in github.files.items() if a["state"] == "uploaded"]
        return {n: staying.noted(whole).get(n.removesuffix(".pmtiles"), set()) for n in whole if n.startswith("watch-") and n.endswith("pmtiles")}

    def cut(github, job):
        """The release after each way in which the job can be cut off."""
        for at in count():
            for way in count():
                one = copy.deepcopy(github)
                one.at, one.way = at, way
                try:
                    job(one)
                except KeyboardInterrupt:
                    assert all(noted(one).values()), "a map without a note"
                    yield one
                except StopIteration:
                    break
                else:
                    return

    def edition_of(github, day, content):
        published(github, *made(watch=content and SPRING, small=content or "", closures=f"closures {day}"), AREAS, KEY, START + day * DAY, **known)
        assert complete(github) and all(noted(github).values())
        for file in on_the_watch(github).values():
            assert noted(github)[file["name"]]
        return {place: f for place, f in on_the_watch(github).items() if noted(github)[f["name"]] & spring}

    nothing = CutOff()
    published(nothing, *made(), AREAS, KEY, START, **known)
    seen = 0
    for start, content in ((nothing, "new"), (watched(content="winter", github=CutOff()), "new"), (watched(content="as ever", github=CutOff()), "as ever")):
        made(watch=SPRING, small=content)
        for left in list(cut(start, lambda github: small(github, SPRING))):
            made(watch=SPRING, small=content)
            assert list(cut(left, lambda github: small(github, SPRING))) or not staying.due(left.assets(), AREAS, SPRING)  # and cut off again
            for cached, then in product((content, None), (content, "second")):  # what the next edition and the job after it find in the cache
                github, seen = copy.deepcopy(left), seen + 1
                named = edition_of(github, 80, cached)
                made(watch=SPRING, small=then)
                small(github, SPRING)
                after = edition_of(github, 81, then)
                assert set(after) == {"east", "state"} and staying.due(github.assets(), AREAS, SPRING) == []
                assert {place: after[place] for place in named} == named, "a second map of the same quarter"
    assert seen == 4 * (18 + 18 + 9)  # the notes of two maps and then the maps, where the third start needs only notes
    # The clean-up, of maps that no edition can name any more.
    made(watch=SPRING, small="new")
    small(nothing, SPRING)
    old, files = made(closures="b")
    assert len(list(cut(nothing, lambda github: published(github, old, files, AREAS, KEY, START + 80 * DAY, **known)))) > 4


def test_an_index_is_read_once_so_that_no_map_is_forgotten(made, known, watched):
    """GitHub does not answer a second time. The maps that are out stay, and none for the same quarter takes their place."""
    github = watched()
    before, read, seen = on_the_watch(github), github.read, set()

    def once(asset):
        if asset["id"] in seen and publish.NEXT not in github.files:  # later its old name is made from it
            raise RuntimeError("GitHub is down")
        seen.add(asset["id"])
        return read(asset)

    github.read = once
    second, files = made(watch=WINTER, small="second", closures="b")
    published(github, second, files, AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == before and current(github)["closures"] == second["closures"] and complete(github)


def test_only_maps_from_an_index_that_we_signed_are_named_again(made, known, watched, capsys):
    """Whoever can write to the release cannot get the next index to vouch for a file of theirs."""
    github = watched()
    before, body = on_the_watch(github), current(github)
    data = b"another map"
    digest = hashlib.sha256(data).hexdigest()
    file = {"name": f"watch-{digest[:16]}.pmtiles", "bytes": len(data), "sha256": digest}
    github.files[file["name"]] = {"id": 99, "name": file["name"], "size": len(data), "state": "uploaded", "digest": f"sha256:{digest}", "data": data}
    github.files[f"watch-{digest[:16]}.0123456789abcdef.json"] = {"id": 98, "size": 2, "state": "uploaded", "digest": None, "data": b"{}"}

    def signed_by(seed):
        signed = edition.index(json.dumps(body | {"watch": file}).encode(), KEY[0], seed, ed25519.public_key(seed))
        github.files[edition.INDEX] |= {"data": signed, "size": len(signed)}

    signed_by(bytes(32))
    draft, files = made(closures="b")
    published(github, draft, files, AREAS, KEY, START + DAY, **known)
    assert "watch" not in current(github) and current(github)["closures"] == draft["closures"] and "No key in" in capsys.readouterr().out
    assert before["state"]["name"] != file["name"]
    github.files[file["name"]] = {"id": 97, "name": file["name"], "size": len(data), "state": "uploaded", "digest": f"sha256:{digest}", "data": data}
    signed_by(SEED)  # it is the signature that decides
    published(github, *made(closures="c"), AREAS, KEY, START + 2 * DAY, **known)
    assert current(github)["watch"] == file


def test_the_workflow_uploads_maps_for_the_watch_only_after_the_edition():
    text = (Path(__file__).parent.parent / ".github/workflows/daily.yml").read_text()
    jobs = dict(re.findall(r"^  (\w+):\n(.*?)(?=^  \w+:\n|\Z)", text.split("\njobs:\n")[1], re.M | re.S))
    needs = {name: re.findall(r"\w+", re.search(r"^    needs: (.*)", job, re.M)[1]) if "    needs:" in job else [] for name, job in jobs.items()}
    small = {"small_maps_due", "small_maps", "upload_small_maps"}
    assert "run: python3 -m trailgood.staying upload" in jobs["upload_small_maps"] and "contents: write" in jobs["upload_small_maps"]
    assert "secrets." not in jobs["upload_small_maps"] and "pip install" not in jobs["upload_small_maps"]
    assert "publish_app" in needs["upload_small_maps"] and "needs.publish_app.result == 'success'" in jobs["upload_small_maps"]
    assert not any(small & set(needs[name]) for name in jobs.keys() - small)  # neither the closures nor an alarm
    # Before the edition there is one short look at a cache, and it may fail.
    before = {name for name in ("build", "app", "publish", "publish_app") if "env.WATCH" in jobs[name]}
    step = next(s for s in re.split(r"\n      - ", jobs["app"]) if "env.WATCH" in s)
    assert before == {"app"} and "continue-on-error: true\n" in step and "timeout-minutes: 1\n" in step


def test_a_release_is_only_made_for_a_commit(monkeypatch):
    done = []

    def run(command, **_):
        done.append(command[1])
        return subprocess.CompletedProcess(command, 1, b"", b"HTTP 404")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match="404"):
        publish.Release("someone/something")
    assert done == ["api"]


def test_a_file_that_tells_where_it_was_made_is_not_published(made, tmp_path):
    draft, _ = made()
    app, maps = tmp_path / "app", tmp_path / "maps"

    def archive(about):
        text = gzip.compress(json.dumps(about).encode(), mtime=0)
        head = b"PMTiles\x03" + (127).to_bytes(8, "little") + bytes(8) + (127).to_bytes(8, "little") + len(text).to_bytes(8, "little")
        return head.ljust(127, b"\0") + text

    def gathered(kind, data):
        path = edition.stored(maps, kind, "east")
        path.write_bytes(data)
        regions = [draft["regions"][0] | {kind: edition.about(path, f"{kind}-east", "pmtiles")}]
        return edition.gather(draft | {"regions": regions}, AREAS, app, maps)

    fine = gathered("contours", archive({"attribution": '<a href="https://mapterhorn.com/home/attribution">Mapterhorn</a>'}))
    assert any("contours" in name for name in fine)
    for told in ("tippecanoe -o /Users/someone/build/out.pmtiles", "/home/runner/work/x", "C:\\\\Users\\\\someone", "file:///opt/x", "a,/private/tmp/x"):
        with pytest.raises(ValueError, match="terrain-east: the file names a folder"):
            gathered("terrain", archive({"generator_options": told}))
        edition.stored(maps, "terrain", "east").write_text("terrain")
        # What a region can be without is left out.
        assert not any("contours" in name for name in gathered("contours", archive({"generator_options": told})))
    named = app / "closures"
    named.write_bytes(files_squeezed(b'{"note": "see /Users/someone/notes.txt"}'))
    assert edition.tells_place(named)
    named.write_bytes(files_squeezed(b'{"note": "https://example.org/Users/12 and https://x.gov/home/ or km/home/ and and/or"}'))
    assert not edition.tells_place(named)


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
