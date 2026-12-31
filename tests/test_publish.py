"""Publishing the files for the app, with a made-up GitHub."""

import base64
import gzip
import hashlib
import json
import subprocess
import sys
from datetime import date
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

    def upload(self, files, patience=None):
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
        files = edition.gather(draft, AREAS, app, maps)
        return draft, files | staying.notes(edition.without_lost(draft, files), maps)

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


def test_a_map_for_the_watch_that_is_out_stays_out(made, known):
    github = GitHub()
    published(github, *made(), AREAS, KEY, START, **known)
    before = current(github)
    assert on_the_watch(github) == {}
    github.done.clear()
    draft, files = made(watch=WINTER)
    published(github, draft, files, AREAS, KEY, START + 60, **known)
    # Two maps, each with its note, and the index. All that was there is as it was.
    names = {draft["watch"]["name"], draft["regions"][0]["watch"]["name"]}
    assert all(publish.OURS.fullmatch(n) for n in names) and names == {f["name"] for f in on_the_watch(github).values()} and complete(github)
    notes = {n for n in github.files if staying.NOTE.fullmatch(n)}
    assert {n for step, n in github.done if step == "upload"} == names | notes | {publish.NEXT} and len(notes) == 2
    after = current(github)
    assert list(after) == [*list(before)[:-1], "watch", "regions"] and list(after["regions"][0]) == [*before["regions"][0], "watch"]
    assert {k: after[k] for k in edition.WHOLE} == {k: before[k] for k in edition.WHOLE}
    # Nothing is made in the next runs, and the caches are empty. The base map is a new one every week.
    for n in range(1, 40):
        github.done.clear()
        published(github, *made(closures=f"closures {n}", basemap=f"base map {n}"), AREAS, KEY, START + n * 3 * DAY, **known)
        assert staying.of(current(github)) == staying.of(after) and complete(github)
        assert not (names | notes) & {name for _, name in github.done}


def test_a_new_quarter_replaces_the_maps_and_the_old_ones_go_after_two_weeks(made, known):
    github = GitHub()
    published(github, *made(watch=WINTER, small="winter"), AREAS, KEY, START, **known)
    old = {n for n in github.files if n.startswith("watch-")}
    published(github, *made(watch=SPRING, small="spring", closures="b"), AREAS, KEY, START + 80 * DAY, **known)
    new = {n for n in github.files if n.startswith("watch-")} - old
    assert len(old) == len(new) == 4 and {f["name"] for f in on_the_watch(github).values()} < new
    published(github, *made(closures="c"), AREAS, KEY, START + 90 * DAY, **known)
    assert old | new < github.files.keys()  # a phone may still go by the first index
    published(github, *made(closures="d"), AREAS, KEY, START + 105 * DAY, **known)
    assert not old & github.files.keys() and new < github.files.keys() and complete(github)


def test_a_map_that_did_not_change_in_a_quarter_stays_and_counts_for_the_new_one(made, known):
    github = GitHub()
    published(github, *made(watch=WINTER), AREAS, KEY, START, **known)
    before = on_the_watch(github)
    assert staying.due(github.assets(), AREAS, WINTER) == [] and staying.due(github.assets(), AREAS, SPRING) == ["east", "state"]
    published(github, *made(watch=SPRING, closures="b"), AREAS, KEY, START + 80 * DAY, **known)
    assert on_the_watch(github) == before and staying.due(github.assets(), AREAS, SPRING) == []


