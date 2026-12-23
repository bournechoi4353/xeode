"""Round parts that turn: a solid disc, sunk between the hub and the rim, which stands up around it like a wall.

That is as light as a wheel with holes, stiffer, and leaves room for a gear, a brake or screw heads inside the rim."""
from __future__ import annotations

import build123d as bd

from .errors import DesignError
from .hardware import fit
from .shafts import opening, read, widest
from .shapes import Shape, cylinder, positive, revolved

SHALLOW = .8  # mm; sinking a disc by less isn't worth it


def bored(shape: Shape, bore, high: float) -> Shape:
    """With an opening for its shaft. bore: a diameter, or a kind of shaft that turns it."""
    d, form = read(bore)
    made = shape.cut((cylinder(d=d, h=high + 2) if form == "round" else opening(bore, high + 2, fit("snug"))).move(z=-1))
    made.meta = {**shape.meta, "bore": form}
    return made


def around(bore) -> float:
    """The radius of the hub that a bore needs."""
    wide = widest(bore) if bore else 0
    return wide / 2 + max(2.5, .15 * wide) if bore else 0


def sunk(shape: Shape, hub: float, rim: float, high: float, top: float = 0, bottom: float = 0) -> Shape:
    """Thinner between two radii, by this much from its top and from its bottom. hub=0 is none."""
    tools = []
    for deep, up in ((top, True), (bottom, False)):
        if deep < SHALLOW or rim - hub < 3:
            continue
        soft = min(1.2, deep / 2, (rim - hub) / 4)  # the corners at the disc are filled a little, where it would crack first
        room = revolved([(hub + soft, 0), (rim - soft, 0), (rim, soft), (rim, deep + .01), (hub, deep + .01), (hub, soft)] if hub else
                        [(0, 0), (rim - soft, 0), (rim, soft), (rim, deep + .01), (0, deep + .01)])
        tools.append(room.move(z=high - deep) if up else Shape(room.raw.mirror(bd.Plane.XY)).move(z=deep))
    return shape.cut(*tools)


def wheel(od: float, width: float, bore=0, deep: float | None = None, disc: float = 0, rim: float = 0, hub: float = 0) -> Shape:
    """A wheel, roller, pulley or flywheel, centred on its axis: a solid disc between hub and rim, thinner than both.

    deep: how far the disc lies below the top edge. Put it deep to make room inside the rim for the gear that turns the wheel;
    without it both sides are alike. disc, rim: how thick those are. bore: a diameter in mm, or a shaft that turns it, such as
    "1/2 hex". hub: the diameter around the bore, or of a solid middle for bearings to go into."""
    positive(od=od, width=width)
    wall, inner = rim or max(2.5, .05 * od), hub / 2 or around(bore)
    thick = disc or min(max(3, .2 * width), width)
    if bore and hub and hub < widest(bore) + 2:
        raise DesignError(f"a {bore} bore leaves no wall in a hub of {hub:g} mm", f"use hub={2 * around(bore):.0f}")
    if wall + inner > od / 2:
        raise DesignError(f"a hub of {2 * inner:g} mm and a rim of {wall:g} mm don't fit in a wheel of {od:g} mm", "make the wheel larger, or the hub or rim smaller")
    if thick > width:
        raise DesignError(f"disc={thick:g} is thicker than the wheel, which is {width:g} mm wide")
    top = (width - thick) / 2 if deep is None else deep
    if not 0 <= top <= width - thick + 1e-6:
        raise DesignError(f"deep={top:g} leaves {max(width - top, 0):g} mm for a disc of {thick:g} mm", f"use 0 to {width - thick:g}, a thinner disc or a wider wheel")
    shape = Shape(cylinder(d=od, h=width).raw, {"axis": (0, 0, 0), "axis_end": (0, 0, width)}, {"kind": "wheel"})
    made = sunk(shape, inner, od / 2 - wall, width, top, width - thick - top)
    return bored(made, bore, width) if bore else made
