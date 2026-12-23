"""Solids with placement in words. New shapes are centred on X and Y and sit on Z=0. Every method returns a new shape."""
from __future__ import annotations

import copy
import hashlib
import math

import build123d as bd

from .errors import DesignError, NoSuch

inch = 25.4
SIDES = {"left": (0, -1), "right": (0, 1), "front": (1, -1), "back": (1, 1), "bottom": (2, -1), "top": (2, 1)}
UP = {"top": (0, 0, 0), "bottom": (180, 0, 0), "front": (90, 0, 0), "back": (-90, 0, 0), "left": (0, -90, 0), "right": (0, 90, 0)}
OTHER = {"top": "bottom", "bottom": "top", "left": "right", "right": "left", "front": "back", "back": "front"}
TINY = 1e-4


def side_of(name: str) -> tuple[int, int]:
    if name not in SIDES:
        raise DesignError(f"{name!r} isn't a side", f"use {', '.join(SIDES)}")
    return SIDES[name]


def positive(**sizes) -> None:
    for name, value in sizes.items():
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise DesignError(f"{name} must be more than 0, not {value!r}")


def unwrap(thing):
    """The build123d object behind a Shape, a part or a raw build123d shape."""
    thing = getattr(thing, "shape", thing)
    raw = thing.raw if isinstance(thing, Shape) else thing
    if not isinstance(raw, bd.Shape):
        raise DesignError("this needs exact faces, and an imported mesh has none" if isinstance(thing, Shape) else f"expected a shape, got {type(thing).__name__}")
    return raw


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def pack(raw) -> bytes:
    """An exact shape as bytes, without its triangles."""
    from nanocct.BinTools import BinTools, BinTools_FormatVersion
    return BinTools.Write_s(raw.wrapped if isinstance(raw, bd.Shape) else raw, False, False, BinTools_FormatVersion.BinTools_FormatVersion_CURRENT)


def unpack(data: bytes):
    """The kernel's own shape from those bytes."""
    import io

    from nanocct.BinTools import BinTools
    from nanocct.TopoDS import TopoDS_Shape
    made = TopoDS_Shape()
    BinTools.Read_s(made, io.BytesIO(data))
    return made


def as_part(wrapped) -> bd.Part:
    """Any of the kernel's shapes as a build123d part, which can be cut and joined."""
    from nanocct.BRep import BRep_Builder
    from nanocct.TopoDS import TopoDS_Compound
    if isinstance(wrapped, TopoDS_Compound):
        return bd.Part(wrapped)
    whole, build = TopoDS_Compound(), BRep_Builder()
    build.MakeCompound(whole)
    build.Add(whole, wrapped)
    return bd.Part(whole)


def together(shapes: list["Shape"]) -> "Shape":
    """Bodies that don't touch as one shape, without working out how they would join."""
    from nanocct.BRep import BRep_Builder
    from nanocct.TopoDS import TopoDS_Compound
    whole, build = TopoDS_Compound(), BRep_Builder()
    build.MakeCompound(whole)
    for shape in shapes:
        for solid in shape.raw.solids():
            build.Add(whole, solid.wrapped)
    return Shape(bd.Part(whole), dict(shapes[0].anchors) if len(shapes) == 1 else {})


def named(thing):
    """The part that has this id, or the thing itself."""
    if isinstance(thing, str):
        from .design import known
        return known(thing)
    return thing


def as_shape(thing) -> "Shape":
    thing = getattr(named(thing), "shape", thing)
    return thing if isinstance(thing, Shape) else Shape(unwrap(thing))


def _missed(verb: str) -> None:
    from .design import note
    note(f"this {verb} changes nothing; the shapes don't touch")


