"""Letting a design stand, fall and run. The engine is held against what a physics book says."""
import json
import math

import numpy as np
import pytest
from manifold3d import Manifold, OpType

from xeode3d import box, cone, cylinder, design, fasten, gear, gears, hinge, part, pivot, plate, ring_gear, screws, slider, slot, snap, sphere, tube
from xeode3d.bodies import meshed
from xeode3d.cli import main
from xeode3d.errors import ProjectError
from xeode3d.linkage import Linkage
from xeode3d.physics import STEP, SWEEP, Scene, _ends, form, groups, loose, run
from xeode3d.pieces import convex, weight
from xeode3d.scene import FORM, ready
from xeode3d.sketch import parse
from xeode3d.testing import scene_basis, scene_rows
from xeode3d.tokens import count
from xeode3d.worker import measure

G = 9.81


@pytest.fixture
def scene(tmp_path):
    """The parts made so far in a scene, as the simulate command sets it up."""
    number = iter(range(99))

    def made(**what):
        out = tmp_path / str(next(number))
        out.mkdir()
        report = measure(design.current, out)
        return Scene(report, {p.id: p.shape for p in design.current.parts.values()}, ready(FORM | what, report))
    return made


def after(scene, seconds):
    for _ in range(round(seconds / STEP)):
        scene.step()
    return scene


def went(scene, name):
    """How far the middle of a part has moved, in mm."""
    t = scene.things[scene.place[name]]
    return scene.data.xipos[t.body] * 1000 - t.middle


def thing(found, name):
    return next(t for t in found["things"] if name in t["names"])


def at(shape, angle):
    """On a slope that goes down towards +X."""
    return shape.rotate(y=angle, about=(0, 0, 0)).move(z=100)


# -- against the book -------------------------------------------------------------

def test_a_fall(scene):
    part("floor", box(50, 50, 5))
    made = after(scene(add=["sphere ball 16 at 0 0 300 mass 5"]), .2)
    assert -went(made, "ball")[2] == pytest.approx(1000 * G * .2 ** 2 / 2, rel=.01)
    after(made, .5)
    assert -went(made, "ball")[2] == pytest.approx(295, abs=.05)  # it lies on the floor and not in it


@pytest.mark.parametrize("angle, slides", [(20.5, False), (21.5, False), (22.3, True), (30, True)])
def test_a_slope(scene, angle, slides):
    """Friction of 0.4 holds up to 21.8 degrees."""
    part("ramp", at(box(400, 60, 10).move(z=-10), angle))
    part("block", at(box(30, 30, 10), angle))
    made = after(scene(hold=["ramp"]), .3)
    speedup = G * (math.sin(math.radians(angle)) - .4 * math.cos(math.radians(angle))) if slides else 0
    assert np.linalg.norm(went(made, "block")) == pytest.approx(1000 * speedup * .3 ** 2 / 2, rel=.05, abs=.05)


@pytest.mark.parametrize("push, tips", [(.9, False), (1.1, True)])
def test_what_it_takes_to_tip_something_over(scene, push, tips):
    tower = part("tower", box(20, 20, 100))
    weighs = tower.shape.volume * 1.24e-6 * G
    made = scene(push=[{"part": "tower", "at": [-10, 0, 100], "force": [push * weighs * 10 / 100, 0, 0]}])
    found = thing(run(made, 2), "tower")
    assert (found["tipped"] is not None) == tips and (found["turned"] > 80) == tips


