"""The design being built: parameters, parts, joints and notes."""
from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass, field

from .errors import DesignError
from .materials import LOOKS, NAMES, kind_of, look
from .names import ID, plain
from .shapes import Shape, as_shape, axis_of

CHANGES = ("hole", "bore", "cutout", "lighten", "chamfer", "fillet", "hollow")  # these work on a part itself, as add and cut do; the others give a copy
COLORS = {"red": "#cf3f3a", "orange": "#e8772e", "yellow": "#f0bd34", "green": "#4c9f70", "teal": "#2a9d8f", "blue": "#3b7dd8", "navy": "#27406b", "purple": "#8e5bd0",
          "pink": "#e57aa5", "brown": "#8b5e3c", "black": "#2b2d30", "gray": "#8a8f98", "silver": "#c3c8ce", "white": "#f2f3f5", "gold": "#d4a72c"}
PALETTE = ("#5b8def", "#f2a65a", "#6cc3a0", "#c98bdb", "#e2737a", "#8fa3b8", "#d6c15c", "#6fb7d6")
MODEL = "model.py"


def here() -> int:
    """The line of model.py being run."""
    frame = sys._getframe()
    while frame:
        if frame.f_code.co_filename == MODEL:
            return frame.f_lineno
        frame = frame.f_back
    return 0


@dataclass
class Param:
    name: str
    value: object
    default: object
    min: float | None
    max: float | None
    unit: str
    note: str
    choices: list | None


class Part:
    """A named part. It can be measured and placed against like a shape, by the sides it was made with. Cutting, drilling and
    rounding change the part itself; what moves or turns a shape gives a copy, since a part stays where it was named."""

    def __init__(self, id: str, shape: Shape, material: str, color: str, buy: str, qty: int, mass: float | None = None):
        self.id, self.material, self.color = id, material, color
        self.painted = False  # whether the design asks for this colour, or it is only there to tell the parts apart
        self.shape = shape.framed()
        self.buy, self.qty = buy, qty  # what to buy; empty for parts you make
        self.mass = mass  # grams, where that is known better than from its volume
        self.rotor = None  # of a motor: the part that is its shaft
        self.touching: set[str] = set()  # parts that it is made to touch, such as the one that a screw or a bearing sits in
        self.bites: list[Shape] = []  # where its thread or its knurl may cut into those
        self.line = here()

    def add(self, *others) -> "Part":
        """Join more material to this part."""
        self.shape = self.shape.add(*others)
        return self

    def cut(self, *others) -> "Part":
        """Remove material from this part."""
        self.shape = self.shape.cut(*others)
        return self

    def __getattr__(self, name):
        if name.startswith("_") or name == "shape":
            raise AttributeError(name)
        found = getattr(self.shape, name)
        if name not in CHANGES:
            return found

        def change(*args, **options) -> "Part":
            self.shape = found(*args, **options)
            return self
        return change

    def __sub__(self, other): return self.shape - other
    def __add__(self, other): return self.shape + other
    def __and__(self, other): return self.shape & other


@dataclass
class Joint:
    id: str
    kind: str  # hinge, slider or gears
    a: str
    b: str
    origin: tuple
    axis: tuple
    range: tuple
    ratio: float = 0
    origin_b: tuple | None = None  # the second gear's centre
    teeth: int = 0  # of the first gear
    axis_b: tuple | None = None  # the second gear's, if their shafts cross


@dataclass
class Design:
    settings: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)  # from params.json
    imports: dict = field(default_factory=dict)  # files that can be used, by name: {"folder": where what was read is kept}
    params: dict[str, Param] = field(default_factory=dict)
    parts: dict[str, Part] = field(default_factory=dict)
    joints: dict[str, Joint] = field(default_factory=dict)
    fastened: list[dict] = field(default_factory=list)  # {"parts": ids that hold together, "by": ids of the screws that do it}
    lies: dict[str, str] = field(default_factory=dict)  # for some parts, the side that lies on the plate when they are printed
    gives: list[dict] = field(default_factory=list)  # {"a", "b", "low", "high"}: a box where a clip of a bends out of the way of b
    notes: list[str] = field(default_factory=list)
    export: list[str] | None = None
    looks: dict[str, int] = field(default_factory=dict)  # how many parts have got a colour of a material
    on_part: object = None  # called with each part as it is named
    kept: object = None  # what the last build worked out, a keeping.Kept


current = Design()


def start(settings: dict, values: dict, imports: dict | None = None) -> Design:
    global current
    current = Design(settings, values, imports or {})
    return current


def note(text: str) -> None:
    """Add a line to the build report."""
    if not any(said == text or said.endswith(f": {text}") for said in current.notes):
        current.notes.append(f"line {here()}: {text}" if here() else text)


def _id(id, kind: str, taken) -> str:
    if isinstance(id, str):
        id = plain(id)
    if not isinstance(id, str) or not ID.fullmatch(id):
        raise DesignError(f"{id!r} can't be a {kind} name", "start with a letter, and use up to 40 letters, digits and _, such as left_arm")
    if id in taken:
        raise DesignError(f"there are two {kind}s called {id}", "give each its own name")
    return id