class Shape:
    exact = True  # False for bodies made of triangles, in bodies.py
    kind = "brep"  # the kind of file that stored() makes and imports.restore reads

    def __init__(self, raw, anchors: dict | None = None, meta: dict | None = None, frame: tuple | None = None):
        if isinstance(raw, (bd.Sketch, bd.Face, bd.Curve, bd.Edge, bd.Wire)):
            raise DesignError("that is flat, not a solid", "extrude it first")
        self.raw, self.anchors, self.meta = raw, anchors or {}, meta or {}
        # Set when a shape becomes a part: its sides stay where they were, whatever is added later.
        self.frame = frame

    # -- measuring --------------------------------------------------------

    @property
    def extent(self) -> tuple[tuple, tuple]:
        """The smallest box around everything."""
        if "_extent" not in self.__dict__:
            if not self.raw.solids():
                raise DesignError("this shape is empty")
            box = self.raw.bounding_box()
            self._extent = tuple(box.min), tuple(box.max)
        return self._extent

    @property
    def bounds(self) -> tuple[tuple, tuple]:
        """The box that sides are measured from."""
        return self.frame or self.extent

    def __getattr__(self, name):
        if name in SIDES:
            axis, sign = SIDES[name]
            return self.bounds[sign > 0][axis]
        if name in ("width", "depth", "height"):
            return self.size[("width", "depth", "height").index(name)]
        if name.startswith("_"):
            raise AttributeError(name)
        raise NoSuch(f"shapes have no .{name}", "for a build123d method, use .raw")

    @property
    def size(self) -> tuple[float, float, float]:
        low, high = self.bounds
        return tuple(b - a for a, b in zip(low, high))

    @property
    def center(self) -> tuple[float, float, float]:
        if "axis_end" in self.anchors:  # with an odd number of teeth, the middle of a gear's box isn't on its axis
            low, high = self.anchors["axis"], self.anchors["axis_end"]
        else:
            low, high = self.bounds
        return tuple((a + b) / 2 for a, b in zip(low, high))

    @property
    def volume(self) -> float:
        if "_volume" not in self.__dict__:
            self._volume = self.raw.volume
        return self._volume

    @property
    def pieces(self) -> int:
        """How many separate solids it has."""
        return len(self.raw.solids())

    @property
    def valid(self) -> bool:
        return bool(self.raw.is_valid)

    def anchor(self, name: str) -> tuple[float, float, float]:
        """A named point: one you set, "center", or sides such as "top" or "top-front-left"."""
        if name in self.anchors:
            return self.anchors[name]
        point = list(self.center)
        for word in name.replace(" ", "-").split("-"):
            if word != "center":
                if word not in SIDES:
                    raise DesignError(f"no anchor {name!r}", f"use sides such as top-front-left{', or ' + ', '.join(self.anchors) if self.anchors else ''}")
                axis, sign = SIDES[word]
                point[axis] = self.bounds[sign > 0][axis]
        return tuple(point)

    def with_anchor(self, name: str, point) -> "Shape":
        made = copy.copy(self)
        made.anchors = self.anchors | {name: tuple(point)}
        return made

    def spans(self, point, direction) -> list[tuple[float, float]]:
        """Where a line through `point` runs inside the solid, as distances along `direction`. A line in its surface counts as inside."""
        d = [v / math.hypot(*direction) for v in direction]
        found = self._hits(point, d)
        spans = []
        for a, b in zip(found, found[1:]):
            if b - a > TINY and self._inside(o + (a + b) / 2 * v for o, v in zip(point, d)):
                if spans and abs(spans[-1][1] - a) < TINY:
                    spans[-1] = (spans[-1][0], b)
                else:
                    spans.append((a, b))
        return spans

    def clear(self, point, direction, reach: float) -> bool:
        """Whether a line through `point` meets nothing of the solid as far as that to both sides."""
        return not self._hits(point, direction, reach) and not self._inside(point)

    def _rays(self) -> tuple:
        """What lines are followed with. It is kept, since loading a shape takes longer than following a line."""
        if "_ray" not in self.__dict__:
            from nanocct.BRepClass3d import BRepClass3d_SolidClassifier
            from nanocct.IntCurvesFace import IntCurvesFace_ShapeIntersector
            hits = IntCurvesFace_ShapeIntersector()
            hits.Load(self.raw.wrapped, 1e-7)
            self._ray = hits, [BRepClass3d_SolidClassifier(s.wrapped) for s in self.raw.solids()]
        return self._ray

    def _hits(self, point, direction, reach: float = 1e6) -> list[float]:
        """How far along a line its surface is met."""
        from nanocct.gp import gp_Dir, gp_Lin, gp_Pnt
        hits = self._rays()[0]
        hits.Perform(gp_Lin(gp_Pnt(*point), gp_Dir(*direction)), -reach, reach)
        return sorted({round(hits.WParameter(i + 1), 5) for i in range(hits.NbPnt())})

    def _inside(self, point) -> bool:
        from nanocct.gp import gp_Pnt
        from nanocct.TopAbs import TopAbs_State
        point = gp_Pnt(*point)
        for one in self._rays()[1]:
            one.Perform(point, 1e-7)
            if one.State() in (TopAbs_State.TopAbs_IN, TopAbs_State.TopAbs_ON):
                return True
        return False

    # -- moving -----------------------------------------------------------

    @staticmethod
    def _turn(location, point) -> tuple[float, float, float]:
        return tuple((location * bd.Location(tuple(point))).position)

    def framed(self) -> "Shape":
        """A copy whose sides stay where they are now, whatever is added to it later."""
        made = copy.copy(self)
        made.frame = self.extent
        return made

    def _moved(self, location) -> "Shape":
        turn = lambda p: self._turn(location, p)
        frame = self.frame and tuple(map(turn, self.frame)) if not any(location.orientation) else None
        return Shape(self.raw.moved(location), {k: turn(p) for k, p in self.anchors.items()}, self.meta, frame)

    def move(self, x: float = 0, y: float = 0, z: float = 0) -> "Shape":
        return self._moved(bd.Location((x, y, z)))

    def rotate(self, x: float = 0, y: float = 0, z: float = 0, about=None) -> "Shape":
        """Degrees, around the shape's own centre unless `about` gives a point."""
        c = bd.Location(tuple(about) if about is not None else self.center)
        return self._moved(c * bd.Location((0, 0, 0), (x, y, z)) * c.inverse())

    def mirror(self, axis: str = "x", about=(0, 0, 0)) -> "Shape":
        planes = {"x": bd.Plane.YZ, "y": bd.Plane.XZ, "z": bd.Plane.XY}
        if axis not in planes:
            raise DesignError(f"can't mirror along {axis!r}", "use x, y or z")
        i = "xyz".index(axis)
        flip = lambda p: tuple(2 * about[i] - v if j == i else v for j, v in enumerate(p))
        raw = self._mirrored(i, about) if not self.exact else self.raw.mirror(planes[axis].offset(0).moved(bd.Location(tuple(about))))
        return (Shape if self.exact else type(self))(raw, {k: flip(p) for k, p in self.anchors.items()})

    def _beside(self, other, side: str, gap: float, center: str) -> "Shape":
        other, (axis, sign) = as_shape(other), side_of(side)
        by = [0.0, 0.0, 0.0]
        by[axis] = other.bounds[sign > 0][axis] + sign * gap - self.bounds[sign < 0][axis]
        for i, letter in enumerate("xyz"):
            if letter in center and i != axis:
                by[i] = other.center[i] - self.center[i]
        return self.move(*by)

    def on_top_of(self, other, gap: float = 0, center: str = "xy") -> "Shape":
        """Rest on another shape, centred over it. center="" keeps X and Y."""
        return self._beside(other, "top", gap, center)

    def below(self, other, gap: float = 0, center: str = "xy") -> "Shape":
        return self._beside(other, "bottom", gap, center)

    def left_of(self, other, gap: float = 0, center: str = "y") -> "Shape":
        return self._beside(other, "left", gap, center)

    def right_of(self, other, gap: float = 0, center: str = "y") -> "Shape":
        return self._beside(other, "right", gap, center)

    def in_front_of(self, other, gap: float = 0, center: str = "x") -> "Shape":
        return self._beside(other, "front", gap, center)

    def behind(self, other, gap: float = 0, center: str = "x") -> "Shape":
        return self._beside(other, "back", gap, center)

    def centered_on(self, other, axes: str = "xy") -> "Shape":
        other = as_shape(other)
        return self.move(*(other.center[i] - self.center[i] if a in axes else 0 for i, a in enumerate("xyz")))

    def flush(self, other, side: str, inset: float = 0) -> "Shape":
        """Line up the same side of both shapes; inset moves it inward."""
        axis, sign = side_of(side)
        by = [0.0, 0.0, 0.0]
        by[axis] = as_shape(other).bounds[sign > 0][axis] - sign * inset - self.bounds[sign > 0][axis]
        return self.move(*by)

    def attach(self, mine: str, other, theirs: str, offset=(0, 0, 0)) -> "Shape":
        """Put my anchor on another shape's anchor."""
        a, b = self.anchor(mine), as_shape(other).anchor(theirs)
        return self.move(*(q - p + o for p, q, o in zip(a, b, offset)))

    def on_side(self, other, side: str, at=(0, 0), sink: float = 0) -> "Shape":
        """Stand on a side of another shape, pointing away from it. `at` is measured from the middle of that side."""
        turned = self._moved(bd.Location((0, 0, 0), UP[side])) if side_of(side) else self
        place = spot(other, side, at)
        axis, sign = SIDES[side]
        by = [p - c for p, c in zip(place, turned.center)]
        by[axis] = place[axis] - sign * sink - turned.bounds[sign < 0][axis]
        return turned.move(*by)

    def on_shaft(self, other, up: float = 0, flip: bool = False, loose: bool = False) -> "Shape":
        """Put this on the axis of a motor, shaft, gear or bearing: its own axis on theirs, and its near end `up` mm from where
        theirs starts, which is the face of a motor. Keys and flats line up. The part made of it then turns with a motor, shaft or
        gear, unless loose=True, as for something that runs on bearings. flip: the other way round."""
        other = named(other)
        (start, along, key, _), (mine, axis, ahead, long) = axis_of(other), axis_of(self)
        way = -1 if flip else 1
        then = bd.Plane(tuple(start + along * (up + (long if flip else 0))), tuple(key), tuple(along * way))
        made = self._moved(then.location * bd.Plane(tuple(mine), tuple(ahead), tuple(axis)).location.inverse())
        carrier = getattr(other, "rotor", None) or other
        made.meta = {k: v for k, v in self.meta.items() if k != "rides"}
        if not loose and as_shape(carrier).meta.get("kind") != "bearing" and getattr(carrier, "shape", None) is not None:
            made.meta["rides"] = carrier.id  # design.part fastens them together
        return made

    def at_each(self, points) -> "Shape":
        """Copies at every (x, y) or (x, y, z), joined into one shape."""
        copies = [self.move(*p) for p in points]
        if not copies:
            raise DesignError("at_each got no points")
        return copies[0].add(*copies[1:]) if len(copies) > 1 else copies[0]

    # -- combining --------------------------------------------------------

    def _with(self, raw) -> "Shape":
        return Shape(raw, self.anchors, self.meta, self.frame)

    def _met(self, *others) -> "Shape":
        """This shape in triangles, if one of the others only has triangles."""
        if all(as_shape(o).exact for o in others):
            return self
        from .bodies import meshed
        return meshed(self)

    def add(self, *others) -> "Shape":
        if (me := self._met(*others)) is not self:
            return me.add(*others)
        others = [unwrap(o) for o in others]
        return self._with(bd.Part() + [self.raw, *others]) if others else self

    def cut(self, *others) -> "Shape":
        if not others:
            return self
        if (me := self._met(*others)) is not self:
            return me.cut(*others)
        raw = self.raw - [unwrap(o) for o in others]
        if raw is None or not raw.solids():
            raise DesignError("the cut removes the whole shape")
        made = self._with(raw)
        if abs(made.volume - self.volume) < 1e-6:
            _missed("cut")
        return made

    def __add__(self, other): return self.add(other)
    def __sub__(self, other): return self.cut(*other) if isinstance(other, (list, tuple)) else self.cut(other)
    def __radd__(self, other): return self if other == 0 else NotImplemented  # so sum() works

    def __and__(self, other) -> "Shape":
        if (me := self._met(other)) is not self:
            return me & other
        raw = self.raw & unwrap(other)
        if raw is None or not raw.solids():
            raise DesignError("these shapes don't overlap, so nothing is left")
        return self._with(raw)

    # -- features ---------------------------------------------------------

    def _faces(self, side: str):
        axis, sign = side_of(side)
        level = self.bounds[sign > 0][axis]
        return [f for f in self.raw.faces() if f.geom_type == bd.GeomType.PLANE
                and abs(tuple(f.center())[axis] - level) < 1e-3 and abs(abs(tuple(f.normal_at())[axis]) - 1) < 1e-3]

    def _edges(self, which):
        if callable(which):
            return [e for e in self.raw.edges() if which(e)]
        edges = self.raw.edges()
        for word in str(which).split("-"):
            if word == "all":
                continue
            if word in ("vertical", "x", "y", "z"):
                edges = edges.filter_by({"x": bd.Axis.X, "y": bd.Axis.Y}.get(word, bd.Axis.Z))
            elif word in SIDES:
                axis, sign = SIDES[word]
                level = self.bounds[sign > 0][axis]
                edges = bd.ShapeList(e for e in edges if all(abs(tuple(e.position_at(t))[axis] - level) < 1e-3 for t in (0, .5, 1)))
            else:
                raise DesignError(f"can't pick edges by {word!r}", "use all, vertical, x, y, or sides, joined like top-front")
        return list(edges)

    def _soften(self, verb: str, size: float, which) -> "Shape":
        positive(**{verb: size})
        edges = self._edges(which)
        if not edges:
            raise DesignError(f"no edges match {which!r}")
        do = (lambda s: self.raw.fillet(s, edges)) if verb == "fillet" else (lambda s: self.raw.chamfer(s, None, edges))

        def works(s):
            try:
                raw = do(s)
                return raw if raw.is_valid and raw.solids() else None
            except Exception:
                return None
        if raw := works(size):
            return self._with(raw)
        low, high = 0.0, size  # find what would work, so the next try is right
        for _ in range(7):
            middle = (low + high) / 2
            low, high = (middle, high) if works(middle) else (low, middle)
        raise DesignError(f"{verb} {size:g} is too big for these {len(edges)} edges",
                          f"use {math.floor(low * 100) / 100:g} or less" if low > .05 else "pick fewer edges, or do this before cutting holes")

    def fillet(self, radius: float, edges="all") -> "Shape":
        """Round edges: "all", "vertical", "top", "top-front", or a function that picks build123d edges."""
        return self._soften("fillet", radius, edges)

    def chamfer(self, size: float, edges="all") -> "Shape":
        return self._soften("chamfer", size, edges)

    def lighten(self, wall: float = 4, rib: float = 4, side: str = "top", depth: float | None = None, round: float = 3) -> "Shape":
        """Pockets in a flat plate that has its holes already. They leave a wall around every hole and along the edge, and
        ribs between the holes. depth: mm, or None for all the way through."""
        from .plates import lighten
        return lighten(self, wall, rib, side, depth, round)

    def hollow(self, wall: float, open="top") -> "Shape":
        """Leave a shell this thick inside the same outside. `open` is a side, several sides, or None."""
        positive(wall=wall)
        if wall * 2 >= min(self.size):
            raise DesignError(f"wall {wall:g} leaves no room inside {' x '.join(f'{s:g}' for s in self.size)}")
        sides = [open] if isinstance(open, str) else list(open or [])
        faces = [f for s in sides for f in self._faces(s)]
        if len(sides) and not faces:
            raise DesignError(f"no flat face to open on {', '.join(sides)}")
        try:
            raw = self.raw.hollow(faces, -wall, kind=bd.Kind.INTERSECTION)
        except Exception:
            raise DesignError(f"can't hollow this shape with a {wall:g} mm wall", "hollow it before adding details, or use a thinner wall") from None
        return self._with(bd.Part() + raw)

    def holes(self, side: str = "top", size=None, under=None, count: int | None = None) -> list:
        """Where its round holes are that open on a side, as places for the `at` of screws. size: only holes that suit this screw,
        such as "10-32". under: only those that this part covers, with room for the screw heads. count: this many, spread out."""
        from .holes import holes
        return holes(self, side, size, under, count)

    def _under(self, side: str, place, outline) -> float:
        """How far behind a side its surface is at a place: 0 mostly, and more in a pocket or on a step.

        outline: points around that place, since a tool starts to cut where any of it first meets the shape."""
        axis, sign = side_of(side)
        inward, across, found = [0, 0, 0], [i for i in range(3) if i != axis], math.inf
        inward[axis] = -sign
        for offset in [(0, 0), *outline]:
            start = list(place)
            for i, v in zip(across, offset):
                start[i] += v
            found = min([found, *(max(a, 0) for a, b in self.spans(start, inward) if b > TINY)])
            if found < TINY:
                return 0.0
        return found if found < math.inf else 0.0

    def _drill(self, tool, side: str, at, depth, reach: float, outline=()) -> "Shape":
        """Cut with tool(length, under), which points up from Z=0, at each spot on a side. A depth counts from the surface there, which is at Z=under.

        outline: the edge of the tool, where it matters at which height it starts."""
        cutters = []
        for spot_ in points(at):
            place, (axis, sign) = spot(self, side, spot_), SIDES[side]
            inward = [0, 0, 0]
            inward[axis] = -sign
            under = self._under(side, place, outline) if outline else 0
            if depth is None:
                length = reach
            elif depth == "wall":
                spans = self.spans(place, inward)
                if not spans:
                    raise DesignError(f"there is no wall behind {side} at {tuple(spot_)}")
                length = spans[0][1]
            elif not isinstance(depth, (int, float)):
                raise DesignError(f"depth {depth!r} isn't a number", 'use a number, "wall" for the first wall, or leave it out to go through')
            else:
                length = under + depth
            start = .01  # begin just outside, so no skin is left
            cutter = tool(length + start + (.01 if depth in (None, "wall") else 0), under + start)
            # The side's own axis points out; the cutter goes in.
            turned = cutter._moved(bd.Location((0, 0, 0), UP[OTHER[side]]))
            shift = list(place)
            shift[axis] += sign * start
            cutters.append(turned.move(*shift))
        return self.cut(*cutters)

    def hole(self, d: float, side: str = "top", at=(0, 0), depth=None, counterbore=None, countersink: float = 0) -> "Shape":
        """Drill from a side. `at` is one (u, v) or several, from the middle of the side: X,Y on top, X,Z on the
        front, Y,Z on the left; or a part, to drill where its axis goes. depth: mm from the surface there, "wall" for only the first wall, or None for all the way
        through. counterbore=(diameter, depth); countersink=diameter at the surface, 90 degrees."""
        positive(d=d)
        axis, _ = side_of(side)

        def tool(length, under):
            shape = cylinder(d=d, h=length)
            if counterbore:
                shape = shape.add(cylinder(d=counterbore[0], h=under + counterbore[1]))
            if countersink > d:
                shape = shape.add(cone(d1=countersink + .02, d2=d, h=(countersink - d) / 2 + .01).move(z=under - .01))
                if under > .02:  # room for the head on its way there
                    shape = shape.add(cylinder(d=countersink, h=under))
            return shape
        return self._drill(tool, side, at, depth, self.size[axis], () if depth is None and not counterbore and not countersink else rim(d))

    def bore(self, shaft, side: str = "top", at=(0, 0), depth=None, gap: float | None = None) -> "Shape":
        """An opening for a shaft that turns with this shape: 8, "8 key", "1/2 hex", "5 D". Same `at` and `depth` as hole.
        gap: on each side; fit("snug") unless you say otherwise."""
        from .hardware import fit
        from .shafts import opening, widest
        axis, _ = side_of(side)
        gap = fit("snug") if gap is None else gap
        return self._drill(lambda length, under: opening(shaft, length, gap), side, at, depth, self.size[axis], () if depth is None else rim(widest(shaft)))

    def cutout(self, w: float, h: float, side: str = "top", at=(0, 0), depth=None, round: float = 0) -> "Shape":
        """Cut a rectangle into a side, w across and h up (or deep, on top). Same `at` and `depth` as hole."""
        positive(w=w, h=h)
        axis, _ = side_of(side)
        # After turning, the tool's own X and Y must land on the side's two directions.
        a, b = (w, h) if axis != 0 else (h, w)
        edge = [(u * w * .499, v * h * .499) for u in (-1, 0, 1) for v in (-1, 0, 1) if u or v]
        return self._drill(lambda length, under: box(a, b, length, round=round), side, at, depth, self.size[axis], () if depth is None else edge)

    # -- for the build --------------------------------------------------------

    def drawn(self, coarse: float = 1):
        """Triangles for the screen. Coarse ones are for a first look, and don't stay with the shape."""
        from .mesh import make
        made = make(self.raw, coarse)
        if coarse != 1:
            from nanocct.BRepTools import BRepTools
            BRepTools.Clean_s(self.raw.wrapped)  # they would change how the finished part is measured
        return made

    def stored(self) -> bytes:
        return pack(self.raw)

    def mark(self) -> str:
        """The same for as long as the shape is. What stored() gives can't tell that, since the kernel may list the same
        faces in another order the next time."""
        if self.kind != "brep":
            return digest(self.stored())
        from nanocct import TopoDS
        from nanocct.BRep import BRep_Tool
        from nanocct.BRepAdaptor import BRepAdaptor_Curve
        from nanocct.NCollection import NCollection_IndexedMap
        from nanocct.TopAbs import TopAbs_ShapeEnum as Kind
        from nanocct.TopExp import TopExp
        from nanocct.TopTools import TopTools_ShapeMapHasher
        edges, faces = (NCollection_IndexedMap[TopoDS.TopoDS_Shape, TopTools_ShapeMapHasher]() for _ in range(2))
        TopExp.MapShapes_s(self.raw.wrapped, Kind.TopAbs_EDGE, edges)
        TopExp.MapShapes_s(self.raw.wrapped, Kind.TopAbs_FACE, faces)
        rows = []
        for i in range(1, edges.Extent() + 1):
            edge = TopoDS.Edge(edges.FindKey(i))
            if not BRep_Tool.Degenerated_s(edge):
                curve = BRepAdaptor_Curve(edge)
                a, b = curve.FirstParameter(), curve.LastParameter()
                start, middle, end = ((round(p.X() * 1e5), round(p.Y() * 1e5), round(p.Z() * 1e5)) for p in map(curve.Value, (a, (a + b) / 2, b)))
                rows.append((middle, min(start, end), max(start, end)))
        return digest(repr((sorted(rows), faces.Extent(), round(self.volume, 3))).encode())

    def __repr__(self):
        return "Shape(" + " x ".join(f"{s:.4g}" for s in self.size) + " mm)"


