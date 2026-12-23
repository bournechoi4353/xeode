"""Real machine parts: screws and their threads, motors, bearings, tube with its holes, shafts, gears and plates."""
import math
import re

import pytest

import xeode3d
from xeode3d import beam, bearing, bevel, box, corners, cylinder, design, gear, gears, motor, part, pivot, plate, ring, ring_gear, screws, shaft, standoffs, tube, wheel
from xeode3d.cli import GUIDES
from xeode3d.clash import overlaps
from xeode3d.errors import DesignError
from xeode3d.holes import found
from xeode3d.stock import load, looked_up
from xeode3d.threads import THREADS, nut, screw, thread, washer


def clean():
    """Nothing overlaps that shouldn't, and every part that is made is one valid solid."""
    parts = list(design.current.parts.values())
    assert overlaps(parts) == ([], [])
    for p in parts:
        assert p.raw.is_valid and (p.buy or p.shape.pieces == 1), p.id
    return {p.id: p for p in parts}


def bought(id):
    return design.current.parts[id].buy


# -- parts that change themselves ---------------------------------------------------

def test_drilling_a_part_changes_the_part():
    base = part("base", box(60, 40, 10))
    full = base.volume
    assert base.hole(10, at=(0, 0)) is base and base.volume == pytest.approx(full - math.pi * 25 * 10, rel=1e-3)
    for change in (lambda: base.chamfer(1, "vertical"), lambda: base.cutout(5, 5, at=(20, 0)), lambda: base.bore("8 key", at=(-20, 0)), lambda: base.hollow(2)):
        before = base.volume
        change()
        assert base.volume < before
    assert design.current.parts["base"].volume == base.volume


def test_a_changed_copy_that_is_thrown_away_is_a_mistake(project):
    from xeode3d.project import JobError
    project.write("from xeode3d import *\nbase = part('base', box(9, 9, 9))\nknob = cylinder(d=5, h=9)\nknob.move(z=9)\n")
    with pytest.raises(JobError) as e:
        project.build()
    assert "throws it away" in str(e.value.info) and e.value.info["line"] == 4
    project.write("from xeode3d import *\nbase = part('base', box(9, 9, 9))\nbase.hole(3)\nknob = cylinder(d=5, h=9).move(z=9)\npart('knob', knob)\n")
    assert len(project.build()["parts"]) == 2


def test_colours_have_names():
    assert part("a", box(1, 1, 1), color="Grey").color == part("b", box(1, 1, 1), color="gray").color
    with pytest.raises(DesignError) as e:
        part("c", box(1, 1, 1), color="puce")
    assert "orange" in e.value.fix


# -- tube and channel ---------------------------------------------------------------

@pytest.mark.parametrize("kind,size,top,front", [("2x1", (254, 50.8, 25.4), 57, 19), ("1x2", (254, 25.4, 50.8), 19, 57), ("1x1", (254, 25.4, 25.4), 19, 19), ("2x2 perforated", (254, 50.8, 50.8), 10, 10)])
def test_tube_has_the_holes_it_is_sold_with(kind, size, top, front):
    rail = part("rail", beam(kind, 254))
    assert rail.size == pytest.approx(size, abs=.01)
    assert (len(rail.holes("top")), len(rail.holes("front"))) == (top, front) == (len(rail.holes("bottom")), len(rail.holes("back")))
    xs = sorted({round(x, 2) for x, *_ in rail.holes("top")})
    assert {round(b - a, 2) for a, b in zip(xs, xs[1:])} == {12.7 if "perf" not in kind else 25.4}
    assert rail.buy and rail.material == ("steel" if "perf" in kind else "aluminum") and "254 mm long" in rail.buy


def test_walls_and_lengths_are_those_in_the_shops():
    thin, thick = beam("2x1", 254, wall="1/16"), beam("2x1", 254, wall="1/8")
    assert thin.volume < .6 * thick.volume and thin.spans((3.2, 6.35, 30), (0, 0, -1))[0] == pytest.approx((30 - 25.4, 30 - 25.4 + 1.5875), abs=.01)
    with pytest.raises(DesignError, match="isn't sold with"):
        beam("2x1", 254, wall=6)
    with pytest.raises(DesignError, match="too short"):
        beam("2x1", 10)
    beam("U-channel", 100)
    assert "steps of 24" in design.current.notes[-1][1] if isinstance(design.current.notes[-1], tuple) else "steps of 24" in str(design.current.notes[-1])


