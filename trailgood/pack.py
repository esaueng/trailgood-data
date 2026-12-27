"""One file per region with everything the app needs without a connection.

`python -m trailgood.pack REGION MAPS_DIR DATA_DIR` writes DATA_DIR/REGION.zip. Only the standard library, so the
job that publishes installs nothing.
"""

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ATTRIBUTION = """TrailGood Data
Hike data: (c) TrailGood Data contributors and (c) OpenStreetMap contributors, under the Open Database License 1.0
  https://opendatacommons.org/licenses/odbl/1-0/  https://www.openstreetmap.org/copyright
Trail sources: Michigan Department of Natural Resources; USDA Forest Service
Base map: Protomaps, (c) OpenStreetMap contributors (ODbL)
Elevation: (c) Mapterhorn, https://mapterhorn.com/attribution

Provided as is. Trails change and close. Not a substitute for posted signs or official notices.
"""
MAPS = ("basemap.pmtiles", "terrain.pmtiles")
DATA = ("hikes.json", "hikes.geojson", "closures.geojson")


def pack(region_id: str, maps: Path, out: Path) -> Path:
    files = {name: out / name for name in DATA} | {name: maps / name for name in MAPS}
    built_for = json.loads(files["hikes.json"].read_text())["region"]
    if built_for != region_id:
        raise ValueError(f"{files['hikes.json']} is about {built_for}, not {region_id}")
    manifest = {"format": 1, "region": region_id, "files": {}}
    for name, path in files.items():
        with path.open("rb") as f:
            manifest["files"][name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(f, "sha256").hexdigest()}
    target = out / f"{region_id}.zip"
    part = target.with_suffix(".part")
    with zipfile.ZipFile(part, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=1))
        z.writestr("ATTRIBUTION.txt", ATTRIBUTION)
        for name, path in files.items():
            squeeze = zipfile.ZIP_STORED if name in MAPS else zipfile.ZIP_DEFLATED
            z.write(path, name, compress_type=squeeze)
    part.replace(target)
    return target


def verify(path: Path) -> None:
    with zipfile.ZipFile(path) as z:
        for name, want in json.loads(z.read("manifest.json"))["files"].items():
            data = z.read(name)
            if len(data) != want["bytes"] or hashlib.sha256(data).hexdigest() != want["sha256"]:
                raise ValueError(f"{name} in {path.name} is damaged")


if __name__ == "__main__":
    verify(pack(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])))
