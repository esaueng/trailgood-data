"""The weather for the app: forecast, rain map, alerts, and how they are published. Nothing here needs a connection."""

import gzip
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
import shapely
from test_publish import KEY, PUBLIC, GitHub

from trailgood import alerts, areas, edition, forecast, grib, grids, noaa, rain, weather, weather_publish

RUN = datetime(2026, 12, 27, 22, tzinfo=UTC)
NOW = datetime(2026, 12, 25, 15, 2, tzinfo=UTC)
DURING = datetime(2026, 12, 25, 2, tzinfo=UTC)  # the storm of ALERTS
ALERTS = json.loads((Path(__file__).parent / "alerts.json").read_text())
LAND = shapely.union_all([shapely.box(-86, 43, -84, 45), shapely.box(-89.2, 47.9, -88.5, 48.1)])


# --- forecast ---


def listed(run_hour=22, without=(), last=188):
    """The list of a run as the Blend has it: every hour to 36, then only what ends at the hours of 3 or 6."""
    found = []
    for h in range(1, last + 1):
        utc = run_hour + h
        if h > 48 and utc % 3:
            continue
        names = [w.pattern.format(h=h) for w in forecast.AT.values()]
        if h <= 36:
            names += [forecast.SEEN.pattern.format(h=h), forecast.THUNDER.pattern.format(a=h - 1, b=h)]
        if h <= 48:
            names += [w.pattern.format(a=h - 1, b=h) for w in forecast.OVER.values()]
        if utc % 3 == 0 and h >= 32:
            names += [forecast.THUNDER.pattern.format(a=h - 3, b=h)]
        if utc % 6 == 0 and h >= 32:
            names += [w.pattern.format(a=h - 6, b=h) for w in (*forecast.OVER.values(), forecast.THUNDER)]
        if utc % 24 == 0 and h >= 12:
            names += [forecast.HIGH.pattern.format(a=h - 12, b=h)]
        found += [noaa.Message(f"f{h:03}", n, 0, 1) for n in names if n not in without]
    return found


@pytest.mark.parametrize("hour", range(24))
def test_every_run_covers_a_week_without_a_gap(hour):
    run = RUN.replace(hour=hour)
    plan = forecast.plan(run, listed(hour))
    assert plan.hours[:36] == list(range(1, 37)) and plan.hours[-1] >= 168
    assert max(np.diff(plan.hours)) == 3
    for spans in (plan.spans, plan.thunder):
        assert spans[0][0] == 1 and spans[-1][1] == plan.hours[-1]
        assert all(a[1] == b[0] for a, b in zip(spans, spans[1:], strict=False))
        assert all(b - a == 1 for a, b in spans[:30])
    assert {b - a for a, b in plan.highs} == {12} and len(plan.highs) >= 6
    assert set(plan.messages) >= {("chance", *span) for span in plan.spans} | {("temperature", h, h) for h in plan.hours}


def test_a_run_that_is_not_all_there_is_not_used():
    gone = forecast.AT["wind"].pattern.format(h=20)
    with pytest.raises(noaa.Missing):
        forecast.plan(RUN, listed(without=[gone]))
    with pytest.raises(noaa.Missing):
        forecast.plan(RUN, listed(without=[forecast.OVER["snow"].pattern.format(a=19, b=20)]))
    with pytest.raises(noaa.Missing):
        forecast.plan(RUN, listed(last=150))


def test_tiling_prefers_short_spans_and_leaves_no_gap():
    spans = {(1, 2), (2, 3), (3, 4), (1, 4), (4, 10), (3, 9), (5, 6)}
    assert forecast.tiling(spans, 1, 10) == [(1, 2), (2, 3), (3, 4), (4, 10)]
    assert forecast.tiling(spans, 1, 9) == [(1, 2), (2, 3), (3, 9)]
    assert forecast.tiling(spans, 1, 11) is None


@pytest.fixture(scope="module")
def made():
    """Values as they can be on our grid, and the file of them."""
    plan, some = forecast.plan(RUN, listed()), np.random.default_rng(1)
    shape = forecast.NY, forecast.NX
    smooth = np.add.outer(np.linspace(0, 3, shape[0]), np.linspace(-2, 2, shape[1]))
    limits = {"temperature": (-35, 38), "feels": (-50, 45), "high": (-30, 40), "wind": (0, 25), "gust": (0, 45), "clouds": (0, 100)}
    limits |= {"chance": (0, 100), "water": (0, 60), "snow": (0, 40), "thunder": (0, 90), "seen": (50, 16000)}
    fields = {}
    for key, a, b in plan.messages:
        low, high = limits.get(key, (0, 100))
        fields[key, a, b] = np.clip(low + (high - low) * some.random() + smooth + some.normal(0, (high - low) / 50, shape), low, high)
    known = forecast.near(LAND)
    return plan, fields, known, forecast.encode(plan.run, forecast.layers(plan, fields), known)