def test_a_pendulum_keeps_time(scene):
    post, bar = part("post", box(20, 20, 200).move(y=20)), part("bar", box(10, 5, 100).move(z=80))
    pivot("swing", post, bar, at=(0, 0, 175), axis="y", range_deg=(-90, 90))
    made = scene(hold=["post"], start={"swing": 20})
    made.model.dof_damping[:] = 0
    seen = np.array([(made.step(), made.value("swing"))[1] for _ in range(1200)])
    down = [i + seen[i] / (seen[i] - seen[i + 1]) for i in range(len(seen) - 1) if seen[i] > 0 >= seen[i + 1]]
    far, spread = .045, (.1 ** 2 + .01 ** 2) / 12
    wide = math.sin(math.radians(10)) ** 2
    period = 2 * math.pi * math.sqrt((spread + far ** 2) / (G * far)) * (1 + wide / 4 + 9 * wide ** 2 / 64)
    assert np.diff(down) * STEP == pytest.approx(period, rel=.001)
    assert np.abs(seen[-500:]).max() == pytest.approx(20, abs=.1)  # nothing is lost


def test_the_torque_an_arm_needs(scene):
    base, arm = part("base", box(40, 40, 20)), part("arm", box(100, 10, 10).move(x=50, z=30))
    pivot("shoulder", base, arm, at=(0, 0, 35), axis="-y", range_deg=(0, 90))
    (joint,) = run(scene(hold=["base"], drive={"shoulder": 60}), 2.5)["joints"]
    assert joint["to"] == pytest.approx(60, abs=.1)
    assert joint["needs"] == pytest.approx(arm.shape.volume * 1.24e-6 * G * .05, rel=.03)  # it is level at first


def test_the_force_a_lift_needs(scene):
    rail, car = part("rail", box(10, 10, 200)), part("car", box(30, 30, 30).move(x=25))
    slider("lift", rail, car, axis="z", range_mm=(0, 150))
    (joint,) = run(scene(hold=["rail"], drive={"lift": [[0, 0], [5, 100]]}), 5.5)["joints"]
    assert joint["to"] == pytest.approx(100, abs=.1) and joint["kind"] == "slider"
    assert joint["needs"] == pytest.approx(car.shape.volume * 1.24e-6 * G, rel=.03)


# -- joints ---------------------------------------------------------------------------

def test_a_lid_falls_shut_and_stops(scene):
    base = part("base", box(80, 60, 30, round=3).hollow(2))
    lid = part("lid", box(80, 60, 3, round=3).on_top_of(base))
    hinge("lid_hinge", base, lid)
    found = run(scene(start={"lid_hinge": 70}), 2)
    (joint,) = found["joints"]
    assert joint["from"] == 70 and joint["to"] == pytest.approx(0, abs=.1) and joint["low"] > -2
    assert "lid_hinge: goes from 70 to 0 deg by itself, where it stops" in scene_rows(found)
    found = run(scene(start={"lid_hinge": 100}), 2)
    assert found["joints"][0]["to"] == pytest.approx(110, abs=.1)
    assert max(map(abs, thing(found, "base")["moved"])) < .1  # the pin and the base are one, and heavy enough


def test_gears_turn_each_other(scene):
    a = part("small", gear(12, 2, h=6))
    b = part("large", gear(24, 2, h=6).mesh_with(a))
    part("plate", box(120, 60, 4).move(x=18, z=-5))
    gears("mesh", a, b)
    made = after(scene(hold=["plate"], drive={"mesh": 90}), 2.2)
    turned = {t.names[0]: made.value("mesh") if t.names[0] == "small" else math.degrees(made.data.joint(f"j{i}").qpos[0]) for t in made.things for i, tie in enumerate(made.ties) if tie.b == made.place[t.names[0]]}
    assert turned == {"small": pytest.approx(90, abs=.1), "large": pytest.approx(-45, abs=.1)}
    assert max(np.abs(went(made, "small")).max(), np.abs(went(made, "large")).max()) < .1  # each stays on its axis


