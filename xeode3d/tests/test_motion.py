import math
import time

import numpy as np
import pytest
from conftest import WINDOWS

from xeode3d import bevel, box, cylinder, design, fasten, gear, gears, hinge, imported, part, pivot, ring_gear, screws, slider, slot, snap, tube
from xeode3d.errors import DesignError
from xeode3d.linkage import Linkage
from xeode3d.motion import Mover
from xeode3d.testing import motion_rows
from xeode3d.worker import measure


@pytest.fixture
def built(tmp_path):
    """Measures the parts made so far, as a build does."""
    count = iter(range(99))

    def measured():
        out = tmp_path / str(next(count))
        out.mkdir()
        return measure(design.current, out)
    return measured


def lidded(wall=2.0):
    base = part("base", box(80, 50, 30).hollow(wall))
    lid = part("lid", box(80, 50, 3).on_top_of(base))
    hinge("lid_hinge", base, lid, edge="back", range_deg=(0, 110))
    return base, lid


def one(report):
    (test,) = report["motion"]
    return test


def shared(a, b):
    return sum(s.volume for item in (a.intersect(b) or []) for s in item.solids())


def test_a_lid_that_hits_something_is_caught(built):
    """The acceptance check of the motion milestone. The angle is confirmed with exact shapes, which the sweep doesn't use."""
    import build123d as bd
    _, lid = lidded()
    post = part("post", box(6, 6, 60).move(y=40))
    report = built()
    (hit,) = one(report)["hits"]
    assert (hit["a"], hit["b"]) == ("lid", "post") and hit["to"] == 110
    joint = design.current.joints["lid_hinge"]
    opened = lambda angle: lid.raw.rotate(bd.Axis(joint.origin, joint.axis), angle)
    assert shared(opened(hit["from"] - .5), post.raw) < .01 < shared(opened(hit["from"] + .5), post.raw)
    (row,) = motion_rows(report)
    assert row.startswith(f"HIT lid_hinge: lid runs into post at {hit['from']:.1f} deg, near (") and row.endswith("x 13.2 mm")


def spun(kind):
    """Something that turns about the middle, 18.5 mm wide towards +y where it stands."""
    import build123d as bd
    if kind == "octagon":
        return bd.Rot(0, 0, 22.5) * bd.extrude(bd.RegularPolygon(18.5 / math.cos(math.pi / 8), 8), 10)
    if kind == "cam":
        return bd.Pos(0, -1, 5) * bd.Cylinder(19.5, 10)
    if kind == "flat":
        return bd.Pos(0, 0, 5) * bd.Cylinder(20, 10) - bd.Pos(0, 28.5, 5) * bd.Box(60, 20, 20)
    if kind == "knob":
        return bd.Pos(0, 0, 5) * bd.fillet(bd.Cylinder(18.5, 10).edges(), 2)
    return bd.Pos(0, 0, 5) * bd.Cylinder(18.5, 10)


@pytest.mark.parametrize("kind,corner", [("octagon", 18.5 / math.cos(math.pi / 8)), ("cam", 20.5), ("flat", 20), ("disc", 0), ("knob", 0)])
def test_only_what_is_round_can_turn_unseen(built, kind, corner):
    """Whatever is round takes the same room however far it turns. An octagon and a cam look much like that."""
    base = part("base", box(80, 60, 4).move(z=-4))
    knob = part("knob", spun(kind))
    part("wall", box(80, 6, 20).move(y=22))  # .5 mm from the knob as it stands
    pivot("turn", base, knob, at=(0, 0, 0), axis="z", range_deg=(0, 350))
    report = built()
    hits = one(report)["hits"]
    assert bool(hits) == bool(corner)
    if corner:
        assert hits[0]["a"] == "knob" and hits[0]["b"] == "wall" and hits[0]["size"][1] == pytest.approx(corner - 19, abs=.05)


def test_a_free_lid_is_free(built):
    lidded()
    report = built()
    assert one(report)["hits"] == [] and one(report)["moves"] == [["lid"]]
    assert motion_rows(report) == ["joints move freely: lid_hinge 0 to 110 deg"]


