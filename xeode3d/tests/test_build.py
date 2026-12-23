import json
import threading
from pathlib import Path

import build123d as bd
import pytest
import trimesh

from xeode3d import box, cylinder
from xeode3d.cli import main
from xeode3d.project import JobError, Project, ProjectError

LID = """
from xeode3d import project, part, param, box, hinge
W = param("width", 60, min=30, max=120)
base = part("base", box(W, 40, 4))
lid = part("lid", box(W, 40, 3).on_top_of(base))
"""


def test_a_box_with_a_lid_exports_files_that_reopen_at_the_right_size(project):
    project.write(LID)
    files = {f.name: f for f in project.export(["step", "stl"])[0]}
    assert set(files) == {"thing.step", "base.stl", "lid.stl"}
    step = bd.import_step(files["thing.step"])
    sizes = {c.label: tuple(round(v, 3) for v in c.bounding_box().size) for c in step.children}
    assert sizes == {"base": (60, 40, 4), "lid": (60, 40, 3)}
    assert round(step.bounding_box().max.Z, 3) == 7
    assert [round(v, 3) for v in trimesh.load_mesh(files["lid.stl"]).extents] == [60, 40, 3]


def test_the_example_in_the_spec_builds(project):
    report = project.write(LID + 'hinge("lid_hinge", base, lid, edge="back", range_deg=(0, 110), clearance=0.3)\nproject.export_parts(base, lid)\n').build()
    assert [p["id"] for p in report["parts"]] == ["base", "lid", "lid_hinge_pin"] and not report["overlaps"]
    assert report["joints"][0]["range"] == [0, 110]


def test_a_failed_build_keeps_the_last_good_one(project, capsys):
    good = project.write(LID).build()
    project.write(LID + "\nlid.shape = 1\nlid2 = part('lid2', box(W, 40, 3).fillet(30))\n")
    assert main(["-C", str(project.root), "build"]) == 1
    said = capsys.readouterr().out
    assert "part lid2: fillet 30 is too big" in said and "try: use 1.4 or less" in said and "unchanged" in said
    assert project.report()["fingerprint"] == good["fingerprint"] and len(list((project.good / "parts").iterdir())) == 2
    assert not list(project.cache.glob("new-*"))


@pytest.mark.parametrize("code,expected", [
    ("from xeode3d import *\nx = tube(3, 4, 5, 6)", ["line 2, x", "try: tube(od, id, h)"]),
    ("from xeode3d import box\npart('a', box(1, 1, 1))", ["line 2, part a", "add part to the import"]),
    ("from xeode3d import *\nbox(1, 1, 1", ["syntax error", "line 2"]),
    ("from xeode3d import *\nx = 1 / 0", ["ZeroDivisionError", "x = 1 / 0"]),
    ("from xeode3d import *\nbox(1, 1, 1)", ["makes no parts"])])
def test_errors_name_the_line_and_a_fix(project, capsys, code, expected):
    project.write(code)
    assert main(["-C", str(project.root), "build"]) == 1
    said = capsys.readouterr().out
    assert all(e in said for e in expected), said
    assert len(said) < 500


def test_faults_are_reported(project, capsys):
    project.write("from xeode3d import *\nprint('hello')\npart('a', box(10, 10, 10))\npart('b', box(10, 10, 10).move(x=8))\n"
                  "part('c', box(5, 5, 5).move(x=40) + box(5, 5, 5).move(x=60))\n")
    assert main(["-C", str(project.root), "build"]) == 0
    said = capsys.readouterr().out
    assert "OVERLAP a and b: 200 mm3 at (4, 0, 5)" in said and "FAULT c (line 5): it is 2 separate pieces" in said and "printed: hello" in said


def test_params_can_be_edited_and_new_defaults_take_effect(project):
    project.write(LID).build()
    path = project.root / "params.json"
    assert json.loads(path.read_text()) == {"width": 60}
    assert project.current().get("seconds") == project.report()["seconds"]  # nothing changed, so nothing was rebuilt
    project.write(LID.replace('"width", 60', '"width", 70'))
    assert project.build()["parts"][0]["size"][0] == 70 and json.loads(path.read_text()) == {"width": 70}
    path.write_text('{"width": 90}')
    report = project.build()
    assert report["parts"][0]["size"][0] == 90 and report["changed"] == ["base", "lid"]
    project.write(LID.replace('"width", 60', '"width", 50'))
    assert project.build()["parts"][0]["size"][0] == 90  # the user's own value stays