def param(name: str, default, min=None, max=None, unit: str = "mm", note: str = "", choices=None):
    """A value the user can change in params.json or in the viewer."""
    name = _id(name, "parameter", current.params)
    value = current.values.get(name, default)
    if isinstance(default, bool) or choices:
        allowed = list(choices) if choices else [True, False]
        unit = ""
        if value not in allowed or (isinstance(default, bool) and not isinstance(value, bool)):
            raise DesignError(f"{name} is {value!r} in params.json", f"use one of {allowed}")
    else:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise DesignError(f"{name} should be a number, not {value!r}")
        for limit, bad, word in ((min, min is not None and value < min, "below its minimum"), (max, max is not None and value > max, "above its maximum")):
            if bad:
                raise DesignError(f"{name} is {value:g}, {word} of {limit:g}", "change it in params.json, or the limit in model.py")
    current.params[name] = Param(name, value, default, min, max, unit, note, list(choices) if choices else None)
    return value


def part(id: str, shape, material: str = "", color: str = "", buy: str = "", qty: int = 1, mass: float | None = None) -> Part:
    """Name a finished shape. `buy` describes a bought item, which is listed but not exported; mass is its weight in grams, if known."""
    id = _id(id, "part", current.parts)
    shape = as_shape(shape)
    if not shape.pieces:
        raise DesignError("this part is empty")
    sold = shape.meta.get("stock", {})  # a beam knows what it is
    material, buy = material or sold.get("material") or current.settings.get("material", "PLA"), buy or sold.get("buy", "")
    if not kind_of(material):
        raise DesignError(f"unknown material {material!r}", f"use one of {', '.join(NAMES)}")
    group, painted = kind_of(material) if kind_of(material) in LOOKS else "", bool(color)
    if not painted:
        color = look(material, current.looks.get(group, 0))[0]
        current.looks[group] = current.looks.get(group, 0) + 1
    color = COLORS.get(color.lower().replace("grey", "gray"), color)
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise DesignError(f"{color!r} isn't a colour", f"use hex, such as #5b8def, or {', '.join(COLORS)}")
    ride = shape.meta.get("rides")
    if ride:
        shape = Shape(shape.raw, shape.anchors, {k: v for k, v in shape.meta.items() if k != "rides"}, shape.frame) if shape.exact else shape
    made = current.parts[id] = Part(id, shape, material, color, buy, qty, mass)
    made.painted = painted
    if ride in current.parts:
        current.fastened.append({"parts": [ride, id], "by": []})
    if current.on_part:
        current.on_part(made)
    return made


def known(thing) -> Part:
    """A part, or the one with this id, such as the "drive_shaft" that came with motor("drive", ...)."""
    if isinstance(thing, str):
        if plain(thing) not in current.parts:
            raise DesignError(f"there is no part called {thing} yet", f"there is {', '.join(current.parts) or 'none'}")
        return current.parts[plain(thing)]
    if not isinstance(thing, Part):
        raise DesignError("this needs a part, not a loose shape", 'name it first: lid = part("lid", ...)')
    return thing


AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}


def _axis(axis) -> tuple:
    if isinstance(axis, str):
        sign, letter = (-1 if axis.startswith("-") else 1), axis.lstrip("+-")
        if letter not in AXES:
            raise DesignError(f"{axis!r} isn't an axis", "use x, y, z, or -x, -y, -z")
        return tuple(sign * v for v in AXES[letter])
    size = math.hypot(*axis)
    return tuple(v / size for v in axis)


def fasten(*parts, by=()) -> None:
    """These parts move as one, as when they are glued. Without it, a joint takes the parts that touch along, and in a simulation they are loose.
    by: the parts that do it, such as screws."""
    ids = [known(p).id for p in parts]
    if len(ids) < 2:
        raise DesignError("fasten needs two or more parts")
    current.fastened.append({"parts": ids, "by": [known(b).id for b in (by if isinstance(by, (list, tuple, set)) else [by])]})


def lay(part, side: str = "bottom") -> None:
    """Which side of a part lies on the plate when it is printed. Without it, export chooses the way with the least that hangs over."""
    from .upright import SIDES
    if side not in SIDES:
        raise DesignError(f"{side!r} isn't a side", f"use one of {', '.join(SIDES)}")
    current.lies[known(part).id] = side


def join(id: str, kind: str, a, b, origin, axis, range, ratio: float = 0, origin_b=None, teeth: int = 0, axis_b=None) -> Joint:
    a, b = known(a), known(b)
    if a is b:
        raise DesignError("a joint needs two different parts")
    if len(range) != 2 or range[0] > range[1]:
        raise DesignError(f"range {tuple(range)} should be (smallest, largest)")
    id = _id(id, "joint", current.joints)
    current.joints[id] = joint = Joint(id, kind, a.id, b.id, tuple(origin), _axis(axis), tuple(range), ratio, origin_b, teeth, _axis(axis_b) if axis_b else None)
    return joint


def pivot(id: str, fixed, moving, at, axis=None, range_deg=(0, 360)) -> Joint:
    """`moving` turns around an axis through the point `at`, upright unless `axis` says otherwise. at: (x, y, z), or a gear,
    shaft, bearing or motor, whose own axis it is then. Adds no geometry."""
    if isinstance(at, (Part, Shape, str)):
        start, along, *_ = axis_of(at)
        at, axis = tuple(start), tuple(along) if axis is None else axis
    return join(id, "hinge", fixed, moving, at, axis or "z", range_deg)


def slider(id: str, fixed, moving, axis="x", range_mm=(0, 10)) -> Joint:
    """`moving` slides along an axis. Adds no geometry."""
    return join(id, "slider", fixed, moving, known(moving).center, axis, range_mm)


class _Project:
    """Choices about the whole design."""

    def export_parts(self, *parts) -> None:
        """Export only these. Without this, everything that isn't bought is exported."""
        current.export = [known(p).id for p in parts]


project = _Project()