def test_a_drawer_meets_its_stop(built):
    case = part("case", box(80, 60, 40).hollow(3, open="front"))
    tray = part("tray", box(73, 56, 20).move(y=-1.5, z=3.3))
    slider("drawer", case, tray, axis="-y", range_mm=(0, 45))
    assert one(built())["hits"] == []
    part("stop", box(10, 3, 12).move(y=-50))
    (hit,) = one(built())["hits"]
    assert hit["from"] == pytest.approx(19, abs=.05)  # the tray ends at -29.5, and the stop begins at -48.5
    assert hit["size"] == pytest.approx([10, 3, 8.7])


def test_thin_things_are_not_jumped_over(built):
    """A sheet thinner than the distance between two looks, in the way of a long slide."""
    base = part("base", box(300, 20, 4))
    cart = part("cart", box(10, 10, 10).move(x=-130, z=4))
    part("foil", box(.3, 20, 20).move(x=40, z=4))
    slider("run", base, cart, axis="x", range_mm=(0, 250))
    (hit,) = one(built())["hits"]
    assert hit["b"] == "foil" and hit["from"] == pytest.approx(130 + 40 - .15 - 5, abs=.05)


def test_gears(built):
    a = part("a", gear(20, 1.5, 6, bore=5))
    part("b", gear(33, 1.5, 6, bore=5).mesh_with(a))
    gears("drive", a, design.current.parts["b"])
    report = built()
    assert motion_rows(report) == ["joints move freely: drive 0 to 594 deg"]  # until the larger one has turned once
    where = Linkage.planned(report["linkage"]).moved({"drive": 33})
    turn = lambda m: math.degrees(math.atan2(m[1, 0], m[0, 0]))
    assert turn(where["a"]) == pytest.approx(33) and turn(where["b"]) == pytest.approx(-20)


def turned(where, id, axis="z"):
    """How far a part has turned, in degrees, seen from what stands still."""
    m, (i, j) = where[id], {"x": (1, 2), "z": (0, 1)}[axis]
    return math.degrees(math.atan2(m[j, i], m[i, i]))


def forked():
    """A fork that turns around the shaft down its middle, which drives a wheel in the fork."""
    base = part("base", tube(od=60, id=30, h=5).move(z=40))
    fork = part("fork", tube(od=29, id=12, h=5).move(z=40))
    pin = part("pin", bevel(16, 32, 1).rotate(x=180).move(z=20))
    crown = part("crown", bevel(32, 16, 1).mesh_with(pin))
    pivot("swivel", base, fork, at=(0, 0, 40), axis="z")
    pivot("spindle", base, pin, at=pin, axis="z")
    pivot("roll", fork, crown, at=crown)
    gears("drive", pin, crown)
    return base


def test_a_gear_on_a_turning_fork_rolls_around_the_other(built):
    forked()
    report = built()
    links = Linkage.planned(report["linkage"])
    assert report["linkage"]["drivers"] == ["swivel", "spindle"] and links.relations[0].keys() == {0, 1, 2}
    held = links.moved({"swivel": 60})  # the shaft is held, as by a motor
    assert turned(held, "pin") == pytest.approx(0) and abs(links.settled({"swivel": 60})[2]) == pytest.approx(30)
    along = links.moved({"swivel": 60, "roll": 0})  # the wheel is held, so the shaft has to come along
    assert turned(along, "pin") == pytest.approx(60) and along["crown"] == pytest.approx(along["fork"])
    assert motion_rows(report) == ["joints move freely: swivel 0 to 360 deg, spindle 0 to 360 deg"]


def test_the_wrong_way_around_teeth_collide(built):
    """The same fork with the wheel's gear held to it: now it can't turn unless the shaft comes along, which stands still."""
    base = forked()
    parts = design.current.parts
    fasten(parts["fork"], parts["crown"])
    fasten(base, parts["pin"])
    del design.current.joints["roll"], design.current.joints["drive"], design.current.joints["spindle"]
    assert "HIT swivel: crown runs into pin" in " ".join(motion_rows(built()))


