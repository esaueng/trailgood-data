"""Downloading, without the network."""

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import textwrap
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
    return tmp_path / "r"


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
    names = re.findall(r"slow-.*", slow)
    ways = "-${{ steps.asked.outputs.ways }}-"
    assert names[0].endswith(ways + "${{ steps.week.outputs.week }}") and names[1].endswith(ways) and names[-1] == "slow-"
    # Without a copy of just that name it reads all again. When that fails or takes too long, the last copy will do.
    assert re.findall(r"^ +(if|continue-on-error|run|timeout-minutes): (.*)", refresh, re.M) == [
        ("if", "steps.slow.outputs.cache-hit != 'true'"),
        ("continue-on-error", "${{ steps.slow.outputs.cache-matched-key != '' }}"),
        ("timeout-minutes", "30"),
        ("run", "python -m trailgood fetch"),
    ]
