"""Reading a small OpenStreetMap file."""

import json

import pytest
import shapely

from trailgood import osm


@pytest.mark.parametrize(("access", "points"), [("private", 6), ("yes", 5)])
def test_the_edge_of_private_land_is_exact(tmp_path, access, points):
    # One corner is only two metres out of line.
    corners = [(-84.0, 45.0), (-83.995, 45.00002), (-83.99, 45.0), (-83.99, 45.01), (-84.0, 45.01)]
    nodes = "".join(f'<node id="{n}" version="1" lon="{x}" lat="{y}"/>' for n, (x, y) in enumerate(corners, 1))
    refs = "".join(f'<nd ref="{n}"/>' for n in (1, 2, 3, 4, 5, 1))
    tags = "".join(f'<tag k="{k}" v="{v}"/>' for k, v in {"leisure": "park", "name": "P", "access": access}.items())
    path = tmp_path / "small.osm"
    path.write_text(f'<osm version="0.6">{nodes}<way id="9" version="1">{refs}{tags}</way></osm>')
    ((_, park),) = osm._parks(path, lambda lon, lat: [0])
    assert park["id"] == "way/9" and shapely.get_num_coordinates(shapely.from_wkt(park["area"])) == points


def test_which_roads_and_sidewalks_are_kept(tmp_path):
    ways = {
        1: ((1, 2), {"highway": "path", "name": "A"}),
        2: ((2, 3), {"highway": "footway", "footway": "crossing"}),
        3: ((3, 4), {"highway": "footway", "footway": "sidewalk"}),  # meets the trail over the crossing
        4: ((4, 5), {"highway": "footway", "footway": "sidewalk", "name": "A"}),  # is the trail
        5: ((5, 6), {"highway": "residential"}),
        6: ((1, 6), {"highway": "service", "service": "driveway"}),
        7: ((1, 7), {"highway": "motorway"}),
        8: ((7, 8), {"highway": "residential"}),  # meets no trail
        9: ((8, 9), {"highway": "path"}),
        10: ((9, 10), {"highway": "residential"}),  # meets a path without a name
        11: ((6, 11), {"highway": "residential"}),  # goes on from 5
        12: ((11, 12), {"highway": "residential"}),
        13: ((12, 13), {"highway": "residential"}),  # too far on
        14: ((13, 14), {"highway": "service"}),
        15: ((13, 14), {"highway": "service", "name": "Park Drive"}),
        16: ((13, 14), {"highway": "residential", "access": "private"}),
        17: ((13, 14), {"highway": "footway", "footway": "sidewalk"}),
    }
    nodes = "".join(f'<node id="{n}" version="1" lon="{-84 + n / 100}" lat="45"/>' for n in range(1, 15))
    lines = "".join(
        f'<way id="{n}" version="1">{"".join(f"""<nd ref="{r}"/>""" for r in refs)}'
        f'{"".join(f"""<tag k="{k}" v="{v}"/>""" for k, v in tags.items())}</way>'
        for n, (refs, tags) in ways.items()
    )
    path = tmp_path / "small.osm"
    path.write_text(f'<osm version="0.6">{nodes}{lines}</osm>')
    osm.extract(path, {tmp_path / "osm.json": {"bbox": [-84, 44.9, -83.8, 45.1], "counties": []}})
    found = json.loads((tmp_path / "osm.json").read_text())
    assert [[w["id"] for w in found[k]] for k in ("trails", "crossings", "beside")] == [[1, 4, 9], [2], [3, 5, 11, 12]]
    assert [w["id"] for w in found["streets"]] == [8, 10, 13, 15]  # the other public roads, for ways back
    # A hike can ask for ways that are none of these.
    osm.extract(path, {tmp_path / "osm.json": {"bbox": [-84, 44.9, -83.8, 45.1], "counties": []}}, asked={1, 6, 14, 16, 99})
    assert found == {**json.loads((tmp_path / "osm.json").read_text()), "asked": []} and not found["asked"]
    assert [w["id"] for w in json.loads((tmp_path / "osm.json").read_text())["asked"]] == [1, 6, 14, 16]


def test_roads_beside_the_trail_of_an_agency_are_kept(tmp_path):
    # OpenStreetMap has none of the trail. The first road begins 90 m from it, and the second one goes on from there.
    roads = {1: (45.0008, 45.01), 2: (45.01, 45.02), 3: (45.02, 45.03), 4: (45.03, 45.04), 5: (45.002, 45.005)}
    places = sorted({lat for ends in roads.values() for lat in ends})
    nodes = "".join(f'<node id="{n}" version="1" lon="-84" lat="{lat}"/>' for n, lat in enumerate(places, 1))
    lines = "".join(
        f'<way id="{n}" version="1">{"".join(f"""<nd ref="{places.index(lat) + 1}"/>""" for lat in ends)}<tag k="highway" v="residential"/></way>'
        for n, ends in roads.items()
    )
    path, out = tmp_path / "small.osm", tmp_path / "osm.json"
    path.write_text(f'<osm version="0.6">{nodes}{lines}</osm>')
    region = {out: {"bbox": [-84.1, 44.9, -83.9, 45.1], "counties": []}}
    osm.extract(path, region, [shapely.LineString([(-84.01, 45), (-84, 45)])])
    assert [w["id"] for w in json.loads(out.read_text())["beside"]] == [1, 2, 3]
    osm.extract(path, region)
    assert not json.loads(out.read_text())["beside"]


