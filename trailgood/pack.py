"""One file per region with everything the app needs without a connection.

`python -m trailgood.pack REGION MAPS_DIR DATA_DIR` writes DATA_DIR/REGION.zip once more after a build. Only the standard library, so the
job that publishes installs nothing.
"""

import hashlib
import json
import shutil
import sys
import zipfile
from pathlib import Path

ATTRIBUTION = """TrailGood Data
Hike data: (c) TrailGood Data contributors and (c) OpenStreetMap contributors, under the Open Database License 1.0
  https://opendatacommons.org/licenses/odbl/1-0/  https://www.openstreetmap.org/copyright
Trail sources: Michigan Department of Natural Resources; USDA Forest Service; U.S. Fish and Wildlife Service;
  National Park Service maps; Oakland County, Michigan
Data provided by Ottawa County, Michigan (Geospatial Insights & Solutions). It was changed: only its lines were
  compared with other maps. The date it was retrieved is in hikes.json.
Base map: Protomaps, (c) OpenStreetMap contributors (ODbL)
Elevation: (c) Mapterhorn, https://mapterhorn.com/attribution

Provided as is. Trails change and close. Not a substitute for posted signs or official notices.
"""
MAPS = ("basemap.pmtiles", "terrain.pmtiles")
DATA = ("hikes.json", "hikes.geojson", "closures.geojson")


def _entry(name: str, path: Path | None = None) -> zipfile.ZipInfo:
    """With the same time for every file, as the same data has to give the same bytes whenever it is packed."""
    entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    entry.create_system, entry.external_attr = 3, 0o644 << 16  # as on Linux, wherever it is packed
    if path:
        entry.file_size = path.stat().st_size  # tells whether it needs the format for large files
        entry.compress_type = zipfile.ZIP_STORED if name in MAPS else zipfile.ZIP_DEFLATED
    return entry


def pack(region_id: str, maps: Path, out: Path, built: str | None = None) -> Path:
    """Writes the pack. With `built`, the manifest of an earlier one, only if every file is still the same."""
    files = {name: out / name for name in DATA} | {name: maps / name for name in MAPS}
    built_for = json.loads(files["hikes.json"].read_text())["region"]
    if built_for != region_id:
        raise ValueError(f"{files['hikes.json']} is about {built_for}, not {region_id}")
    manifest = {"format": 1, "region": region_id, "files": {}}
    for name, path in files.items():
        with path.open("rb") as f:
            manifest["files"][name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(f, "sha256").hexdigest()}
    manifest = json.dumps(manifest, indent=1)
    if built is not None and built != manifest:
        raise ValueError(f"{region_id}: these are not the files that the build used")
    target = out / f"{region_id}.zip"
    part = target.with_suffix(".part")
    with zipfile.ZipFile(part, "w") as z:
        z.writestr(_entry("manifest.json"), manifest)
        z.writestr(_entry("ATTRIBUTION.txt"), ATTRIBUTION)
        for name, path in files.items():
            with path.open("rb") as source, z.open(_entry(name, path), "w") as entry:
                shutil.copyfileobj(source, entry, 1 << 20)
    part.replace(target)
    return target


def verify(path: Path) -> None:
    with zipfile.ZipFile(path) as z:
        for name, want in json.loads(z.read("manifest.json"))["files"].items():
            data = z.read(name)
            if len(data) != want["bytes"] or hashlib.sha256(data).hexdigest() != want["sha256"]:
                raise ValueError(f"{name} in {path.name} is damaged")


if __name__ == "__main__":
    region, maps, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    verify(pack(region, maps, out, (out / "manifest.json").read_text()))