def test_materials_go_by_their_common_names(project):
    project.write("from xeode3d import *\n" + "".join(f"part('p{i}', box(10, 10, 10).move(x={i * 20}), material={m!r})\n" for i, m in enumerate(["Aluminium", "PLA+", "PA12-CF", "petg"])))
    assert [(p["material"], p["mass"]) for p in project.build()["parts"]] == [("Aluminium", 2.7), ("PLA+", 1.24), ("PA12-CF", 1.06), ("petg", 1.25)]
    project.write("from xeode3d import *\npart('p', box(1, 1, 1), material='cheese')")
    with pytest.raises(JobError, match="unknown material 'cheese'"):
        project.build()


@pytest.mark.parametrize("name,kind,density", [
    ("6061 aluminum", "ALUMINUM", 2.7), ("Carbon steel", "STEEL", 7.85), ("stainless steel", "STAINLESS", 8), ("rubber", "RUBBER", 1.24), ("Silicone rubber", "RUBBER", 1.24), ("Delrin", "POM", 1.41),
    ("carbon fiber", "CARBON", 1.52), ("carbon fibre PETG", "PETG", 1.25), ("PLA wood", "PLA", 1.21), ("polyurethane 90A", "URETHANE", 1.1), ("Baltic birch plywood", "WOOD", .6), ("phosphor bronze", "BRONZE", 8.93), ("PLA-CF", "PLA", 1.22), ("glue", "", 0)])
def test_what_a_material_is(name, kind, density):
    from xeode3d.materials import kind_of, material
    assert kind_of(name) == kind and (not kind or material(name).density == density)


def test_ordinary_names_are_made_to_fit(project):
    report = project.write("from xeode3d import *\nw = param('Lid width', 30)\npart('L Bracket', box(w, 9, 9))\n").build()
    assert report["parts"][0]["id"] == "l_bracket" and json.loads((project.root / "params.json").read_text()) == {"lid_width": 30}
    for bad in ("part('l-bracket', box(1, 1, 1))\npart('L bracket', box(1, 1, 1))", "part('2nd', box(1, 1, 1))", "part('--', box(1, 1, 1))", "part(5, box(1, 1, 1))"):
        project.write(f"from xeode3d import *\n{bad}\n")
        with pytest.raises(JobError, match="two parts called|can't be a part name"):
            project.build()


def test_hardware_with_ordinary_names_works_too(project):
    """Every function that names further parts after its own."""
    report = project.write("""from xeode3d import *
Base = part("Base", box(160, 90, 8), "aluminum")
Lid = part("Lid", box(160, 90, 4).move(z=40), "aluminum")
m = motor("NEO", Base, "NEO", at=(-40, 0), side="bottom")
pinion = part("Pinion 14T", gear(14, 1.25, 10, bore="8 key").on_shaft(m, up=10), "steel")
b = bearing("Main Bearing", Base, "FR8", at=(30, 0))
axle = part("Main Axle", shaft("1/2 in", 20).on_shaft(b), "steel")
standoffs("Posts", Base, Lid, "M4", at=corners(Base, 8))
screws("Side Screws", part("Ear", box(20, 20, 5).move(65, 0, 8), "aluminum"), Base, "M4", at=(0, 0), hold="locknut", washers=True)
pivot("Main Turn", Base, axle, at=b)
fasten(Base, "Main Bearing", by="Side Screws")
""").build()
    assert not report["overlaps"] and {"neo", "neo_shaft", "neo_screws", "pinion_14t", "main_bearing", "posts_a", "side_screws_nuts"} <= {p["id"] for p in report["parts"]}
    assert {t["joint"] for t in report["motion"]} == {"neo_spin", "main_turn"} and not any(t.get("hit") for t in report["motion"])


def test_a_fault_of_our_own_is_not_blamed_on_the_design(project, monkeypatch):
    from xeode3d import runner

    class Broken(runner.Worker):
        def job(self, job):
            return super().job(job | {"do": "nothing it knows"})
    monkeypatch.setattr(runner, "Worker", Broken)
    project.write(LID)
    with pytest.raises(JobError, match="fault of its own") as e:
        project.build()
    assert "Error" in e.value.info["cause"] and "Traceback" in e.value.info["detail"]


def test_new_and_bad_files(tmp_path, capsys):
    assert main(["-C", str(tmp_path), "new", "my lamp"]) == 0
    design = Project(tmp_path / "my lamp")
    assert design.settings["title"] == "my lamp" and design.name == "my_lamp"
    assert main(["-C", str(design.root), "build"]) == 1 and "no model.py" in capsys.readouterr().out
    (design.root / "params.json").write_text("{")
    (design.root / "model.py").write_text(LID)
    with pytest.raises(ProjectError, match="params.json isn't valid JSON"):
        design.build()


def test_a_folder_with_only_a_model_works(tmp_path):
    (tmp_path / "model.py").write_text(LID)
    assert len(Project(tmp_path).build()["parts"]) == 2 and (tmp_path / "design.json").exists()