def test_planet_gears_turn_their_arm(scene):
    sun = part("sun", gear(16, 1, 6))
    planet = part("planet", gear(16, 1, 6).mesh_with(sun))
    ring = part("ring", ring_gear(48, 1, 6).mesh_with(planet, angle=180))
    arm = part("arm", cylinder(d=12, h=3).move(*planet.center[:2], z=10))
    pivot("input", ring, sun, at=(0, 0, 0), axis="z")
    pivot("output", ring, arm, at=(0, 0, 0), axis="z")
    pivot("axle", arm, planet, at=planet, axis="z")
    gears("inner", sun, planet)
    gears("outer", planet, ring)
    made = after(scene(hold=["ring"], drive={"input": 120}), 2.3)
    want = Linkage.planned(made.plan).moved({"input": 120})
    assert math.degrees(math.atan2(want["arm"][1, 0], want["arm"][0, 0])) == pytest.approx(30)
    for name, matrix in made.matrices().items():
        assert matrix == pytest.approx(want[name][:3], abs=.15), name


def fourbar():
    base = part("base", box(120, 30, 4).move(x=40, z=-8))
    bar = lambda p, q, z: slot(math.dist(p, q) + 8, 8, 3).rotate(z=math.degrees(math.atan2(q[1] - p[1], q[0] - p[0]))).move((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, z)
    a, b, d = (0, 0), (0, 20), (80, 0)
    wide = math.dist(b, d)
    k = (70 ** 2 - 50 ** 2 + wide ** 2) / (2 * wide)
    h, ux, uy = math.sqrt(70 ** 2 - k ** 2), (d[0] - b[0]) / wide, (d[1] - b[1]) / wide
    c = (b[0] + k * ux - h * uy, b[1] + k * uy + h * ux)
    crank, link, rocker = part("crank", bar(a, b, 0)), part("link", bar(b, c, 4)), part("rocker", bar(c, d, 0))
    pivot("motor", base, crank, at=(*a, 0))
    pivot("second", crank, link, at=(*b, 0), range_deg=(-360, 360))
    pivot("third", link, rocker, at=(*c, 0), range_deg=(-360, 360))
    pivot("fourth", base, rocker, at=(*d, 0), range_deg=(-360, 360))


@pytest.mark.parametrize("angle", [75, 200])
def test_a_loop_of_joints_stays_closed(scene, angle):
    """The motion tests work out where a linkage is in another way, and it has to be the same."""
    fourbar()
    made = after(scene(hold=["base"], drive={"motor": angle}), 2.3)
    want = Linkage.planned(made.plan).moved({"motor": angle})
    for name, matrix in made.matrices().items():
        assert matrix == pytest.approx(want[name][:3], abs=.15)


def test_it_can_start_in_the_middle_of_a_movement(scene):
    fourbar()
    made = scene(hold=["base"], start={"motor": 130})
    want = Linkage.planned(made.plan).moved({"motor": 130})
    assert all(matrix == pytest.approx(want[name][:3], abs=.02) for name, matrix in made.matrices().items())


def test_a_drive_that_is_blocked_says_so(scene):
    base, arm = part("base", box(40, 40, 20)), part("arm", box(100, 10, 10).move(x=50, z=30))
    part("wall", box(10, 60, 90).move(x=80, z=45))
    pivot("shoulder", base, arm, at=(0, 0, 35), axis="-y", range_deg=(0, 90))
    found = run(scene(hold=["base", "wall"], drive={"shoulder": 80}), 3)
    assert found["joints"][0]["to"] < 20
    assert any("DOESN'T GET THERE" in row for row in scene_rows(found))


# -- what holds together ------------------------------------------------------------------

def test_only_what_is_fastened_holds_together(scene):
    base = part("base", box(60, 40, 20))
    lid = part("lid", box(60, 40, 4).on_top_of(base))
    knob = part("knob", box(8, 8, 8).on_top_of(lid))
    part("shelf", box(20, 20, 5).move(x=80, z=40))
    screws("lid_screws", lid, base, size="M3", at=[(-20, 0), (20, 0)])
    made = scene()
    assert sorted(map(len, (t.names for t in made.things))) == [1, 1, 4]
    found = run(made, 1)
    assert "shelf falls 40 mm (nothing fastens it), and rests on the ground after 0.1 s" in scene_rows(found)
    fasten(lid, knob)
    assert len(scene().things) == 2


def test_a_joint_opens_what_was_shut(scene):
    """A snap holds a lid, unless the lid has a hinge. Screws in such a lid are taken out."""
    base = part("base", box(80, 50, 30).hollow(3))
    lid = part("lid", box(80, 50, 4).on_top_of(base))
    snap("catch", lid, base)
    assert len(scene().things) == 1
    hinge("lid_hinge", base, lid)
    made = scene(drive={"lid_hinge": 80})
    assert len(made.things) == 2 and after(made, 2.2).value("lid_hinge") == pytest.approx(80, abs=.1)
    report = {"parts": [{"id": i} for i in ("base", "lid", "bolts")], "joints": [{"a": "base", "b": "lid"}], "fastened": [{"parts": ["lid", "base"], "by": ["bolts"]}],
              "gives": [], "overlaps": [], "linkage": {"out": ["bolts"]}}
    assert groups(report) == [["base"], ["lid"]]


def test_a_lid_lifts_off(scene):
    """A lip that fits with 0.2 mm to spare, in a box with round corners."""
    base = part("base", box(80, 60, 30, round=5).hollow(2))
    part("lid", box(80, 60, 3, round=5).on_top_of(base) + box(75.6, 55.6, 4, round=2.8).move(z=26.5))
    made = scene()
    assert not made.snug and not made.shifted
    after(made, .3)
    assert np.abs(went(made, "lid")).max() < .1
    for n in range(800):
        made.grab("lid", (0, 0, 33), (0, 0, 33 + n / 20))
        made.step()
    assert went(made, "lid")[2] > 25 and np.abs(went(made, "base")).max() < 1
    assert made.pulling == pytest.approx(made.things[made.place["lid"]].mass * 1e-3 * G, rel=.05)
    made.hand = None
    after(made, 1)
    assert went(made, "lid")[2] < 15  # let go, it falls


def test_a_peg_fits_its_hole(scene):
    base = part("base", box(60, 40, 15).hole(5, "top", (10, 0), depth=12))
    part("peg", cylinder(d=4.8, h=30).move(x=10, z=3))
    made = after(scene(), 1)
    assert not made.snug and np.abs(went(made, "peg")).max() < .3
    made.grab("peg", (10, 0, 33), (10, 0, 80))
    assert went(after(made, .5), "peg")[2] > 20 and base


def test_what_is_too_fine_to_simulate_stays_together(scene):
    wheel = gear(60, .5, h=8, dish="none")
    part("hub", box(60, 60, 8) - gear(60, .52, h=8, dish="none"))
    part("core", wheel)
    made = scene()
    assert made.snug == [("hub", "core")] and len(made.things) == 1
    assert scene_rows(run(made, .5))[0] == "taken to hold together, since the hole between them is too fine to simulate: hub and core"


def test_a_scan_with_holes_is_wrapped(scene):
    from xeode3d.bodies import Loose, MeshBody
    points = np.array([[x, y, z] for x in (0, 40) for y in (0, 30) for z in (0, 20)], float)
    lid_off = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4]])
    part("scan", MeshBody(Loose(points, lid_off)))
    found = run(scene(), .5)
    assert found["wrapped"] == ["scan"] and thing(found, "scan")["moved"] == [0, 0, 0]


