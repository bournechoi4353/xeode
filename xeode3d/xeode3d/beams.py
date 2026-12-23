"""Tube and channel as they are sold: with holes all along them, so that anything can be bolted on anywhere."""
from __future__ import annotations

import itertools
import math
import re
from fractions import Fraction

import build123d as bd

from .errors import DesignError
from .shapes import Shape, positive
from .stock import find


def _wall(row: dict, name: str, wall) -> float:
    if wall is None:
        return row["wall"]
    try:
        size = float(Fraction(wall)) * 25.4 if isinstance(wall, str) else float(wall)
    except ValueError:
        raise DesignError(f"wall={wall!r}", 'use mm, or inches as text, such as "1/8"') from None
    near = min(row["walls"], key=lambda w: abs(w - size))
    if abs(near - size) > .1:
        raise DesignError(f"{name} isn't sold with a {size:.2f} mm wall", f"it is with {', '.join(f'{w:.2f}' for w in row['walls'])} mm")
    return near


def _tube(row: dict, length: float, wall: float) -> Shape:
    (w, h), r = row["size"], row.get("corner", 0)
    outline = lambda w, h, r: bd.RectangleRounded(w, h, r) if r > .05 else bd.Rectangle(w, h)
    raw = bd.extrude(bd.Plane.YZ * (outline(w, h, r) - outline(w - 2 * wall, h - 2 * wall, r - wall)), length)
    d, pitch, first = row["hole"], row["pitch"], row["first"]
    along = [first + i * pitch for i in range(int((length - first) / pitch + 1)) if first + i * pitch <= length - d / 2 - .5]
    drill = [bd.Location((x, y, 0)) * bd.Cylinder(d / 2, h + 2) for x in along for y in row["rows"][0]]
    drill += [bd.Location((x, 0, z), (90, 0, 0)) * bd.Cylinder(d / 2, w + 2) for x in along for z in row["rows"][1]]
    return Shape(bd.Part() + raw - drill).move(-length / 2, 0, h / 2)


def _channel(row: dict, length: float, wall: float) -> Shape:
    """Open at the top. Around each large hole, the same small ones in all three walls."""
    (w, h), d, every = row["size"], row["hole"], row["every"]
    raw = bd.Part() + [bd.Location((length / 2, 0, wall / 2)) * bd.Box(length, w, wall),
                       *(bd.Location((length / 2, s * (w - wall) / 2, (h + wall) / 2)) * bd.Box(length, wall, h - wall) for s in (-1, 1))]
    cut, seen = [], set()
    for n in range(round(length / every) + 1):
        middle = n * every
        for u, v, u2, v2 in row["slots"]:  # across the wall, and along it
            for a, b in itertools.product((1, -1), repeat=2):
                ends = sorted([(middle + b * v, a * u), (middle + b * v2, a * u2)])
                key = tuple(round(c, 1) + 0.0 for p in ends for c in p)
                if key not in seen and ends[0][0] > d / 2 and ends[1][0] < length - d / 2:
                    seen.add(key)
                    cut.append(ends)
    drill = []
    for (x, u), (x2, u2) in cut:
        long = math.hypot(x2 - x, u2 - u)
        flat = bd.SlotCenterToCenter(long, d) if long > .01 else bd.Circle(d / 2)
        put = bd.Location(((x + x2) / 2, (u + u2) / 2, 0), (0, 0, math.degrees(math.atan2(u2 - u, x2 - x))))
        drill.append(put * flat)
    drill += [bd.Location((n * every, 0, 0)) * bd.Circle(row["bore"] / 2) for n in range(1, math.ceil(length / every - .01)) if n * every < length - row["bore"] / 2 - 1]
    faces = [f for s in drill for f in s.faces()]
    down = [bd.extrude(f, wall + 2).moved(bd.Location((0, 0, -1))) for f in faces]
    side = bd.Location((0, 0, h / 2), (90, 0, 0))
    over = [bd.extrude(f, w + 2, both=False).moved(bd.Location((0, 0, -w / 2 - 1))).moved(side) for f in faces]
    return Shape(raw - down - over).move(-length / 2, 0, 0)


def beam(kind: str = "2x1", length: float = 300, wall=None) -> Shape:
    """Tube or channel with the holes it is sold with. It lies along X, centred, on Z=0; a channel is open at the top. The part made
    of it knows its material and what to buy. For its holes: x.holes("top", under=plate).

    kind: "2x1" (lying flat) or "1x2" (on edge) and "1x1" for robots, in aluminium with a #10 hole every 1/2 in; "2x2 perforated"
    and other sizes in steel with 7/16 in holes every inch; "U-channel" (goBILDA, 48 mm, M4). wall: mm, or inches as text: "1/8"."""
    positive(length=length)
    edge = re.fullmatch(r"\s*1\s*x\s*2\b(.*)", kind, re.I)
    name, row = find("beams", "2x1" + edge[1] if edge else kind)
    wall = _wall(row, name, wall)
    if length < 2 * row["first"]:
        raise DesignError(f"{length:g} mm of {name} is too short for any of its holes", f"use at least {2 * row['first']:g}")
    made = {"tube": _tube, "channel": _channel}[row["form"]](row, length, wall)
    if edge:
        made = made.rotate(x=90)
        made = made.move(z=-made.bottom)
    if row.get("step") and abs(length / row["step"] - round(length / row["step"])) > .001:
        from .design import note
        note(f"{name} is sold in steps of {row['step']:g} mm; {length:g} mm has to be cut")
    thick = f", {wall:.2f} mm wall" if len(row["walls"]) > 1 else ""
    made.meta = {"kind": "beam", "stock": {"material": row["material"], "buy": f"{row['buy']}{thick}, {length:g} mm long"}}
    return made
