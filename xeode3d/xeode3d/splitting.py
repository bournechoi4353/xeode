"""Cutting a part that is too large for a printer in two, so that the halves find their place again: with dowel pins where the
walls are thick, and with a tongue in a groove where they are thin."""
from __future__ import annotations

import build123d as bd
import numpy as np

from . import design
from .design import Part, known, note
from .errors import DesignError
from .hardware import fit
from .shapes import Shape, box, cylinder

PINS = ((8, 30), (6, 24), (5, 20), (4, 16), (3, 12))  # mm; dowel pins that every hardware shop has
CELL = .25  # mm, for finding room in the cut
WALL = 1.2  # mm that has to stay around a pin
TONGUE, PLAY = 3, .15  # mm: how far a tongue goes in at most, and the gap around it
SLOPE = float(np.tan(np.radians(30)))  # of its flanks, from straight


def split(part, axis: str = "x", at: float | None = None, pins: int | None = None, d: float | None = None) -> list[Part]:
    """Cut a part in two across an axis. ID_a (the lower side) and ID_b take its place, to be glued. Dowel pins in the cut line
    them up, or a tongue in a groove where the walls are too thin for pins.

    at: where on the axis, in the design's coordinates; the middle if left out. pins: how many, or 0 for a tongue. d: their
    diameter. Do this last, since screws and joints belong to the whole part."""
    whole = known(part)
    if axis not in ("x", "y", "z"):
        raise DesignError(f"can't cut across {axis!r}", "use x, y or z")
    if whole.buy:
        raise DesignError(f"{whole.id} is bought, so it isn't cut")
    if not whole.shape.exact:
        raise DesignError(f"{whole.id} is a mesh, which can't be split here", "cut it with cut(box(...)) into two parts")
    if pins is not None and (pins < 0 or pins == 1):
        raise DesignError("one pin lets the halves turn" if pins == 1 else "pins should be how many there are", "use two or more, or 0 for a tongue and groove")
    i, (low, high) = "xyz".index(axis), whole.shape.extent
    at = (low[i] + high[i]) / 2 if at is None else at
    if not low[i] + 1 < at < high[i] - 1:
        raise DesignError(f"{axis}={at:g} doesn't go through {whole.id}", f"it reaches from {low[i]:g} to {high[i]:g}")
    size = [h - l + 20 for l, h in zip(low, high)]
    middle = [(l + h) / 2 for l, h in zip(low, high)]

    def side(sign: int) -> Shape:
        block = box(*size)
        place = [m if k != i else at + sign * size[i] / 2 for k, m in enumerate(middle)]
        return whole.shape & block.move(place[0], place[1], place[2] - size[2] / 2)
    halves = [side(-1), side(1)]
    for half, name in zip(halves, ("lower", "upper")):
        if half.pieces > max(whole.shape.pieces, 1):
            raise DesignError(f"cutting {whole.id} at {axis}={at:g} leaves its {name} side in {half.pieces} loose pieces", "cut it somewhere else, or across another axis")
    cut = _Cut(whole.shape, i, at)
    spots, (pin, long) = cut.room(pins, d) if pins != 0 else ([], (0, 0))
    if not spots:
        if pins or d:
            raise DesignError(f"the walls at {axis}={at:g} have no room for these pins", "leave pins and d out, and it takes what fits")
        tongue, groove = cut.tongue()
        return _replaced(whole, [halves[0].add(tongue), halves[1].cut(groove)], [], "a tongue in a groove")
    halves = [_cut(half, [cut.rod(spot, pin + 2 * fit("snug"), long + 1) for spot in spots]) for half in halves]
    return _replaced(whole, halves, [cut.rod(spot, pin, long) for spot in spots], f"{len(spots)} dowel pins {pin:g} x {long:g} mm", f"dowel pin {pin:g} x {long:g} mm (ISO 8734)")


def _cut(shape: Shape, holes: list[Shape]) -> Shape:
    for hole in holes:
        shape = shape.cut(hole)
    return shape