# -- the start --------------------------------------------------------------------------------

def test_things_that_start_inside_each_other_part_gently(scene):
    part("stand", box(80, 60, 20))
    found = run(scene(add=["box phone 60 9 40 at 0 0 16 mass 100"]), 1)
    assert found["shifted"] == {"phone": pytest.approx(4, abs=.3)} and not found["inside"]
    assert np.abs(thing(found, "phone")["moved"]).max() < 5 and thing(found, "phone")["on"] == ["stand"]
    assert "started inside something, and was moved out first: phone by" in scene_rows(found)[0]


def test_a_fast_ball_does_not_fly_through_a_thin_sheet(scene):
    part("sheet", box(60, 60, .8))
    made = after(scene(hold=["sheet"], ground=-300, add=["sphere shot 5 at 3 4 1200 mass 3"]), .8)
    assert -went(made, "shot")[2] == pytest.approx(1199.2, abs=.1)


def test_how_heavy_things_are(scene):
    cube = part("cube", box(40, 40, 40))
    part("sheet", box(40, 40, 2).move(x=50))
    part("motor", box(20, 20, 20).move(x=100), buy="a motor")
    made = scene(infill=15, mass={"motor": 90}, add=["sphere ball 10 at 0 0 50"])
    mass = {t.names[0]: t.mass for t in made.things}
    skin = 6 * 40 * 40 * 1.2
    assert mass["cube"] == pytest.approx((skin + .15 * (64_000 - skin)) * .00124, rel=.01)
    assert mass["sheet"] == pytest.approx(3200 * .00124, rel=.01) and mass["motor"] == 90
    assert mass["ball"] == pytest.approx(math.pi * 1000 / 6 / 1000, rel=.01)  # as heavy as water
    assert cube and "printed with 15 % infill" in scene_basis(run(made, .2))


