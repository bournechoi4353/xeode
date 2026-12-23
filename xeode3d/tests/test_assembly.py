"""How a design goes together: the order of its parts, the lists of what it takes, and the guide."""
import csv
import io
import json
import re
import tempfile
from pathlib import Path

import numpy as np
import pytest

from xeode3d import bearing, beam, box, cylinder, design, fasten, gear, motor, part, pivot, screws, shaft, standoffs, tube
from xeode3d.assembly import steps
from xeode3d.building import read, rows
from xeode3d.cli import main
from xeode3d.errors import ProjectError
from xeode3d.guide import page
from xeode3d.listing import making, rows as listed, shopping, table
from xeode3d.mesh import Mesh
from xeode3d.reach import Reach, bodies, owners
from xeode3d.worker import measure


def report() -> tuple[dict, dict]:
    """What a build measures of the parts that are there now, and their meshes."""
    with tempfile.TemporaryDirectory() as folder:
        told = measure(design.current, Path(folder))
        return told, {p["id"]: Mesh.load((Path(folder) / "mesh" / f"{p['id']}.bin").read_bytes()) for p in told["parts"]}


def order(notes=None) -> list[dict]:
    told, meshes = report()
    return steps(told, Reach(bodies(told["parts"], meshes)), notes or {})


def said(found) -> str:
    return " / ".join(" ".join(step["say"]) for step in found).replace("`", "")


def when(found, id) -> int:
    """The step in which the last of a part goes in."""
    return max(step["n"] for step in found if id in {one[0] for one in step["new"]} or len(step["there"]) == 1 and step["there"][0][0] == id)


# -- the order ---------------------------------------------------------------------

def test_a_box_what_is_in_it_and_its_lid():
    base = part("base", box(60, 40, 20).hollow(2, open="top"), "PLA")
    part("inside", box(30, 20, 10).move(z=2), "PLA")
    lid = part("lid", box(60, 40, 3).on_top_of(base), "PLA")
    found = order({"inside": "Handle with care."})
    assert said(found[:1]).startswith("Start with base.") and when(found, "inside") <= when(found, "lid") and not any(step["wrong"] for step in found)
    text = said(found)
    assert text.index("into base from above: inside") < text.index("from above: lid") and "Handle with care." in text
    assert all(z > 0 and x == y == 0 for step in found for *_, x, y, z in step["new"])  # they are drawn above their place
    assert lid.bottom == base.top


def test_screws_come_last_and_all_at_once():
    base = part("base", box(60, 40, 10), "aluminum")
    lid = part("lid", box(60, 40, 5).on_top_of(base), "aluminum")
    screws("bolts", lid, base, "M4", at=[(-20, 10), (20, 10), (-20, -10), (20, -10)], washers=True)
    found = order()
    text = said(found)
    assert "4 x bolts" in text and text.index("lid") < text.index("Fasten from above") and "M4 x" in text and "(ISO" not in text
    washers = next(p for p in design.current.parts if "washer" in p)
    assert text.startswith("Start with base.") and text.index(f"then 4 x {washers}") < text.index("4 x bolts (")  # a washer can't go under a head that is there already
    assert sorted(piece for id, piece, *_ in found[-1]["new"] if id == "bolts") == [0, 1, 2, 3]


def test_the_words_keep_the_order():
    """A gasket, a board that goes into the box, and the lid: the lid must not be told together with the gasket."""
    base = part("base", box(60, 40, 20).hollow(4, open="top"), "aluminum")
    gasket = part("gasket", (box(60, 40, 1) - box(54, 34, 3).move(z=-1)).on_top_of(base), "PLA")
    part("board", box(40, 25, 6).move(z=4), "PLA")
    part("lid", box(60, 40, 3).on_top_of(gasket), "aluminum")
    text = said(order())
    assert text.index("into base from above: board") < text.index("lid") and text.index("gasket") < text.index("lid"), text


def test_a_part_that_cannot_get_in_is_named():
    shell = part("shell", box(30, 30, 30) - box(24, 24, 24).move(z=3), "steel")
    part("prisoner", box(10, 10, 10).move(z=3), "steel")
    found = order()
    assert "NO WAY IN was found for `prisoner`: `shell` would have to be out of the way, on every side." in found[-1]["say"] and found[-1]["wrong"] == ["prisoner"]
    assert rows(found)[-1].startswith("CHECK prisoner: no clear way to its place") and shell


@pytest.mark.parametrize("material, says, wrong", [("PLA", "Press over the edge of", []), ("steel", "A narrow edge is in the way between it and", ["ring"])])
def test_what_has_to_get_over_an_edge(material, says, wrong):
    part("post", cylinder(d=20, h=30) + cylinder(d=20.8, h=1).move(z=25) + cylinder(d=40, h=4), material)
    part("ring", tube(od=30, id=20.2, h=5).move(z=8), material)
    found = order()
    assert says in said(found) and found[-1]["wrong"] == wrong


