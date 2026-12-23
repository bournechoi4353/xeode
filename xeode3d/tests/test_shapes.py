import math

import pytest

from xeode3d import box, corners, cylinder, design, grid, note, param, part, pipe, polygon, ring, slot, text, tube
from xeode3d.errors import DesignError


def near(a, b, off=1e-3):
    return all(abs(x - y) < off for x, y in zip(a, b))


def test_new_shapes_are_centred_and_sit_on_the_ground():
    for shape in (box(10, 20, 30), cylinder(d=10, h=30), tube(od=10, id=6, h=30), box(10, 10, 30, round=2)):
        assert near(shape.center[:2], (0, 0)) and abs(shape.bottom) < 1e-6 and abs(shape.top - 30) < 1e-6


def test_placement_in_words():
    base = box(60, 40, 4).move(x=5)
    assert near(box(10, 10, 3).on_top_of(base).bounds[0], (0, -5, 4))
    assert near(box(10, 10, 3).on_top_of(base, gap=1, center="").bounds[0], (-5, -5, 5))
    assert abs(box(10, 10, 3).left_of(base, gap=2).right - (base.left - 2)) < 1e-6
    assert abs(box(10, 10, 3).behind(base).front - base.back) < 1e-6
    assert abs(box(10, 10, 3).flush(base, "right", inset=2).right - (base.right - 2)) < 1e-6
    assert near(box(10, 10, 3).attach("bottom-left-front", base, "top-left-front").bounds[0], (-25, -20, 4))


@pytest.mark.parametrize("side,axis,sign", [("left", 0, -1), ("right", 0, 1), ("front", 1, -1), ("back", 1, 1), ("bottom", 2, -1), ("top", 2, 1)])
def test_standing_on_every_side_points_outward(side, axis, sign):
    cube = box(20, 20, 20)
    post = cylinder(d=4, h=7).on_side(cube, side, at=(1, 3))
    face = cube.bounds[sign > 0][axis]
    assert abs(post.bounds[sign < 0][axis] - face) < 1e-6 and abs(post.bounds[sign > 0][axis] - face - sign * 7) < 1e-6
    others = [post.center[i] - cube.center[i] for i in range(3) if i != axis]
    assert near(others, (1, 3))


@pytest.mark.parametrize("side", ["left", "right", "front", "back", "bottom", "top"])
def test_holes_go_through_from_every_side(side):
    cube = box(20, 20, 20)
    assert abs(cube.volume - cube.hole(4, side).volume - math.pi * 4 * 20) < .01
    assert abs(cube.volume - cube.hole(4, side, depth=5).volume - math.pi * 4 * 5) < .01
    # 6 across and 3 up, whichever way the side faces
    cut = cube - cube.cutout(6, 3, side, depth=2)
    axis = {"left": 0, "right": 0, "front": 1, "back": 1}.get(side, 2)
    assert near([s for i, s in enumerate(cut.size) if i != axis], (6, 3))


def test_a_hole_can_stop_after_the_first_wall():
    shell = box(60, 40, 20).hollow(2)
    assert abs(shell.volume - shell.hole(6, "front", depth="wall").volume - math.pi * 9 * 2) < .01


def test_hollow_keeps_the_outside_and_leaves_the_wall():
    shell = box(60, 40, 20).hollow(2)
    assert near(shell.size, (60, 40, 20)) and abs(shell.volume - (60 * 40 * 20 - 56 * 36 * 18)) < .01


def test_a_fillet_that_is_too_big_says_what_would_work():
    with pytest.raises(DesignError) as e:
        box(60, 40, 4).fillet(30)
    best = float(e.value.fix.split()[1])
    assert 1.5 < best <= 2
    box(60, 40, 4).fillet(best)


def test_a_cut_that_misses_is_reported():
    box(10, 10, 10).cut(box(5, 5, 5).move(x=50))
    assert "changes nothing" in design.current.notes[0]


def test_moves_carry_anchors():
    arm = box(40, 6, 6).with_anchor("tip", (20, 0, 3))
    assert near(arm.rotate(z=90, about=(0, 0, 0)).move(z=1).anchor("tip"), (0, 20, 4))
    assert near(arm.mirror("x").anchor("tip"), (-20, 0, 3))


def test_a_part_keeps_its_sides_when_details_are_added():
    base = part("base", box(60, 40, 4))
    base.add(cylinder(d=5, h=20))
    assert abs(base.top - 4) < 1e-6 and abs(base.shape.extent[1][2] - 20) < 1e-6
    assert abs(box(5, 5, 5).on_top_of(base).bottom - 4) < 1e-6


def test_other_shapes_have_the_right_size():
    assert near(slot(20, 6, 3).size, (20, 6, 3))
    assert near(polygon([(0, 0), (30, 0), (0, 20)], 5).size, (30, 20, 5))
    ramp = [(10, 0), (40, 0), (10, 20)]
    seen = polygon(ramp, 6, side="left")  # (y, z)
    assert near((seen.left, seen.right, seen.front, seen.back, seen.bottom, seen.top), (-3, 3, 10, 40, 0, 20))
    assert seen.raw.is_inside((0, 12, 15)) and not seen.raw.is_inside((0, 38, 15))
    seen = polygon(ramp, 6, side="front")  # (x, z)
    assert near((seen.left, seen.right, seen.front, seen.back, seen.bottom, seen.top), (10, 40, -3, 3, 0, 20))
    assert seen.raw.is_inside((12, 0, 15)) and not seen.raw.is_inside((38, 0, 15))
    with pytest.raises(DesignError, match="crosses itself"):
        polygon([(0, 0), (30, 20), (30, 0), (0, 20)], 5)
    assert abs(pipe([(0, 0, 0), (0, 0, 30)], d=6, inside=4).volume - math.pi * 5 * 30) < .01
    assert text("Hi", 10, 1).height == pytest.approx(1)
    assert len(corners((60, 40), 5)) == 4 and len(grid(3, 2, 10)) == 6 and len(ring(6, 40)) == 6


@pytest.mark.parametrize("make,word", [
    (lambda: cylinder(h=4), "diameter"), (lambda: box(0, 1, 1), "width"), (lambda: box(5, 5, 5).on_side(box(1, 1, 1), "up"), "side"),
    (lambda: box(10, 10, 10).hollow(6), "room"), (lambda: box(5, 5, 5) & box(5, 5, 5).move(x=9), "overlap"),
    (lambda: part("1st base", box(1, 1, 1)), "name"), (lambda: part("a", box(1, 1, 1), material="cheese"), "material"),
    (lambda: (part("a", box(1, 1, 1)), part("a", box(1, 1, 1))), "two parts")])
def test_mistakes_are_explained(make, word):
    with pytest.raises(DesignError, match=word):
        make()


def test_params_come_from_the_file_and_respect_limits():
    design.start({}, {"width": 80, "deep": 999, "lid": False})
    assert param("width", 60, min=30, max=120) == 80 and param("lid", True) is False and param("new", 5) == 5
    with pytest.raises(DesignError, match="above its maximum"):
        param("deep", 5, max=10)


def test_raw_build123d_shapes_are_accepted():
    import build123d as bd
    assert near(part("raw", bd.Box(1, 2, 3)).size, (1, 2, 3))
    with pytest.raises(DesignError, match="flat"):
        part("flat", bd.Rectangle(3, 4))


def test_notes_are_not_repeated():
    note("x")
    note("x")
    assert design.current.notes == ["x"]
