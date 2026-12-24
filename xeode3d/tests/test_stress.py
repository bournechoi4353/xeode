"""Loading a part. The solver is held against problems whose answer is known on paper."""
import json
import os
import time

import numpy as np
import psutil
import pytest
from conftest import WINDOWS

from xeode3d import box, cylinder, stress, tetra
from xeode3d.cli import main
from xeode3d.errors import ProjectError
from xeode3d.materials import MATERIALS
from xeode3d.mesh import Surface
from xeode3d.picks import again, pick, remember
from xeode3d.runner import JobError
from xeode3d.testing import holds, number, ok, rough, stress_rows, times
from xeode3d.tokens import count
from xeode3d.trials import Trials


@pytest.fixture
def bent(tmp_path):
    """Loads a shape in this process, which is quicker. fix and push: faces by name."""
    import build123d as bd

    def load(shape, fix, push, stiffness=2680, squeeze=.35, up=(0, 0, 1)):
        mesh = shape.drawn()
        bd.export_step(shape.raw, tmp_path / "part.step")
        held = [f for word in fix for f in pick(mesh, "it", word).faces]
        pushed = [(pick(mesh, "it", word).faces, force) for word, force in push.items()]
        return stress.bend(tmp_path, shape.raw.volume, shape.raw.area, mesh, stress.Load(held, pushed), stiffness, squeeze, up)
    return load


def tip(length, width, height, force, stiffness, squeeze):
    """How far the end of a beam goes that is held at the other end, from bending and from shear (Timoshenko)."""
    inertia, shear = width * height ** 3 / 12, stiffness / (2 * (1 + squeeze))
    kappa = 10 * (1 + squeeze) / (12 + 11 * squeeze)
    return force * length ** 3 / (3 * stiffness * inertia) + force * length / (kappa * shear * width * height)


def test_a_beam_bends_as_far_as_theory_says(project):
    """The acceptance check of the stress milestone, through everything a real test goes through."""
    project.write('from xeode3d import *\npart("beam", box(100, 10, 10), material="PLA")\n')
    found = Trials(project).run(Trials(project).settled({"part": "beam", "fix": ["left"], "push": {"right": [0, 0, -10]}}), project.current())
    m = MATERIALS["PLA"]
    assert found["bend"]["most"] == pytest.approx(tip(100, 10, 10, 10, m.stiffness, m.squeeze), rel=.05)
    assert found["bend"]["at"][0] == 50 and found["change"] < .05
    in_theory = 10 * 100 * 5 / (10 * 10 ** 3 / 12)  # force x length x half the height / inertia
    assert found["stress"]["most"] == pytest.approx(in_theory, rel=.1)
    assert holds(found) == (pytest.approx(m.strength / found["stress"]["most"]), "material")


@pytest.mark.parametrize("length, width, height, material, push", [(120, 30, 6, "STEEL", (0, 0, 50)), (60, 6, 20, "PETG", (0, 0, -25)), (300, 12, 25, "ALUMINUM", (0, 0, -100))])
def test_other_beams(bent, length, width, height, material, push):
    m = MATERIALS[material]
    found = bent(box(length, width, height), ["left"], {"right": push}, m.stiffness, m.squeeze)
    assert np.linalg.norm(found.moved, axis=1).max() == pytest.approx(tip(length, width, height, abs(push[2]), m.stiffness, m.squeeze), rel=.05)


def test_the_same_question_gets_the_same_answer(bent):
    one, two = (bent(box(40, 20, 8).hole(6), ["left"], {"right": (0, 0, -30)}) for _ in range(2))
    assert (one.stress == two.stress).all() and (one.moved == two.moved).all()


def test_a_hole_doubles_the_stress_and_more(bent):
    """A plate 40 wide with an 8 mm hole. Heywood's formula gives the peak at the side of the hole."""
    found = bent(box(100, 40, 4).hole(8), ["left"], {"right": (1000, 0, 0)})
    away = found.grid.points[:, 0] > -30  # from the held end
    ratio = 2 + (1 - 8 / 40) ** 3
    assert (found.mises * away).max() == pytest.approx(ratio * 1000 / ((40 - 8) * 4), rel=.04)
    x, y, _ = found.grid.points[(found.mises * away).argmax()]
    assert abs(x) < .5 and abs(y) == pytest.approx(4, abs=.1)


def test_a_bar_that_is_pulled(bent):
    """The same stress everywhere but near the held end, a stretch in proportion, and all of it across the layers."""
    found = bent(box(10, 20, 80), ["bottom"], {"top": -400}, 2000, .3)
    middle = np.abs(found.grid.points[:, 2] - 45) < 15
    assert found.mises[middle] == pytest.approx(2, rel=.01) and found.pull((0, 0, 1))[middle] == pytest.approx(2, rel=.01)
    assert found.pull((1, 0, 0))[middle].max() < .02
    assert np.linalg.norm(found.moved, axis=1).max() == pytest.approx(2 / 2000 * 80, rel=.03)


