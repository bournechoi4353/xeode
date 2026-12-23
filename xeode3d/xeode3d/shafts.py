"""Shafts that carry torque, and openings that fit them: round, keyed, hexagonal, square and with a flat.

Keys and their grooves: DIN 6885-1."""
from __future__ import annotations

import math
import re

import build123d as bd

from .errors import DesignError
from .shapes import Shape, inch, positive

#        shafts over (mm), key width, how far it stands out of the shaft, how deep its groove in the hub is
KEYS = ((6, 2, .8, 1.0), (8, 3, 1.2, 1.4), (10, 4, 1.5, 1.8), (12, 5, 2, 2.3), (17, 6, 2.5, 2.8), (22, 8, 3, 3.3), (30, 10, 3, 3.3), (38, 12, 3, 3.3), (44, 14, 3.5, 3.8))
KINDS = {"": "round", "round": "round", "key": "key", "keyed": "key", "hex": "hex", "rounded hex": "rounded hex", "d": "D", "flat": "D", "square": "square"}
FORM = re.compile(r"(\d+/\d+|\d*\.?\d+)\s*(inch|in|\"|mm)?\s*([a-z ]*)", re.I)
ROUNDED = 13.75 / 12.7  # over the turned corners of 1/2 in hex shaft, by its width across the flats (REV Robotics, WestCoast Products)


def read(kind) -> tuple[float, str]:
    """The size in mm and the form of a shaft: 8, "8 key", "1/2 hex", "5 D", "10 square"."""
    if isinstance(kind, (int, float)) and not isinstance(kind, bool):
        positive(shaft=kind)
        return float(kind), "round"
    found = FORM.fullmatch(str(kind).strip())
    form = found and re.sub(r"[\s-]+", " ", found[3].lower()).strip()
    if not found or form not in KINDS:
        raise DesignError(f"no shaft {kind!r}", 'use a diameter in mm, or "8 key", "1/2 hex", "1/2 rounded hex", "5 D", "10 square"')
    over, _, under = found[1].partition("/")
    size = float(over) / float(under) if under else float(over)
    size *= inch if under or (found[2] or "mm").lower() != "mm" else 1
    positive(shaft=size)
    return size, KINDS[form]


def _key(d: float) -> tuple[float, float, float]:
    rows = [k for k in KEYS if d > k[0]]
    if not rows or d > 50:
        raise DesignError(f"no standard key for a {d:g} mm shaft", 'keys fit shafts over 6 and up to 50 mm; for thinner ones use "D"')
    return rows[-1][1:]


def _outline(kind, gap: float, opening: bool):
    size, form = read(kind)
    d = size + 2 * gap
    if form == "hex":
        return bd.RegularPolygon(d / 2, 6, major_radius=False)
    if form == "rounded hex":
        return bd.RegularPolygon(d / 2, 6, major_radius=False) & bd.Circle(size * ROUNDED / 2 + gap)
    if form == "square":
        return bd.Rectangle(d, d)
    circle = bd.Circle(d / 2)
    if form == "key":
        wide, out, deep = _key(size)
        reach = size / 2 + (deep if opening else out)
        return circle + bd.Pos(reach / 2) * bd.Rectangle(reach, wide + 2 * gap)
    if form == "D":
        flat = size / 2 - (.5 if size <= 6.5 else size * .1) + gap  # from the middle to the flat
        return circle - bd.Pos(flat + d) * bd.Rectangle(2 * d, 2 * d)
    return circle


def widest(kind) -> float:
    """The diameter of the circle that the shaft fits in, with the groove for its key."""
    size, form = read(kind)
    return {"hex": size / math.cos(math.pi / 6), "rounded hex": size * ROUNDED, "square": size * math.sqrt(2), "key": size + 2 * _key(size)[2] if form == "key" else 0}.get(form, size)


def shaft(kind, length: float) -> Shape:
    """A shaft standing on Z=0. kind: a diameter in mm, or "8 key", "1/2 hex", "1/2 rounded hex" (whose corners fit a round 13.75 mm
    bearing), "5 D", "10 square". Keys and flats point along X."""
    positive(length=length)
    return Shape(bd.extrude(_outline(kind, 0, False), length), {"axis": (0, 0, 0), "axis_end": (0, 0, length), "key": (1, 0, 0)})


def opening(kind, length: float, gap: float) -> Shape:
    """What to cut so that such a shaft fits, with this gap on each side."""
    return Shape(bd.extrude(_outline(kind, gap, True), length))