def test_planet_gears(built):
    """The ring stands still, so the arm turns by teeth of the sun / (sun + ring) of what the sun does."""
    sun = part("sun", gear(16, 1, 6))
    planet = part("planet", gear(16, 1, 6).mesh_with(sun, angle=30))
    ring = part("ring", ring_gear(48, 1, 6).mesh_with(planet, angle=210))
    arm = part("arm", cylinder(d=12, h=3).move(*planet.center[:2], z=10))
    pivot("input", ring, sun, at=(0, 0, 0), axis="z")
    pivot("output", ring, arm, at=(0, 0, 0), axis="z")
    pivot("axle", arm, planet, at=planet, axis="z")
    gears("inner", sun, planet)
    gears("outer", planet, ring)
    report = built()
    assert report["linkage"]["drivers"] == ["input"]
    where = Linkage.planned(report["linkage"]).moved({"input": 80})
    assert turned(where, "arm") == pytest.approx(20) and turned(where, "ring") == pytest.approx(0)
    assert motion_rows(report) == ["joints move freely: output 0 to 360 deg"]  # the slowest, so the sun turns four times
    assert one(report)["with"]["input"] == [0, 1440]


def test_gears_whose_joint_closes_a_loop(built):
    base, link = four_bars()
    fourth = part("wheel", gear(20, 1, 3).move(80, 0, 10))
    fasten(design.current.parts["rocker"], fourth)
    other = part("other", gear(40, 1, 3).mesh_with(fourth, angle=-90))
    pivot("out", base, other, at=other, axis="z")
    gears("train", fourth, other)
    report = built()
    assert report["linkage"]["drivers"] == ["turn"]
    where = Linkage.planned(report["linkage"]).moved({"turn": 100})
    assert abs(turned(where, "rocker")) > 5 and turned(where, "other") == pytest.approx(-turned(where, "rocker") / 2, abs=1e-3)


def test_joints_that_turn_each_other_cannot_be_put_anywhere(built):
    a = part("a", gear(20, 1, 6))
    b = part("b", gear(40, 1, 6).mesh_with(a))
    base = part("base", box(90, 50, 3).move(x=20, z=-9))
    pivot("one", base, a, at=a)
    pivot("two", base, b, at=b)
    gears("pair", a, b)
    links = Linkage.planned(built()["linkage"])
    assert turned(links.moved({"one": 40, "two": -20}), "b") == pytest.approx(-20)
    with pytest.raises(DesignError) as e:
        links.moved({"one": 40, "two": 20})
    assert "one, two turn each other" in e.value.cause


def test_what_overlaps_already_is_not_called_free(built):
    a = part("a", gear(20, 1.5, 6))
    b = part("b", gear(33, 1.5, 6).mesh_with(a).rotate(z=4, about=(39.75, 0, 0)))
    gears("drive", a, b)
    report = built()
    assert report["overlaps"]
    assert motion_rows(report) == ["drive 0 to 594 deg: not tested for b hitting a, which overlap already"]


CORNERS = (0, 0), (0, 20), (60, 45), (80, 0)  # of a linkage of four bars; the last bar is the base


def four_bars():
    def bar(id, a, b, z):
        return part(id, slot(math.dist(a, b) + 8, 8, 3).rotate(z=math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))).move((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, z))
    a, b, c, d = CORNERS
    base = part("base", box(100, 10, 4).move(x=40, z=-8))
    crank, link, rocker = bar("crank", a, b, 0), bar("link", b, c, 4), bar("rocker", d, c, 0)
    pivot("turn", base, crank, at=(*a, 0))
    pivot("second", crank, link, at=(*b, 0))
    pivot("third", link, rocker, at=(*c, 0))
    pivot("fourth", base, rocker, at=(*d, 0))
    return base, link


def test_a_loop_of_joints_stays_closed(built):
    four_bars()
    report = built()
    assert motion_rows(report) == ["joints move freely: turn 0 to 360 deg"]  # one joint moves all of them
    a, b, c, d = map(np.array, CORNERS)
    links = Linkage.planned(report["linkage"])
    for angle in (45, 100, 215, 360):
        where = links.moved({"turn": angle})
        at = lambda id, p: (where[id] @ (*p, 0, 1))[:2]
        assert at("crank", b) == pytest.approx(20 * np.array([-math.sin(math.radians(angle)), math.cos(math.radians(angle))]))
        assert at("link", b) == pytest.approx(at("crank", b), abs=1e-5)
        assert at("link", c) == pytest.approx(at("rocker", c), abs=1e-5)
        assert np.linalg.norm(at("rocker", c) - d) == pytest.approx(math.dist(c, d))