@pytest.mark.parametrize("shape, true", [(lambda: box(10, 10, 60), 3), (lambda: cylinder(d=20, h=60), 300 / (100 * np.pi)), (lambda: box(60, 60, 1.2), 300 / 3600)])
def test_what_holds_a_part_adds_no_stress_to_it(bent, shape, true):
    """At the edge of a hold that can't give, the stress has no limit, which says nothing about the part. The last one is all beside its hold."""
    found = bent(shape(), ["bottom"], {"top": -300}).mises.max()
    assert found == pytest.approx(true, rel=.12) or shape().size[2] < 2 and found == pytest.approx(true, rel=.6)


def test_the_equations_are_the_library_s_own(bent, monkeypatch):
    """Ours are put together in another way, to need less time and memory."""
    monkeypatch.setattr(stress, "COUNTS", (1500,))
    from skfem import Basis, ElementTetP2, ElementVector, MeshTet
    from skfem.models.elasticity import lame_parameters, linear_elasticity
    found = bent(cylinder(d=20, h=15), ["bottom"], {"top": (5, 0, 0)}, 1000, .4)
    body = stress.Body(found.grid, 1000, .4)
    mesh = MeshTet(np.ascontiguousarray(found.grid.points.T), np.ascontiguousarray(found.grid.cells.T))
    basis = Basis(mesh, ElementVector(ElementTetP2()), intorder=2)
    theirs = linear_elasticity(*lame_parameters(1000, .4)).assemble(basis)
    places = Basis(mesh, ElementTetP2(), intorder=2).doflocs.T
    for field in (lambda p: np.column_stack([p[:, 0] * p[:, 1], p[:, 2] ** 2, np.sin(p[:, 0])]), lambda p: np.column_stack([p[:, 1], -p[:, 0], 0 * p[:, 0]])):
        mine, x = field(places).ravel(), np.zeros(basis.N)
        for i in range(3):  # the library numbers its unknowns in another order
            some = np.unique(np.concatenate([basis.nodal_dofs[i], basis.edge_dofs[i]]))
            x[some] = field(basis.doflocs[:, some].T)[:, i]
        assert mine @ (body.matrix @ mine) == pytest.approx(x @ (theirs @ x), rel=1e-9, abs=1e-6)
    turn = np.column_stack([places[:, 1], -places[:, 0], 0 * places[:, 0]]).ravel()
    assert np.abs(body.matrix @ turn).max() < 1e-6 * np.abs(body.matrix.data).max()  # a part that only turns isn't loaded


def test_sharp_inner_corners_are_named(project):
    """The same angle twice, once with a fillet."""
    project.write("""from xeode3d import *
arm = polygon([(0, 0), (60, 0), (60, 8), (8, 8), (8, 60), (0, 60)], 20)
part("sharp", arm)
part("smooth", (arm + (box(6, 6, 20).move(11, 11) - cylinder(d=12, h=20).move(14, 14))).move(100))
""")
    report, trials = project.current(), Trials(project)
    one = trials.run(trials.settled({"part": "sharp", "fix": ["back"], "push": {"right": [0, -60, 0]}}), report)
    two = trials.run(trials.settled({"part": "smooth", "fix": ["back"], "push": {"right": [0, -60, 0]}}), report)
    assert one["stress"]["corner"] and one["stress"]["at"][:2] == pytest.approx([8, 8], abs=.6) and not two["stress"]["corner"]
    assert one["stress"]["most"] > two["stress"]["most"]
    assert any("a fillet there helps" in row for row in stress_rows(one | {"wanted": 9})) and not any("fillet" in row for row in stress_rows(two | {"wanted": 9}))


def test_layers_split_first(project):
    """The same bar, pulled along its layers and across them."""
    project.write('from xeode3d import *\npart("bar", box(10, 10, 60), material="PA")\n')
    report, trials = project.current(), Trials(project)
    test = {"part": "bar", "fix": ["bottom"], "push": {"top": -300}, "factor": 5}
    standing, lying = (trials.run(trials.settled(test | {"up": up}), report) for up in "zx")
    m = MATERIALS["PA"]
    assert holds(standing) == (pytest.approx(m.across / 3, rel=.12), "layers") and holds(lying)[1] == "material"  # near the held end, which can't get thinner, they slide a little too
    assert not ok(standing) and ok(lying)
    rows = stress_rows(standing)
    assert "300 N pulling out on top face" in rows[0] and rows[1].startswith("TOO WEAK: safety factor ") and "printed with z up" in rows[1]
    assert "printed with x up, its safety factor would be" in rows[1] or "printed with y up, its safety factor would be" in rows[1]
    (project.root / "design.json").write_text(json.dumps(project.settings | {"process": "sls"}))
    assert holds(trials.run(trials.settled(test), project.current()))[1] == "material"  # sintered nylon has no weak layers


