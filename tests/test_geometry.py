import math

import pytest
import shapely

from trailgood import geometry as g

ORIGIN = g.to_metres(shapely.Point(-83.43, 45.06))
MILE = g.METRES_PER_MILE


def lines(*paths):
    return shapely.multilinestrings([shapely.LineString([(ORIGIN.x + x, ORIGIN.y + y) for x, y in p]) for p in paths])


SQUARE = [(0, 0), (400, 0), (400, 400), (0, 400), (0, 0)]


def test_miles_matches_a_known_distance():
    # One minute of latitude at 45 degrees is 1852.2 m on WGS84.
    line = g.to_metres(shapely.multilinestrings([[(-83.5, 45.0), (-83.5, 45 + 1 / 60)]]))
    assert g.miles(line) * MILE == pytest.approx(1852.2, abs=0.5)


def test_dissolve_counts_a_repeated_line_once():
    path = [(0, 0), (1000, 0)]
    assert g.miles(g.dissolve(list(lines(path, path, path).geoms))) == pytest.approx(1000 / MILE, rel=2e-3)


def test_loop():
    s = g.shape_of(lines(SQUARE))
    assert s.kind == "loop" and s.walk_miles == pytest.approx(1600 / MILE, rel=2e-3)


def test_one_way():
    assert g.shape_of(lines([(0, 0), (500, 0)], [(500, 0), (1000, 0)])).kind == "one_way"


def test_lollipop_walks_the_stem_twice():
    s = g.shape_of(lines(SQUARE, [(-300, 0), (0, 0)]))
    assert s.kind == "lollipop" and s.walk_miles == pytest.approx(2200 / MILE, rel=2e-3)


def test_walk_that_ends_near_its_start_is_not_one_way():
    s = g.shape_of(lines([(0, 0), (1000, 0), (1000, 800), (0, 800), (0, 27)]))
    assert (s.kind, s.ends_apart_m) == ("near_loop", 27)


def test_end_against_the_side_of_another_line_is_joined():
    s = g.shape_of(lines([(0, 0), (1000, 0)], [(500, 7), (500, 600)]))
    assert (s.kind, s.pieces) == ("network", 1)


def test_sharp_corner_is_no_way_round():
    # The trail curves away from the road. The road's next end, 11 m on, is only 8 m from the trail.
    road, trail = [[(0, 0), (11, 0)], [(11, 0), (600, 0)]], [(0, 0), (2, 8), (9, 8), (400, 400)]
    s = g.shape_of(lines(*road, [*trail, (600, 400), (600, 0)]))
    assert s.kind == "loop" and s.walk_miles == pytest.approx((600 + 569 + 600) / MILE, rel=0.02)


def test_corner_with_two_equal_sides_is_no_way_round():
    x, y = round(ORIGIN.x), round(ORIGIN.y)  # whole metres, or the sides differ by a hair
    ring = [[(0, 0), (15, 4)], [(15, 4), (600, 300)], [(0, 0), (15, -4)], [(15, -4), (600, -300), (600, 300)]]
    s = g.shape_of(shapely.multilinestrings([shapely.LineString([(x + a, y + b) for a, b in p]) for p in ring]))
    assert s.kind == "loop"


def test_short_branch_between_the_same_two_points_stays():
    s = g.shape_of(lines([(-1000, 0), (0, 0)], [(0, 0), (18, 0)], [(0, 0), (9, 4), (18, 0)], [(18, 0), (1000, 0)]))
    assert (s.kind, s.walk) == ("network", None)