def test_decoding_gives_back_every_value_within_half_a_step(made):
    plan, fields, known, data = made
    head, found = forecast.decode(data)
    assert head["run"] == RUN.timestamp()
    seen = set()
    for f in head["fields"]:
        values = found[f["name"]]
        assert np.isfinite(values[:, known]).all() and np.isnan(values[:, ~known]).all()
        if "names" in f:
            continue
        seen.add(f["name"])
        for a, b, got in zip(f["from"], f["to"], values, strict=True):
            real = fields[f["name"], a, b][known]
            if "step" in f:
                off = f["step"] / 2
            else:  # half of the gap that the value lies in
                levels = np.array(f["levels"])
                above = np.clip(np.searchsorted(levels, real), 1, len(levels) - 1)
                off = (levels[above] - levels[above - 1]) / 2
            assert (np.abs(got[known] - real) <= off + 1e-6).all(), f["name"]
    assert seen == {"temperature", "feels", "high", "wind", "gust", "clouds", "chance", "water", "snow", "thunder"}


def test_a_value_that_is_missing_stops_the_forecast(made):
    plan, fields, _, _ = made
    broken = dict(fields)
    broken["wind", 5, 5] = np.full_like(fields["wind", 5, 5], np.nan)
    with pytest.raises(ValueError, match="wind"):
        forecast.layers(plan, broken)


@pytest.mark.parametrize("name", ["rainy", "freezing", "snowy", "sleet"])
def test_a_type_that_is_missing_is_not_made_up(made, name):
    plan, fields, _, _ = made
    values = fields[name, 5, 5].copy()
    values[70, 60] = np.nan
    with pytest.raises(ValueError, match=name):
        forecast.layers(plan, fields | {(name, 5, 5): values})


def test_an_hour_without_all_of_its_sight_says_nothing_about_fog(made):
    plan, fields, _, _ = made
    values = fields["seen", 5, 5].copy()
    values[70, 60] = np.nan
    times, fog = forecast.layers(plan, fields | {("seen", 5, 5): values})["fog"]
    assert times == [(h, h) for h in plan.seen if h != 5] and len(fog) == len(times)
    blind = {key: np.full_like(v, np.nan) for key, v in fields.items() if key[0] == "seen"}
    assert "fog" not in forecast.layers(plan, fields | blind)


def test_rounding_at_its_ends():
    assert forecast.rounded("temperature", np.array([-90.0, -60, 0, 0.24, 0.26, 65, 90])).tolist() == [0, 0, 120, 120, 121, 250, 250]
    assert forecast.rounded("chance", np.array([0.0, 2, 3, 97, 98, 100])).tolist() == [0, 0, 1, 19, 20, 20]
    assert forecast.rounded("water", np.array([0.0, 0.04, 0.06, 0.4, 999])).tolist() == [0, 0, 1, 3, len(forecast.WATER) - 1]


def test_what_falls():
    kind = lambda types, temperature=5.0, chance=50.0, snow=0.0: forecast.KINDS[  # noqa: E731
        int(forecast.kind_of([np.array(float(t)) for t in types], np.array(temperature), np.array(chance), np.array(snow)))
    ]
    assert kind((40, 0, 0, 0)) == "rain"
    assert kind((0, 0, 40, 0)) == "snow"
    assert kind((20, 0, 20, 0)) == "mix"
    assert kind((40, 20, 0, 0)) == "ice"  # a quarter of it is enough to be told
    assert kind((30, 0, 0, 5)) == "rain"
    assert kind((40, 0, 0, 0), snow=2.0) == "mix"
    assert kind((40, 0, 0, 0), chance=2.0) == "none"
    # Without a type the temperature decides, and near freezing nobody knows.
    assert [kind((0, 0, 0, 0), temperature=t) for t in (-4.0, 1.0, 8.0)] == ["snow", "mix", "rain"]


def test_our_grid_lies_in_that_of_the_blend_and_has_all_of_michigan():
    blend = grib.Lambert(2345, 1597, 19.229, 233.7234, 265.0, 2539.703, 2539.703, 25.0, 25.0, 6371200.0)
    x, y = forecast.take(blend)
    assert x.shape == (forecast.NY, forecast.NX)
    state = areas.michigan(areas.kept())
    known = forecast.near(state)
    assert not (known[0].any() or known[-1].any() or known[:, 0].any() or known[:, -1].any())
    # Every place on land has a value at all four points around it.
    some = np.random.default_rng(2)
    west, south, east, north = state.bounds
    lon, lat = some.uniform(west, east, 20_000), some.uniform(south, north, 20_000)
    land = shapely.contains_xy(state, lon, lat)
    i, j = ((lon - forecast.WEST) / forecast.D_LON).astype(int), ((lat - forecast.SOUTH) / forecast.D_LAT).astype(int)
    assert land.sum() > 3000
    assert (known[j, i] & known[j + 1, i] & known[j, i + 1] & known[j + 1, i + 1])[land].all()


def test_regions_and_their_hikes_are_in_the_state():
    state = areas.michigan(areas.kept())
    for region in edition.regions(Path(__file__).parent.parent):
        west, south, east, north = region["bbox"]
        assert state.intersects(shapely.box(west, south, east, north)), region["id"]
        assert forecast.WEST < west and forecast.SOUTH < south
        assert east < forecast.WEST + forecast.D_LON * (forecast.NX - 1) and north <= forecast.SOUTH + forecast.D_LAT * (forecast.NY - 1)


# --- rain map ---