def test_a_second_map_for_the_same_quarter_never_replaces_one_that_is_out(made, known):
    """When a map was made again all the same, such as from a newer base map after GitHub gave a wrong answer."""
    github = GitHub()
    published(github, *made(watch=WINTER, small="first"), AREAS, KEY, START, **known)
    before = on_the_watch(github)
    github.done.clear()
    published(github, *made(watch=WINTER, small="second", closures="b"), AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == before and complete(github)
    assert not any("watch" in name for _, name in github.done)


def test_some_new_maps_and_some_old_ones_go_out_together(made, known, tmp_path):
    """The run that made them was cut off: each place has its old map or its new one."""
    github = GitHub()
    published(github, *made(watch=WINTER, small="winter"), AREAS, KEY, START, **known)
    before = on_the_watch(github)
    draft, files = made(watch=SPRING, small="spring", closures="b")
    new = staying.of(draft)
    published(github, {k: v for k, v in draft.items() if k != "watch"}, files, AREAS, KEY, START + 80 * DAY, **known)
    assert on_the_watch(github) == {"east": new["east"], "state": before["state"]} and complete(github)
    assert staying.due(github.assets(), AREAS, SPRING) == ["state"]


@pytest.mark.parametrize("broken", ["upload watch-", "upload watch-east", "lost", "lost note"])
def test_closures_go_out_whatever_is_wrong_with_the_maps_for_the_watch(made, known, tmp_path, capsys, broken):
    github, maps = GitHub(), tmp_path / "maps"
    published(github, *made(watch=WINTER, small="winter"), AREAS, KEY, START, **known)
    before = on_the_watch(github)
    draft, files = made(watch=SPRING, small="spring", closures="a bridge is out")
    if broken == "lost":  # the cache between the jobs
        for place in ("east", "state"):
            staying.stored(maps, place).unlink()
        files = edition.gather(draft, AREAS, tmp_path / "app", maps)
        assert staying.notes(edition.without_lost(draft, files), maps) == {}
    elif broken == "lost note":
        files = {n: p for n, p in files.items() if not staying.NOTE.fullmatch(n)}
    else:
        github.broken = broken
    published(github, draft, files, AREAS, KEY, START + 80 * DAY, **known)
    assert current(github)["closures"] == draft["closures"] and complete(github)
    new = staying.of(draft)
    assert all(file in (before[place], new[place]) for place, file in on_the_watch(github).items()) and len(on_the_watch(github)) == 2
    if broken.startswith("upload"):
        assert "Published without some files::watch-" in capsys.readouterr().out
        # The same job once more changes nothing. The next run puts it right.
        github.broken = None
        github.done.clear()
        published(github, draft, files, AREAS, KEY, START + 80 * DAY + 60, built=START + 80 * DAY, **known)
        assert github.done == [] and "is out already" in capsys.readouterr().out
    published(github, *made(watch=SPRING, small="spring", closures="open again"), AREAS, KEY, START + 81 * DAY, **known)
    assert on_the_watch(github) == new and staying.due(github.assets(), AREAS, SPRING) == [] and complete(github)


def test_a_map_comes_back_from_an_older_index_and_never_without_its_file(made, known):
    github = GitHub()
    published(github, *made(watch=WINTER), AREAS, KEY, START, **known)
    before = on_the_watch(github)
    # GitHub does not answer while the last index is read again: the closures go out without the maps.
    read = github.read

    def once(asset):
        if asset["name"] == edition.INDEX and github.asked:
            raise RuntimeError("GitHub is down")
        github.asked = True
        return read(asset)

    github.read, github.asked = once, False
    draft, files = made(closures="b")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(publish, "replace_index", lambda release, signed, real=publish.replace_index: (setattr(github, "asked", False), real(release, signed))[1])
        published(github, draft, files, AREAS, KEY, START + DAY, **known)
    assert on_the_watch(github) == {} and current(github)["closures"] == draft["closures"]
    github.read = read
    published(github, *made(closures="c"), AREAS, KEY, START + 2 * DAY, **known)
    assert on_the_watch(github) == before and complete(github)
    # One that somebody deleted, or that is not what it was, is not named, and has to be made again.
    del github.files[before["state"]["name"]]
    github.files[before["east"]["name"]] |= {"digest": "sha256:" + "0" * 64}
    published(github, *made(closures="d"), AREAS, KEY, START + 3 * DAY, **known)
    assert on_the_watch(github) == {} and complete(github)
    assert staying.due(github.assets(), AREAS, WINTER) == ["east", "state"]


def test_only_maps_from_an_index_that_we_signed_are_named_again(made, known, capsys):
    """Whoever can write to the release cannot get the next index to vouch for a file of theirs."""
    github = GitHub()
    published(github, *made(watch=WINTER), AREAS, KEY, START, **known)
    body = current(github)
    stranger = (KEY[0], bytes(32), ed25519.public_key(bytes(32)))
    data = b"another map"
    file = {"name": f"watch-{hashlib.sha256(data).hexdigest()[:16]}.pmtiles", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    github.files[file["name"]] = {"id": 99, "name": file["name"], "size": len(data), "state": "uploaded", "digest": None, "data": data}
    signed = edition.index(json.dumps(body | {"watch": file}).encode(), *stranger)
    github.files[edition.INDEX] |= {"data": signed, "size": len(signed)}
    draft, files = made(closures="b")
    published(github, draft, files, AREAS, KEY, START + DAY, **known)
    assert "watch" not in current(github) and current(github)["closures"] == draft["closures"]
    assert "No key in" in capsys.readouterr().out


def test_an_upload_that_hangs_is_given_up(monkeypatch):
    def run(command, timeout=None, **_):
        if timeout:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0, b'{"id": 1}', b"")

    monkeypatch.setattr(subprocess, "run", run)
    release = publish.Release("someone/something")
    with pytest.raises(RuntimeError, match="not done after 5 s"):
        release.upload({}, patience=5)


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
