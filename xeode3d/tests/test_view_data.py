"""What the viewer shows that isn't the model itself: sketches, and names for the faces people click."""
import numpy as np
import pytest

from xeode3d import box, cylinder
from xeode3d.faces import describe, face_of
from xeode3d.mesh import make
from xeode3d.sketch import parse


def faces(shape):
    mesh = make(shape.raw)
    return [describe(mesh, i)["about"] for i in range(len(mesh.faces) - 1)]


def test_a_sketch_is_one_shape_a_line():
    shapes, problems = parse("# a stand\nbox base 84 90 5\nbox back 84 6 80 at 0 20 5 turn -15 0 0\n\nCylinder knob 20 10 turn 90 0 0 at 1 2 3  # late\ncone tip 10 0 5\nsphere ball 8")
    assert not problems and [s["kind"] for s in shapes] == ["box", "box", "cylinder", "cone", "sphere"]
    assert shapes[1] == {"kind": "box", "name": "back", "size": [84, 6, 80], "at": [0, 20, 5], "turn": [-15, 0, 0], "mass": 0}
    assert shapes[2]["at"] == [1, 2, 3] and shapes[2]["turn"] == [90, 0, 0]
    assert parse("box Left-arm 1 2 3")[0][0]["name"] == "left_arm"  # as a part of that name is called


@pytest.mark.parametrize("line", ["box a 1 2", "box a 1 2 x", "box 1 2 3", "box a 0 2 3", "box a -1 2 3", "cylinder a nan 3", "box a 1 2 3 at 1 2",
                                  "sphere a 1e99", "cone a 0 0 5", "pyramid a 1 2 3", "box"])
def test_a_line_that_cannot_be_read_is_named_and_the_rest_still_shows(line):
    shapes, problems = parse(f"box ok 1 2 3\n{line}\nbox fine 1 2 3")
    assert [s["name"] for s in shapes] == ["ok", "fine"] and len(problems) == 1 and "line 2" in problems[0]


def test_a_huge_sketch_is_cut():
    shapes, problems = parse("box a 1 2 3\n" * 500)
    assert len(shapes) == 60 and problems == ["only the first 60 shapes are shown"]


def test_faces_are_named_by_side_and_size():
    seen = faces(box(60, 40, 20))
    assert sorted(seen) == sorted(["top face, flat, 60 x 40 mm", "bottom face, flat, 60 x 40 mm", "front face, flat, 60 x 20 mm", "back face, flat, 60 x 20 mm",
                                   "left face, flat, 40 x 20 mm", "right face, flat, 40 x 20 mm"])


def test_holes_posts_and_rounded_edges_are_told_apart():
    assert "hole, 4.2 mm across, 5 mm long" in faces(box(30, 30, 5).hole(4.2))
    assert "round face, 12 mm across, 20 mm long" in faces(cylinder(d=12, h=20))
    assert "rounded edge, radius 3 mm" in faces(box(30, 30, 5, round=3))
    assert "rounded inside corner, radius 3 mm" in faces(box(30, 30, 9).cutout(16, 16, "top", round=3))
    assert any(f.startswith("hole, 6 mm across") for f in faces(box(30, 30, 30).rotate(z=30).cut(cylinder(d=6, h=90).rotate(x=90).move(z=-30, y=0))))


def test_a_sloped_face_says_how_steep_it_is():
    assert "sloped face, 30° from level, flat, 60 x 5 mm" in faces(box(60, 40, 5).rotate(x=60)) or "sloped face, 30° from level, flat, 60 x 40 mm" in faces(box(60, 40, 5).rotate(x=30))


def test_a_triangle_leads_to_its_face():
    mesh = make(box(10, 10, 10).raw)
    assert [face_of(mesh, t) for t in range(12)] == [i // 2 for i in range(12)]
    for bad in (-1, 12):
        with pytest.raises(IndexError):
            face_of(mesh, bad)
    with pytest.raises(IndexError):
        describe(mesh, 6)
    assert np.all(np.diff(mesh.faces.astype(int)) >= 0)
