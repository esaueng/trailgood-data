"""The way through given points along mapped paths."""

import math
import random
from itertools import pairwise

import pytest
import shapely

from trailgood.geometry import dissolve
from trailgood.through import Lost, through


def paths(*coords):
    return [shapely.LineString(c) for c in coords]


def taken(points, lines, sealed=None, shut=()):
    found = through(points, lines, sealed or [False] * len(lines), shut)
    return sum(g.length for _, g in found), sorted({n for n, _ in found})


SQUARE = paths([(0, 0), (1000, 0)], [(1000, 0), (1000, 1000)], [(1000, 1000), (0, 1000)], [(0, 1000), (0, 0)])


def test_it_takes_the_shortest_way_from_point_to_point():
    assert taken([(0, 0), (1000, 200)], SQUARE) == (1200, [0, 1])
    assert taken([(0, 0), (1000, 200), (500, 1000), (0, 0)], SQUARE) == (4000, [0, 1, 2, 3])


def test_the_start_of_a_loop_that_is_shorter_than_the_reach_is_found():
    # A loop at Hartwick Pines, in the metres of the map. GEOS 3.14 makes a buffer of 2 km around it that does not contain
    # the start, so the paths there were not looked at. The same loop moved to 0, 0 comes out right.
    ring = [(606517.9024, 466300.7638), (607707.7917, 467377.9575), (607022.0177, 467699.8326), (606636.8988, 466359.3978)]
    ring.append(ring[0])
    metres, found = taken(ring, paths(*pairwise(ring)))
    assert found == [0, 1, 2, 3]
    assert metres == pytest.approx(shapely.LineString(ring).length)


def test_what_is_walked_twice_counts_once():
    assert taken([(0, 0), (400, 0), (0, 0)], SQUARE) == (400, [0])


def test_a_point_may_be_beside_its_path_but_not_far_from_it():
    assert taken([(100, 25), (400, -25)], SQUARE) == (300, [0])
    with pytest.raises(Lost, match="No path within 30 m"):
        through([(100, 35), (400, 0)], SQUARE, [False] * 4)


def test_a_point_near_a_junction_is_at_the_junction():
    # Else the way would go some metres into the wrong path and back.
    lines = paths([(0, 0), (500, 0)], [(500, 0), (1000, 0)], [(500, 0), (500, 300)])
    assert taken([(0, 0), (503, 6), (1000, 0)], lines) == (1000, [0, 1])


def test_paths_that_do_not_share_a_point_do_not_meet():
    crossing = paths([(0, 0), (1000, 0)], [(500, -500), (500, 500)])
    with pytest.raises(Lost, match="No way leads from point 1 to point 2"):
        through([(0, 0), (500, 500)], crossing, [False, False])


@pytest.mark.parametrize(("gap", "sealed", "met"), [(8, False, True), (12, False, False), (8, True, False)])
def test_a_small_gap_is_crossed_but_not_onto_a_bridge(gap, sealed, met):
    lines = paths([(0, 0), (500, 0)], [(500 + gap, -300), (500 + gap, 300)])
    if met:
        assert taken([(0, 0), (508, 300)], lines, [False, sealed]) == (800, [0, 1])
    else:
        with pytest.raises(Lost):
            through([(0, 0), (508, 300)], lines, [False, sealed])


def test_a_bridge_that_ends_near_a_lower_path_is_not_left_there():
    lines = paths([(0, 0), (500, 0)], [(505, -300), (505, 300)])
    assert taken([(0, 0), (505, 300)], lines) == (800, [0, 1])
    with pytest.raises(Lost, match="No way leads"):
        through([(0, 0), (505, 300)], lines, [True, False])


def test_a_short_way_that_is_closed_is_no_gap():
    # 6 m of the path are private. They are mapped, so nothing is missing there that one could step over.
    lines = paths([(0, 0), (500, 0)], [(506, 0), (1000, 0)])
    assert taken([(0, 0), (1000, 0)], lines) == (994, [0, 1])
    assert taken([(0, 0), (1000, 0)], lines, shut=paths([(500, 40), (506, 40)])) == (994, [0, 1])
    with pytest.raises(Lost, match="No way leads"):
        through([(0, 0), (1000, 0)], lines, [False, False], paths([(500, 0), (506, 0)]))
    # Nor does a way around it count, in one piece or two, or one that crosses the gap.
    for closed in ([[(500, 0), (503, 4), (506, 0)]], [[(500, 0), (503, 4)], [(503, 4), (506, 0)]], [[(503, -50), (503, 50)]]):
        with pytest.raises(Lost, match="No way leads"):
            through([(0, 0), (1000, 0)], lines, [False, False], paths(*closed))
    # A private path that begins at one side of the gap does not lead over it, nor do two that do not meet.
    for spurs in ([[(500, 0), (500, 80)]], [[(506, 0), (506, -80)]], [[(500, 0), (500, 80)], [(506, 0), (506, 80)]]):
        assert taken([(0, 0), (1000, 0)], lines, shut=paths(*spurs)) == (994, [0, 1])


