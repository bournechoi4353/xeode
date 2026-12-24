"""Parts that are cut from a sheet: which ones those are, and their outline at full size for a laser, a router or a saw."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import build123d as bd
import numpy as np

from .errors import DesignError
from .holes import found
from .telling import number, size as sizes

THICK = 30  # mm; what is thicker isn't cut from a sheet
LEVELS = (.02, .23, .5, .77, .98)  # of the thickness, where a part is looked at: not at a quarter, where many pockets end
UNDER = "MARK_BACK"


@dataclass
class Flat:
    """A flat part, laid down with the side up that has the wider ends of its holes."""
    thick: float
    outline: list  # faces on the XY plane, from the corner at 0, 0: what the cutter leaves
    size: tuple[float, float]
    holes: list[tuple[float, float, float]] = field(default_factory=list)  # x, y and diameter of the round ones that go through
    marks: list[tuple[float, float, float, bool]] = field(default_factory=list)  # the same for countersinks and holes that end inside, and whether they open on the side that is up
    pockets: bool = False  # whether something else has to be cut that doesn't go through

    def lines(self, step: float = .05) -> list[np.ndarray]:
        """The outline as closed lines of points, no farther than so much from it."""
        return [_points(w, step) for f in self.outline for w in (f.outer_wire(), *f.inner_wires())]


def _points(wire, step: float) -> np.ndarray:
    out = []
    for edge in wire.order_edges():
        if edge.geom_type == bd.GeomType.LINE:
            count = 1
        elif edge.geom_type == bd.GeomType.CIRCLE:
            count = max(int(np.ceil(edge.length / (8 * edge.radius * step) ** .5)), 4)
        else:
            count = max(int(np.ceil(edge.length / .5)), 8)
        some = [tuple(p)[:2] for p in edge.positions(np.linspace(0, 1, count + 1))]
        if out and np.hypot(*np.subtract(some[0], out[-1])) > np.hypot(*np.subtract(some[-1], out[-1])):
            some.reverse()
        out += some[bool(out):]
    if len(out) > 2 and np.hypot(*np.subtract(out[0], out[1])) > 0 and np.hypot(*np.subtract(out[0], out[-1])) > 1e-3:
        out.append(out[0])
    return np.array(out)


def flat(shape) -> Flat | None:
    """The outline of a part that is one sheet, or nothing."""
    if not shape.exact or shape.pieces != 1:
        return None
    raw = shape.raw
    level = [f for f in raw.faces() if f.geom_type == bd.GeomType.PLANE]
    if not level:
        return None
    top = max(level, key=lambda f: f.area)
    up = top.normal_at()
    up = up if max(tuple(up), key=abs) > 0 else -up
    axis = int(np.abs(tuple(up)).argmax())
    side = bd.Vector(*np.eye(3)[(axis + 1) % 3 if axis else 1]) if axis != 1 else bd.Vector(1, 0, 0)
    side = (side - up * side.dot(up)).normalized()
    edges = {e.tangent_at(0): e.length for e in top.outer_wire().edges() if e.geom_type == bd.GeomType.LINE}
    if edges and all(1e-4 < abs(way.dot(side)) < 1 - 1e-8 for way in edges):  # it leans two ways, so lay it along its longest edge
        side = max(edges, key=edges.get)
    plane = bd.Plane(origin=(0, 0, 0), x_dir=side, z_dir=up)
    body = plane.to_local_coords(raw)
    box = body.bounding_box()
    thick, low = box.size.Z, box.min.Z
    if thick > THICK or thick > .6 * min(box.size.X, box.size.Y) or top.area * thick < .6 * raw.volume:  # the last one is quick, and most gears fail it
        return None
    cuts = [_section(body, low + thick * at) for at in LEVELS]
    if not all(cuts):
        return None
    area = [sum(f.area for f in cut) for cut in cuts]
    whole = max(cuts, key=lambda c: sum(f.area for f in c)) if max(area) - min(area) < 1e-3 * max(area) else _together(cuts)
    if raw.volume < .75 * thick * sum(f.area for f in whole) or _turned(cuts[2], area):  # a tray or a bracket looks like a sheet from above, but isn't one
        return None
    holes, marks = _holes(body, low, low + thick)
    larger = lambda top: sum(d for *_, d, at_top in marks if at_top == top)
    if larger(False) > larger(True):  # turn it over, so the countersinks look up
        turn = lambda f: f.mirror(bd.Plane.YZ)
        whole, box_x = [turn(f) for f in whole], -box.max.X
        holes, marks = [(-x, y, d) for x, y, d in holes], [(-x, y, d, not top) for x, y, d, top in marks]
    else:
        box_x = box.min.X
    move = bd.Location((-box_x, -box.min.Y, 0))
    whole = [f.moved(move) for f in whole]
    shift = lambda x, y, d: (round(x - box_x, 4), round(y - box.min.Y, 4), round(d, 3))
    left = thick * sum(f.area for f in whole) - raw.volume
    sunk = sum(np.pi / 4 * d ** 2 * thick for *_, d, _ in marks)
    return Flat(thick, whole, (box.size.X, box.size.Y), sorted(shift(*h) for h in holes), sorted((*shift(*m[:3]), m[3]) for m in marks), left > sunk + .03 * raw.volume)


def _section(body, z: float) -> list:
    cut = body.intersect(bd.Plane(origin=(0, 0, z)))
    cut = cut if isinstance(cut, (list, tuple)) else [cut] if cut else []
    return [f.moved(bd.Location((0, 0, -z))) for one in cut if hasattr(one, "faces") for f in one.faces() if f.area > .01]


def _turned(middle: list, area: list[float]) -> bool:
    """Whether it is a gear or a wheel whose disc is sunk on both sides: that comes from a lathe."""
    if len(middle) != 1 or area[2] < 1.15 * max(area[1], area[3]):
        return False
    rim = np.array([tuple(p)[:2] for p in middle[0].outer_wire().positions(np.linspace(0, 1, 500))])
    far = np.hypot(*(rim - (rim.min(axis=0) + rim.max(axis=0)) / 2).T)
    return bool(far.min() > .72 * far.max())  # a square has .71


def _together(cuts: list[list]) -> list:
    """All that any of the sections covers: what has to be left when only straight cuts can be made."""
    faces = [f for cut in cuts for f in cut]
    joined = faces[0].fuse(*faces[1:]).clean()
    return [f if f.normal_at().Z > 0 else -f for f in joined.faces()]


def _holes(body, low: float, high: float) -> tuple[list, list]:
    """The round holes across the sheet: those that go through with their narrowest diameter, and what is wider or ends inside, with whether it opens at the top.
    The recess around a hub is none of them."""
    from .shapes import Shape
    spots: dict[tuple, list] = {}
    shape = Shape(body)
    for hole in found(shape):
        if abs(hole.way[2]) > .999:
            a, b = sorted((hole.start[2], hole.end[2]))
            spots.setdefault((round(float(hole.start[0]), 1) + 0., round(float(hole.start[1]), 1) + 0.), []).append((hole.d, a, b, float(hole.start[0]), float(hole.start[1])))
    empty = lambda x, y, d, levels: all(shape.clear((x, y, z), way, .49 * d) for z in levels for way in ((1, 0, 0), (0, 1, 0)))
    rims = [(tuple(e.arc_center), 2 * e.radius) for e in body.edges() if e.geom_type == bd.GeomType.CIRCLE and abs(e.length / e.radius - 2 * np.pi) < .01]
    through, marks = [], []
    for those in spots.values():
        those = [h for h in those if empty(h[3], h[4], h[0], [(h[1] + h[2]) / 2])]
        if not those:
            continue
        d, a, b, x, y = min(those)
        if empty(x, y, d, np.linspace(low + .01, high - .01, 5)):
            through.append((x, y, d))
            marks += [(x, y, wide, hi > high - .05) for wide, _, hi, x, y in those if wide > d + .05]
            ends = {top: min((wide for at, wide in rims if np.abs(np.subtract(at, (x, y, high if top else low))).max() < .05), default=0) for top in (True, False)}  # how wide it comes out
            marks += [(x, y, wide, top) for top, wide in ends.items() if wide > d + .05 and not any(abs(wide - w) < .05 for w, *_ in those)]
        else:
            marks += [(x, y, wide, hi > high - .05) for wide, _, hi, x, y in those]
    return through, marks


# -- files -------------------------------------------------------------------------

def templates(shapes: list, formats: list[str], out: Path, name: str, title: str) -> tuple[list[str], list[str]]:
    """Outlines at full size of the parts that are cut from a sheet: a DXF or SVG file for each, and one PDF for all."""
    sheets, files, said = [(p, sheet) for p, shape in shapes if (sheet := flat(shape))], [], []
    if not sheets:
        raise DesignError("none of these parts is cut from a flat sheet, so there is no outline to cut along", "export step or stl for a machine or a printer")
    for p, sheet in sheets:
        for kind in ("dxf", "svg"):
            if kind in formats:
                draw(sheet, out / f"{p['id']}.{kind}")
                files.append(f"{p['id']}.{kind}")
        under = sum(not up for *_, up in sheet.marks)
        more = [f"{len(sheet.holes)} holes" if len(sheet.holes) > 1 else "1 hole"] * bool(sheet.holes) + [f"{len(sheet.marks)} marked for a drill: countersinks, or holes that end inside"] * bool(sheet.marks)
        more += [f"{under} of these on the other side" + (f", in layer {UNDER}" if {"dxf", "svg"} & {*formats} else "")] * bool(under)
        said.append(f"{p['id']}: {p['qty']} x out of {number(sheet.thick)} mm {p['material']}, {sizes(sheet.size)} mm" + "".join(f", {m}" for m in more)
                    + ("; it also has pockets or steps, which an outline doesn't show, so export step for those" if sheet.pockets else ""))
    if "pdf" in formats:
        from .paper import templates as print_
        files.append(f"{name}_templates.pdf")
        said += [f"on paper, {row}" for row in print_(title, [(p["id"], f"{p['qty']} x {number(sheet.thick)} mm {p['material']}", sheet) for p, sheet in sheets], out / files[-1])]
    if left := [p["id"] for p, _ in shapes if p["id"] not in {q["id"] for q, _ in sheets}]:
        said.append(f"not cut from a sheet, so without an outline: {', '.join(left)}")
    return files, said



def draw(sheet: Flat, file: Path) -> None:
    """Write the outline at full size: a layer CUT, and layers MARK and MARK_BACK with holes that are finished with a drill, from the side that is up and from the other."""
    circles = {layer: [bd.Edge.make_circle(d / 2, bd.Plane(origin=(x, y, 0))) for x, y, d, up in sheet.marks if up == side] for layer, side in (("MARK", True), (UNDER, False))}
    if file.suffix == ".dxf":
        out = bd.ExportDXF(unit=bd.Unit.MM)
        out.add_layer("CUT", color=bd.ColorIndex.RED)
        out.add_layer("MARK", color=bd.ColorIndex.BLUE)
        out.add_layer(UNDER, color=bd.ColorIndex.GREEN)
    else:
        out = bd.ExportSVG(unit=bd.Unit.MM, margin=2, line_weight=.1)
        out.add_layer("CUT", line_color=bd.Color("red"), line_weight=.1)
        out.add_layer("MARK", line_color=bd.Color("blue"), line_weight=.1)
        out.add_layer(UNDER, line_color=bd.Color("green"), line_weight=.1)
    out.add_shape(sheet.outline if file.suffix == ".dxf" else [w for f in sheet.outline for w in f.wires()], layer="CUT")
    for layer, some in circles.items():
        if some:
            out.add_shape(some, layer=layer)
    out.write(file)
    size = _size(file)
    if any(abs(a - b) > .05 for a, b in zip(size, sheet.size)):
        raise DesignError(f"{file.name} came back at {size[0]:.2f} x {size[1]:.2f} mm, and should be {sheet.size[0]:.2f} x {sheet.size[1]:.2f}")


def _size(file: Path) -> tuple[float, float]:
    """How large the outline in such a file is, in mm."""
    if file.suffix == ".dxf":
        import ezdxf
        from ezdxf import bbox
        drawing = ezdxf.readfile(file)
        if drawing.header.get("$INSUNITS") != 4:
            raise DesignError(f"{file.name} doesn't say that it is in mm")
        box = bbox.extents((e for e in drawing.modelspace() if e.dxf.layer == "CUT"), fast=False)
        return box.size.x, box.size.y
    import re
    head = file.read_text(encoding="utf-8")[:2000]
    wide, high = (float(re.search(rf'{word}="([\d.]+)mm"', head)[1]) for word in ("width", "height"))
    return wide - 4 - .1, high - 4 - .1
