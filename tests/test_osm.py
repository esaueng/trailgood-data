"""Reading a small OpenStreetMap file."""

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
    (park,) = osm._parks(path, lambda lon, lat: True)
    assert park["id"] == "way/9" and shapely.get_num_coordinates(shapely.from_wkt(park["area"])) == points
