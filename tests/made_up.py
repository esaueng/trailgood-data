"""Trails drawn in metres around one point, in the form the sources give them."""

import shapely

from trailgood.geometry import to_degrees, to_metres

ORIGIN = to_metres(shapely.Point(-83.43, 45.06))


def line(*points):
    """Metres from the middle of the region, as longitude and latitude."""
    moved = shapely.LineString([(ORIGIN.x + x, ORIGIN.y + y) for x, y in points])
    return [list(p) for p in to_degrees(moved).coords]


def dnr(name, *points, use="Nonmotorized", number=1, **more):
    path = shapely.LineString([(x, y) for x, y in points])
    properties = {"OBJECTID": number, "GlobalID": f"{{{name} {points[0]}}}", "Hiking": "Hiking", "HikingName": name}
    properties |= {
        "SegmentLengthMiles": path.length / 1609.344,
        "OpenClosedStatusNonmotor": "Open",
        "TrailUseCategory": use,
        **more,
    }
    return {"type": "Feature", "properties": properties, "geometry": {"type": "LineString", "coordinates": line(*points)}}


def way(number, *points, **tags):
    return {"id": number, "tags": {"highway": "path", **tags}, "line": line(*points)}