def test_a_lid_stops_where_it_meets_its_own_box(scene):
    """The two sides of a hinge don't collide here, so the joint has to end where the build found that they would."""
    base = part("base", box(60, 40, 20) + box(60, 4, 50).move(y=26))  # a wall behind the hinge
    lid = part("lid", box(60, 37, 3).move(y=-1.5, z=22.2))
    pivot("back", base, lid, at=(0, 18.5, 23.7), axis="-x", range_deg=(0, 170))
    made = scene(hold=["base"], drive={"back": 170})
    (hit,) = made.report["motion"][0]["hits"]
    assert hit["from"] == pytest.approx(98.6, abs=.5)
    (joint,) = run(made, 2.5)["joints"]
    assert joint["to"] == pytest.approx(hit["from"], abs=.5) and joint["range"][1] == pytest.approx(hit["from"])


def test_a_hand_on_a_joint(scene):
    base = part("base", box(80, 60, 30, round=3).hollow(2))
    lid = part("lid", box(80, 60, 3, round=3).on_top_of(base))
    hinge("lid_hinge", base, lid)
    made = scene(drive={"lid_hinge": [[0, 0], [.1, 20]]})
    assert after(made, .3).value("lid_hinge") == pytest.approx(20, abs=.2)
    made.take("lid_hinge", 400)  # farther than it goes, and all at once
    places = [(made.step(), made.value("lid_hinge"))[1] for _ in range(1000)]
    assert places[-1] == pytest.approx(110, abs=.3) and np.diff(places).max() / STEP < 1.15 * 110 / SWEEP
    made.take("lid_hinge", 45)
    assert after(made, 1).value("lid_hinge") == pytest.approx(45, abs=.3)
    made.take("lid_hinge", None)  # now it falls, whatever the scene had in mind for it
    assert after(made, 1).value("lid_hinge") == pytest.approx(0, abs=.1)
    made.reset()
    assert after(made, .3).value("lid_hinge") == pytest.approx(20, abs=.2)


def test_a_reset_starts_over(scene):
    part("tower", box(20, 20, 100))
    made = scene(push=[{"part": "tower", "at": [-10, 0, 100], "force": [.5, 0, 0]}])
    first = after(made, .4).poses()
    made.reset()
    assert np.abs(went(made, "tower")).max() < 1e-9 and made.data.time == 0
    assert after(made, .4).poses() == pytest.approx(first, abs=1e-9)


# -- cutting parts into pieces -------------------------------------------------------------------

def filled(shape, near=None):
    """How many pieces there are, and how much they are too large, as a part of the volume."""
    body = meshed(shape, .03, .35).solid()
    cut = convex(body, near)
    whole = Manifold.batch_boolean([Manifold.hull_points(c) for c in cut], OpType.Add)
    assert (body - whole).volume() < .003 * body.volume()  # nothing is missing
    return len(cut), (whole - body).volume() / body.volume()


