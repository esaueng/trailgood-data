"""Write the built hikes as open data, a review report and an offline pack."""

import hashlib
import json
import zipfile
from collections import Counter
from datetime import date
from pathlib import Path

import shapely

ATTRIBUTION = """TrailGood Data
Hike data: (c) TrailGood Data contributors and (c) OpenStreetMap contributors, under the Open Database License 1.0
  https://opendatacommons.org/licenses/odbl/1-0/  https://www.openstreetmap.org/copyright
Trail sources: Michigan Department of Natural Resources; USDA Forest Service
Base map: Protomaps, (c) OpenStreetMap contributors (ODbL)
Elevation: (c) Mapterhorn, https://mapterhorn.com/attribution

Provided as is. Trails change and close. Not a substitute for posted signs or official notices.
"""
ORDER = ["needs_review", "unverified", "sources_agree", "checked"]
TITLES = {
    "needs_review": "Needs review: something disagrees",
    "unverified": "Unverified: nothing disagrees, but nothing confirms it either",
    "sources_agree": "Sources agree",
    "checked": "Checked by a person",
}


def public(hike: dict) -> dict:
    return {k: v for k, v in hike.items() if not k.startswith("_") and k not in ("geometry", "blind_label")}


def write(hikes: list[dict], unassigned: list[str], region: dict, retrieved: dict, listed: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    head = {
        "region": region["id"],
        "built": date.today().isoformat(),
        "license": "ODbL-1.0",
        "attribution": "© OpenStreetMap contributors; Michigan DNR; USDA Forest Service",
        "retrieved": retrieved,
        "listed": listed,
        "unassigned": unassigned,
    }
    (out / "hikes.json").write_text(json.dumps({**head, "hikes": [public(h) for h in hikes]}, indent=1, ensure_ascii=False))
    features = [
        {"type": "Feature", "id": h["id"], "properties": public(h), "geometry": json.loads(shapely.to_geojson(h["geometry"]))}
        for h in hikes
    ]
    (out / "hikes.geojson").write_text(json.dumps({"type": "FeatureCollection", **head, "features": features}, ensure_ascii=False))
    sections = [
        {
            "type": "Feature",
            "properties": {"hike": h["id"], **{k: v for k, v in s.items() if k != "geometry"}},
            "geometry": json.loads(shapely.to_geojson(s["geometry"])),
        }
        for h in hikes
        for s in h["_sections"]
    ]
    (out / "closures.geojson").write_text(
        json.dumps({"type": "FeatureCollection", **head, "features": sections}, ensure_ascii=False)
    )
    (out / "report.md").write_text(report(hikes, unassigned, region))


def report(hikes: list[dict], unassigned: list[str], region: dict) -> str:
    counts = Counter(h["confidence"] for h in hikes)
    text = [f"# {region['name']}: review report", "", f"Built {date.today().isoformat()}. {len(hikes)} hikes.", ""]
    text += [f"- {TITLES[k]}: **{counts[k]}**" for k in ORDER]
    text += ["", "## Closed or rerouted", ""]
    limited = [h for h in hikes if h["access"]["status"] in ("closed", "partly_closed", "rerouted")]
    for h in limited:
        a = h["access"]
        text.append(f"- **{h['name']}**: {a['status'].replace('_', ' ')}, {a['closed_miles']} of {h['trail_miles']} mi")
        for kind, title in (("closed", "Closed"), ("reroute", "Reroute")):
            found = [s for s in h["_sections"] if s["kind"] == kind]
            if found:
                lost = sum(not s["on_route"] for s in found)
                text.append(
                    f"  - {title}: {len(found)} section{'s' * (len(found) > 1)}, {sum(s['miles'] for s in found):.2f} mi"
                    + (f". {lost} of them do not match the route" if lost else "")
                )
        text += [f"  - {n}" for n in a["notes"]]
    if not limited:
        text.append("None listed.")
    if unassigned:
        text += ["", "## Official trails no hike uses", "", *(f"- {n}" for n in unassigned)]
    for level in ORDER:
        group = [h for h in hikes if h["confidence"] == level]
        if not group:
            continue
        text += ["", f"## {TITLES[level]}", ""]
        for h in group:
            other = "the DNR" if h["sources"][0] == "OpenStreetMap" else "OpenStreetMap"
            shown = "" if h["other_source_shows"] is None else f", {other} shows {h['other_source_shows']:.0%}"
            text.append(f"- **{h['name']}** ({h['place']}): {h['trail_miles']} mi, {h['shape'].replace('_', ' ')}{shown}")
            text += [f"  - {i}" for i in [*h["issues"], *h["remarks"]]]
            if h["links"]:
                text.append(f"  - {len(h['links'])} small gaps closed along other mapped paths, {sum(x['metres'] for x in h['links'])} m in all")
            if level in ("needs_review", "unverified"):
                text.append(f"  - To approve: `{h['id']}` digest `{h['digest']}`")
    return "\n".join(text) + "\n"


def pack(region_id: str, cache: Path, out: Path) -> Path:
    """One file with everything the app needs without a connection."""
    files = {
        "hikes.json": out / "hikes.json",
        "hikes.geojson": out / "hikes.geojson",
        "closures.geojson": out / "closures.geojson",
        "basemap.pmtiles": cache / "basemap.pmtiles",
        "terrain.pmtiles": cache / "terrain.pmtiles",
    }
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
            squeeze = zipfile.ZIP_STORED if name.endswith(".pmtiles") else zipfile.ZIP_DEFLATED
            z.write(path, name, compress_type=squeeze)
    part.replace(target)
    return target


def verify_pack(path: Path) -> None:
    with zipfile.ZipFile(path) as z:
        for name, want in json.loads(z.read("manifest.json"))["files"].items():
            data = z.read(name)
            if len(data) != want["bytes"] or hashlib.sha256(data).hexdigest() != want["sha256"]:
                raise ValueError(f"{name} in {path.name} is damaged")