def test_a_loop_that_locks(built):
    base, link = four_bars()
    pivot("extra", base, link, at=(30, 60, 0))
    assert motion_rows(built()) == ["FAULT turn: it can't move at all, since its loop of joints has no play"]


def test_a_loop_that_only_goes_part_of_the_way(built):
    """Two bars of 45 and 30 mm can't let their ends come farther apart than 75 mm, or closer than 15. The shorter one turns
    all the way round, so that is what the parts are tested with."""
    turned, fixed = np.array([50 * math.cos(math.pi / 4), 50 * math.sin(math.pi / 4)]), np.array([60, 0])
    apart = np.linalg.norm(fixed - turned)
    way, along = (fixed - turned) / apart, (45 ** 2 - 30 ** 2 + apart ** 2) / (2 * apart)
    knee = turned + way * along + np.array([-way[1], way[0]]) * math.sqrt(45 ** 2 - along ** 2)
    base = part("base", box(100, 10, 4).move(x=30, z=-8))
    crank, link, rocker = (part(id, box(4, 4, 3).move(*at, z)) for id, at, z in (("crank", turned, 0), ("link", knee, 5), ("rocker", fixed, 10)))
    pivot("turn", base, crank, at=(0, 0, 0), range_deg=(-60, 120))
    pivot("second", crank, link, at=(*turned, 0))
    pivot("third", link, rocker, at=(*knee, 0))
    pivot("fourth", base, rocker, at=(*fixed, 0))
    report = built()
    ends = [math.degrees(math.acos((50 ** 2 + 60 ** 2 - far ** 2) / (2 * 50 * 60))) - 45 for far in (15, 75)]
    whole, test = report["motion"]
    assert (whole["joint"], whole["range"], whole["stuck"]) == ("fourth", [0, 360], None)
    assert test["joint"] == "turn" and test["stuck"] == pytest.approx(ends, abs=1)
    assert motion_rows(report) == [f"FAULT turn: its loop of joints only lets it go from {test['stuck'][0]:.1f} to {test['stuck'][1]:.1f} deg", "joints move freely: fourth 0 to 360 deg"]
    assert motion_rows(report)[0].startswith("FAULT turn: its loop of joints only lets it go from -3")


def test_a_clip_may_bend_where_it_is_made_to(built, tmp_path):
    base, lid = lidded()
    snap("clip", lid, base, side="front")
    report = built()
    assert one(report)["hits"] == [] and len(report["gives"]) == 1
    # Without that allowance, the hook runs into its window at once.
    shapes = {id: p.shape for id, p in design.current.parts.items()}
    (hit,) = Mover(report | {"gives": []}, shapes).sweep("lid_hinge")["hits"]
    assert (hit["a"], hit["b"]) == ("lid", "base") and hit["from"] < 1


def test_parts_ride_along_with_what_they_touch(built):
    base, lid = lidded()
    knob = part("knob", cylinder(d=8, h=10).on_top_of(lid))
    foot = part("foot", box(10, 10, 5).below(base))
    report = built()
    where = Linkage.planned(report["linkage"]).moved({"lid_hinge": 90})
    assert (where["knob"] == where["lid"]).all() and (where["foot"] == np.eye(4)).all() and (where["base"] == np.eye(4)).all()
    assert (where["lid_hinge_pin"] == np.eye(4)).all()  # it touches both sides, and turning it changes nothing
    assert report["doubts"] == []
    assert (where["knob"] @ (*knob.center, 1))[1] > base.back  # it swung over the hinge
    assert foot.top == base.bottom


def test_a_part_between_two_sides_is_asked_about(built):
    base, lid = lidded()
    hook = part("hook", box(10, 3, 21).in_front_of(base).move(z=12))
    lid.add(box(12, 5, 3).in_front_of(lid))
    report = built()
    (doubt,) = report["doubts"]
    assert doubt["part"] == "hook" and {doubt["with"], doubt["or"]} == {"base", "lid"}
    assert "fasten(lid, hook)" in motion_rows(report)[-1]
    fasten(lid, hook)
    report = built()
    assert report["doubts"] == [] and one(report)["moves"] == [["lid", "hook"]]