ROUND = """from xeode3d import *
body = box(40, 30, 20, round=4).hole(5, "top", at=[(-10, 0), (10, 0)]).hole(3, "front", at=(0, 0))
part("body", body.fillet(2, "top"))
part("ball", sphere(d=12).move(60))
"""


def test_every_face_is_found_again_in_the_mesh(tmp_path):
    """gmsh and the design number their faces by themselves, and a load on the wrong one would be a wrong answer."""
    import build123d as bd

    from xeode3d import tube
    for i, shape in enumerate((box(40, 30, 20, round=4).fillet(2, "top").hole(5, "top", at=[(-10, 0), (10, 0)]), tube(od=30, id=24, h=20).cutout(8, 6, "front"), box(60, 40, 30).hollow(2))):
        mesh, folder = shape.drawn(), tmp_path / str(i)
        folder.mkdir()
        bd.export_step(shape.raw, folder / "part.step")
        filled, _ = tetra.fill(folder, shape.raw.volume, shape.raw.area, 8000)
        face = tetra.matched(filled, mesh)
        assert (face >= 0).all()
        size = np.linalg.norm(filled.outward(), axis=1) / 2
        corner = mesh.points[mesh.triangles].astype(float)
        area = np.linalg.norm(np.cross(corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0]), axis=1) / 2
        for number in range(len(mesh.faces) - 1):
            assert size[face == number].sum() == pytest.approx(area[mesh.faces[number]:mesh.faces[number + 1]].sum(), rel=.05), number
        assert filled.volume == pytest.approx(shape.raw.volume, rel=.02)


def test_faces_by_name(project):
    project.write(ROUND)
    from xeode3d.mesh import Mesh
    report = project.current()
    mesh, ball = (Mesh.load((project.good / "mesh" / f"{id}.bin").read_bytes()) for id in ("body", "ball"))
    assert pick(mesh, "body", "bottom").about == "bottom face, flat, 40 x 30 mm" and pick(mesh, "body", "top").flat
    holes = pick(mesh, "body", "holes")
    assert holes.about == "3 holes, 3 and 5 mm across" or holes.about == "3 holes, 3, 5 mm across"
    assert not holes.flat and len(pick(mesh, "body", "hole:5").faces) == 2 and set(pick(mesh, "body", "hole:3").faces) < set(holes.faces)
    assert pick(mesh, "body", "0,-15,14").faces == pick(mesh, "body", "front").faces
    assert pick(mesh, "body", "left+right").faces == sorted(pick(mesh, "body", "left").faces + pick(mesh, "body", "right").faces)
    for word, said in {"hole:4": "no 4 mm hole; its holes are 3, 5 mm", "0,0,50": "nearest is", "20,-11,8": "meet; name a point inside", "lid": "doesn't name a face", "1,2": "doesn't name a face"}.items():
        with pytest.raises(ProjectError, match=said):
            pick(mesh, "body", word)
    with pytest.raises(ProjectError, match="ball has no flat face at its top"):
        pick(ball, "ball", "top")
    with pytest.raises(ProjectError, match="ball has no holes"):
        pick(ball, "ball", "holes")
    assert report["parts"][0]["id"] == "body"


def test_a_hole_that_was_split_is_one_hole():
    """CAD programs often store a hole as two halves. A click on one of them means all of it."""
    import build123d as bd

    from xeode3d import faces
    from xeode3d.picks import named
    from xeode3d.shapes import Shape
    half = lambda x: bd.Pos(x, 0, 0) * bd.Box(20, 30, 10) - bd.Cylinder(4, 40) - bd.Pos(12, 8, 0) * bd.Cylinder(1.5, 40)
    with bd.SkipClean():
        mesh = Shape(half(-10).fuse(half(10))).drawn()
    pieces = [f for f in range(len(mesh.faces) - 1) if faces.describe(mesh, f)["kind"] == "round"]
    assert len(pieces) > 1 and pick(mesh, "plate", "hole:8").faces == pieces
    for face in pieces:
        assert faces.whole(mesh, face) == (pieces, {"about": "hole, 8 mm across, 10 mm long", "kind": "hole", "diameter": 8})
        assert named(mesh, "plate", face) == ("hole:8", "")
    for seam in ("0,4,1", "0,-4,1", "4,0,1"):
        assert pick(mesh, "plate", seam).faces == pieces
    assert not set(pick(mesh, "plate", "hole:3").faces) & set(pieces)