class _Cut:
    """The plane where a shape is cut, seen as cells: j and k are the two axes in it."""

    def __init__(self, shape: Shape, i: int, at: float):
        self.shape, self.i, self.at = shape, i, at
        self.j, self.k = (i + 1) % 3, (i + 2) % 3
        low, high = (np.array(v, float)[[self.j, self.k]] for v in shape.extent)
        self.low, self.count = low - 1, np.ceil((high - low + 2) / CELL).astype(int)
        self.reach = float(np.hypot(*(high - low)))

    def faces(self, at: float) -> list:
        """What the shape looks like, cut there."""
        normal, origin = [0, 0, 0], [0, 0, 0]
        normal[self.i], origin[self.i] = 1, at
        found = self.shape.raw.intersect(bd.Plane(origin=origin, z_dir=normal))
        found = found if isinstance(found, (list, tuple)) else [found] if found else []
        return [f for one in found if hasattr(one, "faces") for f in one.faces() if f.area > .01]

    def cells(self, at: float) -> np.ndarray:
        """Which cells are solid there."""
        from PIL import Image, ImageDraw

        from .mesh import collect, tessellate
        image = Image.new("1", tuple(2 * int(n) for n in self.count))
        draw = ImageDraw.Draw(image)
        for face in self.faces(at):
            tessellate(face.wrapped, .05, .2)
            points, triangles, _ = collect(face.wrapped)
            for corner in ((points[:, [self.j, self.k]] - self.low) * 2 / CELL)[triangles].reshape(-1, 6).tolist():
                draw.polygon(corner, fill=1)
        return np.asarray(image).reshape(self.count[1], 2, self.count[0], 2).all(axis=(1, 3)).T

    def rod(self, spot, wide: float, length: float) -> Shape:
        """A pin through the cut."""
        place = [0., 0., 0.]
        place[self.i], place[self.j], place[self.k] = self.at, *spot
        turn = ({"y": 90}, {"x": -90}, {})[self.i]
        return cylinder(d=wide, h=length).move(z=-length / 2).rotate(**turn, about=(0, 0, 0)).move(*place)

    def room(self, count: int | None, d: float | None) -> tuple[list, tuple]:
        """Places for the pins, far from each other and with walls around their whole length, and which pins fit there."""
        want = count or (2 if self.reach < 60 else 3 if self.reach < 120 else 4)
        for pin, long in PINS if d is None else [next((p for p in PINS if p[0] == d), (d, 4 * d))]:
            solid = np.logical_and.reduce([self.cells(self.at + step + .013) for step in np.linspace(-long / 2 - 1, long / 2 + 1, 7)])
            need = pin / 2 + WALL + (.15 * pin if d is None else 0)
            for _ in range(8):
                chosen = _far(_deep(solid), need, want, 2.5 * pin)
                if len(chosen) < (count or 2):
                    break
                spots = [tuple(float(v) for v in self.low + (np.array(c) + .5) * CELL) for c in chosen]
                bad = [c for c, spot in zip(chosen, spots) if not self._inside(self.rod(spot, pin + 2, long + 2))]
                if not bad:
                    return spots, (pin, long)
                for x, y in bad:  # something small is in the way there
                    n = int(pin / CELL)
                    solid[max(x - n, 0): x + n, max(y - n, 0): y + n] = False
        return [], (0, 0)

    def _inside(self, other: Shape) -> bool:
        return (self.shape & other).volume > .995 * other.volume

    def tongue(self) -> tuple[Shape, Shape]:
        """What stands out of the lower half, along the middle of its walls, and the groove for it in the upper one. Its flanks are
        slanted, so both print without anything under them whichever way the halves lie."""
        where = f"{'xyz'[self.i]}={self.at:g}"
        half = self.half()
        if not half:
            raise DesignError(f"the walls at {where} are too thin to line the halves up", "cut it where they are 2 mm or thicker, or add a rib inside along the cut")
        edge = min(max(half / 3, .4), 1.2)  # what stays flat along each side of the wall
        tall = min((half - edge - .1) / SLOPE, TONGUE)
        tongue, groove = self._grown(edge, tall), self._grown(edge - PLAY, tall + 2 * PLAY)
        if not tongue or not groove or not self._inside(groove):
            raise DesignError(f"the walls change right at {where}, so there is no room for a tongue and groove", "cut it a few mm further, where the walls run straight on")
        return tongue, groove

    def half(self) -> float:
        """Half the thickness of most of the walls in the cut, or 0 if they are under 2 mm."""
        solid = self.cells(self.at)
        deep = _deep(solid)
        for half in (6, 4.5, 3.5, 3, 2.5, 2, 1.75, 1.5, 1.35, 1.2, 1.1, 1):
            core = deep >= half - CELL / 2
            if core.any() and (solid & (_deep(~core) <= half + .6)).sum() >= .8 * solid.sum():
                return half
        return 0

    def _less(self, edge: float) -> list:
        """The section without so much of its edge."""
        left = []
        for face in self.faces(self.at):
            try:
                left += [f for f in bd.offset(face, amount=-edge, kind=bd.Kind.INTERSECTION).faces() if f.area > .01]
            except Exception:  # nothing is left of a thin rib
                continue
        return left

    def _grown(self, edge: float, tall: float) -> Shape | None:
        """The section without its edge, as a body that gets narrower as it goes into the upper half."""
        way = [0, 0, 0]
        way[self.i] = 1
        area = [sum(f.area for f in self._less(edge + s * tall * SLOPE)) for s in (0, .5, 1)]
        right = tall / 6 * (area[0] + 4 * area[1] + area[2])
        for steps in (1, 5):  # smooth, or in steps where walls of several thicknesses meet
            try:
                made = [bd.extrude(f, amount=(n + 1) * tall / steps, dir=way, taper=30 if steps == 1 else 0)
                        for n in range(steps) for f in self._less(edge + (n + .5) * tall / steps * SLOPE if steps > 1 else edge)]
            except (RuntimeError, ValueError):  # its flanks meet
                continue
            if not made or not all(one.is_valid and one.volume > 0 for one in made):
                continue
            shapes = [Shape(one) for one in made]
            found = shapes[0].add(*shapes[1:]) if len(shapes) > 1 else shapes[0]
            if .85 * right < found.volume < 1.15 * right:
                return found
        return None