def test_screws_that_hold_a_lid_shut_come_out_first(built):
    base, lid = lidded(wall=4)
    screws("lid_screws", lid, base, "M3", at=[(0, -15)], posts=True)
    report = built()
    assert one(report)["out"] == ["lid_screws"] and one(report)["hits"] == []
    assert motion_rows(report) == ["joints move freely: lid_hinge 0 to 110 deg (with lid_screws taken out)"]


@pytest.mark.parametrize("first", ["motor", "table"])
def test_an_arm_on_gears_goes_through_its_own_range(built, first):
    """A motor's joint has no end, which says nothing about how far the arm behind it goes. A post stands at 200 deg of that."""
    base = part("base", box(260, 260, 5).move(z=-10))
    pinion = part("pinion", gear(15, 1, 8, bore=5))
    wheel = part("wheel", gear(60, 1, 8, bore=8).mesh_with(pinion, angle=180))
    arm = part("arm", box(10, 80, 6).move(-37.5, 40, 9))
    fasten(wheel, arm)
    away = math.radians(200)
    part("post", cylinder(d=10, h=40).move(-37.5 - 70 * math.sin(away), 70 * math.cos(away), -5))
    for name, turned in sorted({"motor": pinion, "table": wheel}.items(), key=lambda pair: pair[0] != first):
        pivot(name, base, turned, at=turned)
    gears("drive", pinion, wheel)
    report = built()
    test = one(report)
    assert test["joint"] == "table" and test["range"] == [0, 360] and test["with"] == {"motor": [-1440, 0]}
    (hit,) = test["hits"]
    assert {hit["a"], hit["b"]} == {"arm", "post"} and hit["from"] == pytest.approx(200 - math.degrees(math.asin(5 / 70) + math.asin(5 / 70)), abs=.2)


@pytest.mark.parametrize("first", ["motor", "arm"])
def test_a_joint_that_another_one_stops(built, first):
    """The arm turns by a third of what the motor does, which has its end first."""
    base = part("base", box(200, 100, 5).move(z=-10))
    pinion = part("pinion", gear(20, 1, 8, bore=5))
    wheel = part("wheel", gear(60, 1, 8, bore=8).mesh_with(pinion))
    for name, turned, ends in sorted([("motor", pinion, (-90, 90)), ("arm", wheel, (-100, 45))], key=lambda j: j[0] != first):
        pivot(name, base, turned, at=turned, range_deg=ends)
    gears("drive", pinion, wheel)
    report = built()
    assert motion_rows(report) == ["joints move freely: arm -30 to 30 deg", "arm could go from -100 to 45 deg, but motor moves along and is at the end of its own range there"]
    assert one(report)["with"] == {"motor": [-90, 90]}


def test_gears_that_may_not_turn_as_they_are(built):
    """One may only go from 10 to 20 deg, but then the other would have to be beyond its own range."""
    base = part("base", box(200, 100, 5).move(z=-10))
    one_, two = part("one", gear(20, 1, 8, bore=5)), None
    two = part("two", gear(20, 1, 8, bore=5).mesh_with(one_))
    pivot("left", base, one_, at=one_, range_deg=(10, 20))
    pivot("right", base, two, at=two, range_deg=(5, 40))
    gears("drive", one_, two)
    (row,) = motion_rows(built())
    assert row.startswith("FAULT") and "left" in row and "right" in row