class At(tuple):
    """A point in space, where others count from the middle of a side."""


def _solid(thing) -> bool:
    return isinstance(thing, str) or isinstance(getattr(thing, "shape", thing), Shape)


def points(at) -> list:
    """The places that `at` means: one or several (u, v), or parts whose axis they lie on."""
    if _solid(at) or isinstance(at, At):
        return [at]
    at = list(at)
    return [tuple(at)] if at and isinstance(at[0], (int, float)) else [p if _solid(p) or isinstance(p, At) else tuple(p) for p in at]


def called(at) -> str:
    """A place in the words of an error."""
    if _solid(at):
        return f"on the axis of {at if isinstance(at, str) else getattr(at, 'id', 'that shape')}"
    return f"at ({', '.join(f'{v:g}' for v in at)})"


def axis_of(thing) -> tuple:
    """Where a shape's axis starts, its direction, the direction of its key or of a tooth, and how long it is. Shapes without
    an axis of their own have an upright one through their middle."""
    shape = as_shape(thing)
    if "axis_end" in shape.anchors:
        start = bd.Vector(shape.anchors["axis"])
        line = bd.Vector(shape.anchors["axis_end"]) - start
    else:
        (x, y, _), (low, high) = shape.center, shape.bounds
        start, line = bd.Vector(x, y, low[2]), bd.Vector(0, 0, high[2] - low[2])
    along = line.normalized()
    for name in ("tooth", "key"):
        if name in shape.anchors:
            out = bd.Vector(shape.anchors[name]) - start
            out = out - along * out.dot(along)
            if out.length > 1e-6:
                return start, along, out.normalized(), line.length
    out = bd.Vector(1, 0, 0) if abs(along.X) < .9 else bd.Vector(0, 1, 0)
    return start, along, (out - along * out.dot(along)).normalized(), line.length