def test_flat_parts_are_cut_exactly():
    assert filled(box(20, 30, 40)) == (1, 0)
    assert filled(box(80, 50, 30).hollow(2)) == (5, pytest.approx(0, abs=1e-6))
    stand = box(80, 90, 5) + box(80, 5, 100).rotate(x=-20).move(y=20, z=2) + box(80, 5, 14).move(y=-28, z=5)
    assert filled(stand) == (3, pytest.approx(0, abs=1e-6))


def test_round_parts_come_close():
    number, extra = filled(box(80, 50, 30, round=6).hollow(2))
    assert number < 25 and extra < .02
    number, extra = filled(tube(od=30, id=24, h=40))
    assert number < 25 and extra < .1


def test_small_holes_count_only_near_something():
    plate = box(60, 40, 5).hole(5, at=[(-20, 0), (20, 0)])
    assert filled(plate)[0] == 1
    number, extra = filled(plate, np.array([[15, -5, 0], [25, 5, 5]]))
    assert 8 <= number < 30 and extra < 1.1 * math.pi * 2.5 ** 2 * 5 / plate.volume  # only one hole is still filled


def test_balls_and_rods_are_known_as_such():
    kind = lambda shape: form(convex(meshed(shape, .03, .35).solid())[0])
    assert kind(sphere(d=20))[0] == "ball" and kind(box(5, 6, 7))[0] == "box"
    name, size, middle, turned = kind(cylinder(d=2, h=64).rotate(y=90))  # its corners are all equally far from its middle, as those of a ball are
    assert name == "cylinder" and size == pytest.approx([1, 32, 0], abs=.01) and middle == pytest.approx([0, 0, 32], abs=.01)
    assert turned == pytest.approx([math.sqrt(.5), 0, math.sqrt(.5), 0])
    assert kind(cylinder(d=20, h=10).chamfer(2, "top"))[0] == "mesh"


@pytest.mark.parametrize("line, shape", [("box a 10 20 30", box(10, 20, 30)), ("cylinder a 12 30", cylinder(d=12, h=30)), ("cone a 20 8 30", cone(d1=20, d2=8, h=30))])
def test_added_things_are_turned_as_in_model_py(line, shape):
    (read,), _ = parse(f"{line} at 1 2 3 turn 30 40 50")
    thing, body = loose(read)
    low, high = shape.rotate(30, 40, 50, about=(0, 0, 0)).move(1, 2, 3).extent  # `at` is where the middle of its underside is, turned or not
    assert np.array(body.bounding_box()) == pytest.approx([*low, *high], abs=.02)  # what one sees
    assert np.array(_ends(thing.forms[0])).ravel() == pytest.approx([*low, *high], abs=.02)  # what the engine has


def test_weights():
    volume, middle, turning = weight(meshed(box(20, 30, 40).move(5, 6, 7)).solid())
    assert volume == pytest.approx(24_000) and middle == pytest.approx([5, 6, 27])
    assert np.diag(turning) == pytest.approx([24_000 * (30 ** 2 + 40 ** 2) / 12, 24_000 * (20 ** 2 + 40 ** 2) / 12, 24_000 * (20 ** 2 + 30 ** 2) / 12])


# -- the command ------------------------------------------------------------------------------------

BOX = '''from xeode3d import *
base = part("base", box(80, 60, 30, round=3).hollow(2), material="PETG")
lid = part("lid", box(80, 60, 3, round=3).on_top_of(base))
hinge("lid_hinge", base, lid)
'''


def play(project, **what):
    (project.root / "tabs").mkdir(exist_ok=True)
    (project.root / "tabs" / "try.json").write_text(json.dumps(what))


def said(project, capsys, *args):
    code = main(["-C", str(project.root), "simulate", *args])
    return code, capsys.readouterr().out.strip()