@pytest.mark.parametrize("test, said", [
    ({"part": "body"}, "say what holds body and what pushes on it, such as --fix holes"),
    ({"part": "body", "fix": ["bottom"], "push": {"bottom": 5}}, "bottom is held as well as pushed"),
    ({"part": "body", "fix": ["bottom"], "push": {"hole:3": 5}}, "hole:3 isn't flat, so say which way the force goes, such as hole:3=0,0,-5"),
    ({"part": "body", "fix": ["bottom"], "push": {"top": 5}, "material": "cheese"}, "unknown material 'cheese'"),
    ({"part": "nobody", "fix": ["bottom"], "push": {"top": 5}}, "no part called nobody"),
    ({"part": "body", "fix": ["selected"], "push": {"top": 5}}, "nothing is selected on body"),
    ({"part": "body", "fix": ["comment:7"], "push": {"top": 5}}, "there is no comment 7 on body"),
    ({"part": "body", "fix": "top", "push": {}}, "fix should be a list of faces"),
    ({"part": "body", "fix": [], "push": {"top": [0, 0, 0]}}, "push should be faces with newtons"),
    ({"part": "body", "speed": 3}, "a test has no 'speed'"), ({}, 'a test is about a "part", a "joint", a pair of "gears" or a "bearing"'), ({"joint": "x"}, "no joint called x")])
def test_what_a_test_cannot_be(project, test, said):
    project.write(ROUND)
    trials = Trials(project)
    with pytest.raises(ProjectError) as e:
        trials.run(trials.settled(test), project.current())
    assert said in str(e.value)


def test_what_cannot_be_loaded(project):
    from pathlib import Path
    project.write("""from xeode3d import *
part("two", box(5, 5, 5) + box(5, 5, 5).move(9))
part("mesh", imported("spacer").move(50))
""")
    project.library.add(Path(__file__).parent / "files" / "spacer.stl")
    trials, load = Trials(project), {"fix": ["bottom"], "push": {"top": 5}}
    with pytest.raises(ProjectError, match="two is 2 separate pieces"):
        trials.run(trials.settled(load | {"part": "two"}), project.current())
    with pytest.raises(JobError, match="needs exact faces, and mesh is a mesh"):
        trials.run(trials.settled(load | {"part": "mesh"}), project.current())


HOOK = """from xeode3d import *
W = param("width", 12, min=5, max=40)
part("hook", box(40, W, 6).hole(4, "top", at=(-14, 0)), material="PETG")
part("other", box(5, 5, param("tall", 5)).move(60))
"""


def run(project, capsys, *args):
    code = main(["-C", str(project.root), *args])
    return code, capsys.readouterr().out.strip()


def test_saved_tests_run_again_when_the_part_changes(project, capsys, monkeypatch):
    project.write(HOOK)
    run(project, capsys, "build")
    code, said = run(project, capsys, "test", "hook", "--fix", "hole:4", "--push", "right=0,0,-20", "--as", "bag")
    assert code == 0 and "OK: safety factor" in said and said.endswith("saved as tests/bag.json")
    assert json.loads((project.root / "tests" / "bag.json").read_text())["push"] == {"right": [0, 0, -20]}
    jobs, real = [], project.run
    monkeypatch.setattr(type(project), "run", lambda self, job, *a, **k: jobs.append(job["do"]) or real(job, *a, **k))
    (project.root / "params.json").write_text('{"width": 12, "tall": 9}')
    code, said = run(project, capsys, "build")
    assert "saved tests that pass: bag" in said and jobs == ["build"]  # the hook is the same, so the answer is too
    (project.root / "params.json").write_text('{"width": 5, "tall": 9}')
    code, said = run(project, capsys, "build")
    assert jobs == ["build", "build", "stress"] and code == 0 and "TEST bag: TOO WEAK, safety factor" in said
    code, said = run(project, capsys, "test")
    assert code == 1 and "TEST bag: TOO WEAK" in said and "an estimate, not proof" in said and len(jobs) == 3
    code, said = run(project, capsys, "test", "bag", "--material", "steel")
    assert code == 0 and "hook in steel" in said and "S235" in said
    project.write(HOOK.replace(".hole(4", ".hole(3").replace("at=(-14, 0)", "at=(9, 0)"))
    code, said = run(project, capsys, "build")
    assert "TEST bag can't run: hook has no 4 mm hole; its holes are 3 mm" in said
    assert run(project, capsys, "test", "bag", "--forget") == (0, "forgot bag") and not (project.root / "tests" / "bag.json").exists()