def test_steps_of_rain_snow_and_mix():
    rate = np.array([0.0, 0.05, 0.1, 2.4, 2.5, 7.6, 0.1, 1.0, 2.5, 2.4, 3.0, 9.0])
    snow = np.array([0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0, 1], bool)
    wet = np.array([1, 1, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0], bool)
    ice = np.array([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1], bool)
    names = [rain.NAMES[n] for n in rain.steps(rate, wet, snow, ice)]
    assert names == [
        "none", "none", "light rain", "light rain", "moderate rain", "heavy rain",
        "light snow", "moderate snow", "heavy snow", "light mix", "moderate mix", "heavy mix",
    ]  # fmt: skip
    assert rain.steps(np.array([3.0]), *[np.array([False])] * 3).tolist() == [2]  # without a type it counts as rain


def test_a_rate_that_is_missing_is_not_rain():
    rate, wet = np.array([np.nan, 0.0, 9.0]), np.array([True, True, True])
    assert rain.steps(rate, wet, ~wet, ~wet).tolist() == [rain.UNSEEN, 0, 3]


def field(value, grid, about, valid=None, run=None):
    return grib.Field(about, run or valid, valid, grid, value)


def test_what_the_radar_does_not_know_is_not_rain(monkeypatch):
    now = datetime(2026, 12, 28, 0, 20, tzinfo=UTC)
    at = now - timedelta(minutes=4)
    radar_of(monkeypatch, at)
    monkeypatch.setattr(rain.noaa, "get", lambda url: gzip.compress(url.encode()))
    monkeypatch.setattr(rain, "nearest", lambda grid, width: (np.arange(6)[None], np.zeros((1, 6), int)))
    rate, flag = np.array([[np.nan, 5.0, -3, 5.0, 0.0, 5.0]]), np.array([[1, np.nan, 1, -3, 0, 1]])
    monkeypatch.setattr(rain.grib, "read", lambda data: field(rate, None, (209, 6, 1), at) if b"Rate" in data else field(flag, None, (209, 6, 0), at))
    assert rain.seen(now)[1].tolist() == [[rain.UNSEEN] * 4 + [0, 2]]


@pytest.mark.parametrize("gone", list(rain.MODEL))
def test_what_the_model_does_not_know_is_not_rain(monkeypatch, gone):
    hour = {key: noaa.Message("f", key, 0, 1) for key in rain.MODEL}
    monkeypatch.setattr(rain, "newest_run", lambda now, workers: (RUN, [hour]))
    monkeypatch.setattr(rain, "nearest", lambda grid, width: (np.arange(2)[None], np.zeros((1, 2), int)))
    monkeypatch.setattr(rain.noaa, "load", lambda message: message.what)
    known = {"rate": 5 / 3600, "rain": 1.0, "freezing": 0.0, "sleet": 0.0, "snow": 0.0}

    def read(key, rows=None):
        return field(np.array([[np.nan if key == gone else known[key], known[key]]]), None, rain.MODEL[key][1], RUN + timedelta(hours=1), RUN)

    monkeypatch.setattr(rain.grib, "read", read)
    [(_, picture)] = rain.expected(RUN + timedelta(minutes=80), 2)[1]
    assert picture.tolist() == [[rain.UNSEEN, 2]]


def test_the_rain_map_is_laid_out_in_web_mercator():
    lon, lat = rain.places(rain.WIDTH)
    rows = len(lat)
    assert rows == rain.height(rain.WIDTH) and lat[0, 0] > lat[-1, 0]
    up = np.log(np.tan(np.pi / 4 + np.radians(lat[:, 0]) / 2))
    assert np.allclose(np.diff(up), np.diff(up)[0])
    assert -np.diff(up)[0] == pytest.approx(np.radians(lon[0, 1] - lon[0, 0]), rel=0.005)  # as high as wide
    middle = rain.SOUTH, rain.NORTH
    assert middle[0] < lat.min() < middle[0] + 0.03 and middle[1] - 0.03 < lat.max() < middle[1]


def test_the_pictures_come_back_as_they_were():
    some = np.random.default_rng(3)
    small = [(RUN + timedelta(hours=h), some.integers(0, 10, (4, 5)).astype(np.uint8)) for h in (1, 2)]
    radar = RUN + timedelta(minutes=58), np.full((8, 10), rain.UNSEEN, np.uint8)
    head, pictures = rain.decode(rain.encode(RUN, small, radar))
    assert [f["kind"] for f in head["frames"]] == ["radar", "forecast", "forecast"]
    assert [f["at"] for f in head["frames"]] == [t.timestamp() for t, _ in (radar, *small)]
    for got, (_, sent) in zip(pictures, (radar, *small), strict=True):
        assert np.array_equal(got, sent)
    assert [f["kind"] for f in rain.decode(rain.encode(RUN, small, None))[0]["frames"]] == ["forecast"] * 2


def radar_of(monkeypatch, *times):
    """A bucket with the radar pictures of these times."""
    monkeypatch.setattr(rain.noaa, "names", lambda _, prefix, after="": [n for t in times for k in ("PrecipRate_00.00", "PrecipFlag_00.00") if (n := f"CONUS/{k}/{t:%Y%m%d}/MRMS_{k}_{t:%Y%m%d-%H%M%S}.grib2.gz").startswith(prefix)])  # fmt: skip


