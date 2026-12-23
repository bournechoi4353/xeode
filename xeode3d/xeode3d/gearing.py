"""Gears that mesh: spur gears, ring gears with their teeth inside, and bevel gears for shafts that cross.

Teeth touch each other as on real gears, so a design's motion check can turn them past each other."""
from __future__ import annotations

import math

import build123d as bd

from .design import Part, join, known
from .errors import DesignError
from .gearload import BACKED
from .hardware import fit
from .keeping import lasting
from .shafts import widest
from .shapes import Shape, cylinder, named, positive
from .teeth import ROOT, TIP, flank, involute
from .wheels import SHALLOW, around, bored, sunk

DISHES = ("both", "top", "none")
INSIDE = .6  # how far a ring's teeth reach in; longer ones would run into the feet of a small gear
SPARE = 10  # a ring needs this many teeth more than the gear inside it, or their tips meet


def _around(teeth: int, side: list[list], turn: bool = False) -> list:
    """The outline of a whole gear, from one side of a tooth: its foot and its flank, as (radius, angle from the tooth's middle)."""
    foot, face = side
    at = lambda r, a: (r * math.cos(a), r * math.sin(a))
    edges, step = [], 2 * math.pi / teeth
    for i in range(teeth):
        mid = i * step
        edges.append(bd.Spline(*(at(r, mid - a) for r, a in face)))
        tip = face[-1]
        edges.append(bd.ThreePointArc(at(tip[0], mid - tip[1]), at(tip[0], mid), at(tip[0], mid + tip[1])))
        edges.append(bd.Spline(*(at(r, mid + a) for r, a in reversed(face))))
        after = mid + step
        edges.append(bd.Spline(*(at(r, mid + a) for r, a in reversed(foot)), *(at(r, after - a) for r, a in foot)))
    return edges


def _count(teeth, least: int = 8) -> int:
    if not isinstance(teeth, (int, float)) or teeth != int(teeth):
        raise DesignError(f"{teeth!r} teeth", "use a whole number")
    if teeth < least:
        raise DesignError(f"{teeth:g} teeth is too few", f"use at least {least}; 17 or more run best")
    return int(teeth)


def _bored(shape: Shape, bore, root: float, high: float) -> Shape:
    """With an opening for its shaft. bore: a diameter, or a kind of shaft that turns it. root: the diameter below the teeth."""
    if not bore:
        return shape
    left = (root - widest(bore)) / 2
    if left < .4:
        raise DesignError(f"a {bore} bore leaves {'nothing' if left <= 0 else f'{left:.1f} mm'} below the teeth, which start at {root:.1f} mm",
                          "use more teeth, a larger module or a thinner shaft")
    return bored(shape, bore, high)


def _dished(shape: Shape, bore, rim: float, high: float, web: float | None, dish: str) -> Shape:
    """Thinner between its hub and its teeth: a solid disc, with the teeth around it like a wall. rim: the radius where that wall starts."""
    if dish not in DISHES:
        raise DesignError(f"dish={dish!r}", f"use {', '.join(DISHES)}")
    web = max(.35 * high, 2) if web is None else web
    deep = (high - web) / (2 if dish == "both" else 1)
    if dish == "none" or deep < SHALLOW:
        return shape
    return sunk(shape, around(bore), rim, high, deep, deep if dish == "both" else 0)


@lasting
def gear(teeth: int, module: float = 1, h: float = 5, bore=0, pressure: float = 20, web: float | None = None, dish: str = "both") -> Shape:
    """An involute spur gear, centred on its axis. Pitch diameter is teeth x module. bore: a diameter in mm, or a shaft that
    turns it, such as "8 key". Where there is room, its middle is a thinner solid disc: web is how thick, and dish on which
    sides it is recessed: "both", "top" or "none"."""
    positive(module=module, h=h)
    teeth = _count(teeth)
    foot, face = flank(teeth, pressure, fit("snug") / module)
    sized = [[(r * module, a) for r, a in side] for side in (foot, face)]
    raw = bd.extrude(bd.make_face(_around(teeth, sized)), h)
    shape = Shape(raw, {"axis": (0, 0, 0), "axis_end": (0, 0, h), "tooth": (teeth * module / 2, 0, 0)},
                  {"kind": "spur", "teeth": teeth, "module": module, "pressure": pressure, "width": h})
    root = foot[0][0] * module
    return _bored(_dished(shape, bore, root - max(BACKED * module, 2), h, web, dish), bore, 2 * root, h)


