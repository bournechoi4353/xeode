"""From a design to a printer: which way up a part goes, plates, 3MF files, and cutting what is too large."""
import json
import math
import re
import zipfile

import numpy as np
import pytest
from scipy.ndimage import distance_transform_edt

from xeode3d import box, cylinder, design, hinge, lay, part, split
from xeode3d.clash import overlaps
from xeode3d.cli import main
from xeode3d.errors import DesignError
from xeode3d.packing import GAP, halves, lay_out, outline, ready
from xeode3d.printers import known, printer
from xeode3d.printing import plan, rows
from xeode3d.threemf import read, write
from xeode3d.trials import Trials
from xeode3d.upright import SIDES, turned, ways
from xeode3d.worker import _fine as body


def item(id, shape, group="PLA red", down=None):
    return ready(id, *body(shape), group, down)


def side(shape):
    return ways(*body(shape))[0].side


# -- which way up ------------------------------------------------------------------

def test_parts_lie_on_the_side_that_leaves_least_hanging():
    tray = box(60, 40, 20).hollow(2, open="top")
    assert side(tray) == "bottom" and side(tray.rotate(x=180)) == "top" and side(tray.rotate(y=90)) in ("left", "right")
    lid = box(60, 40, 3).add(box(55, 35, 4).move(z=-4))
    assert side(lid) == "top"
    bracket = box(40, 30, 4).add(box(4, 30, 40).move(-18))
    assert side(bracket) in ("bottom", "left", "front", "back") and ways(*body(bracket))[0].hangs == 0
    hook = box(8, 40, 60).cut(box(20, 25, 40).move(0, 0, 10))  # a C lies down, rather than stand with its arm in the air
    assert side(hook) in ("left", "right")


def test_a_narrow_ledge_is_no_reason_to_turn_a_part():
    walls = box(100, 60, 30).hollow(3, open="top")
    ledge = walls.add(box(100, 1, 1).move(0, -30.5, 20))
    assert side(ledge) == "bottom"


def test_a_turn_brings_the_chosen_side_down():
    for down in (*SIDES.values(), (1, 2, -3), (.3, -.2, .9)):
        turn = turned(down)
        assert np.allclose(turn @ (np.array(down) / np.linalg.norm(down)), (0, 0, -1)) and np.allclose(turn @ turn.T, np.eye(3)) and np.linalg.det(turn) == pytest.approx(1)


# -- plates --------------------------------------------------------------------------

def clear(plate, machine):
    """Everything is on the plate, off the corners that must stay free, and apart from the others."""
    x0, y0, x1, y1 = machine.area
    seen = np.zeros((int(x1 - x0) + 4 * GAP, int(y1 - y0) + 4 * GAP), bool)
    for one in plate.placed:
        there = one.item.points @ one.matrix[:, :3].T + one.matrix[:, 3]
        assert there[:, 2].min() == pytest.approx(0, abs=1e-6)
        assert (there[:, 0].min() > x0 - .01) and (there[:, 1].min() > y0 - .01) and there[:, 0].max() < x1 + .01 and there[:, 1].max() < y1 + .01 and there[:, 2].max() <= machine.height
        cells, low = outline(there, one.item.triangles, 0)
        at = np.round(low - (x0, y0)).astype(int) + 2 * GAP
        room = distance_transform_edt(~seen)[at[0]: at[0] + cells.shape[0], at[1]: at[1] + cells.shape[1]]
        assert not seen.any() or room[cells].min() >= GAP - 2  # whole cells, so up to one is lost on each side
        seen[at[0]: at[0] + cells.shape[0], at[1]: at[1] + cells.shape[1]] |= cells
        for a, b, c, d in machine.apart:
            spot = there[(there[:, 0] > a + 1) & (there[:, 0] < c - 1) & (there[:, 1] > b + 1) & (there[:, 1] < d - 1)]
            assert not len(spot)


def test_everything_is_on_the_plates_and_apart():
    machine = printer("A1 mini")
    things = [item(f"tray{n}", box(70, 50, 20).hollow(2, open="top")) for n in range(4)] + [item(f"ring{n}", cylinder(d=60, h=5).cut(cylinder(d=50, h=9))) for n in range(3)]
    things += [item(f"nut{n}", cylinder(d=20, h=8)) for n in range(6)] + [item("other", box(20, 20, 20), "PLA blue")]
    plates, left = lay_out(things, machine)
    assert not left and sorted(one.item.id for p in plates for one in p.placed) == sorted(t.id for t in things)
    assert {one.item.id for p in plates for one in p.placed if p.group == "PLA blue"} == {"other"}
    for p in plates:
        clear(p, machine)


