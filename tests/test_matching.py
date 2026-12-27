"""Finding the mapped paths that a loose drawing stands for."""

import pytest
import shapely

from trailgood.geometry import dissolve
from trailgood.matching import along_paths


def lines(*ways):
    return [shapely.LineString(w) for w in ways]


def found(drawings, paths):
    parts = along_paths(lines(*drawings), lines(*paths))
    return dissolve(parts) if parts else shapely.MultiLineString()


def same(got, *ways):
    wanted = shapely.union_all(lines(*ways))
    return shapely.hausdorff_distance(got, wanted, densify=0.01) < 1 and got.length == pytest.approx(wanted.length, abs=1)


def test_the_whole_way_decides_and_not_the_nearest_path():
    right = [(0, 0), (1000, 0), (1000, 600), (2000, 600)]
    # Nearer to the drawing for a while, but it leads elsewhere.
    wrong = [(500, 0), (500, 75), (900, 75), (900, 300), (700, 900)]
    got = found([[(0, 70), (930, 70), (930, 670), (2000, 670)]], [right[:2], right[1:], wrong])
    assert same(got, right)


BUMP = [(1000, 0), (1000, -170), (1300, -170), (1300, 0)]  # what a loose drawing leaves out
BESIDE = [(1300, -170), (1300, -900)]


def test_drawn_lines_that_meet_stay_together():
    """By itself, a line that begins above the bump would begin at the far end of it."""
    paths = [[(0, 0), (1000, 0)], BUMP, [(1300, 0), (2400, 0)]]
    got = found([[(0, 0), (1120, 0)], [(1120, 0), (2400, 0)], [(1120, 0), (1120, 60)]], [*paths, BESIDE])
    assert same(got, *paths)


def test_a_loop_may_begin_anywhere():
    around = [(1300, 0), (2400, 0), (2400, 1200), (0, 1200), (0, 0), (1000, 0)]
    drawn = [(1120, 0), *around[1:5], (1120, 0)]
    assert same(found([drawn], [[*BUMP, *around], BESIDE]), [*BUMP, *around])


def test_a_loop_is_matched_all_the_way_round():
    ring = [(0, 0), (800, 0), (800, 800), (0, 800), (0, 0)]
    drawn = [(x * 1.05 - 20, y * 1.05 - 20) for x, y in ring]
    assert same(found([drawn], [ring, [(800, 800), (1500, 1500)]]), ring)


@pytest.mark.parametrize("hole", [30, 140])
def test_a_hole_in_a_path_is_passed_and_never_drawn(hole):
    west, east = [(0, 0), (1000, 0)], [(1000 + hole, 0), (2000, 0)]
    # Without a way over the hole, the drawing would have to follow this one.
    around = [(800, 0), (800, 200), (1500, 200), (1500, 0)]
    got = found([[(0, 30), (2000, 30)]], [west, east, around])
    assert same(got, west, east)


@pytest.mark.parametrize("gap", [0.2, 8])
def test_a_gap_at_a_junction_is_passed_and_never_drawn(gap):
    trail = [[(0, 0), (1000, 0)], [(1000 + gap, 0), (2000, 0)], [(1500, gap), (1500, 800)]]
    got = found([[(0, 30), (2000, 30)], [(1500, 30), (1500, 800)]], trail)
    assert same(got, *trail) and got.intersection(shapely.Point(1000 + gap / 2, 0).buffer(gap / 4)).is_empty


def test_a_real_path_goes_before_a_hole():
    """The first path ends 40 m from the last one, but another one leads there."""
    paths = [[(0, 0), (950, 0)], [(950, 0), (950, 50), (1040, 50), (1040, 0)], [(1040, 0), (2000, 0)]]
    got = found([[(0, 20), (2000, 20)]], [*paths, [(950, 0), (1000, 0)]])
    assert shapely.union_all(lines(*paths)).difference(got.buffer(0.2)).length < 1


def test_a_side_path_is_not_followed_and_back():
    trail = [(0, 0), (1000, 0), (2000, 0)]
    assert same(found([[(0, 60), (2000, 60)]], [trail, [(1000, 0), (1000, 45)]]), trail)


def test_nothing_is_made_up_where_no_path_is():
    assert found([[(0, 0), (1000, 0)]], [[(0, 400), (1000, 400)]]).is_empty
    assert found([[(0, 0), (1000, 0)]], [[(0, 9000), (1000, 9000)]]).is_empty
    trail = [(0, 0), (1000, 0)]
    assert same(found([[(0, 30), (4000, 30)]], [trail]), trail)