def tray(w, d, h, bore=8, aside=5):
    """An open box with a ledge at its front, a hole in its right wall and four posts with holes."""
    posts = [cylinder(d=8, h=10).hole(3).move(x * 30, y * 20, 2) for x in (-1, 1) for y in (-1, 1)]
    shell = box(w, d, h) - box(w - 4, d - 4, h).move(z=2) - cylinder(d=bore, h=10).rotate(y=90).move(w / 2 - 5, aside, h / 2 - 5)
    return sum(posts, shell + box(14, 3, 4).move(y=-d / 2 - 1, z=h - 20))


@pytest.mark.parametrize("word, now", [
    ("0,-33,10", "0,-40.5,10"),  # inside of the front wall
    ("0,-37.5,22", "0,-45,27"),  # a ledge that hangs from the rim
    ("20,0,2", "20,0,2"),  # the floor stays where it is
    ("49,30,40", "61.5,37.5,45"),  # the rim
    ("hole:8", "hole:10"), ("49,1,20", "hole:10"),  # the one hole of this size, by its diameter and by a point on it
    ("hole:3", "hole:3"), ("bottom", "bottom"), ("holes", "holes")])
def test_a_face_is_found_again_when_the_sizes_change(word, now):
    before, after = tray(100, 70, 40).drawn(), tray(125, 85, 45, 10).drawn()
    was = remember(before, "tray", word)
    if word in ("bottom", "holes"):
        assert was == {}
        return
    assert again(before, "tray", word, was) == word
    place = again(after, "tray", word, was)
    near = lambda text: [float(v) for v in text.split(",")] if "," in text else text
    assert near(place) == (pytest.approx(near(now), abs=.02) if "," in now else now)
    pick(after, "tray", place)  # it names one face there
    assert again(after, "tray", place, remember(after, "tray", place)) == place


def test_one_hole_of_several_is_found_again():
    before, after = tray(100, 70, 40).drawn(), tray(125, 85, 45).drawn()
    wall = f"{30 - 1.5 * np.cos(.4):.3f},{20 + 1.5 * np.sin(.4):.3f},8"  # of the post at the right, behind
    word = again(after, "tray", wall, remember(before, "tray", wall))
    assert word.count(",") == 2 and pick(after, "tray", word).about == "hole, 3 mm across, 10 mm long"
    assert np.hypot(*(np.array([float(v) for v in word.split(",")])[:2] - (30, 20))) == pytest.approx(1.5, abs=.05)


def drilled(*sizes, wide=60):
    """A plate with a hole of each size near its corners."""
    spots = [(-22, -12), (22, -12), (22, 12), (-22, 12)]
    return (box(wide, 40, 6) - sum((cylinder(d=d, h=20).move(x, y, -5) for d, (x, y) in zip(sizes, spots)), cylinder(d=1, h=20).move(z=-5))).drawn()


def test_a_hole_is_known_by_its_place_and_not_only_by_its_size():
    before = drilled(4.5, 6, 6, 6)
    was = remember(before, "plate", "hole:4.5")
    assert again(before, "plate", "hole:4.5", was) == "hole:4.5"
    assert again(drilled(6, 4.5, 6, 6), "plate", "hole:4.5", was) == "hole:6"  # another hole has its size now
    assert again(drilled(8, 4.5, 6, 6, wide=80), "plate", "hole:4.5", was) == "hole:8"
    assert again(drilled(6, 6, 6, 6, wide=80), "plate", "hole:4.5", was) == "hole:6"
    was = remember(before, "plate", "hole:6")
    assert len(was["middle"]) == 9 and again(before, "plate", "hole:6", was) == "hole:6"
    assert again(drilled(4.5, 6, 8, 6), "plate", "hole:6", was) == "hole:6+hole:8"  # one of them has changed
    assert again(drilled(4.5, 5, 5, 5), "plate", "hole:6", was) == "hole:5"
    assert again(drilled(6, 5, 5, 5), "plate", "hole:6", was) == "hole:5"
    assert again(drilled(4.5), "plate", "hole:6", was) == "hole:6"  # they are gone, and running the test says so
    wall = f"{-22 + 2.25 * np.cos(.4):.3f},{-12 + 2.25 * np.sin(.4):.3f},3"
    was = remember(before, "plate", wall)
    assert again(before, "plate", wall, was) == wall
    assert again(drilled(9, 4.5, 6, 6), "plate", wall, was) == "hole:9"