@pytest.mark.parametrize("name", known())
def test_a_full_plate_keeps_to_the_printer(name):
    machine = printer(name)
    wide, deep, tall = machine.room
    assert 0 <= machine.area[0] < machine.area[2] <= machine.bed[0] and 0 <= machine.area[1] < machine.area[3] <= machine.bed[1] and known()[name]["source"]
    side = min(wide, deep) / 3 - 2 * GAP
    plates, left = lay_out([item(f"block{n}", box(side, side, 10)) for n in range(10)], machine)
    assert not left and len(plates) <= 2
    for p in plates:
        clear(p, machine)


def test_a_layout_is_centred_on_the_bed():
    """A slicer puts what it gets in the middle of its plate, so that is where it has to be."""
    machine = printer()
    plates, _ = lay_out([item("a", box(100, 40, 5)), item("b", box(30, 80, 5))], machine)
    all_ = np.vstack([one.item.points @ one.matrix[:, :3].T + one.matrix[:, 3] for one in plates[0].placed])
    assert np.allclose((all_.min(axis=0) + all_.max(axis=0))[:2] / 2, machine.middle, atol=1)


def test_a_long_part_goes_on_at_a_slant_and_a_larger_one_is_left():
    machine = printer("H2D")
    plates, left = lay_out([item("bar", box(380, 20, 5)), item("beam", box(700, 60, 10))], machine)
    assert [i.id for i in left] == ["beam"] and plates[0].placed[0].size[0] < 320
    clear(plates[0], machine)
    axis, places = halves(left[0].points, machine)
    assert axis == "x" and len(places) == 2 and np.allclose(places, (-116.7, 116.7), atol=.1)


def test_a_cut_keeps_away_from_what_is_in_the_middle():
    points, _ = body(box(400, 40, 10).cut(cylinder(d=20, h=30)))
    axis, (place,) = halves(points, printer("H2D"))
    assert axis == "x" and abs(place) > 12


def test_printers_by_name_and_by_size():
    assert printer().name == printer("bambu h2d").name == "Bambu Lab H2D" and printer("x1c").height == 250
    own = printer({"name": "Mine", "bed": [250, 210], "height": 220})
    assert own.room == (250, 210, 220) and own.takes((240, 200, 219)) and own.takes((219, 10, 240)) and not own.takes((330, 10, 10))
    assert own.takes((300, 5, 5))  # at a slant
    for wrong in ("Prusa", {"bed": [250]}, {"bed": [0, 9], "height": 3}, {"name": "x"}):
        with pytest.raises(DesignError) as e:
            printer(wrong)
        assert '"bed"' in e.value.fix


# -- 3MF -----------------------------------------------------------------------------

def made(id, shape, place=(0, 0, 0), color="#ff8800", material="PETG"):
    points, triangles = body(shape)
    return {"id": id, "points": points, "triangles": triangles, "color": color, "material": material, "place": place}


def test_a_3mf_keeps_parts_apart_with_names_colours_and_places(tmp_path):
    file = tmp_path / "two.3mf"
    write(file, "Two <things> & more", [made("base", box(40, 30, 5), (100, 50, 0)), made("knob", cylinder(d=12, h=8), (160, 50, 0), "#0088ff", "PLA")])
    base, knob = read(file)
    assert (base["id"], knob["id"]) == ("base", "knob") and np.allclose(base["low"], (80, 35, 0)) and np.allclose(knob["high"], (166, 56, 8), atol=.05)
    text = zipfile.ZipFile(file).read("3D/3dmodel.model").decode()
    assert re.findall(r'<object id="\d+" name="(\w+)"', text) == ["base", "knob"] and len(re.findall("<item ", text)) == 2
    assert 'unit="millimeter"' in text and "&lt;things&gt; &amp; more" in text and "BambuStudio" not in text
    assert re.findall(r'<base name="(\w+)" displaycolor="(#\w+)"', text) == [("PETG", "#FF8800FF"), ("PLA", "#0088FFFF")]


