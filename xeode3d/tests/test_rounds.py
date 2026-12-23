"""One piece after the other: which pieces a design has, and what keeps one from being settled."""
import json
import math
import re
import shutil

import pytest

from xeode3d import bevel, cylinder, design, gear, gearload, part, ring_gear, tetra
from xeode3d.cli import main
from xeode3d.errors import ProjectError
from xeode3d.project import Project
from xeode3d.rounds import BRIEFS, Rounds, pieces
from xeode3d.testing import ok, snaps, wears
from xeode3d.trials import Trials
from xeode3d.worker import measure

GEARED = """from xeode3d import *
base = part("base", box(100, 70, 8).hole(8.1, at=[(-20, 0), (20, 0)]), material="aluminum")
for i, x in enumerate((-20, 20)):
    axle = part(f"axle_{i}", shaft("8", 30).move(x, 0, 0), "steel")
    pivot(f"turn_{i}", base, axle, at=(x, 0, 0), axis="z")
small = part("small", gear(20, module=1, h=WIDE, bore=8).move(-20, 0, 9), "steel 4140")
large = part("large", gear(60, module=1, h=8, bore=8).mesh_with(small), "steel 4140")
fasten("axle_0", small)
fasten("axle_1", large)
gears("drive", small, large)
part("cover", box(100, 70, 3).move(z=35), "aluminum")
for x in (-40, 40):
    part(f"pad_{'ab'[x > 0]}", box(4, 4, 2).move(x, 20, -2), "rubber")
""".replace("WIDE", "10")
STEEL = {"stiffness": 210000, "squeeze": .3, "strength": 235}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The design with gears, built once for all."""
    made = Project.create(tmp_path_factory.mktemp("built") / "thing")
    (made.root / "model.py").write_text(GEARED)
    made.build()
    return made.root


@pytest.fixture
def geared(project, built):
    shutil.copytree(built, project.root, dirs_exist_ok=True)
    return project


@pytest.fixture
def quiet(monkeypatch):
    """Without pictures, which take the longest."""
    monkeypatch.setattr(Rounds, "_pictures", lambda *_: [])


@pytest.fixture
def run(project, capsys):
    def go(*args):
        code = main(["-C", str(project.root), *args])
        return code, capsys.readouterr().out.strip()
    return go


# -- which pieces there are -----------------------------------------------------------

def test_what_turns_comes_before_what_carries_it(geared):
    found = pieces(geared.current())
    assert [(p.id, p.kind) for p in found] == [
        ("loads", "loads"), ("drive", "gears"), ("turn_0", "joint"), ("turn_1", "joint"), ("base", "part"), ("axle_0", "part"), ("cover", "part"), ("small_parts", "small"), ("whole", "whole")]
    by = {p.id: p for p in found}
    assert by["drive"].covers == ["small", "large"]  # there is nothing to them but their teeth
    assert by["axle_0"].parts == ["axle_0", "axle_1"] and "alike" in by["axle_0"].about
    assert by["small_parts"].parts == ["pad_a", "pad_b"]
    settled = [id for p in found for id in p.covers]
    assert sorted(settled) == sorted({p["id"] for p in geared.current()["parts"]})  # each part exactly once


def test_a_design_of_one_part_is_one_piece(project):
    project.write("from xeode3d import *\npart('hook', box(20, 10, 5))\npart('screw', cylinder(3, 9).move(20), buy='M3 x 9')\n")
    assert [(p.id, p.kind, p.parts) for p in pieces(project.build())] == [("whole", "only", ["hook"])]


def test_a_part_that_was_bought_is_no_piece_and_a_joint_called_like_a_part_is(project):
    project.write("""from xeode3d import *