def test_a_face_that_is_still_there_is_not_looked_for_elsewhere():
    """Something new at one side makes the part bigger, but the face of the test has not moved."""
    plate = box(100, 60, 5)
    hooked = plate + box(30, 20, 5).move(x=60)
    for word in ("20,10,5", "40,30,2", "-50,0,2"):
        assert again(hooked.drawn(), "it", word, remember(plate.drawn(), "it", word)) == word
    gone = tray(125, 85, 45) - box(16, 3, 60).move(y=-44)  # the ledge was cut off, and the front wall behind it is no ledge
    was = remember(tray(100, 70, 40).drawn(), "tray", "0,-37.5,22")
    assert again(gone.drawn(), "tray", "0,-37.5,22", was) == "0,-37.5,22"
    with pytest.raises(ProjectError, match="no face of tray is at"):
        pick(gone.drawn(), "tray", "0,-37.5,22")


def test_saved_tests_survive_a_change_of_size(project, capsys):
    project.write("""from xeode3d import *
W, H, D = param("width", 40, min=20, max=80), param("tall", 30, min=20, max=60), param("bore", 6, min=3, max=9)
part("bracket", box(W, 30, 5) + box(W, 5, H).move(y=12.5) - cylinder(d=D, h=9).move(x=W / 2 - 8, y=-6), material="PETG")
""")
    run(project, capsys, "build")
    assert run(project, capsys, "test", "bracket", "--fix", "bottom", "--push", "0,10,20=30", "--as", "lean")[0] == 0
    assert run(project, capsys, "test", "bracket", "--fix", "0,15,20", "--push", "hole:6=0,0,-20", "--as", "hang")[0] == 0
    saved = json.loads((project.root / "tests" / "lean.json").read_text())
    assert saved["was"] == {"0,10,20": {"box": [-20, -15, 0, 20, 15, 30], "way": [0, -1, 0], "size": 1000}}
    (project.root / "params.json").write_text('{"width": 60, "tall": 22, "bore": 8}')
    code, said = run(project, capsys, "build")
    assert code == 0 and "saved tests that pass: hang, lean" in said and said.count("again after the change of size: hang") == 1 and "can't run" not in said
    code, said = run(project, capsys, "test", "hang")
    assert code == 0 and "hole, 8 mm across" in said
    assert run(project, capsys, "test", "hang", "--as", "hang")[0] == 0  # kept as it is now
    saved = json.loads((project.root / "tests" / "hang.json").read_text())
    assert [*saved["push"]] == ["hole:8"] and saved["was"]["hole:8"]["box"] == [-30, -15, 0, 30, 15, 22]
    (project.root / "tests" / "hang.json").write_text(json.dumps(saved | {"was": {"hole:8": [1, 2]}}))
    assert run(project, capsys, "test")[1] == "FAILED: tests/hang.json: was should be left as it was saved, or left out"


def test_numbers_keep_their_zeros():
    assert [number(v, d) for v, d in ((40, 0), (100, 0), (100, 1), (2.50, 2), (-.01, 1), (0, 0))] == ["40", "100", "100", "2.5", "0", "0"]
    assert [times(v) for v in (1.25, 20.2, 9.96, 120)] == ["1.2", "20", "10", "over 100"]
    assert [times(v, 2) for v in (1.8, 1.96, 1.9999, 2, 2.04)] == ["1.8", "1.96", "1.99", "2", "2"]  # what isn't enough never looks as if it were
    assert [rough(v) for v in (.0342, 3.42, 34.2, 153, 1530, 0)] == ["0.034", "3.4", "34", "150", "1500", "0"]


def test_answers_are_short(project, capsys):
    project.write(HOOK)
    said = run(project, capsys, "test", "hook", "--fix", "hole:4", "--push", "right=0,0,-40", "--picture")[1]
    assert count(said) < 300 and "TOO WEAK" in said and said.splitlines()[-1] == f"picture: {project.root / 'look.png'}"
    from PIL import Image
    pixels = np.asarray(Image.open(project.root / "look.png").convert("RGB")).reshape(-1, 3).astype(int)
    assert (np.abs(pixels - (0x8f, 0x1a, 0x1c)).sum(axis=1) < 40).sum() > 20  # the hottest colour is on it
    said = run(project, capsys, "test", "hook")[1]
    assert count(said) < 300 and "right: right face, flat, 12 x 6 mm" in said and "hole:4: 1 of them" in said


def test_marks_of_the_user_become_places(project, capsys):
    """What is selected now will be something else tomorrow, so a saved test keeps the place."""
    from xeode3d.marks import Marks
    project.write(HOOK)
    project.current()
    marks = Marks(project)
    marks.save_look({"selected": [{"part": "hook", "about": "right face", "point": [20, 1.234567, 2]}, {"part": "other", "point": [60, 0, 5]}]})
    marks.add("a bag hangs here", {"part": "hook", "point": [-14, -2, 3]})
    trials = Trials(project)
    test = trials.settled({"part": "hook", "fix": ["comment:1"], "push": {"selected": [0, 0, -8]}})
    assert test["fix"] == ["-14,-2,3"] and test["push"] == {"20,1.23,2": [0, 0, -8]}
    assert run(project, capsys, "test", "hook", "--fix", "comment:1", "--push", "selected=0,0,-8")[0] == 0