def test_an_open_surface_isnt_written(tmp_path):
    points, triangles = body(box(10, 10, 10))
    with pytest.raises(DesignError, match="isn't closed"):
        write(tmp_path / "open.3mf", "x", [{"id": "a", "points": points, "triangles": triangles[1:], "color": "#ffffff", "material": "PLA", "place": (0, 0, 0)}])


PLATES = """
from xeode3d import *
base = part("base", box(60, 40, 20).hollow(2, open="top"), "PETG", color="blue")
lid = part("lid", (box(60, 40, 3) + box(55, 35, 4).move(z=-4)).on_top_of(base), "PETG", color="orange")
foot = part("foot", cylinder(d=12, h=4).move(80), "TPU", color="black", qty=4)
"""


def test_exporting_plates(project, capsys):
    project.write(PLATES)
    (project.root / "exports").mkdir()
    for old in ("thing.3mf", "thing_plate9.3mf", "thing_plates.3mf", "other_plate1.3mf"):
        (project.root / "exports" / old).write_text("old")
    assert main(["-C", str(project.root), "export", "3mf"]) == 0
    said = capsys.readouterr().out
    assert "plate 1 of 3, PETG blue: base; 20 mm tall" in said and "PETG orange: lid on its top; 7 mm tall" in said and "TPU black: 4 x foot" in said and "Bambu Lab H2D" in said
    files = {f.name for f in (project.root / "exports").iterdir()}
    assert files == {"thing_plate1.3mf", "thing_plate2.3mf", "thing_plate3.3mf", "thing_plates.3mf", "other_plate1.3mf"}  # its own old plates are gone
    feet = read(project.root / "exports" / "thing_plate3.3mf")
    assert [f["id"] for f in feet] == ["foot_1", "foot_2", "foot_3", "foot_4"] and all(np.allclose(f["high"] - f["low"], (12, 12, 4), atol=.02) for f in feet)
    lid = read(project.root / "exports" / "thing_plate2.3mf")[0]
    assert lid["low"][2] == pytest.approx(0, abs=1e-4) and np.allclose((lid["low"] + lid["high"])[:2] / 2, (175, 160), atol=1)
    assert main(["-C", str(project.root), "export", "3mf", "--part", "foot", "--printer", "a1mini"]) == 0
    assert "Bambu Lab A1 mini" in capsys.readouterr().out and (project.root / "exports" / "foot.3mf").exists()


def test_parts_without_a_colour_of_their_own_share_a_plate(project, capsys):
    """They look different in the viewer, but one filament does for all, and that is what a slicer has to ask for."""
    project.write(PLATES.replace(', color="blue"', "").replace(', color="orange"', "").replace("qty=4", "qty=1"))
    report = project.build()
    assert len({p["color"] for p in report["parts"]}) == 3
    assert main(["-C", str(project.root), "export", "3mf"]) == 0
    assert "plate 1 of 2, PETG: base, lid on its top; 20 mm tall" in capsys.readouterr().out
    with zipfile.ZipFile(project.root / "exports" / "thing_plate1.3mf") as file:
        text = file.read("3D/3dmodel.model").decode()
    assert len(re.findall(r'<base name="(\w+)" displaycolor="(#\w+)"', text)) == 1


def test_a_part_that_is_too_large_comes_with_the_cut_that_makes_it_fit(project, capsys):
    text = 'from xeode3d import *\nbar = part("bar", box(700, 60, 12).cut(cylinder(d=8, h=20).move(30)), "PETG")\n'
    project.write(text)
    assert project.news(project.build())["review"][0].startswith("CHECK bar: too large to print on the Bambu Lab H2D, 300 x 320 x 320 mm")
    assert main(["-C", str(project.root), "export", "3mf"]) == 0
    said = capsys.readouterr().out
    cuts = re.search(r"DOESN'T FIT: bar, 700 x 60 x 12 mm, in any direction\. Put (.*) at the end of model\.py: that cuts it into 3 pieces", said)[1]
    project.write(text + "\n".join(cuts.split(" and ")) + "\n")
    report = project.news(project.build())
    assert not report["review"] and not report["overlaps"] and len([p for p in report["parts"] if p["export"]]) == 3
    assert main(["-C", str(project.root), "export", "3mf"]) == 0
    said = capsys.readouterr().out
    assert "DOESN'T FIT" not in said and all(id in said for id in ("bar_a", "bar_b_a", "bar_b_b"))