@lasting
def ring_gear(teeth: int, module: float = 1, h: float = 5, od: float = 0, pressure: float = 20) -> Shape:
    """A ring with teeth inside, for a smaller gear that runs in it. `od` is its outside diameter."""
    positive(module=module, h=h)
    teeth = _count(teeth, 24)
    pitch, slope, gap = teeth / 2, math.radians(pressure), fit("snug") / module
    base, low, high = pitch * math.cos(slope), pitch - INSIDE, pitch + ROOT
    od = od or 2 * module * (high + max(2, 3 / module))
    if od / 2 < module * high + 1:
        raise DesignError(f"od={od:g} leaves no ring around {teeth} teeth", f"use at least {2 * (module * high + 1.5):.0f}")
    low = max(low, base + .01)
    half = math.pi / 2 / teeth + gap / 2 / pitch + involute(pitch, base)  # of the room for one tooth of the other gear
    face = [(r * module, half - involute(r, base)) for r in (low + (high - low) * i / 5 for i in range(6))]
    at = lambda r, a: (r * math.cos(a), r * math.sin(a))
    edges, step = [], 2 * math.pi / teeth
    for i in range(teeth):
        mid = (i + .5) * step  # so that a tooth points along X, as on the other gears
        edges.append(bd.Spline(*(at(r, mid - a) for r, a in face)))
        edges.append(bd.ThreePointArc(at(face[-1][0], mid - face[-1][1]), at(face[-1][0], mid), at(face[-1][0], mid + face[-1][1])))
        edges.append(bd.Spline(*(at(r, mid + a) for r, a in reversed(face))))
        edges.append(bd.ThreePointArc(at(face[0][0], mid + face[0][1]), at(face[0][0], mid + step / 2), at(face[0][0], mid + step - face[0][1])))
    room = bd.extrude(bd.make_face(edges), h + 2).moved(bd.Location((0, 0, -1)))
    return Shape((cylinder(d=od, h=h) - Shape(room)).raw, {"axis": (0, 0, 0), "axis_end": (0, 0, h), "tooth": (pitch * module, 0, 0)},
                 {"kind": "ring", "teeth": teeth, "module": module, "pressure": pressure, "width": h})


@lasting
def bevel(teeth: int, mate: int, module: float = 1.5, width: float = 0, bore=0, back: float = 0, shafts: float = 90,
          pressure: float = 20, web: float | None = None, dish: str = "top") -> Shape:
    """A straight bevel gear for shafts that cross, back on Z=0 and teeth up. `mate` is the other gear's number of teeth.
    A large one has a thinner solid disc inside its teeth, `web` thick, which can be bolted flat onto a wheel.

    module: at the wide end. width: of the teeth. bore: a diameter in mm, or a shaft that turns it, such as "1/2 hex". back: more height behind the teeth, for a hub. shafts: the angle between them."""
    positive(module=module)
    teeth, mate = _count(teeth), _count(mate)
    if not 40 <= shafts <= 120:
        raise DesignError(f"shafts={shafts:g}", "bevel gears here take shafts from 40 to 120 degrees apart; for parallel ones use gear")
    cone = math.atan2(math.sin(math.radians(shafts)), mate / teeth + math.cos(math.radians(shafts)))
    if cone > math.radians(85):
        raise DesignError(f"{teeth} teeth with a {mate}-tooth mate is too flat a cone", "use a smaller ratio")
    c, s, pitch = math.cos(cone), math.sin(cone), teeth * module / 2
    reach = pitch / s  # from the point where the shafts cross to the wide end of the teeth
    width = width or min(reach / 3, 8 * module)
    if width > reach * .45:
        raise DesignError(f"width={width:g} is too much for these teeth", f"use {reach / 3:.1f} or less")
    small = 1 - width / reach
    # The teeth are those of a larger imagined gear, unrolled from the cone at the wide end (Tredgold). They all run to one
    # point, so in planes across the axis the outline is the same, only smaller. Heights are from that point, z=1 here.
    foot, face = flank(teeth / c, pressure, fit("snug") / module)
    flat = lambda r, a: (r * module * c / (reach / c - r * module * s), a / c)
    sides = [[flat(r, a) for r, a in side] for side in (foot, face)]
    # The body that the teeth are cut into: (radius, height), from its axis at the front, round the teeth, to its axis at the back.
    rim = min(max(2.2 * module, 2.5), max((pitch - (widest(bore) if bore else 0) / 2 - 1.5) / c - ROOT * module, .8 * module))
    deep, shallow = ROOT * module + rim, min(ROOT * module * small + .3 * rim, reach * small * s / c * .999)
    out, inn = lambda t: (pitch - t * c, reach * c + t * s), lambda t: (small * pitch - t * c, small * reach * c + t * s)
    front, end = inn(shallow), out(deep)
    outline = [(0, front[1]), front, inn(-TIP * module * small), out(-TIP * module), end, (0, end[1])]
    if front[0] < 1e-6:
        outline = outline[1:]
        outline[0] = (0, front[1])
    body = bd.revolve(bd.make_face(bd.Polyline(*[(r, 0, z) for r, z in outline], close=True)), bd.Axis.Z)
    low, high = min(z for _, z in outline) - .1, end[1] + .1
    slices = [bd.make_face(_around(teeth, [[(r * z, a) for r, a in side] for side in sides])).moved(bd.Location((0, 0, z))) for z in (low, high)]
    raw = bd.Part() + (bd.loft(slices, ruled=True) & body)
    if len(raw.solids()) != 1:
        raise DesignError("these bevel teeth can't be made", "use a larger module or a smaller width")
    top = end[1]
    raw = raw.moved(bd.Location((0, 0, top), (180, 0, 0)))  # teeth up, back at Z=0
    if back:
        raw = bd.Part() + [raw, bd.Cylinder(end[0], back + .01, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MAX)).moved(bd.Location((0, 0, .01)))]
        raw = raw.moved(bd.Location((0, 0, back)))
        top += back
    height = top - (low + .1)
    shape = Shape(raw, {"axis": (0, 0, 0), "axis_end": (0, 0, height), "apex": (0, 0, top), "tooth": (pitch, 0, top - reach * c)},
                  {"kind": "bevel", "teeth": teeth, "module": module, "pressure": pressure, "width": width, "mate": mate, "shafts": shafts})
    wall = max(1.2 * module * small, 1.5)
    dished = _dished(shape, bore, front[0] - wall, height, max(.35 * height, 3) + back if web is None else web, "top" if dish == "both" else dish)
    return _bored(dished, bore, 2 * front[0] if front[0] > 1 else 2 * end[0], height)