def rim(d: float) -> list[tuple[float, float]]:
    """Points around the edge of a round tool."""
    return [(d * .499 * math.cos(a), d * .499 * math.sin(a)) for a in (i * math.pi / 4 for i in range(8))]


def spot(thing, side: str, at) -> tuple[float, float, float]:
    """A point on a side. at: (u, v) from the middle of the side, or, for shapes that keep their own coordinates, from their
    zero; or a shape whose axis goes through it."""
    shape, (axis, sign) = as_shape(thing), side_of(side)
    level = shape.bounds[sign > 0][axis]
    if _solid(at):
        start, along, *_ = axis_of(at)
        place = list(start + along * ((level - tuple(start)[axis]) / tuple(along)[axis]) if abs(tuple(along)[axis]) > .5 else start)
    else:
        place = list(at if isinstance(at, At) else shape.anchors.get("zero", shape.center))
    place[axis] = level
    if _solid(at) or isinstance(at, At):
        return tuple(place)
    for i, offset in zip([i for i in range(3) if i != axis], at):
        place[i] += offset
    return tuple(place)


# -- making shapes --------------------------------------------------------

BASE = (bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)


def _radius(d, r, name="cylinder") -> float:
    if (d is None) == (r is None):
        raise DesignError(f"{name} needs a diameter or a radius", f"{name}(d=8, h=20) or {name}(r=4, h=20)")
    positive(**({"d": d} if r is None else {"r": r}))
    return d / 2 if r is None else r