def test_an_old_radar_picture_is_left_out(monkeypatch):
    now = datetime(2026, 12, 28, 0, 20, tzinfo=UTC)
    radar_of(monkeypatch, now - timedelta(minutes=31))
    assert rain.seen(now) is None
    radar_of(monkeypatch)
    assert rain.seen(now) is None
    radar_of(monkeypatch, now + timedelta(minutes=2))  # not one of the future either
    assert rain.seen(now) is None


def test_the_newest_radar_picture_is_used_also_right_after_midnight(monkeypatch):
    now, asked = datetime(2026, 12, 28, 0, 1, tzinfo=UTC), []
    radar_of(monkeypatch, now - timedelta(minutes=9), now - timedelta(minutes=5))

    def get(url):
        asked.append(url)
        raise noaa.Missing("enough")

    monkeypatch.setattr(rain.noaa, "get", get)
    with pytest.raises(noaa.Missing):
        rain.seen(now)
    assert asked[0].endswith("PrecipRate_00.00/20261227/MRMS_PrecipRate_00.00_20261227-235600.grib2.gz")


# --- alerts ---


EST = timezone(timedelta(hours=-5))
STORM = next(f for f in ALERTS["features"] if f["properties"]["event"] == "Winter Storm Warning" and f["properties"]["messageType"] == "Alert")


def answered(at, features=ALERTS["features"]):
    """The alerts that come out of an answer from this time, with all that had been sent by then."""
    there = [f for f in features if datetime.fromisoformat(f["properties"]["sent"]) <= at]
    return alerts.collect(ALERTS | {"features": there}, areas.kept(), at)["alerts"]


def later(kind, zones, action=None, number=1, minutes=60, old="references", geometry=None, **more):
    """A message about the storm warning that came after it, for so many of its zones. In `expired` it names it as one that had expired."""
    p, sent = STORM["properties"], datetime.fromisoformat(STORM["properties"]["sent"])
    words = {"VTEC": [f"/O.{action}.KGRR.WS.W.0004.000000T0000Z-261225T1500Z/"]} if action else {}
    if old == "expired":
        words["expiredReferences"] = [f"nws,urn:oid:2.49.0.1.840.0.1.001.1,2026-12-23T14:00:00-05:00 nws,{p['id']},{p['sent']}"]
    names = {"references": [{"identifier": p["id"], "sent": p["sent"]}] if old == "references" else None, "parameters": words}
    new = {"id": f"urn:oid:2.49.0.1.840.0.9.00{number}.1", "messageType": kind, "sent": (sent + timedelta(minutes=minutes)).isoformat()}
    return {"geometry": geometry, "properties": p | new | {"affectedZones": zones} | names | more}


def test_a_cancelled_warning_is_gone():
    before, after = datetime(2026, 12, 25, 3, 41, tzinfo=EST), datetime(2026, 12, 25, 4, tzinfo=EST)
    assert [a["event"] for a in answered(before)] == ["Winter Storm Warning"]
    assert answered(after) == []


@pytest.mark.parametrize("old", ["references", "expired"])
def test_a_warning_goes_where_it_was_cancelled_and_stays_elsewhere(old):
    zones, at = STORM["properties"]["affectedZones"], datetime(2026, 12, 24, 20, tzinfo=EST)
    names = [areas.name_of(z) for z in zones]
    [rest] = answered(at, [STORM, later("Cancel", zones[:4], "CAN", old=old)])
    assert rest["zones"] == names[4:] and rest["placed"] and rest["text"] == STORM["properties"]["description"]
    # Usually the rest goes on in a message of its own.
    [rest] = answered(at, [STORM, later("Cancel", zones[:4], "CAN", old=old), later("Update", zones[4:], "CON", 2, old=old)])
    assert rest["id"].endswith(".002.1") and rest["zones"] == names[4:]
    # In two steps, and what is left is only in another state.
    assert answered(at, [STORM, later("Cancel", zones[:4], "CAN", old=old), later("Cancel", zones[4:], "CAN", 2, 90, old=old)]) == []
    abroad = STORM | {"properties": STORM["properties"] | {"affectedZones": [*zones, "https://api.weather.gov/zones/forecast/INZ001"]}}
    assert answered(at, [abroad, later("Cancel", zones, "CAN", old=old)]) == []
    # A message without zones is about all of it.
    assert answered(at, [STORM, later("Cancel", [], "CAN", old=old)]) == []


def test_an_update_takes_the_place_of_what_it_names():
    zones, at = STORM["properties"]["affectedZones"], datetime(2026, 12, 24, 20, tzinfo=EST)
    [one] = answered(at, [STORM, later("Update", zones, "EXT", ends="2026-12-25T13:00:00-05:00")])
    assert one["id"].endswith(".001.1") and one["to"] == datetime(2026, 12, 25, 13, tzinfo=EST).timestamp()
    # Another message about the same places that names nothing leaves it alone.
    assert len(answered(at, [STORM, later("Alert", zones, "NEW", old=None)])) == 2