# -- putting them together -------------------------------------------------

def _gear(thing) -> Shape:
    shape = getattr(named(thing), "shape", thing)
    if "teeth" not in getattr(shape, "meta", {}):
        raise DesignError("this isn't a gear", "make it with gear(...), ring_gear(...) or bevel(...)")
    return shape


def _axle(gear: Shape) -> bd.Vector:
    """The direction of a gear's axis: for a bevel gear, towards where the shafts cross."""
    return (bd.Vector(gear.anchor("axis_end")) - bd.Vector(gear.anchor("axis"))).normalized()


def _ahead(gear: Shape) -> bd.Vector:
    """The direction from its axis to the middle of one of its teeth."""
    along, out = _axle(gear), bd.Vector(gear.anchor("tooth")) - bd.Vector(gear.anchor("axis"))
    return (out - along * out.dot(along)).normalized()


def _direction(axle: bd.Vector, angle: float) -> bd.Vector:
    """The direction across an axle at this angle: from X towards Y if it stands up, from Y towards Z if it lies along X, from X towards Z if along Y."""
    size = [abs(v) for v in axle]
    one, two = {2: ((1, 0, 0), (0, 1, 0)), 0: ((0, 1, 0), (0, 0, 1)), 1: ((1, 0, 0), (0, 0, 1))}[max(range(3), key=lambda i: size[i])]
    way = bd.Vector(one) * math.cos(math.radians(angle)) + bd.Vector(two) * math.sin(math.radians(angle))
    return (way - axle * way.dot(axle)).normalized()


def _pair(mine: Shape, theirs: Shape) -> str:
    """How two gears run together, or what keeps them from it."""
    a, b = mine.meta, theirs.meta
    if abs(a["module"] - b["module"]) > 1e-9:
        raise DesignError(f"modules {a['module']:g} and {b['module']:g} don't mesh", "give both gears the same module")
    if a["pressure"] != b["pressure"]:
        raise DesignError(f"pressure {a['pressure']:g} and {b['pressure']:g} don't mesh", "give both gears the same pressure angle")
    kinds = {a["kind"], b["kind"]}
    if kinds == {"bevel"}:
        if (a["teeth"], a["mate"], a["shafts"]) != (b["mate"], b["teeth"], b["shafts"]):
            raise DesignError(f"bevel({a['teeth']}, mate={a['mate']}) and bevel({b['teeth']}, mate={b['mate']}) aren't a pair",
                              f"use bevel({b['teeth']}, mate={a['teeth']}) and bevel({a['teeth']}, mate={b['teeth']}), with the same shafts")
        return "bevel"
    if "bevel" in kinds:
        raise DesignError("a bevel gear only runs with another bevel gear")
    if kinds == {"ring"}:
        raise DesignError("two ring gears can't run together", "put a gear(...) inside one")
    if "ring" in kinds:
        ring, inner = (a, b) if a["kind"] == "ring" else (b, a)
        if ring["teeth"] - inner["teeth"] < SPARE:
            raise DesignError(f"{inner['teeth']} teeth are too many inside a ring of {ring['teeth']}", f"use {ring['teeth'] - SPARE} or fewer")
        return "ring"
    return "spur"


