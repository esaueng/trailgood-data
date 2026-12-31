"""Downloading, without the network."""

import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import zipfile
from pathlib import Path

import pytest

from trailgood import __main__ as command
from trailgood import pack, sources, steps

FILES = ("basemap.pmtiles", "terrain.pmtiles", "osm.json")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "CACHE", tmp_path)
    monkeypatch.setattr(steps, "region", lambda _: {"bbox": [-84, 44, -83, 46], "counties": []})
    monkeypatch.setattr(steps.shutil, "which", lambda *_, **__: "pmtiles")
    monkeypatch.setattr(sources, "get", lambda _: b'[{"key": "1.pmtiles"}]')
    monkeypatch.setattr(sources, "fetch_all", lambda _: None)
    monkeypatch.setattr(steps, "ROOT", tmp_path)
    (tmp_path / "hikes").mkdir()
    (tmp_path / "hikes" / "r.json").write_text('{"hikes": [{"id": "a", "also_on": [7, 8]}, {"id": "b"}]}')
    extracted = lambda official, asked: "new" if (official, asked) == (["line"], {7, 8}) else "?"
    monkeypatch.setattr(steps.osm, "extract", lambda _, regions, *given: [out.write_text(extracted(*given)) for out in regions])
    monkeypatch.setattr(steps, "official_lines", lambda cache: ["line"] if cache == tmp_path else [])
    (tmp_path / "r").mkdir()
    for name in FILES:
        (tmp_path / "r" / name).write_text("old")
    before = signal.getsignal(signal.SIGTERM)
    yield tmp_path / "r"
    signal.signal(signal.SIGTERM, before)


def test_a_failed_download_leaves_every_file_as_it_was(cache, monkeypatch):
    def run(command, **_):
        if "basemap" in command[3]:
            raise subprocess.CalledProcessError(1, command)
        Path(command[3]).write_text("new")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        steps.fetch(["r"])
    assert [(cache / name).read_text() for name in FILES] == ["old"] * 3
    monkeypatch.setattr(subprocess, "run", lambda command, **_: Path(command[3]).write_text("new"))
    steps.fetch(["r"])
    assert {p.name: p.read_text() for p in cache.iterdir()} == dict.fromkeys(FILES, "new")


def test_a_time_limit_leaves_no_mix_of_old_and_new(cache, monkeypatch):
    def stop(*_):
        raise TimeoutError

    signal.signal(signal.SIGTERM, stop)
    move = Path.replace
    monkeypatch.setattr(subprocess, "run", lambda command, **_: Path(command[3]).write_text("new"))
    monkeypatch.setattr(Path, "replace", lambda *a: (move(*a), os.kill(os.getpid(), signal.SIGTERM))[0])
    steps.fetch(["r"])
    assert [(cache / name).read_text() for name in FILES] == ["new"] * 3


def test_a_region_without_hikes_yet_asks_for_no_ways(cache):
    assert steps.asked(["new"]) == set() and steps.asked(["new", "r"]) == {7, 8}


def test_a_pack_is_made_again_only_with_the_same_maps(tmp_path, monkeypatch):
    maps, out = tmp_path / "maps", tmp_path / "out"
    maps.mkdir()
    out.mkdir()
    for name in pack.MAPS:
        (maps / name).write_text("map")
    for name in pack.DATA:
        (out / name).write_text(json.dumps({"region": "r"}))
    with zipfile.ZipFile(pack.pack("r", maps, out)) as z:
        built = z.read("manifest.json").decode()
    (out / "manifest.json").write_text(built)
    (out / "r.zip").unlink()

    def publish():
        monkeypatch.setattr("sys.argv", ["pack", "r", str(maps), str(out)])
        runpy.run_path(pack.__file__, run_name="__main__")

    publish()
    assert (out / "r.zip").exists()
    (out / "r.zip").unlink()
    (maps / "terrain.pmtiles").write_text("another map")
    for _ in range(2):  # trying again does not help
        with pytest.raises(ValueError, match="not the files"):
            publish()
    assert (out / "manifest.json").read_text() == built and not (out / "r.zip").exists()


