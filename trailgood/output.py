"""Write the built hikes as open data and a review report."""

import json
from collections import Counter
from datetime import date
from pathlib import Path

import shapely

from . import places, surveys
from .timber import lines_of, open_sales

CREDIT = (
    "© OpenStreetMap contributors; Michigan DNR; USDA Forest Service; National Park Service; Oakland County; "
    "U.S. Fish and Wildlife Service; data provided by Ottawa County, Michigan (Geospatial Insights & Solutions), "
    "changed: only its lines were compared with other maps"
)
ORDER = ["needs_review", "unverified", "sources_agree", "checked"]
TITLES = {
    "needs_review": "Needs review: something disagrees",
    "unverified": "Unverified: nothing disagrees, but nothing confirms it either",
    "sources_agree": "Sources agree",
    "checked": "Checked by a person",
}


def public(hike: dict) -> dict:
    return {k: v for k, v in hike.items() if not k.startswith("_") and k not in ("geometry", "blind_label")}


def write(hikes: list[dict], unassigned: list[str], region: dict, retrieved: dict, listed: dict, out: Path, gone=(), unused=()) -> None:
    out.mkdir(parents=True, exist_ok=True)
    head = {
        "region": region["id"],
        "built": date.today().isoformat(),
        "license": "ODbL-1.0",
        "attribution": CREDIT,
        "retrieved": retrieved,
        "listed": listed,
        "unassigned": unassigned,
        "gone": list(gone),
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
    (out / "timber.json").write_text(json.dumps(open_sales(hikes, head["built"]), indent=1, ensure_ascii=False))
    (out / "places.json").write_text(json.dumps(places.listed(hikes), indent=1, ensure_ascii=False))
    (out / "report.md").write_text(report(hikes, unassigned, region, gone, unused))


def report(hikes: list[dict], unassigned: list[str], region: dict, gone=(), unused=()) -> str:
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
    if gone:
        text += ["", "## Hikes that no source shows as open to walkers any more", "", *(f"- `{i}`" for i in gone)]
    if unused:
        text += ["", "## Closures in a national park that no hike shows", "", *(f"- {n}" for n in unused)]
    if logged := [h for h in hikes if h.get("_timber")]:
        text += ["", "## Timber sales along hikes", "", "Each with what its paper says. Those that a remark by hand speaks of are not here.", ""]
        for h in logged:
            text += [f"- **{h['name']}** (`{h['id']}`)", *(f"  - {line}" for line in lines_of(h["_timber"]))]
    for level in ORDER:
        group = [h for h in hikes if h["confidence"] == level]
        if not group:
            continue
        text += ["", f"## {TITLES[level]}", ""]
        for h in group:
            best, *more = [s for s in h["sources"][1:] if s != surveys.NAME] or ["OpenStreetMap"]
            shown = "" if h["other_source_shows"] is None else f", {h['other_source_shows']:.0%} also in {best}"
            shown += f", in whole or in part also in {' and '.join(more)}" if more else ""
            text.append(f"- **{h['name']}** ({h['place']}): {h['trail_miles']} mi, {h['shape'].replace('_', ' ')}{shown}")
            text += [f"  - May be private: {why}"] if (why := h["may_be_private"]) else []
            if back := h["way_back"]:
                text.append(f"  - A loop of {back['loop_miles']} mi with {back['miles']} mi another way back, {back['road_miles']} mi of it along roads")
            text += [f"  - {i}" for i in [*h["issues"], *h["remarks"], *(h["access"]["notes"] if h not in limited else [])]]
            own = [x["metres"] for x in h["links"] if "own" in x]
            if gaps := [x["metres"] for x in h["links"] if not {"own", "map"} & x.keys()]:
                text.append(f"  - {len(gaps)} small gaps closed along other mapped paths and roads, {sum(gaps)} m in all")
            if own:
                text.append(f"  - {len(own)} holes in the agency's line filled with OpenStreetMap's line of the trail, {sum(own)} m in all")
            if level in ("needs_review", "unverified"):
                text.append(f"  - To approve: `{h['id']}` digest `{h['digest']}`")
    return "\n".join(text) + "\n"
