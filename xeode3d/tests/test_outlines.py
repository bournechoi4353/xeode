"""Outlines at full size for a laser, a router, or paper: which parts have one, and whether the files hold it."""
import contextlib
import io
import re
import zlib

import ezdxf
import numpy as np
import pytest
from ezdxf import bbox

from xeode3d import box, cylinder, gear, part, screws, slot, tube
from xeode3d.cli import main
from xeode3d.flat import flat, templates
from xeode3d.paper import HIGH, POINT, ROOM, WIDE
from xeode3d.project import Project

PLATES = """from xeode3d import *
base = part("base", box(60, 40, 12), "aluminum")
lid = part("lid", box(60, 40, 5).on_top_of(base), "aluminum")
screws("bolts", lid, base, "M4", at=corners(lid, 8), head="flat")
long = part("long", polygon([(0, 0), (300, 0), (300, 60), (150, 90), (0, 60)], 6).move(200), "plywood", qty=2)
long.cut(cylinder(d=20, h=6).move(350, 40))
part("wheel", gear(20, 1, 6).move(0, 100), "steel")
"""


def sheet(shape):
    found = flat(shape)
    assert found, "this is a flat part"
    return found


# -- which parts have one ----------------------------------------------------------

def test_holes_and_countersinks_are_told_apart():
    base = part("base", box(80, 60, 12), "aluminum")
    lid = part("lid", box(80, 60, 5).on_top_of(base), "aluminum")
    screws("bolts", lid, base, "M4", at=[(-30, 20), (30, -20)], head="flat")
    lid.cut(cylinder(d=12, h=20))
    lid.cut(cylinder(d=6, h=2).move(10, 10, 15))  # ends inside
    found = sheet(lid.shape)
    assert (found.thick, found.size) == (5, pytest.approx((80, 60)))
    assert sorted((round(x, 1), round(y, 1)) for x, y, _ in found.holes) == [(10, 50), (40, 30), (70, 10)] and max(d for *_, d in found.holes) == 12
    assert all(up for *_, up in found.marks)
    wide = {(round(x), round(y)): d for x, y, d, _ in found.marks}
    assert set(wide) == {(10, 50), (70, 10), (50, 40)} and wide[10, 50] > 7 and wide[50, 40] == 6 and not found.pockets


def test_what_is_drilled_from_the_other_side_says_so(tmp_path):
    """Nobody can tell from the outline alone, and a countersink on the wrong side spoils the part."""
    plate = box(60, 40, 6)
    for side, x in (("top", -20), ("top", -5), ("bottom", 15)):
        plate = plate.hole(4, side=side, at=(x, 0), countersink=8)
    found = sheet(plate)
    assert sorted((round(x), round(d), up) for x, _, d, up in found.marks) == [(10, 8, True), (25, 8, True), (45, 8, False)]
    files, said = templates([({"id": "plate", "qty": 1, "material": "steel"}, plate)], ["dxf", "svg", "pdf"], tmp_path, "thing", "Thing")
    assert "3 holes, 3 marked for a drill: countersinks, or holes that end inside, 1 of these on the other side, in layer MARK_BACK" in said[0]
    circles = {e.dxf.layer: e.dxf.center.x for e in ezdxf.readfile(tmp_path / "plate.dxf").modelspace() if e.dxftype() == "CIRCLE" and e.dxf.layer != "CUT" and e.dxf.center.x > 30}
    assert circles == {"MARK_BACK": pytest.approx(45)}
    assert 'id="MARK_BACK"' in (tmp_path / "plate.svg").read_text() and "(back) Tj" in pages(tmp_path / files[-1])[1]


@pytest.mark.parametrize("turn", [{}, {"x": 90}, {"y": 90}, {"x": 180}, {"x": 35, "z": 20}])
def test_it_does_not_matter_how_a_plate_stands(turn):
    plate = (box(80, 50, 4) - cylinder(d=10, h=4).move(20, 10) - slot(20, 6, 4).move(-20)).rotate(**turn)
    found = sheet(plate)
    assert found.thick == pytest.approx(4) and sorted(found.size) == pytest.approx([50, 80], abs=.01) and len(found.lines()) == 3 and [d for *_, d in found.holes] == [10]
    area = sum(f.area for f in found.outline)
    assert area == pytest.approx(plate.volume / 4, rel=1e-4)


@pytest.mark.parametrize("shape", [
    gear(20, 1, 6), gear(24, 1, 6, bore=5), gear(20, 2, 6, bore="5 D"), box(60, 40, 20).hollow(2, open="top"), box(40, 40, 40), box(60, 40, 4) + box(4, 40, 30),
    tube(od=30, id=20, h=60), box(80, 60, 35)], ids=["gear", "gear with a hub", "gear on a D shaft", "tray", "cube", "bracket", "tube", "thick"])
def test_what_is_no_sheet_has_no_outline(shape):
    assert flat(shape) is None


def test_a_gear_without_a_sunk_disc_can_be_cut_out():
    found = sheet(gear(24, 1, 6, bore=5, dish="none"))
    assert [d for *_, d in found.holes] == [5] and not found.marks and not found.pockets


@pytest.mark.parametrize("bore", [cylinder(d=5, h=8), box(5, 4, 8)], ids=["round", "square"])
def test_a_recess_around_a_hub_is_no_hole(bore):
    """A drill of 40 mm would take the hub away."""
    found = sheet(box(80, 60, 8) - (cylinder(d=40, h=3) - cylinder(d=12, h=3)).move(z=5) - bore)
    assert found.pockets and not found.marks and 40 not in [d for *_, d in found.holes]