@pytest.fixture
def building(tmp_path, monkeypatch):
    """`python -m trailgood build --regions-only`, with an app folder of an earlier build."""
    monkeypatch.setattr("sys.argv", ["trailgood", "build", "--regions-only"])
    monkeypatch.setattr(command, "CACHE", tmp_path)
    monkeypatch.setattr(command, "OUT", tmp_path)
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "files.json").write_text("old")
    built = []
    monkeypatch.setattr(command, "spread", lambda _, names: built.extend(names) or [])
    return built


def test_every_build_removes_what_an_earlier_one_made_for_the_app(building, tmp_path, monkeypatch):
    monkeypatch.setattr(command.time, "time", lambda: 1_800_000_000.7)
    assert command.main() == 0 and building == steps.REGIONS
    assert not (tmp_path / "app").exists()
    assert json.loads((tmp_path / "built.json").read_text()) == {"built": 1_800_000_000}
    # One region alone is no edition, so nothing says any more when all of them were built.
    monkeypatch.setattr("sys.argv", ["trailgood", "build", "--region", steps.REGIONS[0]])
    assert command.main() == 0 and not (tmp_path / "built.json").exists()


@pytest.mark.parametrize("before", [signal.SIG_DFL, signal.SIG_IGN])
def test_only_the_download_alone_ends_deaf_to_a_time_limit(cache, building, tmp_path, monkeypatch, before):
    (tmp_path / "dnr_places.json").write_text('{"features": []}')
    monkeypatch.setattr(command, "ROOT", Path(__file__).parent.parent)
    monkeypatch.setattr(command, "fetch", lambda _: signal.signal(signal.SIGTERM, signal.SIG_IGN))
    monkeypatch.setattr(command.claims, "check", lambda *_: [])
    for step, after in (("fetch", signal.SIG_IGN), ("all", before)):
        signal.signal(signal.SIGTERM, before)
        monkeypatch.setattr("sys.argv", ["trailgood", step, "--regions-only"])
        assert command.main() == 0 and signal.getsignal(signal.SIGTERM) == after


def test_two_hikes_with_one_id_stop_every_build(building, tmp_path, monkeypatch):
    (tmp_path / "hikes").mkdir()
    for name in ("east", "west"):
        (tmp_path / "hikes" / f"{name}.json").write_text('{"hikes": [{"id": "pine"}]}')
    found = command.doubled_ids(tmp_path)
    assert found == ["pine"]
    monkeypatch.setattr(command, "doubled_ids", lambda: found)
    with pytest.raises(SystemExit, match="the id pine"):
        command.main()
    assert building == []


def test_the_daily_check_reads_the_map_again_when_a_hike_asks_for_another_way(tmp_path):
    """Its copy of the map is kept for a week, and has only the ways that hikes asked for when it was made."""
    root = Path(__file__).parent.parent
    daily = (root / ".github/workflows/daily.yml").read_text()
    step = textwrap.dedent(re.search(r"- id: asked\n +run: \|\n(.*?)\n\n", daily, re.S)[1])
    shutil.copytree(root / "trailgood", tmp_path / "trailgood", ignore=shutil.ignore_patterns("__pycache__"))
    for folder in ("regions", "hikes"):
        (tmp_path / folder).mkdir()
    (tmp_path / "regions" / "r.json").write_text("{}")
    python = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"

    def key(*hikes):
        (tmp_path / "hikes" / "r.json").write_text(json.dumps({"hikes": hikes}))
        out = tmp_path / "output"
        out.unlink(missing_ok=True)
        env = os.environ | {"GITHUB_OUTPUT": str(out), "PATH": python, "PYTHONPATH": str(tmp_path)}
        subprocess.run(["bash", "-e", "-c", step], check=True, cwd=tmp_path, env=env)
        return re.fullmatch(r"ways=([0-9a-f]{12})\n", out.read_text())[1]

    first = key({"id": "a", "also_on": [7]}, {"id": "b"})
    assert key({"id": "a", "also_on": [7, 8]}, {"id": "b"}) != first
    assert key({"id": "a", "also_on": [7], "note": "New."}, {"id": "c", "also_on": [7]}) == first
    slow, refresh = (re.search(rf"- id: {name}\n(.*?)\n      - ", daily, re.S)[1] for name in ("slow", "refresh"))
    assert daily.index("- id: asked") < daily.index("- id: slow") < daily.index("- id: refresh")
    ways, week = "${{ steps.asked.outputs.ways }}-", "${{ steps.week.outputs.week }}"
    code = re.search(r" key: (slow-\$\{\{ hashFiles\(.*\) \}\}-)" + re.escape(ways + week) + "\n", slow)[1]
    assert re.findall(r"^ {12}(.*)", slow.split("restore-keys: |\n")[1], re.M) == [code + ways, code, "slow-"]
    # Without a copy of just that name it reads all again. When that fails, the last copy will do.
    assert "if: steps.slow.outputs.cache-hit != 'true'\n" in refresh
    assert "continue-on-error: ${{ steps.slow.outputs.cache-matched-key != '' }}\n" in refresh


