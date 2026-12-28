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


def _names(p: dict) -> set[str]:
    """The earlier messages that this one takes the place of. The Weather Service names those that have expired apart from the others."""
    expired = (p.get("parameters") or {}).get("expiredReferences") or []
    return {r["identifier"] for r in p.get("references") or []} | {name.split(",")[1] for text in expired for name in text.split() if name.count(",") == 2}


def _is_withdrawal(p: dict) -> bool:
    """It says that something is not in effect any more: cancelled, or replaced by another kind of alert.

    When the message it withdraws has expired, it is of the type Alert, and only its code (VTEC, "/O.UPG.KGRR.WS.A.0003...") tells.
    """
    actions = {code.split(".")[1] for code in (p.get("parameters") or {}).get("VTEC") or []}
    return p["messageType"] == "Cancel" or bool(actions) and actions <= {"CAN", "UPG"}


def _left(p: dict, newer: list[dict]) -> list[str] | None:
    """The zones in which an alert still holds after newer messages about it. None when it is gone.

    In CAP a message takes the place of all of an earlier one. The Weather Service splits an alert: it cancels some zones in one message
    and goes on with the others in a second. If that second one is missing here, the zones that nobody spoke of still count.
    """
    zones = p["affectedZones"]
    if not newer:
        return zones
    if any(not n["affectedZones"] for n in newer):
        return None
    told = {zone for n in newer for zone in n["affectedZones"]}
    left = [zone for zone in zones if zone not in told]
    # What goes on elsewhere comes in messages that nobody gets who asks for Michigan.
    ours = [zone for zone in left if (name := areas.name_of(zone)) is None or name.split("/")[1].startswith("MI")]
    return left if ours else None


def collect(answer: dict, known: dict[str, list[str]], now: datetime, load=areas.load) -> dict:
    """Everything that is in effect or will be. Tests, withdrawn and replaced alerts and those that are over are none."""
    if answer.get("type") != "FeatureCollection" or answer.get("pagination"):
        raise ValueError("Not all alerts, or no alerts at all")
    real = [f for f in answer["features"] if f["properties"]["status"] == "Actual" and f["properties"]["messageType"] in ("Alert", "Update", "Cancel")]
    newer = {}
    for feature in real:
        for name in _names(feature["properties"]) - {feature["properties"]["id"]}:
            newer.setdefault(name, []).append(feature["properties"])
    used, found = {}, []
    for feature in real:
        p = feature["properties"]
        zones = _left(p, newer.get(p["id"], []))
        if zones is None or _is_withdrawal(p) or _time(p.get("ends") or p["expires"]) <= now.timestamp():
            continue
        # A storm on its way has an outline instead, which stays whole until all of its counties are done.
        found.append(one(feature | {"properties": p | {"affectedZones": zones}}, known, used, load))
    found.sort(key=lambda a: (a["from"], a["id"]))
    return {"format": 1, "read": int(now.timestamp()), "alerts": found, "zones": used}


def make(now: datetime) -> dict:
    answer = json.loads(noaa.get(URL, accept="application/geo+json"))
    # What we were given can be older than now. Say what is true of it.
    updated = datetime.fromisoformat(answer["updated"]) if answer.get("updated") else now
    return collect(answer, areas.kept(), min(now, updated.astimezone(UTC)))