def test_what_was_withdrawn_is_no_alert_whatever_its_message_is_called():
    zones, at = STORM["properties"]["affectedZones"], datetime(2026, 12, 24, 20, tzinfo=EST)
    # As the Weather Service sent it when a warning took the place of a watch that had expired as a message: of the type Alert.
    for action in ("UPG", "CAN"):
        assert answered(at, [STORM, later("Alert", zones, action, old="expired")]) == []
    assert [a["event"] for a in answered(at, [STORM, later("Alert", zones, "CON", old="expired")])] == ["Winter Storm Warning"]


def test_only_a_real_message_can_cancel():
    zones, at = STORM["properties"]["affectedZones"], datetime(2026, 12, 24, 20, tzinfo=EST)
    for wrong in ({"status": "Test"}, {"status": "Exercise"}, {"messageType": "Error"}, {"messageType": "Ack"}):
        assert [a["id"] for a in answered(at, [STORM, later("Cancel", zones, "CAN", **wrong)])] == [STORM["properties"]["id"]]


def test_a_storm_on_its_way_stays_until_all_of_it_is_cancelled():
    zones, at = STORM["properties"]["affectedZones"], datetime(2026, 12, 24, 20, tzinfo=EST)
    area = {"type": "Polygon", "coordinates": [[[-86, 43], [-85, 43], [-85, 44], [-86, 44], [-86, 43]]]}
    storm = STORM | {"geometry": area}
    [found] = answered(at, [storm, later("Cancel", zones[:4], "CAN")])
    assert found["outline"] and found["zones"] == []
    assert answered(at, [storm, later("Cancel", zones, "CAN")]) == []
    smaller = {"type": "Polygon", "coordinates": [[[-85.5, 43], [-85, 43], [-85, 44], [-85.5, 44], [-85.5, 43]]]}
    [found] = answered(at, [storm, later("Cancel", zones[:4], "CAN"), later("Update", zones[4:], "CON", 2, geometry=smaller)])
    assert found["id"].endswith(".002.1")


def test_what_is_over_is_left_out():
    [note] = answered(datetime(2026, 12, 24, 2, 59, tzinfo=EST))
    assert note["to"] is None and answered(datetime(2026, 12, 24, 3, 0, tzinfo=EST)) == []
    # A newer text is due, but the danger goes on.
    longer = STORM | {"properties": STORM["properties"] | {"expires": "2026-12-24T22:00:00-05:00"}}
    assert len(answered(datetime(2026, 12, 24, 23, tzinfo=EST), [longer])) == 1


def test_the_words_of_an_alert_are_not_touched():
    found = {"alerts": [], "zones": {}}
    for at in (datetime(2026, 12, 24, 2, 30, tzinfo=EST), datetime(2026, 12, 24, 15, tzinfo=EST), datetime(2026, 12, 25, 10, tzinfo=EST)):
        there = [f for f in ALERTS["features"] if datetime.fromisoformat(f["properties"]["sent"]) <= at]
        now = alerts.collect(ALERTS | {"features": there}, areas.kept(), at)
        assert now["read"] == at.timestamp()
        found = {"alerts": found["alerts"] + now["alerts"], "zones": found["zones"] | now["zones"]}
    real = {f["properties"]["id"]: f["properties"] for f in ALERTS["features"]}
    assert len(found["alerts"]) == 3
    for a in found["alerts"]:
        p = real[a["id"]]
        assert (a["text"], a["advice"], a["headline"], a["area"]) == (p["description"], p["instruction"], p["headline"], p["areaDesc"])
        assert (a["event"], a["severity"], a["source"]) == (p["event"], p["severity"], p["senderName"])
        assert a["from"] == datetime.fromisoformat(p["onset"]).timestamp() and a["expires"] == datetime.fromisoformat(p["expires"]).timestamp()
        assert a["to"] == (datetime.fromisoformat(p["ends"]).timestamp() if p["ends"] else None)
        assert a["placed"] and all(z in found["zones"] for z in a["zones"])
        assert bool(a["outline"]) != bool(a["zones"])


def test_withdrawn_alerts_and_tests_are_left_out():
    warning = next(f for f in ALERTS["features"] if f["properties"]["messageType"] == "Alert")
    test = warning | {"properties": warning["properties"] | {"status": "Test"}}
    answer = ALERTS | {"features": [f for f in ALERTS["features"] if f["properties"]["messageType"] == "Cancel"] + [test]}
    assert alerts.collect(answer, areas.kept(), DURING)["alerts"] == []


def test_an_alert_without_a_known_place_says_so():
    warning = next(f for f in ALERTS["features"] if f["geometry"] is None and f["properties"]["messageType"] == "Alert")

    def offline(name):
        raise noaa.Missing(name)

    for url in ("https://api.weather.gov/zones/forecast/MIZ999", "https://example.com/zones/forecast/MIZ001"):
        changed = warning | {"properties": warning["properties"] | {"affectedZones": [*warning["properties"]["affectedZones"], url]}}
        [found] = alerts.collect(ALERTS | {"features": [changed]}, areas.kept(), DURING, offline)["alerts"]
        assert not found["placed"] and len(found["zones"]) == len(warning["properties"]["affectedZones"])
    [found] = alerts.collect(ALERTS | {"features": [warning | {"properties": warning["properties"] | {"affectedZones": []}}]}, {}, DURING)["alerts"]
    assert not found["placed"]