def box(w: float, d: float, h: float, round: float = 0) -> Shape:
    """Width (X), depth (Y), height (Z). `round` rounds the four upright corners."""
    positive(width=w, depth=d, height=h)
    if round and round * 2 >= min(w, d):
        raise DesignError(f"round={round:g} is too big for a {w:g} x {d:g} box", f"use less than {min(w, d) / 2:g}")
    if round:
        return Shape(bd.extrude(bd.RectangleRounded(w, d, round), h))
    return Shape(bd.Part() + bd.Box(w, d, h, align=BASE))


def cylinder(d: float | None = None, h: float | None = None, *, r: float | None = None) -> Shape:
    positive(h=h)
    return Shape(bd.Part() + bd.Cylinder(_radius(d, r), h, align=BASE))


def tube(od: float, id: float, h: float) -> Shape:
    positive(od=od, id=id, h=h)
    if id >= od:
        raise DesignError(f"inside {id:g} must be smaller than outside {od:g}")
    return cylinder(d=od, h=h).cut(cylinder(d=id, h=h + 2).move(z=-1))


def cone(d1: float, d2: float, h: float) -> Shape:
    """d1 at the bottom, d2 at the top; either can be 0."""
    positive(h=h, widest=max(d1, d2))
    if d1 == d2:
        return cylinder(d=d1, h=h)
    return Shape(bd.Part() + bd.Cone(d1 / 2, d2 / 2, h, align=BASE))


