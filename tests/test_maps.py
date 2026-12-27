"""Reading trails from a map sheet made up here."""

import numpy as np
import pytest
import shapely
from pyproj import Transformer

from trailgood import maps

pytest.importorskip("pypdf")
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

UTM = Transformer.from_crs(4326, 26916, always_xy=True)
EAST, NORTH, METRES = 600000, 5100000, 50  # the corner of the page, and what one point on it covers


def made(path, content, bent=0.0):
    """A page of 200 by 100 points with two layers."""
    writer = PdfWriter()
    page = writer.add_blank_page(200, 100)

    def d(**items):
        return DictionaryObject({NameObject(f"/{k}"): v for k, v in items.items()})

    def numbers(*values):
        return ArrayObject(FloatObject(v) for v in values)

    corners = [(0, 0), (0, 1), (1, 1), (1, 0)]
    ground = [UTM.transform(EAST + x * 200 * METRES + bent * x * y, NORTH + y * 100 * METRES, direction="INVERSE") for x, y in corners]
    measure = d(
        GCS=d(EPSG=NumberObject(26916)),
        LPTS=numbers(*(v for c in corners for v in c)),
        GPTS=numbers(*(v for lon, lat in ground for v in (lat, lon))),
    )
    page[NameObject("/VP")] = ArrayObject([d(BBox=numbers(0, 0, 200, 100), Measure=measure)])
    layers = d(**{key: writer._add_object(d(Name=TextStringObject(name))) for key, name in (("MC0", "Trails"), ("MC1", "Roads"))})
    page[NameObject("/Resources")] = d(Properties=layers)
    stream = DecodedStreamObject()
    stream.set_data(content.encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)
    return path


def on_page(line):
    return np.round((np.c_[UTM.transform(*shapely.get_coordinates(line).T)] - (EAST, NORTH)) / METRES, 2).tolist()


def test_only_the_lines_of_the_trail_layer_are_read(tmp_path):
    path = made(
        tmp_path / "map.pdf",
        "q 2 0 0 2 10 10 cm /OC /MC0 BDC 0 0 m 20 10 l S EMC Q "  # moved and doubled
        "/OC /MC1 BDC 0 0 m 50 50 l S EMC "  # a road
        "/OC /MC0 BDC 10 10 m 20 20 l 30 10 l f "  # an area
        "10 50 m 10 70 50 70 50 50 c S EMC 0 0 m 9 9 l S",  # a curve, and a line in no layer
    )
    (straight, curve), scale = maps.sheet(path, {"Trails"})
    assert on_page(straight) == [[10, 10], [50, 30]]
    assert on_page(curve)[0] == [10, 50] and on_page(curve)[4] == [30, 65] and on_page(curve)[-1] == [50, 50]
    assert scale == pytest.approx(METRES * 72 / 0.0254, rel=0.001)
    with pytest.raises(ValueError, match="nothing in"):
        maps.sheet(path, {"Rivers"})


def test_a_page_that_does_not_fit_the_ground_is_refused(tmp_path):
    with pytest.raises(ValueError, match="does not fit"):
        maps.sheet(made(tmp_path / "map.pdf", "/OC /MC0 BDC 0 0 m 9 9 l S EMC", bent=100), {"Trails"})