def test_an_answer_that_is_not_all_of_it_is_refused():
    for answer in ({"type": "Problem"}, ALERTS | {"pagination": {"next": "x"}}):
        with pytest.raises(ValueError):
            alerts.collect(answer, {}, NOW)


def test_outlines_have_all_of_the_area():
    coast = shapely.Polygon([(-86, 44), (-85.5, 44.001), (-85, 44), (-85.2, 44.4), (-85, 45), (-85.99, 44.9)])
    both = shapely.union_all([coast, shapely.box(-86.5, 44.2, -86.49, 44.21)])
    simple = areas.shape(areas.simple(both))
    assert simple.covers(both) and simple.difference(both.buffer(0.004)).area < 1e-9


def test_every_area_has_an_outline():
    kept = areas.kept()
    assert {n.split("/")[0] for n in kept} == {"county", "forecast", "fire"}
    assert all(areas.NAME.fullmatch(name) and lines for name, lines in kept.items())
    assert 150_000 < areas.michigan(kept).area * 111.3**2 * np.cos(np.radians(44.5)) < 170_000  # km²


# --- publishing ---


class Dated(GitHub):
    """GitHub also says when a file came."""

    now = 1_800_000_000.0

    def upload(self, files):
        try:
            super().upload(files)
        finally:
            for asset in self.files.values():
                asset.setdefault("created_at", datetime.fromtimestamp(self.now, UTC).isoformat())


def build(folder, number, **content):
    """What a build makes. A part with None could not be made."""
    folder.mkdir(exist_ok=True)
    draft = {"edition": number}
    for name, ending in weather_publish.ENDINGS.items():
        data = content.get(name, f"{name} {number}".encode())
        if data is None:
            draft[name] = None
            continue
        part = folder / "part"
        part.write_bytes(data)
        about = edition.about(part, name, ending)
        part.replace(folder / about["name"])
        draft[name] = {"file": about, "made": number - 3600}
    return draft, weather_publish.gather(draft, folder)


def send(github, folder, now, **content):
    github.now = now
    return weather_publish.send(github, *build(folder, int(now), **content), KEY, now)


def out(github):
    return edition.read(github.files[weather_publish.INDEX]["data"])


def test_a_new_edition_replaces_the_last_and_old_files_go(tmp_path):
    github, start = Dated(), Dated.now
    assert send(github, tmp_path, start)
    first = {n for n in github.files if n != weather_publish.INDEX}
    assert len(first) == 3 and out(github)["kind"] == "weather"
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "test-1.pub").write_text(weather.base64.b64encode(PUBLIC).decode())
    assert edition.read(github.files[weather_publish.INDEX]["data"], tmp_path / "keys")["edition"] == start
    for hours in range(1, 12):
        assert send(github, tmp_path, start + 3600 * hours)
        body = out(github)
        assert {body[n]["file"]["name"] for n in weather_publish.ENDINGS} <= github.files.keys()
    assert not first & github.files.keys()
    assert len(github.files) <= 1 + 3 * 8
    assert not {weather_publish.NEXT, weather_publish.OLD} & github.files.keys()


def test_nothing_older_is_published(tmp_path):
    github = Dated()
    assert send(github, tmp_path, Dated.now)
    before = dict(github.files)
    assert not send(github, tmp_path, Dated.now)
    assert not send(github, tmp_path, Dated.now - 100)
    assert github.files == before


def dated(folder, number, made, radar=None, **content):
    """A build whose parts are from these times."""
    draft, files = build(folder, number, **content)
    for name, at in made.items():
        draft[name]["made"] = at
    if draft["rain"]:
        draft["rain"]["radar"] = radar
    return draft, files


@pytest.mark.parametrize("name", list(weather_publish.ENDINGS))
def test_no_part_goes_back_to_an_older_one(tmp_path, name):
    github, start = Dated(), int(Dated.now)
    send(github, tmp_path, start)
    first = out(github)[name]
    old = first["made"] - 3600
    github.now = start + 1800
    assert weather_publish.send(github, *dated(tmp_path, start + 1800, {name: old}), KEY, github.now)
    body = out(github)
    assert body[name] == first and body["edition"] == start + 1800
    assert all(body[other]["made"] == start - 1800 for other in weather_publish.ENDINGS if other != name)
    # What nobody will be told of isn't uploaded either.
    assert len(github.files) == 1 + 3 + 2
    # Too old to go out again, and the build has only an older one: then there is none.
    late = first["made"] + weather_publish.USABLE[name]
    assert weather_publish.send(github, *dated(tmp_path, late, {name: old}), KEY, late)
    assert out(github)[name] is None


def test_a_build_with_nothing_newer_is_not_published(tmp_path):
    github, start = Dated(), int(Dated.now)
    send(github, tmp_path, start)
    before = dict(github.files)
    old = dict.fromkeys(weather_publish.ENDINGS, start - 7200)
    assert not weather_publish.send(github, *dated(tmp_path, start + 1800, old), KEY, start + 1800)
    assert github.files == before