def test_the_printer_in_the_design(project):
    project.write('from xeode3d import *\npart("a", box(200, 20, 5))\n')
    project.build()
    settings = json.loads((project.root / "design.json").read_text())
    for wanted, said in (("A1 mini", ""), ({"name": "Old one", "bed": [120, 120], "height": 100}, "too large to print on the Old one, 120 x 120 x 100 mm"), ("Nope", "no printer called 'Nope'")):
        (project.root / "design.json").write_text(json.dumps(settings | {"printer": wanted}))
        review = project.news(project.build())["review"]
        assert (not review) if not said else said in review[0]


def test_metal_parts_share_a_plate_to_try_the_fit():
    points, triangles = body(box(20, 20, 5))
    parts = [{"id": id, "material": material, "color": color, "painted": True, "qty": 1} for id, material, color in (("a", "aluminum", "#c3c8cf"), ("b", "steel", "#111111"), ("c", "PLA", "#ff0000"))]
    planned = plan(parts, {p["id"]: (points, triangles) for p in parts}, printer())
    assert [[one["id"] for one in p["parts"]] for p in planned["plates"]] == [["a", "b"], ["c"]]
    assert "not plastic: a, b. A print of these is only good for trying the fit" in rows(planned, parts)


# -- how it lies, and how strong it is then --------------------------------------------

HOOK = """
from xeode3d import *
arm = part("arm", box(80, 12, 8).add(box(8, 12, 40).move(36)), "PLA")
"""


def test_lay_decides_which_side_is_down(project):
    project.write(HOOK + 'lay(arm, "left")\n')
    planned = project.plates()
    assert planned["plates"][0]["parts"][0]["lies"] == "left" and planned["plates"][0]["parts"][0]["size"][2] == pytest.approx(80)
    part("x", box(1, 1, 1))
    with pytest.raises(DesignError, match="isn't a side"):
        lay("x", "under")


def test_a_strength_test_takes_the_way_a_part_is_printed(project):
    trials = Trials(project)
    load = lambda **more: trials.save("load", {"part": "arm", "fix": ["left"], "push": {"top": [0, 0, -20]}} | more)

    def look(more=""):
        """The axis that the test takes as up, the side on the plate, and what export says when they don't go together."""
        project.write(HOOK + more)
        report, planned = project.current(), project.plates()
        return trials._stress(trials.saved()["load"], report)[1]["up"], planned["plates"][0]["parts"][0]["lies"], trials.otherwise(planned, report)
    load()
    up, side, said = look()
    assert up == "y" and side in ("front", "back") and not said  # lying flat, nothing hangs over
    found = trials.all(project.current())["load"]
    assert found["up"] == "y" and set(found["pull"]) == {"x", "y", "z"}
    assert look('lay(arm, "bottom")\n') == ("z", "bottom", [])
    load(up="x")
    assert look('lay(arm, "bottom")\n')[2] == ["NOT AS TESTED: arm is laid out printed with z up, and its test load was for one printed with x up. Test it with --up z"]
    up, side, said = look()  # nothing else says how it lies, so the test does
    assert up == "x" and side in ("left", "right") and not said


def test_a_part_that_is_printed_at_a_slant(project):
    """A prop that stands best on a face that isn't straight."""
    project.write('from xeode3d import *\npart("prop", polygon([(0, 0), (60, 25), (55, 37), (-5, 12)], 40).rotate(x=90).add(cylinder(d=10, h=20).rotate(x=0, y=-22.6).move(20, 0, 20)))\n')
    report, trials = project.build(), Trials(project)
    trials.save("press", {"part": "prop", "fix": ["front"], "push": {"back": 10}})
    test = trials.saved()["press"]
    assert project.plates()["plates"][0]["parts"][0]["lies"] == ""
    job, about, _ = trials._stress(test, report)
    assert about["up"] == "slant" and math.hypot(*job["up"][1]) == pytest.approx(1) and max(map(abs, job["up"][1])) < .99
    assert not trials.otherwise(project.plates(), report)


# -- cutting in two ----------------------------------------------------------------------

def whole_again(id, volume, gap=.02):
    """The pieces are as large together as the part was, and don't run into each other."""
    parts = design.current.parts
    pieces = [p for name, p in parts.items() if name.startswith(id) and not p.buy]
    assert sum(p.volume for p in pieces) == pytest.approx(volume, rel=gap) and all(p.shape.pieces == 1 and p.raw.is_valid for p in pieces)
    assert overlaps(list(parts.values())) == ([], [])
    return pieces