def test_exporting_an_unknown_part(project):
    project.write(LID)
    with pytest.raises(ProjectError, match="there are base, lid"):
        project.export(["stl"], ["lidd"])
    assert JobError({"cause": "x"}).info["cause"] == "x"


def test_a_failed_assert_shows_what_it_compared(project):
    project.write('from xeode3d import *\nW = 82\nstand = part("stand", box(W, 40, 4))\nassert stand.size[0] >= 90, "phone is wider"\n')
    with pytest.raises(JobError) as e:
        project.build()
    assert e.value.info["cause"] == "check failed: phone is wider (82 against 90)" and e.value.info["line"] == 4


def test_two_builds_at_once_make_it_once(project):
    """The viewer builds as soon as a file is saved, often just when the model runs build."""
    project.write(LID)
    reports = []
    both = [threading.Thread(target=lambda: reports.append(Project(project.root).build(note="one of two"))) for _ in range(2)]
    [t.start() for t in both]
    assert project.building() or both[0].is_alive()
    [t.join() for t in both]
    first, second = reports
    assert first["seconds"] == second["seconds"] and first["fingerprint"] == second["fingerprint"] and first["saved"] == second["saved"] == 1
    assert not project.building() and not project.early.exists()


def test_a_failure_is_kept_for_the_viewer_until_it_is_fixed(project):
    project.write(LID + "1 / 0")
    with pytest.raises(JobError):
        project.build()
    failed = json.loads(project.failed.read_text())
    assert failed["fingerprint"] == project.fingerprint() and "ZeroDivisionError" in failed["info"]["cause"]
    project.write(LID).build()
    assert not project.failed.exists()


def test_params_changed_during_a_build_are_not_lost(project):
    project.write(LID)
    path = project.root / "params.json"
    project._save_params({"params": [{"name": "width", "value": 60}], "fingerprint": ""}, {"width": 45})  # built with 45, but the file holds {} by now
    assert json.loads(path.read_text()) == {}


def test_holes_start_at_the_surface_that_is_there():
    """A hole from the top, beside an arm that stands out from its plate: depths count from the plate, not from the top of the arm."""
    import math

    from xeode3d import box, cylinder
    plate = box(60, 130, 12) + box(34, 30, 38).move(0, 0, 12)
    gone = lambda before, after: before.raw.volume - after.raw.volume
    disc = lambda d, h: math.pi * d * d / 4 * h
    assert gone(plate, plate.hole(4, at=(0, -50), counterbore=(9, 5))) == pytest.approx(disc(9, 5) + disc(4, 7), rel=1e-4)
    assert gone(plate, plate.hole(4, at=[(0, -50), (0, 0)], depth=6)) == pytest.approx(2 * disc(4, 6), rel=1e-4)  # on the plate, and on the arm
    assert gone(plate, plate.cutout(10, 6, at=(0, 50), depth=3)) == pytest.approx(180, rel=1e-4)
    sunk = plate.hole(4, at=(0, 50), countersink=8)
    assert gone(plate, sunk) == pytest.approx(disc(4, 10) + math.pi * 2 / 3 * (16 + 8 + 4), rel=1e-4)

    # a tool starts where any of it meets the shape: here the edge of the 4 mm hole that it widens, not the floor under that
    shell = box(40, 40, 20).hollow(2, open=None).hole(4, depth="wall")
    assert gone(shell, shell.hole(8, depth=1)) == pytest.approx(disc(8, 1) - disc(4, 1), rel=1e-4)
    ball = cylinder(d=30, h=40)
    assert gone(ball, ball.hole(4, "front", depth=5)) == pytest.approx(disc(4, 5), rel=.03)


def test_no_module_hides_a_name_that_designs_use(project):
    """Importing xeode3d.x puts the module x where a design looks for its own x."""
    import xeode3d
    modules = {file.stem for file in Path(xeode3d.__file__).parent.glob("*.py")}
    assert set(xeode3d.__all__) & modules == {"project"}
    report = project.write("from xeode3d import *\npart('a', box(1, 1, 1))\nprint(type(project).__name__)\n").build()
    assert report["printed"].split() == ["_Project"]  # that module is never loaded where designs run