def sphere(d: float | None = None, *, r: float | None = None) -> Shape:
    return Shape(bd.Part() + bd.Sphere(_radius(d, r, "sphere"), align=BASE))


def prism(sides: int, across: float, h: float) -> Shape:
    """A regular prism; `across` is the distance between flats, as for a nut."""
    positive(across=across, h=h)
    if sides < 3:
        raise DesignError("a prism needs at least 3 sides")
    return Shape(bd.extrude(bd.RegularPolygon(across / 2, int(sides), major_radius=False), h))


def polygon(outline, h: float, round: float = 0, side: str = "top") -> Shape:
    """Extrude a closed outline, which keeps its coordinates instead of being centred. `at` of its holes and screws is in the
    same coordinates.

    Seen from the top it takes (x, y) points and stands on them, h tall. Seen from the front it takes (x, z)
    and from the left or right (y, z); it is then h wide, centred on the other axis.
    """
    positive(h=h)
    if len(outline) < 3:
        raise DesignError("an outline needs at least 3 points")
    if side not in ("top", "front", "back", "left", "right"):
        raise DesignError(f"an outline can't be seen from {side!r}", 'use "top", "front" or "left"')
    face = bd.make_face(bd.Polyline(*[tuple(p) for p in outline], close=True))
    if not face.is_valid or face.area < TINY:
        raise DesignError("the outline crosses itself or has no area", "list its corners in order, going around")
    if round:
        try:
            face = bd.fillet(face.vertices(), round)
        except Exception:
            raise DesignError(f"round={round:g} is too big for this outline") from None
    raw = bd.extrude(face, h)
    if side != "top":
        plane = bd.Plane.XZ if side in ("front", "back") else bd.Plane.YZ
        return Shape(raw.moved(plane.location * bd.Location((0, 0, -raw.bounding_box().center().Z))), {"zero": (0, 0, 0)})
    box_ = raw.bounding_box()
    return Shape(raw if box_.min.Z > -TINY else raw.moved(bd.Location((0, 0, -box_.min.Z))), {"zero": (0, 0, 0)})


