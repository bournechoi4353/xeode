"""What is kept from one build to the next, and that nothing old is taken for what has changed."""
import json

import pytest

from xeode3d import box, cylinder, design, gear, ring, sphere
from xeode3d.keeping import Kept
from xeode3d.shapes import Shape, as_part

PAIR = """from xeode3d import *
base = part("base", box(60, 60, 6), "steel")
one = part("one", gear(20, 1, 6, bore="8 key").move(z=10), "steel")
two = part("two", gear(TEETH, 1, 6).mesh_with(one, angle=0), "steel")
post = part("post", cylinder(d=8, h=20).move(AT, 0, 0), "steel")
pivot("spin", base, one, at=one, axis="z")
pivot("other", base, two, at=two, axis="z")
gears("pair", one, two)
"""


def test_a_value_is_worked_out_once_and_forgotten_when_nobody_asks(tmp_path):
    asked = []
    ask = lambda kept, *key: kept.value(*key, make=lambda: asked.append(key) or list(key))
    builds = [tmp_path / str(i) for i in range(4)]
    for folder in builds:
        folder.mkdir()
    first = Kept(None, builds[0], "a")
    assert ask(first, "x", 1) == ask(first, "x", 1) == ["x", 1] and ask(first, "y", 2) and len(asked) == 2
    first.close()
    second = Kept(builds[0], builds[1], "a")
    assert ask(second, "x", 1) == ["x", 1] and len(asked) == 2
    second.close()
    third = Kept(builds[1], builds[2], "a")
    assert ask(third, "y", 2) and len(asked) == 3  # the second build didn't ask for it
    changed = Kept(builds[0], builds[3], "b")
    assert ask(changed, "x", 1) and len(asked) == 4  # xeode3d itself has changed


def test_a_damaged_file_is_not_used(tmp_path):
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "kept.json").write_text("{")
    assert Kept(tmp_path / "old", tmp_path, "a").value("x", make=lambda: 5) == 5


def test_a_gear_from_the_last_build_is_the_same_gear(tmp_path):
    design.start({"process": "cnc"}, {})
    plain = gear(24, 1.5, 8, bore="8 key")
    made = []
    for old, new in ((None, "a"), ("a", "b")):
        (tmp_path / new).mkdir()
        design.start({"process": "cnc"}, {}).kept = Kept(old and tmp_path / old, tmp_path / new, "x")
        made.append(gear(24, 1.5, h=8, bore="8 key"))
        assert len(list((tmp_path / new / "shapes").iterdir())) == 1
    design.start({}, {})
    assert made[0].stored() == made[1].stored() and made[0].mark() == made[1].mark() == plain.mark()
    for one in made:
        assert one.volume == pytest.approx(plain.volume) and one.anchors == plain.anchors and one.meta == plain.meta


def _turned_around(shape: Shape) -> Shape:
    """The same solid with its faces listed the other way around, as the kernel sometimes does by itself."""
    from nanocct.BRep import BRep_Builder
    from nanocct.TopoDS import TopoDS_Shell, TopoDS_Solid
    build, shell, solid = BRep_Builder(), TopoDS_Shell(), TopoDS_Solid()
    build.MakeShell(shell)
    for face in reversed(shape.raw.faces()):
        build.Add(shell, face.wrapped)
    shell.Closed(True)
    build.MakeSolid(solid)
    build.Add(solid, shell)
    return Shape(as_part(solid))


def test_the_mark_of_a_shape():
    plate = lambda start=0, d=3.0, deep=6: box(40, 40, 6).cut(cylinder(d=d, h=deep).move(z=6 - deep).at_each(ring(4, 25, start=start)))
    one = plate()
    other = _turned_around(one)
    assert other.volume == pytest.approx(one.volume) and other.stored() != one.stored() and other.mark() == one.mark() == plate().mark()
    marks = [s.mark() for s in (one, plate(start=45), plate(d=3.001), plate(deep=5), one.move(x=.001), box(40, 40, 6), sphere(d=8), sphere(d=8).move(z=1))]
    assert len(set(marks)) == len(marks)


def test_only_what_changed_is_worked_out_again(project):
    """Four builds, of which each has to say what a first one would."""
    kept = lambda: json.loads((project.good / "kept.json").read_text())["values"]
    write = lambda teeth, at: project.write(PAIR.replace("TEETH", str(teeth)).replace("AT", str(at)))
    write(40, 80)
    first, had = project.build(), kept()
    assert not first["overlaps"] and [(t["joint"], t["hits"]) for t in first["motion"]] == [("other", [])]  # the slower one of the two
    write(40, 3)  # now the post stands in the smaller gear
    second = project.build()
    assert {(o["a"], o["b"]) for o in second["overlaps"]} == {("base", "post"), ("one", "post")}
    assert set(had) & set(kept()) and set(kept()) - set(had)
    write(40, 80)
    third = project.build()
    write(41, 80)
    fourth = project.build()
    assert third["parts"] == first["parts"] and third["motion"] == first["motion"] and not third["overlaps"]
    assert [p["id"] for p, q in zip(first["parts"], fourth["parts"]) if p["hash"] != q["hash"]] == ["two"] and not fourth["overlaps"]