a = part("a", box(20, 20, 5).hole(5.2))
arm = part("arm", cylinder(5, 30))
b = part("b", box(9, 9, 9).move(30), buy="a cube")
pivot("arm", a, arm, at=(0, 0, 0), axis="z")
""")
    found = pieces(project.build())
    assert [p.id for p in found] == ["loads", "arm_joint", "a", "arm", "whole"] and found[1].joint == "arm"


# -- settling them ----------------------------------------------------------------------

def test_one_after_the_other(geared, quiet):
    rounds = Rounds(geared)
    said = rounds.next()
    assert said.startswith("piece 1 of 9: loads, the forces on everything\n\n") and "xeode3d pieces done loads" in said
    assert "drive (the gears small and large)" in said  # what the loads are for
    assert rounds.next().startswith("piece 1 of 9 is still open: loads")
    with pytest.raises(ProjectError, match="say what limits it"):
        rounds.done("loads", "ok")
    said, settled = rounds.done("loads", "worst: 2 N m on axle_0 when the motor stalls")
    assert settled and said.startswith("loads is settled\n\npiece 2 of 9: drive, the gears small and large\n")
    assert "- loads: worst: 2 N m on axle_0" in said and "small turns large at 3:1, 40 mm between their axes, and 8 mm of their faces meet" in said
    assert "share the factor 20" in said and "xeode3d test drive --torque GEAR=NM" in said


def test_a_piece_of_gears_needs_a_test_of_their_teeth(geared, quiet, run):
    rounds = Rounds(geared)
    rounds.done("loads", "worst: 2 N m on axle_0 when the motor stalls")
    said, settled = rounds.done("drive", "the teeth are fine, I think, without a test")
    assert not settled and said.startswith("NOT SETTLED: drive\n- nothing has tested these teeth yet: xeode3d test drive --torque small=NM --as NAME")
    assert run("pieces", "done", "drive", "the teeth are fine, I think, without a test")[0] == 1
    assert run("test", "drive", "--torque", "small=90", "--as", "stall")[0] == 1
    said, settled = rounds.done("drive", "the teeth are too weak, but nobody cares")
    assert not settled and "TEST stall: TOO WEAK" in said and "nothing has tested" in said
    assert run("test", "drive", "--torque", "small=2", "--as", "stall")[0] == 0
    code, said = run("pieces", "done", "drive", "stall gives a factor of 5 at the feet of the small gear")
    assert code == 0 and "drive is settled" in said and "piece 3 of 9: turn_0, where axle_0 turns on base" in said


@pytest.mark.skipif(not tetra.program(), reason="needs gmsh: uv sync --all-extras")
def test_a_part_needs_a_load_and_comes_up_again_when_it_no_longer_holds_it(project, quiet, run):
    text = "from xeode3d import *\npart('arm', box(60, 10, 8), 'PETG')\npart('foot', box(30, 30, 8).move(z=-8), 'PETG')\n"
    project.write(text)
    project.build()
    rounds = Rounds(project)
    rounds.done("loads", "someone pulls down the arm with 20 N at its end")
    said, settled = rounds.done("arm", "it is thick enough for what pulls on it")
    assert not settled and "no saved test has loaded arm yet: xeode3d test arm --fix FACE --push FACE=X,Y,Z --as NAME" in said
    assert run("test", "arm", "--fix", "left", "--push", "right=0,0,-20", "--as", "pull")[0] == 0
    assert rounds.done("arm", "bending at its left end limits it, factor 3")[1]
    said, settled = rounds.done("foot", "it lies flat on the table, so nothing bends it", because="nothing pushes on it but the table")
    assert settled and "foot is settled, although nothing pushes on it but the table" in said and "piece 4 of 4: whole" in said
    assert rounds.done("whole", "arm and foot do what they should", because="they are only a test")[1]
    assert rounds.next().startswith("every piece is settled\nfoot is settled although nothing pushes on it but the table\nwhole is settled although")
    project.write(text.replace("60, 10, 8", "60, 10, 2.5"))
    project.build()
    said = rounds.next()  # the arm is thin now, and its test says so
    assert said.startswith("piece 3 of 4: arm") and "pull on arm: TOO WEAK" in said and "- foot: it lies flat on the table" in said


def test_new_parts_are_due_and_what_was_settled_stays_so(geared, quiet):
    rounds = Rounds(geared)
    for p in pieces(geared.current()):
        rounds.done(p.id, "nothing to say about this one but that it is fine", because="this is a test of pieces")
    assert rounds.next().startswith("every piece is settled")
    geared.write(GEARED + "part('knob', cylinder(30, 12).move(z=38), 'PETG')\n")
    geared.build()
    assert [p.id for p in rounds.due(geared.current(), {})] == ["knob", "whole"]  # the whole always comes last, and again after anything else
    assert rounds.done("knob", "a knob that nothing much happens to", because="this is a test of pieces")[1]
    assert [p.id for p in rounds.due(geared.current(), {})] == ["whole"]


def test_leaving_a_piece_goes_on_and_is_told_at_the_end(geared, quiet, run):
    code, said = run("pieces", "leave")
    assert code == 1 and "no piece is being worked on" in said
    run("pieces", "next")
    code, said = run("pieces", "leave")
    assert code == 0 and said.startswith("loads stays open\n\npiece 2 of 9: drive")
    assert "loads: left open" in run("pieces")[1] and "drive: now" in run("pieces")[1]
    rounds = Rounds(geared)
    for p in pieces(geared.current())[1:]:
        rounds.done(p.id, "nothing to say about this one but that it is fine", because="this is a test of pieces")
    said = rounds.next()
    assert "left open: loads" in said and "Now answer the user" in said


def test_a_fault_anywhere_keeps_a_piece_open_until_someone_says_why_it_is_right(geared, quiet):
    geared.write(GEARED + "part('lump', box(10, 10, 10).move(40, 20), 'steel')\n")
    geared.build()
    rounds = Rounds(geared)
    said, settled = rounds.done("loads", "worst: 2 N m on axle_0 when the motor stalls")
    assert not settled and "OVERLAP" in said and "base" in said and "lump" in said
    assert rounds.done("loads", "worst: 2 N m on axle_0 when the motor stalls", because="the lump is cast into the base")[1]
    assert rounds.done("turn_0", "two bushings carry axle_0, 40 N each at most")[1]  # nobody has to say it twice


def test_what_a_piece_is_told_names_the_folder_and_shows_pictures(geared, run):
    from PIL import Image
    code, said = run("pieces", "next")
    assert code == 0 and f"xeode3d -C {geared.root} pieces done loads" in said
    Rounds(geared).done("loads", "worst: 2 N m on axle_0 when the motor stalls", because="this is a test")
    code, said = run("pieces", "next")
    files = re.findall(r"^picture: (.+)$", said, re.M)
    assert len(files) == 2 and all(Image.open(f).size[0] >= 1024 for f in files)


@pytest.mark.parametrize("kind", ["loads", "gears", "joint", "part", "small", "whole", "only"])
def test_every_kind_has_its_instructions(kind):
    text = (BRIEFS / f"{kind}.md").read_text()
    assert set(re.findall(r"{(\w+)}", text)) <= {"run", "id", "part"}


def test_pieces_only_start_by_themselves_in_a_new_design(project):
    project.write("from xeode3d import *\npart('hook', box(20, 10, 5))\n")
    project.build()
    assert json.loads((project.root / "pieces.json").read_text()) == {}
    (project.root / "pieces.json").unlink()
    project.build()
    assert not (project.root / "pieces.json").exists()  # someone took it away, or the design is older than this


# -- teeth ------------------------------------------------------------------------------------

def test_teeth_against_a_sum_by_hand():
    a, b = ({"kind": "spur", "teeth": z, "module": 1.27, "pressure": 20} | m for z, m in ((17, STEEL), (51, {"stiffness": 68300, "squeeze": .33, "strength": 240})))
    found = gearload.load([a, b], 2.6, 13, .05)
    force, slope = 2 * 2600 / (17 * 1.27), math.radians(20)
    soft = (1 - .3 ** 2) / 210000 + (1 - .33 ** 2) / 68300
    round_ = 1 / (17 * 1.27 / 2 * math.sin(slope)) + 1 / (51 * 1.27 / 2 * math.sin(slope))
    assert found["force"] == pytest.approx(force)
    assert found["press"] == pytest.approx(math.sqrt(force / math.cos(slope) / 13 * round_ / (math.pi * soft)))
    assert found["feet"][0] == pytest.approx(force / (13 * 1.27 * .303), rel=.08)  # .303 is Lewis's number for 17 teeth; ours are a little thinner


def test_a_bevel_and_a_ring_press_differently():
    spur = lambda z, kind="spur", **more: {"kind": kind, "teeth": z, "module": 1.5, "pressure": 20, **more} | STEEL
    flat = gearload.load([spur(18), spur(36)], 5, 10, .05)
    slanted = gearload.load([spur(18, "bevel", shafts=90), spur(36, "bevel", shafts=90)], 5, 10, .05)
    assert slanted["force"] > 1.1 * flat["force"] and slanted["feet"][0] > flat["feet"][0]  # the same torque at the smaller middle of the teeth
    inside = gearload.load([spur(18), spur(36, "ring")], 5, 10, .05)
    assert inside["press"] < .65 * flat["press"] and inside["feet"][1] < flat["feet"][1]  # hollow against round
    backwards = gearload.load([spur(36, "bevel", shafts=90), spur(18, "bevel", shafts=90)], 10, 10, .05)
    assert backwards["force"] == pytest.approx(slanted["force"]) and backwards["feet"][::-1] == pytest.approx(slanted["feet"])


def test_testing_a_pair_of_gears(geared, run):
    code, said = run("test", "drive", "--torque", "small=2", "--as", "stall")
    assert code == 0 and said.splitlines()[0] == "drive: 2 N m on small (20 teeth, steel 4140), so 6 N m on large (60 teeth, steel 4140); 8 mm of face"
    assert "OK: safety factor" in said and "an estimate, not proof" in said and "steel 4140 as 4140, sold hardened" in said and said.endswith("saved as tests/stall.json")
    trials = Trials(geared)
    one, other = (trials.run(trials.settled({"gears": "drive", "torque": {id: n}}), geared.current()) for id, n in (("small", 2), ("large", 6)))
    assert one["force"] == pytest.approx(other["force"]) == pytest.approx(200) and ok(one)
    needed = float(re.search(r"a face of ([\d.]+) mm would just do", said)[1])
    assert needed == pytest.approx(8 * max(2 / snaps(one)[0], 1 / wears(one)), abs=.05)
    assert "saved tests that pass: stall" in run("build")[1]
    assert run("test", "small", "--torque", "small=2")[0] == 0  # it is in one pair only, so it is clear which
    code, said = run("test", "stall", "--torque", "small=200")
    assert code == 1 and "TOO WEAK: safety factor" in said and "without its grade" not in said
    assert run("test", "drive", "--torque", "small=2", "--picture")[1].endswith(f"picture: {geared.root / 'look.png'}")


@pytest.mark.parametrize("args, said", [
    (("drive", "--torque", "base=2"), "say the torque on one of the two gears in N m, such as --torque small=2.5"),
    (("drive", "--torque", "small=2", "--torque", "large=3"), "say the torque on one of the two gears"),
    (("drive", "--torque", "small=much"), "use GEAR=N, such as pinion=2.6"),
    (("drive", "--torque", "small=-2"), "torque should be a gear with a torque in N m above 0"),
    (("base", "--torque", "small=2"), "no pair of gears called base; there are drive"),
    (("drive", "--torque", "small=2", "--fix", "top"), "a test has no 'fix'; it has gears, torque, factor")])
def test_what_a_test_of_teeth_cannot_be(geared, run, args, said):
    code, told = run("test", *args)
    assert code == 1 and said in told


def test_gears_that_miss_each_other(project, run):
    project.write(GEARED.replace("mesh_with(small)", "mesh_with(small).move(z=12)"))
    project.build()
    code, said = run("test", "drive", "--torque", "small=2")
    assert code == 1 and "don't lie side by side" in said


def test_soft_steel_dents_first(project, run):
    project.write(GEARED.replace("steel 4140", "steel"))
    project.build()
    code, said = run("test", "drive", "--torque", "small=2")
    assert code == 1 and "TOO WEAK: where the teeth touch, they press with" in said and "dent from 392" in said and "their feet are strong enough" in said
    assert "plain steel counts as S235 mild steel; write the grade" in said and "steel as S235 mild steel" in said


# -- bearings ---------------------------------------------------------------------------------

BORNE = """from xeode3d import *
block = part("block", box(40, 40, 30), "aluminum")
low, high = bearing("low", block, "608", side="bottom"), bearing("high", block, "608")
ring = bearing("ring", part("disc", cylinder(d=120, h=14).move(100), "aluminum"), "KB025XP0")
own = bearing("own", part("foot", box(40, 40, 12).move(-100), "aluminum"), (10, 24, 6))
axle = part("axle", shaft("8", 44).on_shaft(high, up=-38), "steel")
pivot("turn", block, axle, at=high)
"""


@pytest.fixture(scope="module")
def carried(tmp_path_factory):
    made = Project.create(tmp_path_factory.mktemp("carried") / "thing")
    (made.root / "model.py").write_text(BORNE)
    made.build()
    return made.root


@pytest.fixture
def borne(project, carried):
    shutil.copytree(carried, project.root, dirs_exist_ok=True)
    return project


def test_bearings_against_their_ratings(borne, run):
    code, said = run("test", "low", "--radial", "600", "--axial", "100", "--as", "stall")
    assert code == 0 and said.splitlines()[:2] == [
        "low, 608 ball bearing, 8 x 22 x 7 mm: 600 N across its axis and 100 N along it", "OK: safety factor 2.3, wanted 1.5. It takes 1370 N across its axis before its balls dent the rings"]
    assert "its maker's static rating" in said and "stall.json" in said
    code, said = run("test", "low", "--radial", "100", "--axial", "300")
    assert code == 1 and "TOO WEAK: safety factor 1.1, wanted 1.5. Along its axis it takes only 342 N" in said
    code, said = run("test", "ring", "--radial", "507", "--axial", "1263", "--tilt", "18.08")
    assert code == 0 and "safety factor 3.3" in said and "this is 30 % of what it takes in all" in said  # a tenth of each
    assert "shouldn't carry a load across its axis alone" in run("test", "ring", "--radial", "500")[1]
    assert "saved tests that pass: stall" in run("test")[1]
    from xeode3d.bench import Bench
    [one] = Bench(borne).saved(borne.report())
    found = Bench(borne).run(one["test"])
    assert one["said"] == "safety factor 2.3, you want 1.5" and found["kind"] == "bearing" and found["parts"] == ["low"]


@pytest.mark.parametrize("args, said", [
    (("low", "--tilt", "3"), "low can't hold what tilts it. Take two bearings some way apart"), (("low", "--radial", "0"), "say what low carries"),
    (("own", "--radial", "9"), "nobody has told xeode3d what own (10 x 24 x 6 mm ball bearing) takes"), (("axle", "--radial", "9"), "no bearing called axle; there are low, high, ring, own"),
    (("low", "--radial", "-5"), "radial should be a number, 0 or more"), (("low", "--radial", "5", "--fix", "top"), "a test has no 'fix'; it has bearing, radial, axial, tilt, factor")])
def test_what_a_test_of_a_bearing_cannot_be(borne, run, args, said):
    code, told = run("test", *args)
    assert code == 1 and said in told


def test_a_joint_needs_a_test_of_its_bearings(borne, quiet, run):
    rounds = Rounds(borne)
    rounds.done("loads", "600 N across the axle, 9 mm above the upper bearing")
    said, settled = rounds.done("turn", "two bearings carry the axle, 23 mm apart")
    assert not settled and "nothing has tested its bearings yet: xeode3d test low --radial N --axial N --as NAME, and the same for high if they carry more" in said
    assert "608 ball bearing, 8 x 22 x 7 mm; static rating 1370 N" in rounds.next()
    assert run("test", "high", "--radial", "835", "--as", "high_worst")[0] == 0
    assert rounds.done("turn", "the upper bearing gets 835 N of the 1370 N it takes")[1]


def test_every_rated_bearing_and_motor_is_told(run):
    from xeode3d.stock import load, looked_up
    for name, row in load()["bearings"].items():
        assert ("static" in row) != name.startswith("1/2"), name
        if "dynamic" in row:
            assert .2 < row["static"]["radial"] / row["dynamic"] < .9 and row["static"]["axial"] < row["static"]["radial"], name
    assert all(row.get("torque") for row in load()["motors"].values())
    assert "static rating 1370 N, dynamic 3300 N" in looked_up(["608"])[0] and "2.6 N m when it stalls" in looked_up(["neo", "1.0"])[0]
    assert "180.8 N m of tilting" in looked_up(["KB025XP0"])[0]


def test_the_viewer_shows_a_test_of_teeth(geared, run):
    from xeode3d.bench import Bench
    run("test", "drive", "--torque", "small=2", "--as", "stall")
    bench = Bench(geared)
    [one] = bench.saved(geared.report())
    assert one["ok"] and one["said"].startswith("safety factor") and one["test"]["gears"] == "drive"
    found = bench.run(one["test"])
    assert found["ok"] and found["kind"] == "teeth" and found["parts"] == ["small", "large"] and found["pose"] == {}


# -- little metal under the teeth

HARD = {"stiffness": 205000, "squeeze": .29, "strength": 655}


def gear_of(shape, folder):
    """What the build says about a gear."""
    design.start({"process": "cnc"}, {})
    part("a", shape(), "steel 4140")
    folder.mkdir()
    return measure(design.current, folder)["parts"][0]["gear"]


@pytest.mark.parametrize("bore, times", [(0, 1), (8, 1), (31, 2.59), (33, 3.70)])
def test_a_thin_rim_bends_along(tmp_path, bore, times):
    """20 teeth of module 2 are 4.5 mm high and start at 17.5 mm. AGMA wants 1.2 times their height under them."""
    a = gear_of(lambda: gear(20, 2, 15, bore=bore, dish="none"), tmp_path / "a")
    assert a["rim"] == pytest.approx(17.5 - bore / 2 if bore else 35, abs=.05)
    full, now = (gearload.load([g | HARD, {"kind": "spur", "teeth": 40, "module": 2, "pressure": 20} | HARD], 20, 15, .05) for g in (a | {"rim": None}, a))
    assert now["thin"] == [pytest.approx(times, rel=.02), 1] and now["feet"][0] == pytest.approx(times * full["feet"][0], rel=.02)
    assert now["press"] == full["press"] and now["feet"][1] == full["feet"][1]


def test_the_metal_is_measured_on_the_finished_part(tmp_path):
    """A keyway, an opening that was cut later and one beside the axis count, wherever the gear lies. A ring gets its housing's metal."""
    plain = gear(20, 2, 15, dish="none")
    for n, (shape, left) in enumerate((
            (lambda: plain - cylinder(d=31, h=40).move(z=-5), 2), (lambda: gear(20, 2, 15, bore=31, dish="none").rotate(x=90, about=(0, 0, 0)).move(5, 6, 7), 2),
            (lambda: gear(40, 2, 15, dish="none") - cylinder(d=6, h=40).move(x=33, z=-5), 1.5), (lambda: gear(60, 1.5, 12, bore=8), 2.7 * 1.5),
            (lambda: ring_gear(48, 2, 10), 4), (lambda: ring_gear(48, 2, 10) + (cylinder(d=140, h=10) - cylinder(d=104, h=30).move(z=-5)), 19.5))):
        found = gear_of(shape, tmp_path / str(n))
        assert found["rim"] == pytest.approx(left, abs=.06)
        assert (gearload.thin(found) < 1.001) == (left > gearload.backed(found) - .01)
    keyed, bored = (gear_of(lambda: gear(20, 2, 15, bore=bore, dish="none"), tmp_path / str(bore)) for bore in ("8 key", 8))
    assert keyed["rim"] < bored["rim"] - .5
    assert gear_of(lambda: bevel(40, 20, 1.5, bore=8), tmp_path / "cone")["rim"] is None