def mesh_with(self: Shape, other, angle: float = 0) -> Shape:
    """Place this gear against another, with the teeth meshed. `angle` is the direction from the other gear's axis to this
    gear, in degrees: from X towards Y around an upright axis, from Y towards Z around one along X, from X towards Z around
    one along Y. A bevel gear gets its axis in that direction."""
    mine, theirs = _gear(self), _gear(other)
    kind, axle = _pair(mine, theirs), _axle(theirs)
    toward, centre = _direction(axle, angle), bd.Vector(theirs.anchor("axis"))
    step, step_other = 360 / mine.meta["teeth"], 360 / theirs.meta["teeth"]
    module, larger = mine.meta["module"], mine.meta["teeth"] > theirs.meta["teeth"]
    if kind == "bevel":
        shafts = math.radians(mine.meta["shafts"])
        away = axle * -math.cos(shafts) + toward * math.sin(shafts)  # from where the shafts cross to this gear
        place = bd.Vector(theirs.anchor("apex")) + away * math.dist(mine.anchor("apex"), mine.anchor("axis"))
        mine_axle, touch, from_mine, way = -away, toward, (-axle - away * math.cos(shafts)).normalized(), -1
    elif kind == "ring":
        apart = module * abs(mine.meta["teeth"] - theirs.meta["teeth"]) / 2
        place, mine_axle, touch, way = centre + toward * apart, axle, toward * (-1 if larger else 1), 1
        from_mine = touch
    else:
        apart = module * (mine.meta["teeth"] + theirs.meta["teeth"]) / 2
        place, mine_axle, touch, from_mine, way = centre + toward * apart, axle, toward, -toward, -1
    ahead = _ahead(theirs)
    past = math.degrees(math.atan2(touch.cross(ahead).dot(axle), touch.dot(ahead)))  # how far their tooth is past the point of contact
    turn = way * (past / step_other + .5) * step
    tooth = from_mine.rotate(bd.Axis((0, 0, 0), tuple(mine_axle)), turn)
    now = bd.Plane(mine.anchor("axis"), tuple(_ahead(mine)), tuple(_axle(mine))).location
    then = bd.Plane(tuple(place), tuple(tooth), tuple(mine_axle)).location
    made = mine._moved(then * now.inverse())
    made.meta = {k: v for k, v in mine.meta.items() if k != "rides"}
    return made


Shape.mesh_with = mesh_with


def gears(id: str, a: Part, b: Part):
    """Say that two meshed gears turn together, for the motion check."""
    a, b = known(a), known(b)
    ga, gb = _gear(a), _gear(b)
    kind, axis, other = _pair(ga, gb), _axle(ga), _axle(gb)
    help = f"place one with .mesh_with({a.id})"
    ratio = -ga.meta["teeth"] / gb.meta["teeth"]
    if kind == "bevel":
        off = math.dist(ga.anchor("apex"), gb.anchor("apex"))
        between = math.degrees(math.acos(max(-1, min(1, axis.dot(other)))))
        if off > .3 or abs(between - ga.meta["shafts"]) > .5:
            raise DesignError(f"the tips of the cones of {a.id} and {b.id} are {off:.2f} mm apart, with shafts at {between:.0f} degrees, but they mesh where both meet at {ga.meta['shafts']:g}", help)
        return join(id, "gears", a, b, ga.anchor("axis"), tuple(axis), (0, 360), ratio, gb.anchor("axis"), ga.meta["teeth"], tuple(other))
    if abs(axis.dot(other)) < .9999:
        raise DesignError(f"{a.id} and {b.id} don't turn around parallel axes", "for shafts that cross use bevel(...) for both")
    across = bd.Vector(gb.anchor("axis")) - bd.Vector(ga.anchor("axis"))
    apart = (across - axis * across.dot(axis)).length
    if kind == "ring":
        want, ratio = ga.meta["module"] * abs(ga.meta["teeth"] - gb.meta["teeth"]) / 2, -ratio
    else:
        want = ga.meta["module"] * (ga.meta["teeth"] + gb.meta["teeth"]) / 2
    if abs(apart - want) > .3:
        raise DesignError(f"{a.id} and {b.id} are {apart:.2f} mm apart, but mesh at {want:.2f} mm", help)
    return join(id, "gears", a, b, ga.anchor("axis"), tuple(axis), (0, 360), ratio, gb.anchor("axis"), ga.meta["teeth"])
