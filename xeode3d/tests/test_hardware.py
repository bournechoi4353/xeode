import math

import pytest

from xeode3d import bearing, box, corners, design, gear, gears, hinge, insert, motor, nut_trap, part, screws, snap
from xeode3d.clash import overlaps
from xeode3d.errors import DesignError


def whole():
    """Every part is one valid solid, and nothing overlaps that shouldn't."""
    parts = list(design.current.parts.values())
    assert overlaps(parts) == ([], [])
    for p in parts:
        assert p.raw.is_valid and (p.buy or len(p.raw.solids()) == 1), p.id
    return {p.id: p for p in parts}


def lidded(base=None, lid=3.0):
    base = part("base", base or box(60, 40, 20).hollow(2))
    return base, part("lid", box(60, 40, lid).on_top_of(base))


def turned(shape, joint, degrees):
    import build123d as bd
    axis = bd.Axis(joint.origin, joint.axis)
    return shape.raw.rotate(axis, degrees)


def shared(a, b):
    return sum(s.volume for item in (a.intersect(b) or []) for s in item.solids())


def test_what_is_pressed_in_sits_at_the_surface_that_is_there():
    """On a plate, beside an arm that stands out from it."""
    plate = box(60, 130, 12) + box(34, 30, 38).move(0, 0, 12)
    base, before = part("base", plate), plate.raw.volume
    feet, roll = insert("feet", base, "M3", at=(0, 50)), bearing("roll", base, "623", at=(0, -50))
    nut_trap(base, "M4", at=(20, 50), side="top")
    whole()
    assert round(feet.top, 3) == round(roll.top, 3) == 12
    assert before - base.raw.volume == pytest.approx(84.2 + 628.3 + 292.3, abs=.2)  # mm3, worked out by hand for each of the three


@pytest.mark.parametrize("edge", ["back", "front", "left", "right"])
def test_a_hinge_opens_without_hitting_anything(edge):
    base, lid = lidded()
    hinge("h", base, lid, edge=edge)
    whole()
    joint = design.current.joints["h"]
    opened = turned(lid, joint, 90)
    assert opened.bounding_box().max.Z > 40  # it swings up, not down
    for angle in range(0, 111, 10):
        assert shared(base.raw, turned(lid, joint, angle)) < .01, angle


def test_hinge_mistakes():
    base = part("base", box(60, 40, 4))
    with pytest.raises(DesignError, match="must sit on"):
        hinge("h", base, part("far", box(60, 40, 3).move(z=30)))
    with pytest.raises(DesignError, match="mm apart"):
        hinge("h", base, part("short", box(60, 30, 3).on_top_of(base)))


def test_clips_catch_in_their_windows():
    base, lid = lidded()
    snap("clip", lid, base, side="front", at=[-15, 15])
    whole()
    # Pulling the lid up must run into the wall.
    assert shared(base.raw, lid.shape.move(z=1).raw) > 1


@pytest.mark.parametrize("options,bought", [
    ({"posts": True}, {"M3 x 8 socket head screw (ISO 4762)", "M3 heat-set insert, 5.7 mm long, for a 4 mm hole"}),
    ({"posts": True, "hold": "thread", "head": "button"}, {"M3 x 10 button head screw (ISO 7380-1)"})])
def test_screws_into_a_hollow_box(options, bought):
    base, lid = lidded()
    screws("s", lid, base, "M3", at=corners(lid, 7), **options)
    parts = whole()
    assert {p.buy for p in parts.values() if p.buy} == bought and all(p.qty == 4 for p in parts.values() if p.buy)


@pytest.mark.parametrize("options", [{"hold": "nut", "sink": True}, {"hold": "thread", "head": "flat"}, {"hold": "insert"}])
def test_screws_into_a_solid_block(options):
    base, lid = lidded(box(60, 40, 12), lid=6)
    screws("s", lid, base, "M4", at=corners(lid, 9), **options)
    whole()
    if options.get("sink") or options.get("head") == "flat":
        assert design.current.parts["s"].shape.extent[1][2] <= lid.top + .01  # nothing sticks out


def test_screw_mistakes_say_what_to_do():
    base, lid = lidded()
    with pytest.raises(DesignError) as e:
        screws("s", lid, base, at=corners(lid, 8))
    assert "posts=True" in e.value.fix
    thin = part("thin", box(60, 40, 3).below(base))
    with pytest.raises(DesignError, match="deep"):
        screws("s", thin, part("thinner", box(60, 40, 3).below(thin)), side="top")