def test_a_shaft_with_its_bearings_is_put_together_on_the_bench():
    """The gear is wider than the hole of its housing, and the far bearing holds it in."""
    left = part("left", box(10, 60, 60), "aluminum")
    right = part("right", box(10, 60, 60).right_of(left, gap=40), "aluminum")
    foot = part("foot", box(80, 60, 6).below(left).move(20), "aluminum")
    for id, wall in (("a", left), ("b", right)):
        screws(f"{id}_screws", foot, wall, "M4", at=[(wall.center[0] - foot.center[0], y) for y in (-20, 20)], side="bottom")
    near = bearing("near", left, "608", side="right")
    far = bearing("far", right, "608", side="left")
    axle = part("axle", shaft("8", 58).on_shaft(near, up=-8), "steel")
    wheel = part("wheel", gear(30, 1, 10, bore=8).on_shaft(near, up=15), "steel")
    fasten(axle, wheel)
    pivot("turn", left, axle, at=near)
    found = order()
    assert not any(step["wrong"] for step in found), said(found)
    assert far and {one[0] for step in found for one in step["new"]} | {step["base"] for step in found} >= {"left", "right", "near", "far", "axle", "wheel", "foot"}
    walls = [when(found, "left"), when(found, "right")]
    assert when(found, "axle") <= max(walls)  # it can't get between two walls that stand already


def test_a_motor_brings_its_shaft():
    deck = part("deck", box(80, 80, 6), "aluminum")
    drive = motor("drive", deck, "NEMA 17", side="bottom")
    part("pinion", gear(16, 1, 8, bore="5 D").on_shaft(drive, up=9), "steel")
    found = order()
    going = next(step for step in found if "drive" in step["ids"])
    moves = {tuple(move) for id, _, *move in going["new"] if id in ("drive", "drive_shaft")}
    assert len(moves) == 1 and "drive_shaft" not in said(found)  # one thing to pick up
    assert when(found, "pinion") > going["n"] and "Slide onto drive from above: pinion" in said(found) and "Fasten from above: 4 x drive_screws (M3" in said(found)


def test_a_slanted_screw_goes_in_along_its_own_axis():
    block = part("block", box(40, 40, 40), "steel")
    way = np.array([1, 0, 1]) / 2 ** .5
    hole = cylinder(d=5, h=80).move(z=-40).rotate(y=45, about=(0, 0, 0)).move(z=20)
    block.cut(hole & box(200, 200, 200).move(z=-100), (cylinder(d=9, h=40).move(z=18)).rotate(y=45, about=(0, 0, 0)).move(z=20))
    pin = part("pin", (cylinder(d=4.8, h=22).move(z=-4) + cylinder(d=8.5, h=5).move(z=18)).rotate(y=45, about=(0, 0, 0)).move(z=20), "steel", buy="M5 x 22 screw")
    fasten(block, pin)
    found = order()
    assert not found[-1]["wrong"] and "along its own axis: pin" in said(found) and pin
    assert abs(np.array(found[-1]["way"]) @ way) > .999


def test_pieces_are_told_by_their_faces():
    base = part("base", box(60, 40, 10), "aluminum")
    lid = part("lid", box(60, 40, 5).on_top_of(base), "aluminum")
    screws("bolts", lid, base, "M4", at=[(-20, 0), (0, 0), (20, 0)])
    told, meshes = report()
    pieces = bodies(told["parts"], meshes)
    of = owners(pieces, meshes)
    assert set(of) == {"bolts"} and len(of["bolts"]) == len(meshes["bolts"].faces) - 1 and set(of["bolts"]) == {0, 1, 2}
    mesh = meshes["bolts"]
    for piece in range(3):
        own = [r for i, which in enumerate(of["bolts"]) if which == piece for r in range(mesh.faces[i], mesh.faces[i + 1])]
        assert np.ptp(mesh.points[mesh.triangles[own]].reshape(-1, 3)[:, 0]) < 8  # one screw, not two


# -- lists -------------------------------------------------------------------------

def test_the_lists_put_like_things_together():
    base = part("base", box(60, 40, 10), "aluminum", qty=2)
    lid = part("lid", box(80, 40, 5).on_top_of(base), "PLA")
    screws("some", lid, base, "M4", at=[(-20, 0), (20, 0)])
    screws("more", lid, base, "M4", at=[(0, 0)])
    part("drive", box(20, 20, 20).move(100), buy="=cmd|' /C calc'!A0")
    part("drive_shaft", cylinder(d=5, h=5).move(100, z=20), buy="=cmd|' /C calc'!A0", qty=0)
    told, _ = report()
    buy = shopping(told)
    assert [(b["count"], b["parts"]) for b in buy] == [(1, ["drive"]), (3, ["some", "more"])]  # what is large first, and a shaft comes with its motor
    assert [m["id"] for m in making(told)] == ["lid", "base"] and making(told)[1]["count"] == 2
    cells = list(csv.reader(io.StringIO(table(told))))
    assert cells[0][0] == "Kind" and len({len(row) for row in cells}) == 1 and not any(cell[:1] in "=+-@" for row in cells for cell in row if cell)  # a spreadsheet would run those
    assert listed(told)[0] == "to buy:" and "  2 x base: aluminum, 60 x 40 x 10 mm" in "\n".join(listed(told))


