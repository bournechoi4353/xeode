"""Screws, nuts and washers that shops sell: their sizes, and what they look like.

Metric: ISO 4762, 7380-1 and 10642 (heads), 4032 and DIN 985 (nuts), 7089 (washers), 273 medium (clearance holes); inserts are ruthex's.
Inch: ASME B18.3 (heads), B18.6.3 (nuts), B18.21.1 narrow (washers); lock nuts are as McMaster-Carr lists them."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction

import build123d as bd

from .errors import DesignError
from .shapes import Shape, cylinder, inch, prism, tube

HEADS = {"socket": "socket head screw", "button": "button head screw", "flat": "flat head screw"}
METRIC = {"socket": "ISO 4762", "button": "ISO 7380-1", "flat": "ISO 10642", "nut": "ISO 4032", "locknut": "DIN 985", "washer": "ISO 7089"}
INCH = {"socket": "ASME B18.3", "button": "ASME B18.3", "flat": "ASME B18.3", "nut": "ASME B18.6.3", "locknut": "nylon insert", "washer": "SAE"}


@dataclass(frozen=True)
class Thread:
    name: str
    d: float  # over the thread
    hole: float  # that it goes through freely
    tap: float  # the hole to cut its thread into
    heads: dict  # by kind: diameter, height, and the hex key it takes
    nut: tuple  # across its flats, height
    locknut: tuple
    washer: tuple  # inside, outside, thickness
    insert: tuple | None  # its hole, outside, length
    lengths: tuple  # that are sold
    most: float = math.inf  # the longest one with a button head
    angle: float = 90  # of a flat head

    @property
    def inch(self) -> bool:
        return "-" in self.name

    def named(self, kind: str, length: float = 0) -> str:
        """What to ask for in a shop."""
        by = (INCH if self.inch else METRIC)[kind]
        what = HEADS.get(kind) or {"nut": "hex nut", "locknut": "lock nut", "washer": "washer"}[kind]
        return f"{self.name}{f' x {self.long(length)}' if length else ''} {what} ({by})"

    def long(self, mm: float) -> str:
        """A length as it is sold: 10, or 1 1/4 in."""
        part = Fraction(mm / inch).limit_denominator(16)
        if not self.inch or abs(float(part) * inch - mm) > .02:
            return f"{mm:g} mm" if self.inch else f"{mm:g}"
        whole, rest = divmod(part, 1)
        return " ".join([str(whole)] * bool(whole) + [str(rest)] * bool(rest)) + " in"


LENGTHS = (4, 5, 6, 8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 80, 90, 100)
STEPS = tuple(round(n * inch / 16, 4) for n in (3, 4, 6, 8, 10, 12, 14, 16, 20, 24, 28, 32, 36, 40, 44, 48, 52, 56))


def _metric(name, d, hole, tap, socket, button, flat, nut, locknut, washer, insert, shortest):
    heads = {k: v for k, v in (("socket", socket), ("button", button), ("flat", flat)) if v}
    return Thread(name, d, hole, tap, heads, nut, locknut, washer, insert, tuple(n for n in LENGTHS if n >= shortest))


def _inch(name, d, hole, tap, socket, button, flat, nut, locknut, washer, shortest, most):
    return Thread(name, d, hole, tap, {"socket": socket, "button": button, "flat": flat}, nut, locknut, washer, None, tuple(n for n in STEPS if n >= shortest), most, 82)


THREADS = {t.name: t for t in (
    #       name, d, hole, tap, socket head, button head, flat head, nut, lock nut, washer, insert, shortest
    _metric("M2", 2, 2.4, 1.6, (3.98, 2, 1.5), None, (3.8, 1.2, 1.25), (4, 1.6), (4, 2.8), (2.2, 5, .3), (3.2, 3.6, 4.0), 4),
    _metric("M2.5", 2.5, 2.9, 2.05, (4.68, 2.5, 2), None, (4.7, 1.5, 1.5), (5, 2), (5, 3.8), (2.7, 6, .5), (3.9, 4.6, 5.7), 4),
    _metric("M3", 3, 3.4, 2.5, (5.68, 3, 2.5), (5.7, 1.65, 2), (5.54, 1.86, 2), (5.5, 2.4), (5.5, 4), (3.2, 7, .5), (4.0, 4.6, 5.7), 5),
    _metric("M4", 4, 4.5, 3.3, (7.22, 4, 3), (7.6, 2.2, 2.5), (7.53, 2.48, 2.5), (7, 3.2), (7, 5), (4.3, 9, .8), (5.6, 6.3, 8.1), 6),
    _metric("M5", 5, 5.5, 4.2, (8.72, 5, 4), (9.5, 2.75, 3), (9.43, 3.1, 3), (8, 4.7), (8, 5), (5.3, 10, 1), (6.4, 7.1, 9.5), 8),
    _metric("M6", 6, 6.6, 5.0, (10.22, 6, 5), (10.5, 3.3, 4), (11.34, 3.72, 4), (10, 5.2), (10, 6), (6.4, 12, 1.6), (8.0, 8.7, 12.7), 10),
    _metric("M8", 8, 9.0, 6.8, (13.27, 8, 6), (14, 4.4, 5), (15.24, 4.96, 5), (13, 6.8), (13, 8), (8.4, 16, 1.6), (9.6, 10.1, 12.7), 12),
    #     name, d, hole, tap, socket head, button head, flat head (between its smallest and its sharp edge), nut, lock nut, washer, shortest, longest button
    _inch("4-40", 2.845, 3.454, 2.261, (4.648, 2.845, 2.381), (5.41, 1.499, 1.588), (6.0, 1.82, 1.588), (6.35, 2.489), (6.35, 3.572), (3.175, 7.925, .813), 4.7, 12.7),
    _inch("6-32", 3.505, 4.305, 2.705, (5.74, 3.505, 2.778), (6.655, 1.854, 1.984), (7.24, 2.15, 1.984), (7.938, 2.896), (7.938, 4.366), (3.962, 9.525, 1.245), 4.7, 15.875),
    _inch("8-32", 4.166, 4.915, 3.454, (6.858, 4.166, 3.572), (7.925, 2.21, 2.381), (8.51, 2.5, 2.381), (8.731, 3.302), (8.731, 5.953), (4.775, 11.125, 1.245), 6.3, 19.05),
    _inch("10-32", 4.826, 5.613, 4.039, (7.925, 4.826, 3.969), (9.169, 2.565, 3.175), (9.78, 2.85, 3.175), (9.525, 3.302), (9.525, 5.953), (5.563, 12.7, 1.245), 6.3, 25.4),
    _inch("1/4-20", 6.35, 7.143, 5.105, (9.525, 6.35, 4.763), (11.1, 3.353, 3.969), (12.84, 3.73, 3.969), (11.113, 4.902), (11.176, 7.569), (7.137, 15.875, 1.651), 9.5, 25.4),
)}
SHORT = {t.partition("-")[0]: t for t in THREADS if "-" in t}


def thread(size) -> Thread:
    """The thread that this means: "M3", "M3x0.5", "10-32", "#10-32 UNF", "#10"."""
    if isinstance(size, Thread):
        return size
    word = re.sub(r"\s|^#|NO\.?|UN[CF].*", "", str(size).upper())
    if (long := re.fullmatch(r"(M[\d.]+|\d+-\d+|1/4-20)X([\d./]+)", word)) and (float(Fraction(long[2])) >= 2 or "-" in long[1]):
        raise DesignError(f"{size!r} has a length in it", f'use size="{long[1]}" and length= in mm, or leave the length to xeode3d')
    word = re.sub(r"X[\d.]+$", "", word)
    word = SHORT.get(word, word)
    if word not in THREADS:
        raise DesignError(f"no screw size {size!r}", f"use one of {', '.join(THREADS)}")
    return THREADS[word]


# -- what they look like ----------------------------------------------------

def down(shape: Shape) -> Shape:
    """Hang a new shape below Z=0."""
    return shape.move(z=-shape.top)


def _turned(points: list[tuple]) -> Shape:
    """Spin an outline of (radius, z) around Z. A point with two more numbers ends an arc that passes there."""
    edges, at = [], points[-1][:2]
    for p in points:
        if math.dist(at, p[:2]) > 1e-6:
            a, b = (at[0], 0, at[1]), (p[0], 0, p[1])
            edges.append(bd.ThreePointArc(a, (p[2], 0, p[3]), b) if len(p) == 4 else bd.Line(a, b))
        at = p[:2]
    return Shape(bd.revolve(bd.make_face(bd.Wire(edges)), bd.Axis.Z))


def screw(t: Thread, head: str, length: float) -> Shape:
    """Under its head at Z=0, pointing down. The top of a flat head is at Z=0."""
    wide, high, key = t.heads[head]
    r, big, tip = t.d / 2, wide / 2, min((t.d - t.tap) / 2, length / 4)
    foot = [(0, -length), (r - tip, -length), (r, -length + tip)]
    if head == "flat":
        slope = math.tan(math.radians(t.angle / 2))
        return _turned([*foot, (r, -(big - r) / slope), (big, 0), (0, 0)]).cut(down(prism(6, key, high * .55)))
    if head == "socket":
        edge = min(.08 * wide, .5)
        top = [(big, high - edge), (big - edge, high)]
    else:  # a dome that ends in a small flat
        low, flat = .1 * high, .3 * wide
        middle = (big ** 2 + low ** 2 - flat ** 2 - high ** 2) / (2 * (low - high))
        bow = math.hypot(big, low - middle)
        way = (math.atan2(low - middle, big) + math.atan2(high - middle, flat)) / 2
        top = [(big, low), (flat, high, bow * math.cos(way), middle + bow * math.sin(way))]
    deep = min(.55 * high if head == "button" else .5 * t.d, .7 * high)
    return _turned([*foot, (r, 0), (big, 0), *top, (0, high)]).cut(prism(6, key, deep + .01).move(z=high - deep))


def nut(t: Thread, lock: bool = False) -> Shape:
    """Hanging below Z=0, where it presses on a part. A lock nut has its nylon ring at the far end."""
    flats, high = t.locknut if lock else t.nut
    body = prism(6, flats, high * (.68 if lock else 1))
    if lock:
        body = down(body).add(down(cylinder(d=.9 * flats, h=high)))
    return down(body).cut(cylinder(d=t.d, h=high + 2).move(z=-high - 1))


def washer(t: Thread) -> Shape:
    inside, outside, thick = t.washer
    return down(tube(od=outside, id=inside, h=thick))


def heat_set(t: Thread) -> Shape:
    _, outside, deep = t.insert
    return down(tube(od=outside, id=t.d, h=deep))