def revolved(outline, angle: float = 360) -> Shape:
    """Spin an outline of (radius, z) points around the Z axis."""
    if any(p[0] < 0 for p in outline):
        raise DesignError("radius can't be negative in a revolved outline")
    face = bd.make_face(bd.Polyline(*[(p[0], 0, p[1]) for p in outline], close=True))
    return Shape(bd.revolve(face, bd.Axis.Z, angle))


def slot(length: float, width: float, h: float) -> Shape:
    """A bar with round ends; `length` includes them."""
    positive(length=length, width=width, h=h)
    if length <= width:
        raise DesignError(f"slot length {length:g} must be more than its width {width:g}")
    return Shape(bd.extrude(bd.SlotOverall(length, width), h))


def text(string: str, size: float, h: float, font: str = "Arial", bold: bool = False) -> Shape:
    positive(size=size, h=h)
    return Shape(bd.extrude(bd.Text(string, font_size=size, font=font, font_style=bd.FontStyle.BOLD if bold else bd.FontStyle.REGULAR), h))


def pipe(path, d: float, bend: float = 0, inside: float = 0) -> Shape:
    """A round bar or tube through (x, y, z) points. `bend` rounds the corners."""
    positive(d=d)
    path = [tuple(p) for p in path]
    line = bd.FilletPolyline(*path, radius=bend) if bend and len(path) > 2 else bd.Polyline(*path)
    start = bd.Plane(line @ 0, z_dir=line % 0)
    along = lambda size: bd.sweep(start * bd.Circle(size / 2), path=line, transition=bd.Transition.ROUND)
    raw = along(d)
    return Shape(raw - along(inside) if inside else raw)