def test_a_saved_test_that_is_damaged_says_so(project, capsys):
    project.write(HOOK)
    (project.root / "tests").mkdir()
    (project.root / "tests" / "odd.json").write_text('{"part": "hook", "fix": [1]}')
    code, said = run(project, capsys, "test")
    assert code == 1 and said == "FAILED: tests/odd.json: fix should be a list of faces"


def test_the_surface_file(project):
    project.write(HOOK)
    trials = Trials(project)
    found = trials.run(trials.settled({"part": "hook", "fix": ["left"], "push": {"right": [0, 0, -8]}}), project.current())
    skin = Surface.load(trials.surface(found["key"]))
    assert skin.stress.max() == pytest.approx(found["stress"]["most"], rel=1e-5) and np.linalg.norm(skin.moved, axis=1).max() == pytest.approx(found["bend"]["most"], rel=1e-5)
    assert np.ptp(skin.points, axis=0) == pytest.approx([40, 12, 6]) and skin.triangles.max() == len(skin.points) - 1


def test_without_gmsh(project, monkeypatch, capsys):
    """An install can lose it. Then everything else must still work, and the answer must say how to get it."""
    monkeypatch.setattr("xeode3d.trials.program", lambda: None)
    project.write(HOOK)
    code, said = run(project, capsys, "test", "hook", "--fix", "left", "--push", "right=5")
    assert code == 1 and "gmsh" in said and "Install xeode again" in said


def fillers(folder):
    """The gmsh programs that work in this folder."""
    return [p.pid for p in psutil.process_iter(["cmdline"]) if "part.geo" in (p.info["cmdline"] or ()) and os.path.realpath(p.cwd()) == str(folder)]


def test_gmsh_is_stopped_with_its_worker(project):
    project.write('from xeode3d import *\npart("sieve", box(80, 80, 6) - cylinder(d=5, h=6).at_each(grid(6, 6, 12, 12)))\n')
    trials, report, seconds = Trials(project), project.current(), 40 if WINDOWS else 6  # there it takes longer until gmsh runs
    job, _, _ = trials._stress(trials.settled({"part": "sieve", "fix": ["left"], "push": {"right": 5}}), report)
    seen = []

    def freeze(out):
        for pid in fillers(out.parent):
            psutil.Process(pid).suspend()  # so that it never gets done
            seen.append(pid)
    with pytest.raises(JobError, match=f"stopped after {seconds} seconds"):
        with project.run(job, freeze, timeout=seconds):
            pass
    assert seen
    time.sleep(.3)
    assert not any(psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE for pid in set(seen))


def test_the_memory_of_gmsh_counts_too(project):
    project.write('from xeode3d import *\npart("block", box(50, 50, 50))\n')
    trials, report = Trials(project), project.current()
    job, _, _ = trials._stress(trials.settled({"part": "block", "fix": ["left"], "push": {"right": 5}}), report)
    with project.run(job) as (result, _):
        assert result["peak"] > 3e8
    with pytest.raises(JobError, match="memory limit"):
        with project.run(job, memory=1.5e8):
            pass


# -- holes that hold a part, or are pushed

def strap(width, *holes):
    return box(60, width, 4) - sum((cylinder(d=5, h=20).move(x, y, -5) for x, y in holes[1:]), cylinder(d=5, h=20).move(*holes[0], -5))


@pytest.mark.parametrize("width", [10, 14, 20, 30])
def test_a_strap_tears_beside_its_hole(bent, width):
    """Pulled at one end, it hangs on a screw. Pilkey gives how many times the mean stress beside the hole it gets there, from a pin that fits closely,
    for a hole of .15 to .75 of the width that is at least one width away from the end. Seen from the screw it is the same load."""
    long, mean, d = 60 + 2 * width, 500 / ((width - 5) * 4), 5 / width
    at = width - long / 2
    shape = box(long, width, 4) - cylinder(d=5, h=20).move(at, 0, -5)
    book = mean * (12.882 - 52.714 * d + 89.762 * d ** 2 - 51.667 * d ** 3)
    held, pushed = bent(shape, ["hole:5"], {"right": (500, 0, 0)}), bent(shape, ["right"], {"hole:5": (-500, 0, 0)})
    for found in (held, pushed):
        beside = found.mises * (np.abs(found.grid.points[:, 0] - at) < 1.2)
        assert beside.max() == pytest.approx(book, rel=.12) and abs(found.grid.points[beside.argmax()][1]) == pytest.approx(2.5, abs=.3)
        if width < 20:  # where a wide strap is pressed it has more to bear than beside the hole
            assert beside.max() == (found.mises * (found.grid.points[:, 0] < 0)).max()