def test_a_channel_is_open_at_the_top():
    rail = beam("U-channel", 120)
    assert rail.size == pytest.approx((120, 48, 48), abs=.01) and len(rail.spans((5, 1, 60), (0, 0, -1))) == 1
    assert {round(h.d) for h in found(rail)} == {4, 14}


def test_screws_go_through_the_holes_that_are_there():
    rail = part("rail", beam("2x1", 254))
    deck = part("deck", box(60, 50.8, 6).on_top_of(rail), "aluminum")
    before = rail.volume
    places = rail.holes("top", "10-32", under=deck, count=4)
    assert len(places) == 4 and len({round(abs(x), 1) for x, *_ in places}) == 1 and len({round(abs(p[1]), 1) for p in places}) == 1  # the corners
    screws("bolts", deck, rail, "10-32", at=places, across=True, washers=True)
    assert rail.volume == pytest.approx(before)  # not drilled again
    parts = clean()
    assert parts["bolts"].qty == parts["bolts_nuts"].qty == 4 and "lock" in parts["bolts_nuts"].buy.lower() and parts["bolts_washers"].qty == 8
    assert parts["bolts"].shape.extent[0][2] < parts["bolts_nuts"].shape.extent[0][2] < parts["bolts_nuts"].shape.extent[1][2] < 0  # below the rail


def test_a_screw_needs_a_hole_that_its_head_covers():
    rail = part("rail", beam("2x2 perforated", 254))
    deck = part("deck", box(100, 50, 6).on_top_of(rail), "steel")
    with pytest.raises(DesignError, match="no holes for M3|there are no"):
        rail.holes("top", "M3")
    assert rail.holes("top", "M8", under=deck)
    with pytest.raises(DesignError, match="under nowhere"):
        rail.holes("top", "M8", under=part("nowhere", box(5, 5, 5).move(500)))


def test_lines_through_a_drilled_part():
    rail = beam("2x1", 254)
    assert [tuple(round(v, 2) for v in s) for s in rail.spans((6.35, 6.35, 25.4), (0, 0, -1))] == [(0, 3.17), (22.23, 25.4)]
    x, y, _ = rail.holes("top")[0]
    assert rail.spans((x, y, 30), (0, 0, -1)) == []
    # A line that lies in a surface counts as inside.
    block = box(20, 20, 20)
    assert block.spans((-10, 0, 30), (0, 0, -1)) == [pytest.approx((10, 30))]


# -- screws -----------------------------------------------------------------------------