def test_the_command(project, capsys):
    project.write(BOX)
    code, text = said(project, capsys)
    assert code == 0 and text.startswith("lid_hinge: stays at 0 deg\nstays in place: base\nsimulated for 5 s: gravity, contact, friction 0.4")
    play(project, say="Shut the ball in", drive={"lid_hinge": [[0, 100], [1, 100], [2, 5]]}, add=["sphere ball 16 at 0 0 60 mass 5"], hold=["base"], seconds=3)
    code, text = said(project, capsys, "--picture")
    assert code == 0 and "ball falls" in text and "lid_hinge: driven to 5 deg, which takes up to" in text
    assert "only moved, not simulated: lid_hinge" in text and text.endswith(f"picture: {project.root / 'look.png'}") and (project.root / "look.png").stat().st_size > 5_000
    assert count(text) < 200
    code, text = said(project, capsys, "--seconds", "0")
    assert code == 0 and text.startswith("simulated for 0 s")


@pytest.mark.parametrize("what, wrong", [
    ({"hold": ["bse"]}, "hold: no part called bse; there is base, lid, lid_hinge_pin"),
    ({"drive": {"lid": 90}}, "drive: no joint called lid; there is lid_hinge"),
    ({"drive": {"lid_hinge": 150}}, "drive: lid_hinge can't be at 150, since it goes from 0 to 110"),
    ({"drive": {"lid_hinge": [[1, 0], [0, 20]]}}, "drive should be joints with a place each"),
    ({"add": ["ball 16 at 0 0 60"]}, "add: line 1: no shape called ball"),
    ({"add": ["box lid 1 2 3"]}, "add: there is already something called lid"),
    ({"push": [{"part": "lid", "force": [0, 0, 1]}]}, "push should be a list such as"),
    ({"gravity": 1}, "there is no 'gravity'"),
    ({"seconds": 1e9}, "seconds should be at most 60"),
])
def test_scenes_that_make_no_sense(project, what, wrong):
    project.write(BOX)
    play(project, **what)
    with pytest.raises(ProjectError, match="tabs/try.json") as e:
        project.simulate()
    assert wrong in str(e.value)


def test_a_scene_that_is_not_json(project, capsys):
    project.write(BOX)
    play(project)
    (project.root / "tabs" / "try.json").write_text("{hold: base}")
    code, text = said(project, capsys)
    assert code == 1 and text.startswith("FAILED: tabs/try.json isn't valid JSON")


# -- gears and loops that carry a load

def lifting(first, *more):
    """Gears of module 1.5 in a row, two for each step, with an arm on the last one. Gives the arm's weight times its lever, in N m."""
    base, turn, at = part("base", box(300, 10, 60).move(80, 40, 0), "aluminum"), None, 0
    for n, (small, large) in enumerate((first, *more)):
        y = -20 * n
        a = part(f"a{n}", gear(small, 1.5, 10, bore=5).rotate(x=90, about=(0, 0, 0)).move(at, y, 0), "steel")
        b = part(f"b{n}", gear(large, 1.5, 10, bore=5).rotate(x=90, about=(0, 0, 0)).move(at, y, 0).mesh_with(a), "aluminum")
        fasten(turn, a) if turn else pivot("motor", base, a, at=a, range_deg=(-3600, 3600))
        at += .75 * (small + large)
        gears(f"g{n}", a, b)
        turn = b
        pivot(f"turn{n}", base, b, at=b, range_deg=(-360, 360))
    arm = part("arm", box(200, 20, 40).move(at + 100, y - 25, -20), "aluminum")
    fasten(turn, arm)
    return arm.shape.volume * 2.7e-6 * G * .1


@pytest.mark.parametrize("steps", [[(14, 56)], [(12, 60), (12, 48)]])
def test_gears_do_not_slip_under_a_heavy_arm(scene, steps):
    """The pinion weighs next to nothing. It has to take the arm along all the same, with the arm's torque divided by the ratio."""
    ratio, torque = math.prod(b / a for a, b in steps), lifting(*steps)
    made = scene(hold=["base"], ground=False, drive={"motor": [[0, 0], [3, 20 * ratio]]})
    joint = next(j for j in run(made, 3.5)["joints"] if j["id"] == "motor")
    assert joint["to"] == pytest.approx(20 * ratio, abs=.02 * ratio)
    assert abs(made.value(f"turn{len(steps) - 1}")) == pytest.approx(20, abs=.05)
    assert joint["needs"] == pytest.approx(torque / ratio, rel=.03)  # level at first