def test_round_pockets_on_both_sides_are_marked_on_both():
    found = sheet(box(80, 60, 8) - cylinder(d=40, h=2).move(z=6) - cylinder(d=40, h=2))
    assert [(d, bool(up)) for *_, d, up in found.marks] == [(40, False), (40, True)] and not found.pockets


def test_a_step_in_a_plate_is_said():
    found = sheet(box(80, 60, 8) - box(40, 30, 3).move(z=5))
    assert found.pockets and len(found.lines()) == 1  # the pocket isn't cut through


# -- the files ----------------------------------------------------------------------

@pytest.fixture(scope="module")
def cut(tmp_path_factory):
    """The folder with the files, and what was said about them."""
    made = Project.create(tmp_path_factory.mktemp("cut") / "thing")
    (made.root / "model.py").write_text(PLATES)
    with contextlib.redirect_stdout(io.StringIO()) as said:
        assert main(["-C", str(made.root), "export", "dxf", "svg", "pdf"]) == 0
    return made.root / "exports", said.getvalue()


def pages(file) -> list[str]:
    """What is drawn on each page of a PDF, as its instructions."""
    data = file.read_bytes()
    return [zlib.decompress(m[1]).decode("cp1252") for m in re.finditer(rb"stream\n(.*?)\nendstream", data, re.S)]


def test_the_files_hold_the_parts_at_full_size(cut):
    folder, out = cut
    assert {f.name for f in folder.iterdir()} == {"base.dxf", "base.svg", "lid.dxf", "lid.svg", "long.dxf", "long.svg", "thing_templates.pdf"}
    assert "long: 2 x out of 6 mm plywood, 300 x 90 mm, 1 hole" in out and "lid: 1 x out of 5 mm aluminum, 60 x 40 mm, 4 holes, 4 marked for a drill" in out
    assert "without an outline: wheel" in out and "bolts" not in out.split("without an outline")[1]
    drawing = ezdxf.readfile(folder / "lid.dxf")
    assert drawing.header["$INSUNITS"] == 4 and {e.dxf.layer for e in drawing.modelspace()} == {"CUT", "MARK"}
    box_ = bbox.extents(e for e in drawing.modelspace() if e.dxf.layer == "CUT")
    assert (box_.size.x, box_.size.y) == (pytest.approx(60, abs=.02), pytest.approx(40, abs=.02))
    svg = (folder / "long.svg").read_text()
    wide, high = (float(re.search(rf'{word}="([\d.]+)mm"', svg)[1]) for word in ("width", "height"))
    assert wide == pytest.approx(300, abs=5) and high == pytest.approx(90, abs=5)


def test_xeode3d_reads_its_own_outlines(cut, project, capsys):
    folder, _ = cut
    for name in ("lid.dxf", "long.svg"):
        assert main(["-C", str(project.root), "import", str(folder / name)]) == 0
    out = capsys.readouterr().out
    assert "60 x 40 mm" in out and "300 x 90 mm" in out


def test_the_paper_has_a_square_to_measure(cut):
    folder, _ = cut
    data = (folder / "thing_templates.pdf").read_bytes()
    assert data.startswith(b"%PDF-1.4") and b"/PrintScaling/None" in data  # or a printer would shrink it
    first = pages(folder / "thing_templates.pdf")[0]
    assert f"{POINT:.8f} 0 0 {POINT:.8f} 0 0 cm" in first and "50 mm" in first  # from here on, one unit is a millimetre
    corners = [tuple(map(float, xy)) for xy in re.findall(r"([\d.]+) ([\d.]+) [ml]", next(line for line in first.splitlines() if " l " in line))]
    assert np.ptp([x for x, _ in corners]) == 50 == np.ptp([y for _, y in corners]) and len(corners) == 5
    size = [float(v) for v in re.search(rb"MediaBox\[0 0 ([\d.]+) ([\d.]+)\]", data).groups()]
    assert size == pytest.approx([WIDE * POINT, HIGH * POINT], abs=.01)


def test_what_is_too_long_goes_over_several_pages(cut):
    """The pages overlap, and together they show the whole outline."""
    folder, out = cut
    drawn = pages(folder / "thing_templates.pdf")
    assert "on paper, long: pages 2 to 3, 2 across and 1 up" in out and "on paper, lid: page 4" in out and len(drawn) == 4
    where = []
    for nth, page in enumerate(drawn[1:3]):
        assert f"column {nth + 1} of 2" in page and page.count(" re W n") == 1
        lines = [np.array([tuple(map(float, xy)) for xy in re.findall(r"(-?[\d.]+) (-?[\d.]+) [ml]", row)]) for row in page.splitlines() if " l " in row]
        whole = max(lines, key=lambda line: np.ptp(line[:, 0]))
        assert np.ptp(whole, axis=0) == pytest.approx([300, 90], abs=.01)
        where.append(whole[:, 0].min())
    assert 300 - ROOM[0] <= where[0] - where[1] < ROOM[0]  # the second page goes on before the first one ends, and reaches the end


def test_nothing_flat_is_an_error_that_helps(project, capsys):
    project.write("from xeode3d import *\npart('wheel', gear(20, 1, 6), 'steel')\n")
    assert main(["-C", str(project.root), "export", "dxf"]) == 1
    said = capsys.readouterr()
    assert "none of these parts is cut from a flat sheet" in said.out + said.err and "export step or stl" in said.out + said.err