@pytest.mark.parametrize("gap", [0, 0.3, 0.8, 1.7, 3, 9])
def test_a_closed_way_in_a_gap_of_any_size(gap):
    lines, start, end = paths([(0, 0), (500, 0)], [(500 + gap, -300), (500 + gap, 300)]), (0, 0), (500 + gap, 300)
    slants = [(math.cos(math.radians(a)), math.sin(math.radians(a))) for a in range(15, 180, 15)]
    # One that begins at a side of the gap leads somewhere else, whichever way it goes.
    for x, y in slants:
        assert taken([start, end], lines, shut=paths([(500, 0), (500 + 80 * x, 80 * y)])) == (800, [0, 1])
        assert taken([start, end], lines, shut=paths([(500 + gap, 0), (500 + gap + 80 * x, 80 * y)])) == (800, [0, 1])
    over = [[[(500, 0), (500 + gap, 0)]], [[(500, 0), (500 + gap / 2, gap / 2)], [(500 + gap / 2, gap / 2), (500 + gap, 0)]]]
    # One that crosses it does so anywhere between its sides, at any angle.
    over += [[[(500 + gap * share - 50 * x, -50 * y), (500 + gap * share + 50 * x, 50 * y)]] for share in (0.4, 0.5, 0.65) for x, y in slants]
    for closed in over if gap else ():
        with pytest.raises(Lost, match="No way leads"):
            through([start, end], lines, [False, False], paths(*closed))


def test_a_point_stays_on_its_own_path_beside_the_junction_of_another():
    # Two paths side by side, 8 m apart. Only the other one has a junction there.
    lines = paths([(0, 0), (1000, 0)], [(0, 8), (500, 8)], [(500, 8), (1000, 8)], [(500, 8), (500, 300)], [(0, 0), (0, 8)], [(1000, 0), (1000, 8)])
    assert taken([(0, 0), (500, 1), (1000, 0)], lines) == (1000, [0])
    assert taken([(0, 8), (500, 7), (1000, 8)], lines) == (1000, [1, 2])


def test_a_path_that_crosses_itself_can_be_left_there():
    knot = paths([(0, 0), (500, 0), (800, 300), (500, 300), (500, 0), (500, -200)])
    assert taken([(0, 0), (500, -200)], knot) == (700, [0])


def test_the_same_place_twice_is_a_mistake():
    with pytest.raises(Lost, match="Points 2 and 3 are one place"):
        through([(0, 0), (400, 0), (402, 0), (900, 0)], paths([(0, 0), (400, 0)], [(400, 0), (900, 0)]), [False, False])


def test_the_way_is_as_short_as_any_other():
    """Against another way to count: every step along a grid with streets of different length."""
    dice = random.Random(7)
    for _ in range(40):
        across, up = ([0, *(sum(steps[: i + 1]) for i in range(4))] for steps in ([dice.randint(50, 300) for _ in range(4)] for _ in range(2)))
        steps = [((x, y), (x2, y)) for y in up for x, x2 in pairwise(across)] + [((x, y), (x, y2)) for x in across for y, y2 in pairwise(up)]
        steps = [s for s in steps if dice.random() < 0.8]
        far = {(across[0], up[0]): 0.0}
        for _ in range(25):
            for a, b in [*steps, *((b, a) for a, b in steps)]:
                if a in far and (d := far[a] + abs(a[0] - b[0]) + abs(a[1] - b[1])) < far.get(b, 1e9):
                    far[b] = d
        end = (across[-1], up[-1])
        lines = paths(*steps)
        if end in far and any((across[0], up[0]) in s for s in steps):
            assert taken([(across[0], up[0]), end], lines)[0] == pytest.approx(far[end])
        else:
            with pytest.raises(Lost):
                through([(across[0], up[0]), end], lines, [False] * len(lines))


def test_nothing_is_drawn_that_is_not_mapped():
    lines = paths([(0, 0), (500, 3)], [(507, -300), (507, 300)])
    whole = dissolve([g for _, g in through([(100, 0), (507, 200)], lines, [False, False])])
    assert whole.difference(shapely.union_all(lines).buffer(0.2)).length < 0.01