@pytest.mark.parametrize("name, holds, taken", [
    ("aluminum", 240, "6061-T6"), ("6061-T651 aluminum", 240, "6061-T6"), ("aluminum 6063", 110, "6063-T5"), ("6063-T52", 110, "6063-T5"), ("aluminium 6063-T6", 170, "6063-T6"),
    ("5052-H32", 160, "5052"), ("EN AW-6082 T6", 240, "6082"), ("aluminum MIC-6", 105, "cast"), ("7075-T6", 460, "7075"), ("aluminum 7075-T651", 460, "7075"), ("2024-T351", 280, "2024"),
    ("titanium", 830, "Ti-6Al-4V"), ("Ti-6Al-4V", 830, "grade 5"), ("titanium grade 5", 830, "grade 5"), ("titanium grade 2", 275, "grade 2"), ("Titanium Gr. 2", 275, "grade 2"), ("CP titanium", 275, "grade 2"),
    ("steel", 235, "S235"), ("S235JR steel", 235, "S235"), ("steel 1018", 370, "1018"), ("4140", 655, "4140"), ("stainless steel 304", 190, "304"), ("steel 304", 190, "304"), ("316L stainless", 200, "316"),
    ("stainless 1.4404", 200, "316"), ("steel 1.4301", 190, "304"), ("brass", 160, "CuZn39Pb3"), ("brass C360", 140, "360"), ("C36000 brass", 140, "360"), ("bronze SAE 660", 125, "C93200"), ("bronze C932", 125, "C93200")])
def test_metals_go_by_their_grade(name, holds, taken):
    from xeode3d.materials import material
    found = material(name)
    assert found.strength == holds and taken in found.taken and not found.remark


@pytest.mark.parametrize("name, kind", [("aluminum 5456", "ALUMINUM"), ("6061-T4", "ALUMINUM"), ("6061-O", "ALUMINUM"), ("steel 4340", "STEEL"), ("stainless 440C", "STAINLESS"), ("brass 260", "BRASS"), ("bronze C95400", "BRONZE"), ("titanium grade 23", "TITANIUM")])
def test_a_grade_that_nobody_knows_counts_as_the_softest(name, kind):
    from xeode3d.materials import MATERIALS, kind_of, material
    found, softest = material(name), min(m.strength for known, m in MATERIALS.items() if known.split()[0] == kind)
    assert kind_of(name) == kind and found.strength == softest and "isn't known here" in found.remark


def test_every_material_is_found_by_its_own_name():
    """The viewer lists them all, and sends the name of the one that was chosen."""
    from xeode3d.materials import MATERIALS, material
    assert all(material(name) is m for name, m in MATERIALS.items())
    assert material("PA12-CF") is MATERIALS["PA CF"] and material("nylon", "sls") is MATERIALS["PA SLS"] and material("Tough 2000 resin") is MATERIALS["RESIN"]


@pytest.mark.parametrize("settings, layers, solid", [
    ({"process": "fdm"}, ["PLA", "PETG CF"], ["steel", "PC sheet"]),
    ({"process": "cnc", "material": "aluminum"}, ["PLA", "PETG", "polycarbonate"], ["aluminum", "PC sheet", "POM", "resin"]),
    ({"process": "cnc", "material": "PC"}, ["PLA", "nylon"], ["PC"]), ({"process": "sls", "material": "PA"}, ["PETG"], ["PA"]), ({"process": "resin", "material": "resin"}, ["PLA"], ["resin"])])
def test_which_parts_have_layers(settings, layers, solid):
    """A printed cover on an aluminium frame still splits along its layers. A sheet of polycarbonate has none."""
    from xeode3d.materials import layered
    assert [n for n in layers + solid if layered(n, settings)] == layers


def test_thin_walls_are_found_on_a_large_plate():
    from xeode3d.walls import thinnest
    big = box(300, 200, 6)
    for shape, mm, at in ((big, 6, None), (big - box(20, 5, 10).move(40, 97.1, -2), .4, (40, 99.8)), (big.hole(5, at=(-60, 97)), .5, (-60, 99.8)), (big - box(8, 8, 10).move(-100, 20, .3), .3, (-100, 20)),
                          (big - cylinder(d=4, h=10).move(90, -40, .2), .2, (90, -40)), (big.hole(5, at=[(0, 0), (5.3, 0)]), .3, (2.6, 0))):
        found = thinnest(shape.drawn())
        assert found["mm"] == pytest.approx(mm, abs=.06)
        assert at is None or (abs(found["at"][0] - at[0]) < 11 and abs(found["at"][1] - at[1]) < 5)


def test_a_wall_that_is_too_thin_is_told_at_every_build(project):
    text = 'from xeode3d import *\npart("deck", box(300, 200, 6).hole(5, at=(-60, 97)))\npart("rod", tube(4, 3.4, 60).move(z=6), buy="rod")\n'
    walls = lambda: [row for row in project.news(project.build())["review"] if "walls" in row]
    project.write(text)
    (said,) = walls()
    assert said.startswith("CHECK walls under 0.8 mm come out weak or not at all: deck has one of 0.5 mm at (")
    project.write(text.replace("at=(-60, 97)", "at=(-60, 90)"))
    assert not walls()  # what is bought may be as thin as it likes