def test_each_region_gets_its_own_trails_from_one_reading(tmp_path):
    nodes = "".join(f'<node id="{n}" version="1" lon="{x}" lat="45"/>' for n, x in enumerate((-86, -85.99, -84.55, -84.54, -83, -82.99), 1))
    ways = "".join(
        f'<way id="{n}" version="1"><nd ref="{2 * n - 1}"/><nd ref="{2 * n}"/><tag k="highway" v="path"/></way>' for n in (1, 2, 3)
    )
    path = tmp_path / "small.osm"
    path.write_text(f'<osm version="0.6">{nodes}{ways}</osm>')
    boxes = {"west": [-86.1, 44.9, -85, 45.1], "east": [-84.1, 44.9, -82, 45.1]}
    osm.extract(path, {tmp_path / name: {"bbox": box, "counties": []} for name, box in boxes.items()})
    found = {name: [w["id"] for w in json.loads((tmp_path / name).read_text())["trails"]] for name in boxes}
    assert found == {"west": [1, 2], "east": [2, 3]}  # the one in the middle is within the margin of both


def test_grounds(tmp_path):
    """Land that is not for everyone. A road that comes back to its start is none, and a park for all is not either."""
    areas = [
        {"leisure": "golf_course"},
        {"landuse": "forest", "access": "private"},
        {"highway": "service", "access": "private"},
        {"building": "yes", "amenity": "school"},
        {"leisure": "park"},
        {"tourism": "camp_site", "name": "Pine Camp"},
        {"tourism": "camp_site", "access": "private"},
        {"landuse": "military"},
    ]
    nodes = refs = ways = ""
    for i, tags in enumerate(areas):
        refs = ""
        for k, (x, y) in enumerate(((0, 0), (0.01, 0), (0.01, 0.01), (0, 0.01), (0, 0))):
            refs += f'<nd ref="{10 * i + k % 4 + 1}"/>'
            nodes += f'<node id="{10 * i + k + 1}" version="1" lon="{-84 + i * 0.1 + x:.3f}" lat="{45 + y}"/>' if k < 4 else ""
        ways += f'<way id="{i + 1}" version="1">{refs}{"".join(f"""<tag k="{k}" v="{v}"/>""" for k, v in tags.items())}</way>'
    path = tmp_path / "small.osm"
    path.write_text(f'<osm version="0.6">{nodes}{ways}</osm>')
    found = {round((shapely.from_wkt(g["shape"]).bounds[0] + 84) * 10): g["shared"] for g in osm.grounds(path)}
    assert found == {0: False, 1: False, 5: True, 6: False, 7: True}


def test_landmarks(tmp_path):
    corners = [(-84.0, 45.0), (-83.99, 45.0), (-83.99, 45.01), (-84.0, 45.01)]
    places = [{"place": "village", "name": "Dale"}, {"place": "village"}, {"natural": "peak", "name": "Pine"}, {"natural": "tree", "name": "Oak"}]
    areas = [
        {"natural": "water", "name": "Mud Lake"},
        {"natural": "water"},
        {"natural": "water", "water": "river", "name": "Mill River"},
        {"place": "island", "name": "Deer Island"},
        {"leisure": "park", "name": "Heron Park"},
    ]

    def tagged(tags):
        return "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items())

    nodes = "".join(f'<node id="{n}" version="1" lon="{x}" lat="{y}"/>' for n, (x, y) in enumerate(corners, 1))
    nodes += "".join(f'<node id="{n}" version="1" lon="-83.5" lat="45.5">{tagged(tags)}</node>' for n, tags in enumerate(places, 5))
    refs = "".join(f'<nd ref="{n}"/>' for n in (1, 2, 3, 4, 1))
    ways = "".join(f'<way id="{n}" version="1">{refs}{tagged(tags)}</way>' for n, tags in enumerate(areas, 1))
    path = tmp_path / "small.osm"
    path.write_text(f'<osm version="0.6">{nodes}{ways}</osm>')
    found = {m["name"]: (m["kind"], shapely.from_wkt(m["shape"])) for m in osm.landmarks(path)}
    assert {name: kind for name, (kind, _) in found.items()} == {
        "Dale": "village",
        "Pine": "peak",
        "Mud Lake": "lake",
        "Deer Island": "island",
    }
    assert found["Mud Lake"][1].equals(shapely.Polygon(corners)) and found["Dale"][1].equals(shapely.Point(-83.5, 45.5))