def engine(first, stroke):
    """A crank of 20 mm that moves a piston up and down over a rod, and a post beside the crank."""
    base = part("base", box(200, 10, 220).move(0, 40, -90))
    crank = part("crank", (cylinder(d=12, h=5) + box(12, 20, 5).move(y=10) + cylinder(d=12, h=5).move(y=20)).rotate(x=90, about=(0, 0, 0)).move(0, 5, 0))
    rod = part("rod", (cylinder(d=10, h=5).move(y=20) + box(10, 60, 5).move(y=50) + cylinder(d=10, h=5).move(y=80)).rotate(x=90, about=(0, 0, 0)).move(0, -1, 0))
    piston = part("piston", box(20, 20, 20).move(0, -17, 70), "steel")
    part("post", cylinder(d=8, h=30).rotate(x=90, about=(0, 0, 0)).move(27, 20, 5))
    joints = {"lift": lambda: slider("lift", base, piston, axis="z", range_mm=stroke), "turn": lambda: pivot("turn", base, crank, at=(0, 0, 0), axis="y")}
    for name in sorted(joints, key=lambda name: name != first):
        joints[name]()
    pivot("pin", crank, rod, at=(0, 0, 20), axis="y", range_deg=(-360, 360))
    pivot("wrist", rod, piston, at=(0, 0, 80), axis="y", range_deg=(-90, 90))


@pytest.mark.parametrize("first", ["turn", "lift"])
def test_a_crank_moves_a_piston_whichever_is_named_first(built, first):
    """The piston turns back at both ends, so moving that one doesn't get the crank all the way round."""
    engine(first, (-40, 0))
    test = one(built())
    assert (test["joint"], test["range"], test["stuck"]) == ("turn", [0, 360], None)
    assert test["with"]["lift"] == pytest.approx([-40, 0], abs=.05)
    assert [(h["a"], h["b"], round(h["from"])) for h in test["hits"]] == [("crank", "post", 63), ("rod", "post", 67)]


def test_a_piston_that_should_go_farther_than_its_crank_lets_it(built):
    engine("lift", (-60, 0))
    whole, test = built()["motion"]
    assert whole["joint"] == "turn" and whole["hits"] and test["joint"] == "lift" and test["stuck"] == pytest.approx([-40, 0], abs=.05)


@pytest.mark.parametrize("long,at", [(700, 611.37), (2000, 1732.84), (2000, 1999.2)])
def test_a_thin_sheet_across_a_long_way(built, long, at):
    """A blade of 0.4 mm on a slide, and a sheet as thin in its way. Its looks are up to 1.4 mm apart."""
    rail = part("rail", box(long + 100, 20, 5).move(x=long / 2, z=-10))
    cart = part("cart", box(20, 20, 5).move(x=-12) + box(.4, 10, 20).move(z=0))
    part("gate", box(.4, 30, 30).move(at, 0, 2))
    slider("slide", rail, cart, axis="x", range_mm=(0, long))
    (hit,) = one(built())["hits"]
    assert {hit["a"], hit["b"]} == {"cart", "gate"} and hit["from"] == pytest.approx(at - .4, abs=.1)


@pytest.mark.parametrize("turns,at", [(1, 299.1), (5, 77.7), (10, 201.3)])
def test_a_thin_post_beside_a_long_arm(built, turns, at):
    """Half a meter out, one degree is almost 9 mm. After one turn, all the others are the same."""
    base = part("base", cylinder(d=60, h=10))
    arm = part("arm", (cylinder(d=20, h=6) + box(500, .5, 6).move(250)).move(z=10))
    part("post", cylinder(d=.6, h=30).move(494 * math.cos(math.radians(at)), 494 * math.sin(math.radians(at))))
    pivot("turn", base, arm, at=(0, 0, 10), axis="z", range_deg=(0, 360 * turns))
    (hit,) = one(built())["hits"]
    assert hit["from"] == pytest.approx(at - math.degrees(.55 / 494), abs=.02)