def _deep(cells: np.ndarray) -> np.ndarray:
    """How far each cell is from the edge, in mm."""
    from scipy.ndimage import distance_transform_edt
    return np.maximum(distance_transform_edt(cells) * CELL - CELL / 2, 0)


def _far(deep: np.ndarray, need: float, want: int, apart: float) -> list:
    """Up to so many cells that are deep enough inside, and as far from each other as they can be."""
    good = np.argwhere(deep >= need)
    if not len(good):
        return []
    chosen = [good[deep[tuple(good.T)].argmax()]]
    while len(chosen) < want:
        far = np.min([np.hypot(*(good - c).T) for c in chosen], axis=0) * CELL
        if far.max() < apart:
            break
        chosen.append(good[far.argmax()])
        if len(chosen) == 2:  # the first one was only a start
            chosen[0] = good[np.hypot(*(good - chosen[1]).T).argmax()]
    return chosen


def _replaced(whole: Part, halves: list[Shape], dowels: list[Shape], how: str, buy: str = "") -> list[Part]:
    """Put the halves where the whole part was: in the list, in the joints, and in what is fastened."""
    now = design.current
    order, line = list(now.parts), whole.line
    ids = [f"{whole.id[:38]}_a", f"{whole.id[:38]}_b"]
    del now.parts[whole.id]
    made = [design.part(id, half, whole.material, whole.color) for id, half in zip(ids, halves)]
    for half in made:
        half.painted = whole.painted
    rods = [design.part(f"{whole.id[:35]}_pins", dowels[0].add(*dowels[1:]), "steel", buy=buy, qty=len(dowels))] if dowels else []
    for one in made:
        one.line, one.touching = line, set(whole.touching)
        now.lies |= {one.id: now.lies[whole.id]} if whole.id in now.lies else {}
    for other in now.parts.values():
        if whole.id in other.touching:
            other.touching = other.touching - {whole.id} | set(ids)
    now.lies.pop(whole.id, None)
    swap = lambda names: [n for name in names for n in (ids if name == whole.id else [name])]
    for one in now.fastened:
        one["parts"] = swap(one["parts"])
    now.fastened.append({"parts": ids, "by": [r.id for r in rods]})
    for joint in now.joints.values():
        joint.a, joint.b = (ids[0] if id == whole.id else id for id in (joint.a, joint.b))
    now.gives = [g | {"a": a, "b": b} for g in now.gives for a in swap([g["a"]]) for b in swap([g["b"]])]
    if now.export:
        now.export = swap(now.export)
    at = order.index(whole.id)
    fresh = [*ids, *(r.id for r in rods)]
    now.parts = {id: now.parts[id] for id in [*order[:at], *fresh, *(id for id in now.parts if id not in order and id not in fresh), *order[at + 1:]]}
    note(f"{whole.id} is glued from {ids[0]} and {ids[1]}, with {how} in the cut")
    return made