def test_a_ring_needs_a_back():
    ring = lambda back: {"kind": "ring", "module": 2, "rim": back}
    assert gearload.thin(ring(7)) == 1 and gearload.thin(ring(4)) == pytest.approx(1.15 * math.log(8.324 / 2)) and gearload.backed(ring(4)) == 7


@pytest.mark.parametrize("teeth, module, h", [(40, 1, 8), (60, 2, 12), (90, .8, 6)])
def test_a_sunk_disc_leaves_the_teeth_as_strong_as_they_are(tmp_path, teeth, module, h):
    found = gear_of(lambda: gear(teeth, module, h, bore=6), tmp_path / "a")
    assert found["rim"] < module * teeth / 4 and gearload.thin(found) == pytest.approx(1, abs=.005)


def test_a_thin_rim_is_named(project, run):
    project.write("""from xeode3d import *
base = part("base", box(160, 80, 5).move(30, 0, -20), "aluminum")
small = part("small", gear(20, 2, 15, bore=31, dish="none"), "steel 4140")
large = part("large", gear(40, 2, 15, bore=10, dish="none").mesh_with(small), "steel")
pivot("one", base, small, at=small)
pivot("two", base, large, at=large)
gears("drive", small, large)
""")
    project.build()
    code, said = run("test", "drive", "--torque", "small=20", "--factor", "3.5")
    assert code == 1 and "small has only 2 mm of metal under its teeth, which bends along and makes them 2.6 times weaker; from 5.4 mm on it doesn't" in said
    assert "large has only" not in said and "plain steel counts as S235 mild steel; write the grade" in said