def test_many_turns_of_a_fast_shaft_take_no_time(built):
    """The slow shaft turns once while the fast one turns 36 times. Wheels lie right above each other, and a pin stands in the way of a lever on the fast shaft."""
    base = part("base", box(400, 300, 5).move(z=-30))
    slow = part("slow", gear(72, 1, 6, bore=8))
    middle = part("middle", gear(12, 1, 6, bore=5).mesh_with(slow, angle=0))
    second = part("second", gear(72, 1, 6, bore=5).move(42, 0, 6))
    fasten(middle, second)
    fast = part("fast", gear(12, 1, 6, bore=4).mesh_with(second, angle=0))
    lever = part("lever", (cylinder(d=8, h=4) + box(30, 1, 4).move(15)).move(84, 0, 12))
    fasten(fast, lever)
    part("pin", cylinder(d=1, h=60).move(84 + 26 * math.cos(1), -26 * math.sin(1), -20))
    for name, turned in (("p1", slow), ("p2", middle), ("p3", fast)):
        pivot(name, base, turned, at=turned)
    gears("g1", slow, middle)
    gears("g2", second, fast)
    began = time.monotonic()
    test = one(built())
    assert test["joint"] == "p1" and {(h["a"], h["b"]) for h in test["hits"]} == {("lever", "pin")} and time.monotonic() - began < (30 if WINDOWS else 8)
    assert test["with"]["p3"] == [0, 12960]

def test_what_contradicts_itself_is_a_fault(built):
    base, lid = lidded()
    fasten(base, lid)
    assert motion_rows(built()) == ["FAULT lid_hinge can't move, since lid is fastened to base"]


def test_a_tight_pass_is_told(built):
    base = part("base", box(100, 40, 4))
    cart = part("cart", box(10, 20, 10).move(x=-40, z=4))
    part("wall", box(20, 4, 20).move(x=20, y=12.3, z=4))
    slider("run", base, cart, axis="x", range_mm=(0, 80))
    test = one(built())
    assert test["hits"] == [] and test["close"]["gap"] == pytest.approx(.3, abs=.01)
    assert motion_rows(built())[-1].startswith("run: cart passes wall by only 0.3 mm at ")


def test_an_import_in_the_way(project, tmp_path):
    """The post is an imported file, whose solids are made only when the lid comes near."""
    import build123d as bd
    bd.export_step(box(6, 6, 60).raw, tmp_path / "post.step")
    project.library.add(tmp_path / "post.step")
    project.write('''
from xeode3d import *
base = part("base", box(80, 50, 30).hollow(2))
lid = part("lid", box(80, 50, 3).on_top_of(base))
hinge("lid_hinge", base, lid, edge="back", range_deg=(0, 110))
part("post", imported("post").move(y=40), buy="a post")
''')
    (hit,) = one(project.build())["hits"]
    assert (hit["a"], hit["b"]) == ("lid", "post") and 101 < hit["from"] < 103


def test_a_broken_surface_is_told(built):
    from xeode3d.bodies import Loose, MeshBody
    base = part("base", box(100, 40, 4))
    cart = part("cart", box(10, 10, 10).move(x=-40, z=4))
    points, triangles = MeshBody.from_exact(box(4, 10, 10).move(x=20, z=4)).arrays()
    part("scan", MeshBody(Loose(points, triangles[2:])))
    slider("run", base, cart, axis="x", range_mm=(0, 80))
    report = built()
    assert "not tested for cart hitting scan, since the surface of scan is broken" in motion_rows(report)[-1]


def test_a_check_that_fails_does_not_stop_the_build(built, monkeypatch):
    lidded()
    monkeypatch.setattr(Mover, "sweep", lambda *_: 1 / 0)
    assert motion_rows(built()) == ["FAULT moving lid_hinge couldn't be checked (ZeroDivisionError)"]


def test_several_joints_at_once(built):
    """An arm on an arm: the second turns about where the first has brought it."""
    base = part("base", box(20, 20, 4))
    upper = part("upper", box(50, 6, 4).move(x=25, z=6))
    lower = part("lower", box(50, 6, 4).move(x=75, z=12))
    pivot("shoulder", base, upper, at=(0, 0, 0))
    pivot("elbow", upper, lower, at=(50, 0, 0))
    where = Linkage.planned(built()["linkage"]).moved({"shoulder": 90, "elbow": 90})
    assert (where["lower"] @ (100, 0, 0, 1))[:3] == pytest.approx([-50, 50, 0], abs=1e-9)