@pytest.mark.parametrize("ends", [[(15, 4), (15, -4)], [(15, 4), (15, 0), (15, -4)], [(15, 4), (17, 0), (15, -4)]])
def test_small_island_with_a_mapped_way_across_stays(ends):
    arms = [(0, 0), (15, 4)], [(0, 0), (15, -4)]
    s = g.shape_of(lines([(-1000, 0), (0, 0)], *arms, ends, [(ends[len(ends) // 2][0] if len(ends) == 3 else 15, 0), (1000, 0)]))
    assert (s.kind, s.walk) == ("network", None)


def test_corner_beside_a_real_branch_does_not_hide_it():
    branch = [(0, 0), (12, 6)], [(0, 0), (4, 8), (12, 6)]
    s = g.shape_of(lines([(-1000, 0), (0, 0)], *branch, [(12, 6), (700, 700)], [(0, 0), (12, 0)], [(12, 0), (700, 0), (700, 700)]))
    assert (s.kind, s.walk) == ("network", None)


def test_small_way_round_counts_where_it_is_much_of_the_trail():
    road, trail = [[(0, 0), (11, 0)], [(11, 0), (90, 0)]], [(0, 0), (2, 8), (9, 8), (80, 80)]
    assert g.shape_of(lines(*road, trail)).kind == "network"


def test_wider_gap_stays_a_gap():
    s = g.shape_of(lines([(0, 0), (1000, 0)], [(500, 40), (500, 600)]))
    assert (s.kind, s.pieces, s.gap_m) == ("disconnected", 2, 40)


def test_circuit_takes_the_link_between_loops_twice_and_skips_dead_ends():
    second = [(x + 700, y) for x, y in SQUARE]
    s = g.shape_of(lines(SQUARE, [(400, 0), (700, 0)], second, [(1100, 400), (1100, 900)]))
    assert s.kind == "network"
    assert s.circuit_miles == pytest.approx((1600 + 1600 + 2 * 300) / MILE, rel=3e-3)


def test_circuit_is_not_doubled_by_small_gaps_at_junctions():
    s = g.shape_of(
        lines(
            [(0, 0), (400, 0), (400, 400)],
            [(396, 404), (0, 400), (0, 5)],
            [(4, -4), (-300, 0)],
            [(-303, 4), (-700, 0), (-700, 400), (-300, 400), (-300, 6)],
        )
    )
    assert s.kind == "network"
    assert s.circuit_miles == pytest.approx((1600 + 1600 + 2 * 300) / MILE, rel=0.02)


def test_circuit_goes_round_the_outside_of_touching_loops():
    s = g.shape_of(lines([(0, 0), (400, 0), (400, 400), (0, 400), (0, 0)], [(400, 0), (800, 0), (800, 400), (400, 400)]))
    assert s.circuit_miles == pytest.approx(2400 / MILE, rel=3e-3)


def test_covered():
    path = lines([(0, 0), (1000, 0)])
    half = lines([(0, 10), (500, 10)])
    assert g.covered(path, half.geoms) == pytest.approx(0.5, abs=0.05)
    assert g.covered(path, []) == 0
    assert not math.isnan(g.covered(lines([(0, 0), (3, 0)]), half.geoms))


def test_pieces():
    found = g.pieces(lines([(0, 0), (1000, 0)], [(1008, 0), (1500, 0)], [(500, 30), (500, 400)]))
    assert [round(p.length) for p in found] == [1500, 370]


def test_link_takes_the_shortest_mapped_way():
    a, b = lines([(0, 0), (100, 0)]), lines([(160, 0), (300, 0)])
    straight, detour = [(98, 3), (130, 3)], [(100, 5), (100, 30), (160, 30), (160, 5)]
    found = g.link(a, b, [lines(straight), lines([(130, 3), (163, 3)]), lines(detour)])
    assert found.length == pytest.approx(66, abs=4)
    assert found.distance(a) == pytest.approx(0, abs=0.01) and found.distance(b) == pytest.approx(0, abs=0.01)
    assert g.link(a, b, [lines(straight)]) is None  # it stops halfway
    assert g.link(a, b, [lines([(100, 5), (100, 45), (160, 45), (160, 5)])]) is None  # over 100 m
    assert g.link(a, b, []) is None


def test_link_leaves_a_trail_wherever_a_path_comes_close():
    # The path crosses the trail far from the other one, and only comes near its end.
    a, b = lines([(0, 0), (200, 0), (200, 99)]), lines([(260, 100), (400, 100)])
    assert g.link(a, b, [lines([(-10, -10), (10, 10), (10, 100), (260, 100)])]).length == pytest.approx(61, abs=0.5)


def test_link_does_not_turn_onto_a_path_it_only_passes_over():
    a, b = lines([(0, 0), (100, 0)]), lines([(140, 40), (140, 300)])
    under, over = [(100, 0), (160, 0)], [(130, -30), (130, 40), (140, 40)]
    assert g.link(a, b, [lines(under), lines(over)]) is None
    joined = [(130, -30), (130, 0), (130, 40), (140, 40)]
    assert g.link(a, b, [lines([(100, 0), (130, 0), (160, 0)]), lines(joined)]).length == pytest.approx(80, abs=0.5)


def test_link_takes_the_bridge_at_which_a_trail_ends():
    a, b, bridge = lines([(0, 0), (100, 0)]), lines([(130, 0), (300, 0)]), lines([(100, 0), (130, 0)])
    assert g.link(a, b, [], [bridge]).length == pytest.approx(30, abs=0.5)
    assert g.link(a, b, [], [lines([(100, 3), (130, 0)])]) is None  # begins beside it


def test_link_enters_a_bridge_only_at_its_ends():
    a, b = lines([(0, 0), (500, 0)]), lines([(0, 60), (500, 60)])
    bridge = lines([(250, -20), (250, 60)])
    assert g.link(a, b, [], [bridge]) is None
    path = lines([(270, 0), (270, -20), (250, -20)])
    assert g.link(a, lines([(250, 40), (250, 500)]), [path], [bridge]) is None  # leaves it halfway
    away = lines([(250, 60), (250, 65)])
    assert g.link(a, b, [lines([(250, 0), (250, 20)]), away], [lines([(250, 20), (250, 60)])]).length == pytest.approx(60, abs=0.5)


def test_link_does_not_step_onto_a_trail_at_a_bridge():
    a, b = lines([(0, 0), (100, 0)]), lines([(160, -200), (160, 200)])
    before, over, after = lines([(100, 0), (130, 0)]), lines([(130, 0), (165, 0)]), lines([(165, 0), (180, 0)])
    assert g.link(a, b, [before, after], [over]) is None  # the trail passes under it
    assert g.link(a, b, [before, over, after]).length == pytest.approx(60, abs=0.5)
    below, trail = lines([(130, -60), (130, 5)]), lines([(100, 0), (300, 0)])
    b = lines([(130, -60), (130, -300)])
    assert g.link(trail, b, [below], [lines([(110, 0), (200, 0)])]) is None  # the trail is the bridge
    assert g.link(trail, b, [below], [lines([(130, 0), (200, 0)])]).length == pytest.approx(60, abs=0.5)  # it begins there
    meets = lines([(130, -60), (130, 0), (130, 5)])
    assert g.link(trail, b, [meets], [lines([(110, 0), (130, 0), (200, 0)])]).length == pytest.approx(60, abs=0.5)


def test_link_makes_no_junction_with_what_passes_over():
    # The trail ends 5 m from a path, next to where two parts of a bridge meet above it.
    a, b = lines([(50, -100), (50, -5)]), lines([(50, 80), (50, 300)])
    path, bridge = lines([(0, 0), (90, 0)]), [lines([(20, 60), (50, 0)]), lines([(50, 0), (50, 80)])]
    assert g.link(a, b, [path], bridge) is None
    assert g.route(a, b, [path], bridge, closed=[]) is None


def test_link_follows_a_path_that_crosses_both_pieces():
    a, b = lines([(0, 0), (500, 0)]), lines([(0, 60), (500, 60)])
    assert g.link(a, b, [lines([(250, -300), (250, 300)])]).length == pytest.approx(60, abs=0.5)