@pytest.mark.parametrize(("errors", "ends", "waits"), [(0, 0, []), (1, 0, ["10"]), (2, 0, ["10", "60"]), (3, 1, ["10", "60"])])
def test_one_error_of_github_does_not_end_the_publishing(tmp_path, errors, ends, waits):
    """It deletes the old files first, so a region without its new ones has none, and the app gets no newer closures."""
    daily = (Path(__file__).parent.parent / ".github/workflows/daily.yml").read_text()
    step = textwrap.dedent(re.search(r"- name: Publish\n +run: \|\n(.*?)\n      (?:- |#)", daily, re.S)[1])
    commands = {
        "python3": 'touch "$5/$3.zip"',
        "sleep": f'echo "$1" >> {tmp_path}/waits',
        "gh": f"""[ "$2" = upload ] || exit 0
            echo "$3" >> {tmp_path}/tries
            ls closures.geojson "$3.zip" > /dev/null || exit 9
            [ "$3" != b ] || [ $(grep -c b {tmp_path}/tries) -gt {errors} ]""",
    }
    for name, does in commands.items():
        (tmp_path / name).write_text(f"#!/bin/bash\n{does}\n")
        (tmp_path / name).chmod(0o755)
    for region in "abc":
        (tmp_path / "out" / region).mkdir(parents=True)
        (tmp_path / "out" / region / "closures.geojson").touch()
    env = os.environ | {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "GITHUB_SHA": "1"}
    assert subprocess.run(["bash", "-e", "-c", step], cwd=tmp_path, env=env, timeout=30).returncode == ends
    assert (tmp_path / "waits").read_text().split() == waits if waits else not (tmp_path / "waits").exists()
    # After the last error nothing goes on, and nobody is told that all is out.
    assert (tmp_path / "tries").read_text().split() == ["a", *["b"] * min(errors + 1, 3), *([] if ends else ["c"])]


def test_the_time_limit_of_the_map_ends_all_that_it_started(tmp_path):
    """Or it would write the same files as the reading of the closures that comes next."""
    daily = (Path(__file__).parent.parent / ".github/workflows/daily.yml").read_text()
    step = re.search(r"- id: refresh\n.*?\n +run: (.*?)\n", daily, re.S)[1]
    # Never by force, which would cut off the swap of the files as well.
    assert step == 'timeout --preserve-status "$LIMIT" python -m trailgood fetch'
    python, written = tmp_path / "python", tmp_path / "written"
    env = os.environ | {"LIMIT": "0.5", "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}

    def run(does):
        python.write_text(f"#!/bin/bash\n{does}\n")
        python.chmod(0o755)
        return subprocess.run(["bash", "-e", "-c", step], cwd=tmp_path, env=env, timeout=30).returncode

    assert run("(for i in {1..600}; do echo >> written; sleep 0.05; done) & wait") != 0
    size = written.stat().st_size
    time.sleep(0.3)
    assert written.stat().st_size == size > 0
    assert run("trap '' TERM; for i in {1..20}; do sleep 0.05; done") == 0  # what `fetch` does with its last step