def test_other_hardware():
    base = part("base", box(60, 60, 12))
    bearing("b", base, "608")
    insert("i", base, "M3", at=corners(base, 6))
    nut_trap(base, "M4", at=(20, 0))
    assert set(whole()) == {"base", "b", "i"}


@pytest.mark.parametrize("a,b,module,angle", [(20, 33, 1.5, 37), (12, 50, 2, -100), (40, 40, 1, 0)])
def test_gears_mesh_all_the_way_round(a, b, module, angle):
    one = part("one", gear(a, module, 5, bore=4))
    two = part("two", gear(b, module, 5).mesh_with(one, angle=angle))
    drive = gears("drive", one, two)
    whole()
    assert math.dist(drive.origin[:2], drive.origin_b[:2]) == pytest.approx(module * (a + b) / 2)
    for i in range(6):  # through one tooth
        turn = 360 / a * i / 6
        x = one.shape.rotate(z=turn, about=drive.origin)
        y = two.shape.rotate(z=turn * drive.ratio, about=drive.origin_b)
        assert shared(x.raw, y.raw) < .01
    # The teeth really do reach into each other.
    assert shared(one.raw, two.shape.rotate(z=180 / b, about=drive.origin_b).raw) > .1


def test_fits_follow_the_process():
    from xeode3d import fit
    assert fit("press") < fit("snug") < fit("sliding") < fit("loose")
    design.start({"process": "cnc"}, {})
    assert fit() == .05
    design.start({"process": "magic"}, {})
    with pytest.raises(DesignError, match="magic"):
        fit()


# -- parts that are sunk into what they are mounted on

def clash():
    return {(o["a"], o["b"]): o["volume"] for o in overlaps(list(design.current.parts.values()))[0]}


def test_a_motor_in_a_wall_is_told():
    """Its plate touches it on purpose, so that pair used to be left out. The wall stands 18 mm from its middle, and it needs 21.15."""
    bracket = part("bracket", box(70, 60, 3) + box(3, 60, 50).move(19.5, 0, 3))
    motor("m", bracket, "NEMA 17", at=(0, 0), side="top", head="button")
    assert clash()["bracket", "m"] > 3000


def test_lock_nuts_in_a_wall_are_told():
    channel = part("channel", box(80, 40, 3) + box(80, 3, 30).move(0, -10, -30))
    screws("bolts", part("plate", box(80, 40, 3).move(0, 0, 3)), channel, "M4", at=[(-25, -6), (25, -6)], hold="locknut")
    assert list(clash()) == [("channel", "bolts_nuts")]


@pytest.mark.parametrize("hold", ["insert", "thread"])
def test_a_rib_that_fills_a_screw_hole_is_told(hold):
    design.start({"process": "fdm" if hold == "insert" else "cnc"}, {})
    base = part("base", box(60, 40, 30).hollow(2))
    top = part("top", box(60, 40, 5).on_top_of(base))
    screws("s", top, base, "M3", at=corners(top, 6), hold=hold, posts=True)
    assert not clash()
    base.add(box(60, 6, 25).move(0, 14, 3))
    assert clash() and all("base" in pair for pair in clash())


def test_what_is_meant_to_bite_is_no_overlap():
    """Threads, inserts, tight fits, nuts, washers and flat heads."""
    for settings, hold, more in (({"process": "fdm"}, "insert", {}), ({"process": "cnc"}, "thread", {}), ({"process": "fdm"}, "nut", {}), ({"process": "cnc"}, "locknut", {"washers": True})):
        design.start(settings, {})
        base = part("base", box(60, 40, 30).hollow(2) if hold != "locknut" else box(60, 40, 20))
        top = part("top", box(60, 40, 5).on_top_of(base))
        screws("s", top, base, "M3", at=corners(top, 6), hold=hold, **more, **({} if hold == "locknut" else {"posts": True}))
        assert not clash(), hold
    for more in ({}, {"sink": True}, {"head": "flat"}):
        design.start({"process": "cnc"}, {})
        motor("m", part("plate", box(70, 70, 5)), "NEMA 17", at=(0, 0), side="top", **more)
        assert not clash(), more
    for size in ("608", "6204", "R8"):
        design.start({}, {})
        plate = part("plate", box(70, 70, 20))
        bearing("b", plate, size, at=(0, 0), side="top")
        insert("i", plate, "M4", at=[(28, 28), (-28, 28)])
        assert not clash(), size


@pytest.mark.parametrize("size, grams", [("608", 12), ("625", 4.9), ("626", 8.15), ("6204", 107)])
def test_a_bearing_weighs_what_its_maker_says(size, grams):
    made = bearing("b", part("p", box(80, 80, 30)), size, side="top")
    assert made.mass == pytest.approx(grams, rel=.03)
