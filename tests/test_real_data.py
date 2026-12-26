"""Facts about real trails that must stay true. Skipped until `python -m trailgood fetch` has run."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(not (ROOT / ".cache" / "osm.json").exists(), reason="no downloaded data")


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
    listed = {f["p"]["HikingName"] for f in build.closures if f["p"]["OpenClosedStatusNonmotor"].startswith("Temporarily Closed")}
    for definition in build.hikes:
        if listed & set(definition.get("dnr", [])):
            assert hikes[definition["id"]]["access"]["status"] in ("closed", "partly_closed"), definition["id"]


def test_every_listed_closure_is_placed_on_the_route(built):
    for h in built[1].values():
        access, sections = h["access"], h["_sections"]
        assert (access["status"] in ("closed", "partly_closed", "rerouted")) == bool(sections), h["id"]
        assert access["sections_placed"] in (None, True), h["id"]
        shut = sum(s["miles"] for s in sections if s["kind"] == "closed")
        assert shut == pytest.approx(access["closed_miles"], rel=0.05, abs=0.05), h["id"]


def test_ocqueoc_circuit_matches_the_published_loop(built):
    assert built[1]["ocqueoc-falls-pathway"]["circuit_miles"] == pytest.approx(6.3, rel=0.15)


def test_state_trail_is_about_seventy_miles(built):
    assert built[1]["north-eastern-state-trail"]["walk_miles"] == pytest.approx(70, rel=0.05)