def test_every_screw_nut_and_washer_can_be_made():
    for name in THREADS:
        t = thread(name)
        for head, (wide, high, _) in t.heads.items():
            one = screw(t, head, t.lengths[len(t.lengths) // 2])
            assert one.valid and one.size[0] == pytest.approx(wide, abs=.02), (name, head)
        assert nut(t).valid and nut(t, lock=True).valid and washer(t).valid
        assert t.tap < t.d < t.hole


def test_a_screw_through_several_parts_is_long_enough():
    base = part("base", box(40, 40, 20), "aluminum")
    spacer = part("spacer", tube(od=12, id=5, h=8).on_top_of(base), "aluminum")
    cover = part("cover", box(40, 40, 3).on_top_of(spacer), "aluminum")
    screws("s", [cover, spacer], base, "M4", at=(0, 0), washers=True)
    clean()
    long = int(re.search(r"M4 x (\d+)", bought("s"))[1])
    assert 8 + 3 + 4 <= long <= 8 + 3 + 12 and design.current.parts["s_washers"].qty == 1


def test_how_a_screw_is_held_follows_the_material():
    for material, thick, holds in (("aluminum", 10, None), ("aluminum", 2, "_nuts"), ("PETG", 12, "_inserts"), ("plywood", 12, "_nuts")):
        design.start({}, {})
        base = part("base", box(40, 40, thick), material)
        screws("s", part("lid", box(40, 40, 4).on_top_of(base), material), base, "M4", at=(0, 0))
        assert {i for i in design.current.parts if i.startswith("s_")} == ({"s" + holds} if holds else set()), material
        clean()


def test_standoffs_hold_two_plates_apart():
    low = part("low", box(60, 60, 5), "aluminum")
    high = part("high", box(60, 60, 5).move(z=35), "aluminum")
    standoffs("posts", low, high, "M4", at=corners(low, 8))
    parts = clean()
    assert parts["posts"].shape.size[2] == pytest.approx(30) and "30 mm long" in parts["posts"].buy and {parts[i].qty for i in ("posts", "posts_a", "posts_b")} == {4}
    with pytest.raises(DesignError, match="too short"):
        standoffs("p2", low, part("near", box(60, 60, 5).move(z=10), "aluminum"), "M4")


# -- motors, bearings and shafts ------------------------------------------------------------

def test_every_motor_can_be_mounted():
    for name, row in load()["motors"].items():
        design.start({"process": "cnc"}, {})
        base = part("base", box(150, 150, 5), "aluminum")
        gone = {"holes", "depth", "shaft"} & set(row.get("missing", ()))
        if gone:
            with pytest.raises(DesignError, match="no data sheet"):  # nothing is made up
                motor("m", base, name)
            if "shaft" in gone:
                continue
            m = motor("m", base, name, screws=0)
        else:
            m = motor("m", base, name)
            assert not row.get("holes") or design.current.parts["m_screws"].qty >= 2, name
        clean()
        assert m.bottom == pytest.approx(5 - (row.get("pilot") or (0, 0))[1], abs=.01) or row.get("flange") or row.get("ears"), name  # flat on the plate
        assert m.mass and m.buy
        if m.rotor:
            assert m.rotor.bottom < 0 and "m_spin" in design.current.joints, name


def test_a_pinion_turns_with_the_motor_it_sits_on(project):
    project.write("""from xeode3d import *
base = part("base", box(80, 80, 6), "aluminum")
m = motor("m", base, "NEO", side="bottom")
pinion = part("pinion", gear(14, 1.25, 10, bore="8 key").on_shaft(m, up=10), "steel", buy="pinion")
post = part("post", cylinder(d=6, h=20).move(9, 0, 6), "steel")
""")
    report = project.build()
    assert [sorted((o["a"], o["b"])) for o in report["overlaps"]] == [["pinion", "post"]]
    project.write((project.root / "model.py").read_text().replace("move(9, 0, 6)", "move(33, 33, 6)"))
    report = project.build()
    assert not report["overlaps"] and [t["joint"] for t in report["motion"]] == ["m_spin"] and not any(t.get("hit") for t in report["motion"])


def test_a_motor_that_is_described_works_like_one_in_the_list():
    base = part("base", box(60, 60, 4), "aluminum")
    m = motor("m", base, {"name": "Gearmotor X", "d": 36, "length": 50, "shaft": "6 D", "reach": 20, "pilot": (12, 2), "holes": {"circle": 28, "count": 4}, "thread": "M3", "depth": 4, "mass": 210})
    clean()
    assert "Gearmotor X" in m.buy and m.mass == 210 and design.current.parts["m_screws"].qty == 4


def test_every_bearing_has_its_catalogue_size():
    for name, row in load()["bearings"].items():
        bore, outside, width = row["size"]
        design.start({"process": "cnc"}, {})
        block = part("block", box(outside + 20, outside + 20, width + 4), "aluminum")
        b = bearing("b", block, name)
        flange = (row.get("flange") or [0])[0]
        assert b.size[0] == pytest.approx(max(outside, flange), abs=.05) and b.size[2] == pytest.approx(width, abs=.01), name
        assert overlaps(list(design.current.parts.values())) == ([], []), name


def test_a_thin_plate_takes_a_flanged_bearing_or_none_behind_a_lip():
    sheet = part("sheet", box(40, 40, 3), "aluminum")
    with pytest.raises(DesignError, match="behind a lip"):
        bearing("b", sheet, "608")
    bearing("b", sheet, "608", lip=False)
    bearing("own", part("block", box(40, 40, 12).move(60), "aluminum"), (10, 24, 6), at=(0, 0))
    clean()
    assert "10 x 24 x 6" in bought("own")


@pytest.mark.parametrize("kind,wide", [(8, 8), ("8 key", 8.8), ("1/2 hex", 14.66), ("1/2 rounded hex", 13.75), ("5 D", 5), ("10 square", 10)])
def test_shafts_fit_their_bores_and_turn_what_sits_on_them(kind, wide):
    axle = part("axle", shaft(kind, 40), "steel")
    hub = part("hub", cylinder(d=30, h=10).bore(kind).on_shaft(axle, up=12), "steel")
    clean()
    assert max(axle.size[:2]) == pytest.approx(wide, abs=.1) and hub.bottom == pytest.approx(12)
    assert {"axle", "hub"} in [set(f["parts"]) for f in design.current.fastened]
    if kind != 8:
        assert overlaps([axle, part("wrong", cylinder(d=30, h=10).bore(kind).move(z=25).rotate(z=15), "steel")])[0]


def test_a_part_can_be_given_by_its_name():
    """As the "drive_shaft" that comes with motor("drive", ...)."""
    plate_ = part("plate", box(80, 80, 10), "aluminum")
    bearing("b", plate_, "608", at=(20, -10))
    axle = part("axle", shaft(8, 40).on_shaft("b", up=-15), "steel")
    one = part("one", gear(20, 1, 6, bore=8).on_shaft("axle", up=30), "steel")
    two = part("two", gear(20, 1, 6).mesh_with("one", angle=90), "steel")
    assert axle.center[:2] == one.center[:2] == pytest.approx((20, -10)) and two.center[:2] == pytest.approx((20, 10))
    assert {"axle", "one"} in [set(f["parts"]) for f in design.current.fastened]
    assert part("lid", box(10, 10, 5).on_top_of("plate", gap=30)).bottom == pytest.approx(40)
    assert pivot("turn", "plate", "two", at="two").origin[:2] == pytest.approx((20, 10))
    assert part("cover", box(80, 80, 3).move(z=60), "aluminum").hole(9, at="axle").shape.spans((20, -10, 80), (0, 0, -1)) == []
    with pytest.raises(DesignError, match="no part called three"):
        gear(20, 1, 6).mesh_with("three")


def test_what_runs_loosely_on_an_axle_does_not_turn_with_it():
    axle = part("axle", shaft(8, 40), "steel")
    part("roller", tube(od=30, id=8.2, h=10).on_shaft(axle, up=5, loose=True))
    assert not design.current.fastened


def test_a_part_gives_the_place_where_its_axis_goes():
    base = part("base", box(80, 80, 10), "aluminum")
    b = bearing("b", base, "608", at=(20, -10))
    top = part("top", box(80, 80, 6).move(z=30), "aluminum").hole(9, at=b)
    assert top.shape.spans((20, -10, 50), (0, 0, -1)) == [] and top.shape.spans((20, -4, 50), (0, 0, -1))
    turn = pivot("turn", base, top, at=b)
    assert turn.origin[:2] == pytest.approx((20, -10)) and [abs(round(v, 6)) for v in turn.axis] == [0, 0, 1]


# -- gears ------------------------------------------------------------------------------------

def openings(shape, z):
    """How many holes a level cut through a shape has."""
    import build123d as bd
    cut = shape.raw & bd.Pos(0, 0, z) * bd.Rectangle(500, 500)
    faces = cut.faces()
    assert len(faces) == 1
    return len(faces[0].inner_wires())


def test_a_large_gear_is_a_solid_disc_inside_its_teeth():
    big = gear(80, 1.25, 10, bore="1/2 hex")
    assert openings(big, 5) == 1  # only its bore
    middle = big.spans((25, 0, 20), (0, 0, -1))
    assert len(middle) == 1 and middle[0][1] - middle[0][0] < 7 and big.spans((49, 0, 20), (0, 0, -1)) in ([], [pytest.approx((10, 20))])
    assert gear(80, 1.25, 10, web=3).spans((25, 0, 20), (0, 0, -1))[0] == pytest.approx((13.5, 16.5))
    top = gear(80, 1.25, 10, dish="top").spans((25, 0, 20), (0, 0, -1))[0]
    assert top[1] == pytest.approx(20) and top[0] > 12
    assert gear(80, 1.25, 10, dish="none").spans((25, 0, 20), (0, 0, -1))[0] == pytest.approx((10, 20))
    assert openings(bevel(45, 15, 1.5, bore=20), .5) == 1


def test_a_wheel_is_a_solid_disc_inside_its_rim():
    """It may lie deep in one side, so that a gear has room inside the rim there."""
    down = lambda shape, r: shape.spans((r, 0, 50), (0, 0, -1))
    even, deep = wheel(76, 25, bore=8), wheel(76, 25, hub=30, deep=14)
    assert even.size == pytest.approx((76, 76, 25)) and openings(even, 12) == 1 and openings(deep, 8) == 0
    assert down(even, 25)[0] == pytest.approx((35, 40)) and down(deep, 25)[0] == pytest.approx((39, 44))
    assert down(even, 36)[0] == down(deep, 36)[0] == down(deep, 10)[0] == pytest.approx((25, 50))  # rim and hub are as wide as the wheel
    assert down(wheel(76, 25, disc=6, deep=0), 25)[0] == pytest.approx((25, 31))
    assert wheel(20, 8, bore=5).volume == pytest.approx(math.pi * (100 - 2.5 ** 2) * 8, rel=1e-3)  # too small for a disc
    assert wheel(76, 25, bore="1/2 hex").spans((6.6, 0, 50), (0, 0, -1)) == [] and wheel(76, 25, bore="1/2 hex").spans((0, 6.6, 50), (0, 0, -1))
    for wrong, fix in ((dict(deep=22), "0 to 20"), (dict(bore=20, hub=20), "hub="), (dict(hub=70), "larger"), (dict(disc=30), "")):
        with pytest.raises(DesignError) as e:
            wheel(76, 25, **wrong)
        assert fix in e.value.fix


def test_a_gear_fits_inside_the_deep_side_of_a_wheel():
    core = part("core", wheel(100, 30, hub=30, deep=16), "aluminum")
    crown = part("crown", gear(60, 1.25, 10, bore=34, dish="none").move(z=14), "steel")
    screws("crown_screws", crown, core, "M4", at=ring(6, 40), hold="nut")
    clean()
    assert crown.top < core.top and crown.size[0] < core.size[0]


@pytest.mark.parametrize("made,said", [
    ("wheel(80, 16, hub=20) - cylinder(d=10, h=40).move(z=-9).at_each(ring(6, 52))", True),
    ("(wheel(80, 16, hub=20) - cylinder(d=10, h=40).move(z=-9).at_each(ring(6, 52))).rotate(y=90)", True),
    ("wheel(80, 16, hub=20) - box(14, 14, 40).move(z=-9).at_each(ring(4, 52))", True),
    ("gear(80, 1, 8, dish='none') - cylinder(d=9, h=40).move(z=-9).at_each(ring(5, 50))", True),
    ("wheel(80, 16, hub=20)", False),
    ("wheel(80, 16, hub=20) - cylinder(d=5, h=40).move(z=-9).at_each(ring(6, 52))", False),  # for screws
    ("box(80, 80, 16) - cylinder(d=10, h=40).move(z=-9).at_each(ring(6, 52))", False)])
def test_holes_that_only_save_weight_in_what_turns(project, made, said):
    axis = "x" if "rotate" in made else "z"
    project.write(f"""from xeode3d import *
base = part("base", box(100, 100, 5).move(z=-60))
turning = part("turning", {made})
pivot("spin", base, turning, at=turning.center, axis="{axis}")
""")
    rows = project.news(project.build())["review"]
    assert any("turning has" in row and "solid disc" in row for row in rows) == said, rows


def test_openings_that_something_goes_through_are_fine(project):
    project.write("""from xeode3d import *
base = part("base", box(100, 100, 5).move(z=-60))
turning = part("turning", wheel(80, 16, hub=20) - cylinder(d=10, h=40).move(z=-9).at_each(ring(6, 52)))
part("pins", cylinder(d=9.6, h=30).move(z=-5).at_each(ring(6, 52)), "steel", buy="dowel pins")
fasten("turning", "pins")
pivot("spin", base, turning, at=(0, 0, 0), axis="z")
""")
    assert not [row for row in project.news(project.build())["review"] if "openings" in row]


@pytest.mark.parametrize("made,said", [
    ("gear(40, 1, 8, bore=10)", True),
    ("gear(40, 1, 8).cut(cylinder(d=10, h=20).move(z=-1))", True),
    ("gear(40, 1, 8, bore='10 key')", False),
    ("gear(40, 1, 8, bore=10).cut(box(4, 14, 20).move(z=-1))", False),  # a groove for a key
    ("gear(40, 1, 8).cut(prism(6, 10, 20).move(z=-1))", False),
    ("(gear(40, 1, 8, bore=10) + tube(od=20, id=10, h=9).move(z=7.9)).cut(cylinder(d=3, h=20).rotate(y=90).move(x=10, z=2.5))", False),  # a hole for a set screw
    ("gear(40, 1, 8)", False)])
def test_a_gear_whose_shaft_would_slip_is_noticed(project, made, said):
    project.write(f"""from xeode3d import *
base = part("base", box(100, 60, 5).move(z=-30))
axle = part("axle", cylinder(d=10, h=40).move(z=-20), "steel")
one = part("one", {made}, "steel")
two = part("two", gear(20, 1, 8, bore="8 key").mesh_with(one, angle=0), "steel")
fasten(axle, one)
pivot("spin", base, one, at=(0, 0, 0), axis="z")
pivot("other", base, two, at=two.anchor("axis"), axis="z")
gears("pair", one, two)
""")
    rows = project.news(project.build())["review"]
    assert any("one has a plain round bore" in row for row in rows) == said, rows


def test_the_advice_on_a_plate_that_fits_no_motor_screw_works():
    """What it says is tried: every thickness that it names has to work."""
    import re
    tried = 0
    for name, thick, options in (("NEO", 12, {"sink": True}), ("NEO", 8.2, {"sink": True}), ("NEO", 9, {"head": "flat"}), ("NEO 550", 7, {"sink": True}), ("NEMA 17", 14, {"sink": True, "head": "button"})):
        make = lambda h: motor("m", part("deck", box(120, 120, h), "aluminum"), name, **options)
        design.start({"process": "cnc"}, {})
        try:
            make(thick)
            continue
        except DesignError as e:
            advice = e.fix
        ways = re.findall(r"([\d.]+) to ([\d.]+)", advice)
        assert ways, advice
        for value in (float(v) for way in ways for v in way):
            design.start({"process": "cnc"}, {})
            make(value)
            tried += 1
    assert tried >= 4


PAIRS = [("gear(12, 1, 8)", "gear(60, 1, 8)", 30), ("gear(14, 1.25, 8).rotate(x=35, y=20)", "gear(31, 1.25, 8)", 10), ("ring_gear(60, 1, 8)", "gear(14, 1, 8)", 40),
         ("bevel(15, 45, 1.5)", "bevel(45, 15, 1.5)", 90), ("bevel(45, 15, 1.5).rotate(x=180)", "bevel(15, 45, 1.5)", 215), ("bevel(12, 18, 2, shafts=60)", "bevel(18, 12, 2, shafts=60)", 0)]


@pytest.mark.parametrize("a,b,angle", PAIRS)
def test_gears_of_every_kind_turn_past_each_other(project, a, b, angle):
    (project.root / "design.json").write_text('{"process": "cnc"}')
    project.write(f"""from xeode3d import *
base = part("base", box(10, 10, 2).move(0, 0, -90))
a = part("a", {a}, "steel")
b = part("b", {b}.mesh_with(a, angle={angle}), "steel")
pivot("turn_a", base, a, at=a), pivot("turn_b", base, b, at=b)
gears("mesh", a, b)
""")
    report = project.build()
    assert not report["overlaps"] and [(t["hits"], t["skipped"]) for t in report["motion"]] == [([], [])]


def test_a_gear_that_stands_a_little_wrong_is_caught(project):
    project.write("""from xeode3d import *
base = part("base", box(10, 10, 2).move(0, 0, -20))
a = part("a", gear(20, 1.5, 8), "steel")
b = part("b", gear(33, 1.5, 8).mesh_with(a).rotate(z=3, about=(39.75, 0, 0)), "steel")
""")
    assert [(o["a"], o["b"]) for o in project.build()["overlaps"]] == [("a", "b")]


def test_gears_that_cannot_run_together_are_refused():
    one = part("one", gear(20, 1, 5))
    for other in (gear(20, 1.25, 5), bevel(20, 20, 1), gear(20, 1, 5, pressure=14.5)):
        with pytest.raises(DesignError):
            other.mesh_with(one)
    with pytest.raises(DesignError, match="inside a ring"):
        gear(55, 1, 5).mesh_with(part("round", ring_gear(60, 1, 5)))
    with pytest.raises(DesignError):
        gears("g", one, part("far", gear(20, 1, 5).move(70)))


def test_a_ring_gear_has_its_teeth_inside():
    big = ring_gear(60, 1, 8, od=80)
    assert big.size[0] == pytest.approx(80) and big.spans((0, 0, 20), (0, 0, -1)) == [] and big.spans((31.5, 0, 20), (0, 0, -1)) or big.spans((35, 0, 20), (0, 0, -1))


# -- plates ---------------------------------------------------------------------------------------

SPOTS = [(0, 0, 40), (90, 0, 24), (90, 70, 16), (0, 70, 16)]


def test_a_plate_wraps_around_what_it_holds():
    straight, drawn = plate(SPOTS, 6), plate(SPOTS, 6, waist=6)
    assert straight.bounds[0][:2] == pytest.approx((-20, -20), abs=.01) and straight.bounds[1][:2] == pytest.approx((102, 78), abs=.01)
    assert drawn.volume < straight.volume and drawn.valid and drawn.pieces == 1
    for x, y, d in SPOTS:  # the whole of every circle is still there
        for i in range(12):
            a = i * math.pi / 6
            assert drawn.spans((x + (d / 2 - .1) * math.cos(a), y + (d / 2 - .1) * math.sin(a), 20), (0, 0, -1))
    made = part("made", drawn, "aluminum").hole(5, at=(90, 70))
    assert made.shape.spans((90, 70, 20), (0, 0, -1)) == []  # in the same coordinates


@pytest.mark.parametrize("side,turn", [("top", {}), ("bottom", {}), ("front", {"x": 90}), ("back", {"x": 90}), ("left", {"y": 90}), ("right", {"y": 90})])
def test_pockets_leave_walls_around_the_holes(side, turn):
    flat = plate(SPOTS, 6, waist=4)
    for x, y, d in SPOTS:
        flat = flat.hole(5, at=(x, y))
    flat = flat.rotate(**turn) if turn else flat
    lighter = flat.lighten(wall=4, rib=4, side=side)
    assert lighter.volume < .85 * flat.volume and lighter.valid and lighter.pieces == 1
    if not turn:
        for x, y, _ in SPOTS:
            for i in range(24):
                a = i * math.pi / 12
                assert lighter.spans((x + 6.4 * math.cos(a), y + 6.4 * math.sin(a), 20), (0, 0, -1)), (x, y, i)
        floor = flat.lighten(wall=4, rib=4, side=side, depth=4)
        assert lighter.volume < floor.volume < flat.volume


def test_pockets_need_holes_and_room():
    with pytest.raises(DesignError, match="at least 3 holes"):
        box(60, 60, 5).lighten()
    with pytest.raises(DesignError, match="no room"):
        plate([(0, 0, 14), (20, 0, 14), (0, 20, 14)], 5).hole(5, at=[(0, 0), (20, 0), (0, 20)]).lighten(wall=6, rib=6)


# -- the lists and the guides ------------------------------------------------------------------------

def test_every_row_of_the_list_names_its_source():
    for kind, rows in load().items():
        for name, row in rows.items():
            said = looked_up([name])
            assert any("http" in line or "NOT KNOWN" in line or "standard" in line.lower() or "ISO" in line for line in said), (kind, name)


def test_the_guides_examples_are_sound_designs(project):
    """What the guides show is what gets copied, so it has to be right in every way that can be checked."""
    from xeode3d.cli import faults, summary
    blocks = [b for p in GUIDES.glob("*.md") for b in re.findall(r"```python\n(.*?)```", p.read_text(), re.S)]
    assert len(blocks) >= 2
    for code in blocks:
        project.write(code)
        report = project.build()
        said = summary(project, report)
        checks = [row for row in said.splitlines() if "CHECK" in row and "no gears(" not in row]  # the wheel is shown without what drives it
        assert not report["overlaps"] and not faults(report) and not checks and "HIT" not in said, said


def test_the_parts_list_puts_what_is_called_so_first(capsys, tmp_path):
    named = lambda *words: [row.split(":")[0] for row in looked_up(list(words))]
    assert named("shaft") == ["1/2 in hex shaft, rounded corners", "shaft also comes up for"]
    assert named("NEO") == ["NEO", "NEO Vortex", "NEO 550"] and named("nema 17") == named("nema", "17") == ["NEMA 17", "NEMA 17 38 mm"]
    assert named("bearing", "bore", "12") == ["6801", "6901", "6001", "6201"]  # and not bore 12.7 or 8 with 12 outside
    assert named("key") == ["NEO", "CIM"]  # nothing is called so, so it tells all about what has one
    assert named("planetary") == []


def test_a_picture_names_the_parts_that_show_most():
    from xeode3d.picture import largest
    places = {i: (.5, .5, i) for i in range(100)}
    assert list(largest(places, 768)) == list(range(99, 75, -1)) and len(largest(places, 100)) == 6 and len(largest({1: (0, 0, 5)}, 768)) == 1