def test_both_ways_from_the_model(built):
    """A lever that starts in the middle of its range is stopped on both sides, and each is told from the middle."""
    base = part("base", box(100, 60, 4))
    lever = part("lever", box(6, 40, 5).move(y=15, z=6))
    part("left_post", box(4, 4, 20).move(x=-25, y=25, z=4))
    part("right_post", box(4, 4, 20).move(x=15, y=30, z=4))
    pivot("swing", base, lever, at=(0, 0, 6), range_deg=(-90, 90))
    first, second = one(built())["hits"]
    assert (first["b"], second["b"]) == ("right_post", "left_post")
    assert -25 < first["from"] < -15 and 30 < second["from"] < 45
    assert first["to"] < first["from"] and second["to"] > second["from"]


def test_the_place_it_was_modelled_in_is_looked_at_exactly(built):
    lidded()
    report = built()
    shapes = {p.id: p.shape for p in design.current.parts.values()}
    (hit,) = Mover(report, shapes).sweep("lid_hinge", span=(-90, 61))["hits"]
    assert -.2 < hit["from"] <= 0 and hit["to"] == -90 and hit["volume"] > 1000


DESK = """from xeode3d import *
case = part("case", box(80, 60, 40).hollow(3, open="front"))
tray = part("tray", box(73, 56, 20).move(y=-1.5, z=3.3))
slider("drawer", case, tray, axis="-y", range_mm=(0, 45))
arm = part("arm", box(4, 50, 4).move(y=-60, z=30))
wall = part("wall", box(10, 10, 60).move(x=60, y=-60))
pivot("swing", case, arm, at=(0, -84, 32), axis="x", range_deg=(0, 40))
"""


def command(project, capsys, *args):
    from xeode3d.cli import main
    code = main(["-C", str(project.root), *args])
    return code, capsys.readouterr().out.strip()


def test_the_test_command_moves_joints(project, capsys):
    project.write(DESK)
    said = command(project, capsys, "build")[1]
    assert "\njoints move freely: drawer 0 to 45 mm, swing 0 to 40 deg\n" in said and said.endswith("CHECK wall touches nothing, so it floats")
    assert command(project, capsys, "test") == (0, "joints move freely: drawer 0 to 45 mm, swing 0 to 40 deg")
    assert command(project, capsys, "test", "drawer", "--range", "-4,20") == (1, command(project, capsys, "test", "drawer", "--range=-4,20")[1])
    code, said = command(project, capsys, "test", "swing", "--range", "-60,0", "--at", "drawer=45", "--as", "arm_down")
    assert code == 1 and said.startswith("HIT swing: arm runs into tray at -") and said.endswith("saved as tests/arm_down.json")
    assert "TEST arm_down: HIT swing" in command(project, capsys, "build")[1]
    for args, words in ((("swing", "--at", "lid=3"), "no joint called lid; there are drawer, swing"), (("swing", "--range", "5,1"), "range should be two numbers"),
                        (("swing", "--range", "0-90"), "--range 0-90: use A,B, such as --range 0,90"), (("swing", "--range", "5"), "range should be two numbers"),
                        (("swing", "--at", "drawer"), "--at drawer: use JOINT=N"), (("door",), "nothing here is called door; there is part case, tray, arm, wall; joint drawer, swing; saved test arm_down")):
        code, said = command(project, capsys, "test", *args)
        assert code == 1 and words in said, said


def test_a_picture_with_a_joint_moved(project, capsys):
    """The drawer is drawn where it is, and the picture is as wide as that."""
    project.write(DESK)
    options = {"views": ["right"], "size": 256, "explode": 0, "section": "", "hide": [], "only": ["case", "tray"], "path": project.root / "a.png"}
    project.build(options)
    project.build(options | {"pose": {"drawer": 45}, "path": project.root / "b.png"})
    from PIL import Image
    seen = [np.asarray(Image.open(project.root / f"{n}.png").convert("RGB")).astype(int) for n in "ab"]
    tray = [(np.abs(image - np.median(image[100:160, 100:160].reshape(-1, 3), axis=0)).sum(axis=2) < 12).sum() for image in seen]
    assert not np.array_equal(*seen) and all(tray)
    assert command(project, capsys, "look", "c.png", "--pose", "drawer=20")[0] == 0
    code, said = command(project, capsys, "look", "c.png", "--pose", "lid=20")
    assert code == 1 and "no joint called lid" in said
    assert "picture: " in command(project, capsys, "test", "drawer", "--range", "-4,20", "--picture", "d.png")[1]
