"""Downloading, without the network."""

import json
import runpy
import subprocess
import zipfile
from pathlib import Path

import pytest

from trailgood import pack, sources, steps

FILES = ("basemap.pmtiles", "terrain.pmtiles", "osm.json")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "CACHE", tmp_path)
    monkeypatch.setattr(steps, "region", lambda _: {"bbox": [-84, 44, -83, 46], "counties": []})
    monkeypatch.setattr(steps.shutil, "which", lambda *_, **__: "pmtiles")
    monkeypatch.setattr(sources, "get", lambda _: b'[{"key": "1.pmtiles"}]')
    monkeypatch.setattr(sources, "fetch_all", lambda _: None)
    monkeypatch.setattr(steps.osm, "extract", lambda _, regions: [out.write_text("new") for out in regions])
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


def test_the_fingerprint_is_about_what_the_sources_say_and_not_when(tmp_path):
    def read(status, retrieved):
        (tmp_path / "dnr_closures.json").write_text(json.dumps({"retrieved": retrieved, "features": [{"status": status}]}))
        return sources.fingerprint(tmp_path)

    first = read("closed", "2026-12-27T09:20:00")
    assert read("closed", "2026-12-27T17:20:00") == first != read("open", "2026-12-27T09:20:00")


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