def test_the_same_weather_once_more_is_not_published(tmp_path):
    """NOAA has no newer forecast, and the rest could not be made."""
    github, start = Dated(), int(Dated.now)
    send(github, tmp_path, start)
    first, before = out(github), dict(github.files)
    now = start + 45 * 60
    assert weather_publish.is_needed(first, now)
    same = dated(tmp_path, now, {"forecast": first["forecast"]["made"]}, forecast=f"forecast {start}".encode(), rain=None, alerts=None)
    assert same[0]["forecast"] == first["forecast"]
    assert not weather_publish.send(github, *same, KEY, now)
    # The same run of the models in a file with fewer hours isn't newer either.
    assert not weather_publish.send(github, *dated(tmp_path, now, {n: first[n]["made"] for n in weather_publish.ENDINGS}), KEY, now)
    assert github.files == before and out(github)["published"] == first["published"]
    # So the next run doesn't take it for new, and what it gets goes out.
    now += 15 * 60
    assert weather_publish.is_needed(out(github), now)
    assert weather_publish.send(github, *dated(tmp_path, now, {"rain": start}, forecast=None, alerts=None), KEY, now)
    assert out(github)["rain"]["made"] == start and out(github)["forecast"] == first["forecast"]
    assert not weather_publish.is_needed(out(github), now + 60)


def test_a_part_that_got_too_old_goes_and_the_next_run_still_builds(tmp_path):
    github, start = Dated(), int(Dated.now)
    send(github, tmp_path, start)
    first = out(github)
    now = first["rain"]["made"] + weather_publish.USABLE["rain"]
    same = lambda at: dated(tmp_path, at, {"forecast": first["forecast"]["made"]}, rain=None, alerts=None)  # noqa: E731
    assert weather_publish.send(github, *same(now), KEY, now)
    body = out(github)
    assert body["rain"] is None and body["alerts"] is None and body["forecast"] == first["forecast"]
    # Phones have to take it, but nothing in it is new.
    assert body["edition"] == now and body["published"] == first["published"]
    assert weather_publish.is_needed(body, now + 60)
    assert not weather_publish.send(github, *same(now + 900), KEY, now + 900)


def test_when_nothing_could_be_made_what_is_too_old_goes_and_the_step_fails(tmp_path, monkeypatch):
    github, start = Dated(), int(Dated.now)
    send(github, tmp_path, start)
    first, before = out(github), dict(github.files)
    monkeypatch.setenv("GH_REPO", "some/where")
    monkeypatch.setattr(weather_publish.publish, "signer", lambda _: KEY)
    monkeypatch.setattr(weather_publish.publish, "Release", lambda *_: github)

    def run(now):
        folder = tmp_path / str(now)
        folder.mkdir()
        (folder / weather_publish.DRAFT).write_text(json.dumps({"edition": now} | dict.fromkeys(weather_publish.ENDINGS)))
        github.now = now
        monkeypatch.setattr(weather_publish.time, "time", lambda: now)
        with pytest.raises(SystemExit) as end:
            weather_publish.main("publish", str(folder))
        assert end.value.code not in (None, 0)

    run(start + 3600)
    assert github.files == before
    late = first["rain"]["made"] + weather_publish.USABLE["rain"]
    run(late)
    body = out(github)
    assert body["edition"] == late and body["published"] == first["published"]
    assert body["rain"] is None and body["alerts"] is None and body["forecast"] == first["forecast"]
    before = dict(github.files)
    run(late + 900)
    assert github.files == before


def test_lay_out_says_which_edition_is_there(tmp_path):
    folder, to = tmp_path / "weather", tmp_path / "out"
    (tmp_path / "cache").mkdir()

    def lay_out(number, made):
        draft, _ = dated(folder, number, dict.fromkeys(weather_publish.ENDINGS, made), **{n: b"same" for n in weather_publish.ENDINGS})
        (folder / weather_publish.DRAFT).write_text(json.dumps(draft))
        said = weather.lay_out(to, folder, tmp_path / "cache")
        assert said == edition.read((to / weather_publish.INDEX).read_bytes())["edition"]
        return said

    start = 1_800_000_000
    assert [lay_out(start, start), lay_out(start + 60, start), lay_out(start + 120, start + 90)] == [start, start, start + 120]


def test_the_radar_does_not_go_back_either(tmp_path):
    github, start = Dated(), int(Dated.now)
    made = {"rain": start - 3600}
    weather_publish.send(github, *dated(tmp_path, start, made, radar=start - 300), KEY, start)
    first = out(github)["rain"]
    for number, radar in ((start + 600, None), (start + 1200, start - 900)):  # the same run of the model
        weather_publish.send(github, *dated(tmp_path, number, made, radar=radar), KEY, number)
        assert out(github)["rain"] == first
    weather_publish.send(github, *dated(tmp_path, start + 1800, made, radar=start + 1500), KEY, start + 1800)
    assert out(github)["rain"]["radar"] == start + 1500


def test_a_part_that_failed_stays_the_last_one_until_it_is_too_old(tmp_path):
    github, start = Dated(), Dated.now
    send(github, tmp_path, start)
    first = out(github)
    for hours in range(1, 5):
        send(github, tmp_path, start + 3600 * hours, rain=None)
        assert out(github)["rain"] == first["rain"] and first["rain"]["file"]["name"] in github.files
        assert out(github)["forecast"] != first["forecast"]
    send(github, tmp_path, start + 3600 * 5, rain=None)
    assert out(github)["rain"] is None