def test_a_guide_holds_text_as_text():
    bad = "<img src=x onerror=alert(1)>"
    part("a", box(5, 5, 5), "PLA")
    part("b", box(5, 5, 5).move(20), buy=bad)
    told, _ = report()
    text = page(bad, told, [], [], {"tools": [bad], "first": bad, "last": "", "notes": {}})
    assert bad not in text and text.count("&lt;img src=x onerror=alert(1)&gt;") >= 4


# -- the whole way ---------------------------------------------------------------

BOLTED = """from xeode3d import *
base = part("base", box(60, 40, 12), "aluminum")
lid = part("lid", box(60, 40, 5).on_top_of(base), "aluminum")
screws("bolts", lid, base, "M4", at=corners(lid, 8))
"""


def test_exporting_the_lists_and_the_guide(project, capsys):
    project.write(BOLTED)
    (project.root / "tabs").mkdir()
    (project.root / "tabs" / "build.json").write_text(json.dumps({"tools": ["hex key 3 mm"], "first": "Break all edges.", "notes": {"lid": "The `lid` goes on dry."}, "last": "Done."}))
    assert main(["-C", str(project.root), "export", "bom", "guide", "step"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"4 x M4 x \d+ socket head screw \(ISO 4762\): bolts", out) and "goes together in" in out and "NO WAY" not in out and "The lid goes on dry." in out
    folder = project.root / "exports"
    assert {f.name for f in folder.iterdir()} == {"thing_bom.csv", "thing_guide.html", "thing.step", "thing_assembly.step"}
    text = (folder / "thing_guide.html").read_text()
    count = len(project.steps())
    assert text.count("data:image/jpeg;base64,") == count and "hex key 3 mm" in text and "Break all edges." in text and "The <b>lid</b> goes on dry." in text and "http" not in text.replace("http-equiv", "")
    assert (folder / "thing_bom.csv").read_bytes().startswith(b"\xef\xbb\xbfKind,Count")
    import build123d as bd
    assert {c.label for c in bd.import_step(folder / "thing_assembly.step").children} == {"base", "lid", "bolts"}  # all of it in its place
    assert {c.label for c in bd.import_step(folder / "thing.step").children} == {"base", "lid"}  # what has to be made

    kept = (project.good / "steps.json").stat().st_mtime_ns
    assert project.together()["pieces"].keys() == {"bolts"} and (project.good / "steps.json").stat().st_mtime_ns == kept  # worked out once
    (project.root / "tabs" / "build.json").write_text(json.dumps({"notes": {"bolts": "Crosswise."}}))
    assert "Crosswise." in said(project.steps())


@pytest.mark.parametrize("text, says", [
    ("{", "isn't valid JSON"), ("[]", "should be an object"), ('{"tool": []}', "there is no 'tool'; it can have tools, first, notes, last"), ('{"tools": "a vice"}', "tools should be a list"),
    ('{"notes": ["x"]}', "notes should be parts with a text each"), ('{"notes": {"lidd": "x"}}', "no part called lidd")])
def test_a_wrong_build_file_says_what_is_wrong(project, text, says):
    (project.root / "tabs").mkdir()
    (project.root / "tabs" / "build.json").write_text(text)
    with pytest.raises(ProjectError, match=re.escape(says)):
        read(project, {"parts": [{"id": "lid"}]})


def test_one_part_needs_no_steps(project, capsys):
    project.write("from xeode3d import *\npart('spacer', tube(od=20, id=8, h=5), 'PETG')\n")
    assert main(["-C", str(project.root), "export", "guide", "bom"]) == 0
    out = capsys.readouterr().out
    assert "one part, so there is nothing to put together" in out and "nothing to buy" in out and "1 x spacer: PETG, 20 x 20 x 5 mm" in out


def test_a_beam_and_standoffs():
    """Bought stock that is cut to length counts as any other part."""
    rail = part("rail", beam("2x1", 200))
    top = part("top", box(60, 60, 6).on_top_of(rail, gap=30), "aluminum")
    low = part("low", box(60, 60, 6).on_top_of(rail), "aluminum")
    standoffs("legs", low, top, "M4", at=[(-20, 24), (20, 24), (-20, -24), (20, -24)])
    found = order()
    assert not any(step["wrong"] for step in found), said(found)
    assert min(when(found, "legs"), when(found, "low")) <= when(found, "top") or when(found, "top") == 1
