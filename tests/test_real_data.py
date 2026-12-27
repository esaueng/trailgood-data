"""Facts about real trails that must stay true. Skipped until `python -m trailgood fetch` has run.

The daily check publishes nothing when one fails, so whatever the DNR may list tomorrow has to pass.
"""

from pathlib import Path

import pytest
import shapely
import shapely.affinity

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(not (ROOT / ".cache" / "northeast-michigan" / "osm.json").exists(), reason="no downloaded data")


@pytest.fixture(scope="module")
def built():
    from trailgood.build import Build

    build = Build(ROOT, "northeast-michigan")
    return build, {h["id"]: h for h in build.run()}


def test_every_official_trail_is_used_or_skipped_on_purpose(built):
    assert built[0].unassigned() == []


def test_no_circuit_is_longer_than_walking_everything_twice(built):
    for h in built[1].values():
        if h["circuit_miles"]:
            assert h["circuit_miles"] <= 2 * h["trail_miles"], h["id"]


def test_listed_closures_reach_the_hike(built):
    build, hikes = built
    listed = {f["p"]["HikingName"] for f in build.closures if (f["p"]["OpenClosedStatusNonmotor"] or "").startswith("Temporarily Closed")}
    for definition in build.hikes:
        if listed & set(definition.get("dnr", [])):
            assert hikes[definition["id"]]["access"]["status"] in ("closed", "partly_closed"), definition["id"]


def test_closed_sections_agree_with_the_access_status(built):
    for h in built[1].values():
        access, sections = h["access"], h["_sections"]
        # A closure that cannot be placed is allowed, as the DNR can list one any day, but it must say so.
        placed = access["sections_placed"]
        assert (access["status"] in ("closed", "partly_closed", "rerouted")) == (placed is not None), h["id"]
        assert not placed or (sections and all(s["on_route"] for s in sections)), h["id"]
        assert not access["closed_miles"] or any(s["kind"] == "closed" for s in sections), h["id"]


@pytest.fixture
def with_closure(built):
    """Access of High Country Pathway with one more closure from the DNR."""
    build, _ = built
    definition = next(h for h in build.hikes if h["id"] == "high-country-pathway")
    kept = build.closures, build.undrawn

    def access(*lines):
        p = {"OBJECTID": -1, "Hiking": "Hiking", "HikingName": "High Country Pathway"}
        p |= {"OpenClosedStatusNonmotor": "Closed in this test only", "PublicComments": "Gone"}
        if lines:
            build.closures = [*kept[0], *({"p": p, "g": line} for line in lines)]
        else:
            build.undrawn = [*kept[1], p]
        h = build._hike(definition)
        return h["access"], h["_sections"]

    yield access
    build.closures, build.undrawn = kept


def test_a_closure_without_a_line_still_counts(with_closure):
    access, _ = with_closure()
    assert access["status"] in ("partly_closed", "closed") and access["sections_placed"] is False
    assert "Gone" in access["notes"] and "Closed in this test only" in access["reasons"]


def test_closures_with_the_same_number_are_both_kept(with_closure, built):
    lines = built[1]["high-country-pathway"]["_g"].geoms
    _, sections = with_closure(lines[0], lines[len(lines) - 1])
    assert len([s for s in sections if s["status"] == "Closed in this test only"]) == 2


def test_a_closure_counts_when_the_agency_no_longer_draws_the_trail(built):
    build, _ = built
    # Without the agency's line the route comes from OpenStreetMap.
    definition = next(h for h in build.hikes if len(h.get("dnr", [])) == 1 and h.get("osm") and not h.get("usfs"))
    kept = build.dnr, build.undrawn
    name = definition["dnr"][0]
    build.dnr = [f for f in build.dnr if f["p"]["HikingName"] != name]
    build.undrawn = [{"HikingName": name, "OpenClosedStatusNonmotor": "Closed in this test only", "PublicComments": None}]
    try:
        access = build._hike(definition)["access"]
    finally:
        build.dnr, build.undrawn = kept
    assert access["status"] in ("partly_closed", "closed") and access["sections_placed"] is False
    assert "Closed in this test only" in access["reasons"] and access["as_of"]


def test_a_closure_off_the_route_still_counts(with_closure, built):
    away = shapely.affinity.translate(built[1]["high-country-pathway"]["_g"].geoms[0], 0, 3000)
    access, sections = with_closure(away)
    assert access["status"] in ("partly_closed", "closed") and access["sections_placed"] is False
    assert [s["on_route"] for s in sections if s["status"] == "Closed in this test only"] == [False]


def test_ocqueoc_circuit_matches_the_published_loop(built):
    assert built[1]["ocqueoc-falls-pathway"]["circuit_miles"] == pytest.approx(6.3, rel=0.15)


def test_state_trail_is_about_seventy_miles(built):
    assert built[1]["north-eastern-state-trail"]["walk_miles"] == pytest.approx(70, rel=0.05)