def press(wall=False):
    """A crank of 20 mm with a rod of 60 mm that holds up 1.7 kg of steel."""
    base = part("base", box(100, 10, 200).move(0, 40, -60), "aluminum")
    crank = part("crank", plate([(0, 0, 12), (0, 20, 12)], 5).rotate(x=90, about=(0, 0, 0)).move(0, 5, 0), "aluminum")
    rod = part("rod", plate([(0, 20, 10), (0, 80, 10)], 5).rotate(x=90, about=(0, 0, 0)).move(0, -1, 0), "aluminum")
    load = part("load", box(60, 60, 60).move(0, -45, 50), "steel")
    pivot("turn", base, crank, at=(0, 0, 0), axis="y", range_deg=(-170, 170))
    pivot("pin", crank, rod, at=(0, 0, 20), axis="y", range_deg=(-170, 170))
    pivot("wrist", rod, load, at=(0, 0, 80), axis="y", range_deg=(-170, 170))
    slider("lift", base, load, axis="z", range_mm=(-60, 60))
    if wall:
        part("wall", box(40, 40, 20).move(0, -45, 20), "steel")


def test_a_crank_carries_a_heavy_load(scene):
    press()
    made = scene(hold=["base"], ground=False, drive={"turn": [[0, 0], [2, 90]]})
    joint = next(j for j in run(made, 2.5)["joints"] if j["id"] == "turn")
    height = lambda a: 20 * math.cos(a) + math.sqrt(60 ** 2 - (20 * math.sin(a)) ** 2) - 80
    assert joint["to"] == pytest.approx(90, abs=.1) and made.value("lift") == pytest.approx(height(math.pi / 2), abs=.1)
    most = max(60 ** 3 * 7.85e-6 * G * (height(a) - height(a + 1e-4)) / .1 for a in (math.radians(d) for d in range(90)))  # from the work it does
    assert joint["needs"] == pytest.approx(most, rel=.03)


def test_a_firm_drive_does_not_push_through_a_wall(scene):
    press(wall=True)
    made = scene(hold=["base", "wall"], ground=False, drive={"turn": [[0, 0], [2, 90]]})
    (deep,) = (deep for pair, deep in (run(made, 2.5), made.meets())[1].items())
    assert deep < 1 and 50 < made.value("turn") < 60  # it meets the wall after 10 mm, at 52 degrees


def test_a_hand_on_a_stretched_loop_does_not_tear_it(scene):
    """The scene holds the crank at its highest point, and somebody pulls the load higher still."""
    press()
    made = scene(hold=["base"], ground=False, drive={"turn": 0})
    made.take("lift", 5)
    for _ in range(1000):
        made.step()
    assert abs(made.value("lift")) < .5 and abs(made.value("turn")) < .5


@pytest.mark.parametrize("angle", [30, 100])
def test_a_slider_in_a_loop_starts_where_the_crank_has_it(scene, angle):
    """It closes the loop, so nothing but the other joints says where it is. It used to start where it was modelled, and was torn into place."""
    press()
    made = scene(hold=["base"], ground=False, drive={"turn": [[0, angle], [1, angle + 5]]})
    height = lambda a: 20 * math.cos(a) + math.sqrt(60 ** 2 - (20 * math.sin(a)) ** 2) - 80
    assert made.value("lift") == pytest.approx(height(math.radians(angle)), abs=.01)
    joint = next(j for j in run(made, 1.2)["joints"] if j["id"] == "turn")
    assert joint["to"] == pytest.approx(angle + 5, abs=.1) and joint["needs"] < .45