@pytest.mark.parametrize("step", ["upload forecast", "upload weather-1-next", "rename weather-1.json", "rename weather-1-", "delete"])
def test_whatever_breaks_phones_have_an_index_after_the_next_run(tmp_path, step):
    github, start = Dated(), Dated.now
    send(github, tmp_path, start)
    github.broken = step
    try:
        send(github, tmp_path, start + 3600)
    except RuntimeError:
        assert step != "delete" or out(github)
    github.broken = None
    assert send(github, tmp_path, start + 7200)
    assert out(github)["edition"] == start + 7200
    assert not {weather_publish.NEXT, weather_publish.OLD} & github.files.keys()
    assert all(github.files[out(github)[n]["file"]["name"]]["state"] == "uploaded" for n in weather_publish.ENDINGS)
    assert send(github, tmp_path, start + 12 * 3600)  # what broke off is no use to anyone, and goes with the old files
    assert all(a["state"] == "uploaded" for a in github.files.values())


def test_only_what_the_build_wrote_down_is_published(tmp_path):
    draft, files = build(tmp_path, 1_800_000_000)
    next(iter(files.values())).write_bytes(b"something else")
    with pytest.raises(ValueError):
        weather_publish.gather(draft, tmp_path)
    other = json.loads(json.dumps(draft))
    other["rain"]["file"]["name"] = "../index-1.json"
    with pytest.raises(ValueError):
        weather_publish.gather(other, tmp_path)


def test_the_weather_cannot_touch_the_release_of_the_trails():
    from trailgood import publish

    assert weather_publish.TAG != publish.TAG
    for name in ("index-1.json", "index-1-next.json", "closures-0123456789abcdef.json.gz", "catalog-0123456789abcdef.json.gz"):
        assert not weather_publish.OURS.fullmatch(name)


def test_when_a_new_edition_is_needed_and_when_someone_has_to_look():
    draft = {"edition": 1_800_000_000} | {n: {"file": {}, "made": 1_800_000_000 - 3600} for n in weather_publish.ENDINGS}
    body = json.loads(weather_publish.payload(draft, None, 1_800_000_000))
    needed, late = weather_publish.is_needed, weather_publish.late
    assert not needed(body, 1_800_000_000 + 25 * 60) and needed(body, 1_800_000_000 + 45 * 60) and needed(None, 0)
    assert late(body, 1_800_000_000 + 2 * 3600) == []
    assert late(body, 1_800_000_000 + 4 * 3600) == ["alerts: 5 hours old"]
    assert late(body | {"rain": None}, 1_800_000_000) == ["rain: missing"]
    assert late(None, 0) == ["nothing can be downloaded"]


def test_one_part_that_fails_does_not_hold_up_the_others(tmp_path, monkeypatch):
    def broken(*_):
        raise noaa.Missing("NOAA is down")

    monkeypatch.setattr(weather.forecast, "make", broken)
    monkeypatch.setattr(weather.rain, "make", lambda _: (b"rain", RUN, None))
    monkeypatch.setattr(weather.alerts, "make", lambda now: alerts.collect(ALERTS, areas.kept(), now))
    draft = weather.make(tmp_path / "weather", NOW)
    assert draft["forecast"] is None and draft["rain"]["radar"] is None and draft["alerts"]["made"] == NOW.timestamp()
    assert len(weather_publish.gather(draft, tmp_path / "weather")) == 2
    (tmp_path / "cache").mkdir()
    assert weather.lay_out(tmp_path / "out", tmp_path / "weather", tmp_path / "cache") == int(NOW.timestamp())
    signed = (tmp_path / "out" / weather_publish.INDEX).read_bytes()
    assert edition.read(signed, tmp_path / "out")["alerts"] == draft["alerts"]


def test_a_file_that_is_cut_off_is_noticed():
    parts = grids.Parts()
    where = parts.add(b"abc" * 100)
    data = grids.pack({"a": 1}, parts)
    assert grids.head(data) == {"a": 1} and grids.part(data, where) == b"abc" * 100
    with pytest.raises(ValueError):
        grids.part(data[:-1], where)
    with pytest.raises(ValueError):
        grids.head(data[:9])


ONLY = """
import sys
from importlib.metadata import packages_distributions
allowed, module = set(sys.argv[1].split()), sys.argv[2]
missing = {name for name, of in packages_distributions().items() if name != "trailgood" and not allowed & {d.lower() for d in of}}
class Missing:
    def find_spec(name, path=None, target=None):
        if name.split(".")[0] in missing:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
sys.meta_path.insert(0, Missing)
assert "pmtiles" in missing
__import__(module)
"""


def test_it_starts_with_only_what_its_workflow_installs():
    root = Path(__file__).parent.parent
    steps = (root / ".github/workflows/weather.yml").read_text()
    (line,) = re.findall(r"pip install .*", steps)
    allowed = " ".join(re.findall(r'"([a-z]+)>=', line))
    assert allowed == "numpy shapely pillow"
    for packages, module in (allowed, "trailgood.weather"), ("", "trailgood.weather_publish"):
        done = subprocess.run([sys.executable, "-c", ONLY, packages, module], cwd=root, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