# -- places ---------------------------------------------------------------

def corners(of, inset: float) -> list[tuple[float, float]]:
    """Four points for `at`, this far in from the corners of a shape's top, or of a (width, depth)."""
    flat = isinstance(of, (tuple, list))
    w, d = of if flat else as_shape(of).size[:2]
    x, y = w / 2 - inset, d / 2 - inset
    if x <= 0 or y <= 0:
        raise DesignError(f"inset {inset:g} is past the middle")
    zero = None if flat else as_shape(of).anchors.get("zero")
    u, v = (c - z for c, z in zip(as_shape(of).center, zero[:2])) if zero else (0, 0)
    return [(u - x, v - y), (u + x, v - y), (u + x, v + y), (u - x, v + y)]


def grid(nx: int, ny: int, dx: float, dy: float | None = None) -> list[tuple[float, float]]:
    dy = dx if dy is None else dy
    return [((i - (nx - 1) / 2) * dx, (j - (ny - 1) / 2) * dy) for j in range(ny) for i in range(nx)]


def ring(n: int, d: float, start: float = 0) -> list[tuple[float, float]]:
    """n points on a circle of this diameter."""
    return [(d / 2 * math.cos(math.radians(start + 360 * i / n)), d / 2 * math.sin(math.radians(start + 360 * i / n))) for i in range(n)]