def test_two_screws_press_each_its_own_way(bent):
    """The end is pushed sideways, so that one screw pulls and the other pushes. Its thinnest place is between the holes and the edge."""
    found = bent(strap(30, (-22, 8), (-22, -8)), ["hole:5"], {"right": (0, 60, 0)})
    x, y, _ = found.grid.points[found.mises.argmax()]
    assert abs(x + 22) < 2 and abs(y) > 8


def test_a_plate_that_is_screwed_down_is_held_all_round(bent, monkeypatch):
    """Its end is pushed down: the screws clamp it, and none of them presses on one side."""
    seen, real = [], stress.Load.press
    monkeypatch.setattr(stress.Load, "press", lambda *a: seen.append(real(*a)) or seen[-1])
    found = bent(strap(30, (-22, 8), (-22, -8)), ["hole:5"], {"right": (0, 0, -60)})
    assert seen and not any(seen)
    assert found.mises.max() == pytest.approx(60 * 52 / (20 * 4 ** 2 / 6), rel=.25)  # what is left between the holes bends


def test_a_pin_presses_on_the_half_in_its_way():
    angle = np.radians(np.arange(5, 360, 10))
    outward = np.column_stack([-np.cos(angle), -np.sin(angle), 0 * angle]) * np.where(angle < 3, 1, 2)[:, None]  # the wall of a hole, with triangles of two sizes
    push = np.array([30, 40, 7.])
    pull = stress._pin(outward, push, np.array([0, 0, 1.]))
    assert pull.sum(axis=0) == pytest.approx(push)
    behind = -outward @ push < 0
    assert np.abs(pull[behind, :2]).max() < 1e-9 and (pull[behind, 2] > 0).all()  # what goes along the hole is spread all round
    hardest = np.linalg.norm(pull[:, :2], axis=1) / np.linalg.norm(outward, axis=1)
    assert np.degrees(angle[hardest.argmax()]) == pytest.approx(np.degrees(np.arctan2(40, 30)), abs=6)
    assert stress._pin(outward, np.array([0, 0, 5.]), np.array([0, 0, 1.])) == pytest.approx(np.linalg.norm(outward, axis=1)[:, None] / 54 * np.array([0, 0, 5]), rel=.2)


def test_layers_slide_along_each_other(bent):
    """A beam that is printed lying down. Half way along it and half way up nothing pulls at the layers, but they slide: by 1.5 times the mean (Jourawski)."""
    found = bent(box(80, 5, 10), ["left"], {"right": (0, 0, -60)})
    x, _, z = found.grid.points.T
    middle = (abs(x) < 10) & (abs(z - 5) < .8)
    assert found.pull((0, 0, 1))[middle].max() == pytest.approx(3 ** .5 * 1.5 * 60 / 50, rel=.06)
    assert (found.pull((1, 0, 0)) >= found.pull((0, 0, 1)).max()).any()  # standing up, bending would split it


@pytest.mark.parametrize("angle", [0, 30, 45, 90])
def test_layers_at_a_slant(angle):
    """A bar pulled with 10 N/mm2 along X, whose layers lie at a slant: part of that pulls them apart, and part slides them."""
    c, s = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    bar = stress.Bent(None, 1, np.zeros(2, bool), np.zeros((2, 3)), np.stack([np.diag([10., 0, 0]), np.diag([-10., 0, 0])]))
    pulled, pressed = bar.pull((c, 0, s))
    assert pulled == pytest.approx(10 * c * np.sqrt(c * c + 3 * s * s), abs=1e-9)
    assert pressed == pytest.approx(10 * np.sqrt(3) * c * s, abs=1e-9)  # what presses them together doesn't split them


def test_a_printed_part_of_a_metal_design_is_tested_with_its_layers(project):
    (project.root / "design.json").write_text(json.dumps(project.settings | {"process": "cnc", "material": "aluminum"}))
    project.write('from xeode3d import *\npart("post", box(10, 10, 60), material="PLA")\npart("bar", box(10, 10, 60).move(x=30))\n')
    report, trials = project.build(), Trials(project)
    post, bar = (trials.run(trials.settled({"part": id, "fix": ["bottom"], "push": {"top": [0, 0, 500]}, "up": "z"} if id == "post" else {"part": id, "fix": ["bottom"], "push": {"top": [0, 0, 500]}}), report) for id in ("post", "bar"))
    assert post["layered"] and holds(post) == (pytest.approx(MATERIALS["PLA"].across / post["pull"]["z"]["most"]), "layers") and not bar["layered"]
