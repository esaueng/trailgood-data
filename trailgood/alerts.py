"""The weather alerts for Michigan that are in effect, in the words of the National Weather Service.

Nothing in a text is changed or left out. What an app needs to decide where and when an alert counts is put next to it: the times,
and the outline, which is the alert's own or that of the zones and counties it names.
"""

import json
from datetime import UTC, datetime

import shapely

from . import areas, noaa

URL = f"{areas.API}/alerts/active?area=MI"


def _time(text: str | None) -> int | None:
    return int(datetime.fromisoformat(text).timestamp()) if text else None


def one(feature: dict, known: dict[str, list[str]], used: dict[str, list[str]], load=areas.load) -> dict:
    """An alert as an app gets it. The outlines it needs go into `used`."""
    p = feature["properties"]
    short = (p.get("parameters") or {}).get("NWSheadline") or [None]
    found = {
        "id": p["id"],
        "event": p["event"],  # "Winter Storm Warning"
        "severity": p["severity"],  # Extreme, Severe, Moderate, Minor or Unknown, as `certainty` and `urgency` in the words of CAP
        "certainty": p["certainty"],
        "urgency": p["urgency"],
        "sent": _time(p["sent"]),
        "from": _time(p.get("onset") or p["effective"]),
        "to": _time(p.get("ends")),  # None: the text says when it is over, or it goes on until further notice
        "expires": _time(p["expires"]),  # when there will be a newer text. The danger can last longer.
        "headline": p.get("headline"),
        "short": short[0],
        "text": p["description"],
        "advice": p.get("instruction"),
        "area": p["areaDesc"],
        "source": p["senderName"],
    }
    if feature.get("geometry"):  # a storm on its way: not everywhere in the counties it names
        return found | {"outline": areas.simple(shapely.from_geojson(json.dumps(feature["geometry"]))), "zones": [], "placed": True}
    zones, placed = [], bool(p["affectedZones"])
    for url in p["affectedZones"]:
        name = areas.name_of(url)
        try:
            if name is None:
                raise ValueError(f"{url} is not known")
            if name not in used:
                used[name] = known.get(name) or load(name)
            zones.append(name)
        except (OSError, ValueError, noaa.Missing) as error:  # an app has to show it everywhere then
            print(f"::warning title=An alert without a place::{' '.join(str(error).split())}")
            placed = False
    return found | {"outline": None, "zones": zones, "placed": placed}


def collect(answer: dict, known: dict[str, list[str]], now: datetime, load=areas.load) -> dict:
    """Everything that is in effect or will be. Tests and withdrawn alerts are none."""
    if answer.get("type") != "FeatureCollection" or answer.get("pagination"):
        raise ValueError("Not all alerts, or no alerts at all")
    used, found = {}, []
    for feature in answer["features"]:
        p = feature["properties"]
        if p["status"] == "Actual" and p["messageType"] != "Cancel":
            found.append(one(feature, known, used, load))
    found.sort(key=lambda a: (a["from"], a["id"]))
    return {"format": 1, "read": int(now.timestamp()), "alerts": found, "zones": used}


def make(now: datetime) -> dict:
    answer = json.loads(noaa.get(URL, accept="application/geo+json"))
    # What we were given can be older than now. Say what is true of it.
    updated = datetime.fromisoformat(answer["updated"]) if answer.get("updated") else now
    return collect(answer, areas.kept(), min(now, updated.astimezone(UTC)))
