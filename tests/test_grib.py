"""The reader of GRIB2 files, against what ecCodes reads from the same messages.

`tests/grib` has cut-outs of real files of 27 December 2026: `read-by-eccodes.json` says what ecCodes 2.50 finds in them. The
one of the HRRR is a whole message. Those of the Blend are around Michigan, packed again in the way of the original.
"""

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from trailgood import grib

FOLDER = Path(__file__).parent / "grib"
KNOWN = json.loads((FOLDER / "read-by-eccodes.json").read_text())


def message(name):
    return (FOLDER / f"{name}.grib2").read_bytes()


@pytest.mark.parametrize("name", KNOWN)
def test_values_and_times_are_those_of_eccodes(name):
    field, known = grib.read(message(name)), KNOWN[name]
    assert field.values.shape == tuple(known["shape"])
    assert list(field.about) == known["about"]
    assert field.run == datetime.fromisoformat(known["run"]) and field.valid == datetime.fromisoformat(known["valid"])
    for at, value in known["values"].items():
        assert field.values[tuple(map(int, at.split(",")))] == pytest.approx(value, abs=1e-3), at
    assert field.values.mean(dtype=np.float64) == pytest.approx(known["mean"], abs=1e-3)
    assert field.values.max() == pytest.approx(known["largest"], abs=1e-3)


@pytest.mark.parametrize("name", KNOWN)
def test_places_are_those_of_eccodes(name):
    field, known = grib.read(message(name)), KNOWN[name]
    rows, columns = known["shape"]
    for (lat, lon), at in ((known["first"], (0, 0)), (known["last"], (columns - 1, rows - 1))):
        assert field.grid.index(lon, lat) == pytest.approx(at, abs=0.01)


@pytest.mark.parametrize("name", KNOWN)
def test_some_rows_are_the_same_as_in_the_whole(name):
    whole = grib.read(message(name)).values
    rows = len(whole)
    for part in ((0, 1), (1, 2), (rows // 3, rows // 2), (rows - 1, rows)):
        assert np.array_equal(grib.read(message(name), part).values, whole[slice(*part)])
    with pytest.raises(grib.GribError):
        grib.read(message(name), (0, rows + 1))


def test_what_is_damaged_is_refused():
    good = message("nbm-temperature")
    for bad in (b"", good[:-1], good[:100] + good[101:], b"JUNK" + good[4:], good + good):
        with pytest.raises((grib.GribError, IndexError)):
            grib.read(bad)


def test_other_ways_of_packing_are_refused():
    good = bytearray(message("nbm-temperature"))
    at = 16
    while good[at + 4] != 5:
        at += int.from_bytes(good[at : at + 4], "big")
    good[at + 10] = 40  # JPEG 2000
    with pytest.raises(grib.GribError, match="40"):
        grib.read(bytes(good))


def test_missing_values_in_the_complex_way_of_packing():
    """No message we read has any, but the standard and the reader know them."""
    s5 = bytearray(49)
    s5[19], s5[21], s5[22] = 4, 1, 1  # bits, general groups, one kind of missing value
    s5[31:35] = (2).to_bytes(4, "big")  # groups
    s5[35], s5[36] = 0, 3
    s5[37:41], s5[41], s5[42:46], s5[46] = (3).to_bytes(4, "big"), 1, (2).to_bytes(4, "big"), 1
    # Bases 5 and 15 (missing), widths 2 and 0, lengths 3 and 2 (said by the last length), then 1, 3 (missing) and 0 as two bits each.
    s7 = bytes(5) + bytes([0x5F, 0b01000000, 0, 0b01110000])
    values, missing = grib._complex(bytes(s5), s7, 2, 5)
    assert missing.tolist() == [False, True, False, True, True]
    assert values[~missing].tolist() == [6, 5]