def test_a_thick_part_gets_dowel_pins_away_from_its_holes():
    bar = part("bar", box(560, 60, 25).cut(cylinder(d=20, h=40).move(6, 0, -5)), "PETG", color="orange")
    volume = bar.volume
    a, b = split(bar)
    pins = design.current.parts["bar_pins"]
    assert [a.id, b.id] == ["bar_a", "bar_b"] and list(design.current.parts) == ["bar_a", "bar_b", "bar_pins"]
    assert pins.qty == 2 and pins.buy == "dowel pin 8 x 30 mm (ISO 8734)" and pins.shape.pieces == 2
    assert all(abs(y) > 18 for y in (pins.shape.extent[0][1] + 4, pins.shape.extent[1][1] - 4))
    whole_again("bar", volume)
    assert a.size[0] == b.size[0] == pytest.approx(280) and a.color == b.color
    assert design.current.fastened[-1] == {"parts": ["bar_a", "bar_b"], "by": ["bar_pins"]} and "2 dowel pins" in design.current.notes[-1]["text" if isinstance(design.current.notes[-1], dict) else 0:]


@pytest.mark.parametrize("name, shape, axis", [
    ("tray", lambda: box(420, 200, 60).fillet(8, "vertical").hollow(2.4, open="top"), "x"),
    ("ribs", lambda: box(420, 100, 50).fillet(6, "vertical").hollow(2.4, open="top").add(box(400, 2, 20).move(0, 20, 1), box(400, 1.2, 20).move(0, -20, 1)), "x"),
    ("pipe", lambda: cylinder(d=200, h=500).cut(cylinder(d=194, h=600).move(z=-10)), "z"),
    ("thick", lambda: box(100, 400, 50).hollow(5, open="top"), "y"),
])
def test_thin_walls_get_a_tongue_in_a_groove(name, shape, axis):
    made_ = part(name, shape(), "PETG")
    volume, before = made_.volume, made_.shape.extent
    a, b = split(made_, axis)
    whole_again(name, volume)
    i = "xyz".index(axis)
    tongue = a.shape.extent[1][i] - b.shape.extent[0][i]
    assert .5 < tongue <= 3.01 and not any(p.buy for p in design.current.parts.values())
    assert np.allclose(np.minimum(a.shape.extent[0], b.shape.extent[0]), before[0], atol=1e-3) and np.allclose(np.maximum(a.shape.extent[1], b.shape.extent[1]), before[1], atol=1e-3)
    for half in (a, b):  # it still prints the way it did, since the flanks are steep
        if name == "tray":
            assert ways(*body(half.shape))[0].side == "bottom"


def test_a_cut_part_keeps_its_joints_and_its_place():
    base = part("base", box(300, 60, 12), "PETG")
    lid = part("lid", box(300, 60, 8).on_top_of(base), "PETG")
    hinge("lid_hinge", base, lid, edge="back", range_deg=(0, 90))
    split(lid, at=-40)
    joint = design.current.joints["lid_hinge"]
    assert joint.b == "lid_a" and [id for id in design.current.parts if not id.endswith("_pins") and "pin" not in id] == ["base", "lid_a", "lid_b"]


def test_what_cant_be_cut():
    thin = part("thin", box(400, 100, 50).hollow(1.4, open="top"))
    solid = part("solid", box(100, 30, 20))
    motor = part("motor", box(50, 50, 50), buy="a motor")
    loose = part("loose", box(100, 60, 20).cut(box(110, 20, 30).move(20, 0, 5)))
    for wrong, said in ((lambda: split(thin), "too thin"), (lambda: split(solid, "x", at=80), "doesn't go through"), (lambda: split(solid, pins=1), "lets the halves turn"), (lambda: split(solid, "w"), "can't cut across"),
                        (lambda: split(motor), "is bought"), (lambda: split(solid, d=30), "no room for these pins"), (lambda: split(solid, pins=-1), "how many")):
        with pytest.raises(DesignError) as e:
            wrong()
        assert said in e.value.cause
    assert set(design.current.parts) == {"thin", "solid", "motor", "loose"}  # and nothing was changed
    assert split(solid, pins=2, d=6) and design.current.parts["solid_pins"].buy.startswith("dowel pin 6 x 24")
    assert loose.shape.pieces == 1
