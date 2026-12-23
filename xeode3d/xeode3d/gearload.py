"""How much the teeth of two gears hold.

Two things can go wrong. A tooth breaks off at its foot: it is taken as a short beam that carries the whole force at its tip,
as Lewis did, but with the shape that our teeth really have. Or the faces of the teeth wear: they press on each other along a
line, which Hertz worked out, and once the metal below that line gives way, they pit."""
from __future__ import annotations

import math

from .teeth import ROOT, TIP, flank

BACKED = 1.2 * (TIP + ROOT)  # modules; the least metal under the teeth that doesn't bend along with them (AGMA 2001)
YIELDS = 1.67  # times the strength of a material: from this pressure along a line on, it gives way below its surface
RACK = 400  # teeth; a ring's are at least as thick at their feet as those of a gear this large


def foot(teeth: float, pressure: float, gap: float) -> float:
    """The stress at the foot of a tooth in N/mm2, for module 1 and 1 N at the pitch line on each mm of its face.

    teeth: can be a fraction, for the imagined gear that a bevel gear's teeth belong to. gap: how much thinner a tooth is, in modules."""
    low, face = flank(teeth, pressure, gap, steps=30)
    slope = math.radians(pressure)
    base, (tip, half) = teeth / 2 * math.cos(slope), face[-1]
    lean = math.acos(base / tip) - half  # of the force at the tip, against a line across the tooth
    top = base / math.cos(lean)  # where that force crosses the middle of the tooth
    places = [(r * math.cos(a), 2 * r * math.sin(a)) for r, a in [*low, *face]]
    return max(6 * (top - x) * math.cos(lean) / math.cos(slope) / wide ** 2 for x, wide in places if x < top)


def backed(gear: dict) -> float:
    """How much metal in mm it takes under the teeth of a gear, or behind those of a ring, so that it doesn't bend along."""
    return gear["module"] * (3.5 if gear["kind"] == "ring" else BACKED)


def thin(gear: dict) -> float:
    """How many times the stress at the feet grows because there is less than that. For gears by AGMA 2001, for rings by ISO 6336-3."""
    if gear.get("rim") is None:
        return 1.0
    left = max(gear["rim"], .01) / gear["module"]
    return max(1.0, 1.15 * math.log(8.324 / left) if gear["kind"] == "ring" else 1.6 * math.log(2.242 * (TIP + ROOT) / left))


def load(gears: list[dict], torque: float, face: float, gap: float) -> dict:
    """What a torque on the first of two gears does to their teeth.

    gears: what the build says about each, with the stiffness, squeeze and strength of its material. torque: in N m. face: how
    much of their faces meets, in mm. gap: how much thinner their teeth are made, in mm. Returns the force between them in N,
    the stress at the foot of a tooth of each and how much of it comes from a thin rim, and the pressure where they touch, in N/mm2."""
    a, b = gears
    module, slope = a["module"], math.radians(a["pressure"])
    cones = [math.cos(cone) for cone in _cones(a, b)]
    if a["kind"] == "bevel":  # at the middle of the teeth, where they are smaller than at the outside
        reach = a["module"] * a["teeth"] / 2 / math.sin(_cones(a, b)[0])
        module *= 1 - face / 2 / reach
    force = 2000 * torque / (module * a["teeth"])
    across = [module * g["teeth"] / c for g, c in zip(gears, cones)]  # of the imagined gear that lies flat
    bends = [(-1 if g["kind"] == "ring" else 1) * 2 / (d * math.sin(slope)) for g, d in zip(gears, across)]
    soft = sum((1 - g["squeeze"] ** 2) / g["stiffness"] for g in gears)
    press = math.sqrt(force / math.cos(slope) / face * sum(bends) / (math.pi * soft))
    thins = [thin(g) for g in gears]
    feet = [t * force / face / module * foot(RACK if g["kind"] == "ring" else g["teeth"] / c, g["pressure"], gap / module) for g, c, t in zip(gears, cones, thins)]
    return {"force": force, "feet": feet, "thin": thins, "press": press}


def faces(a: dict, b: dict) -> float:
    """How much of the teeth of two gears lies side by side, in mm. a, b: what the build says about each."""
    if a["kind"] == "bevel":
        return min(a["width"], b["width"])
    way = [(q - p) / (math.dist(a["from"], a["to"]) or 1) for p, q in zip(a["from"], a["to"])]
    ends = [sorted(sum(v * w for v, w in zip(at, way)) for at in (g["from"], g["to"])) for g in (a, b)]
    return max(min(ends[0][1], ends[1][1]) - max(ends[0][0], ends[1][0]), 0)


def _cones(a: dict, b: dict) -> list[float]:
    """Half the angle at the tip of each gear's cone; none for gears on parallel shafts."""
    if a["kind"] != "bevel":
        return [0.0, 0.0]
    shafts = math.radians(a["shafts"])
    return [math.atan2(math.sin(shafts), other["teeth"] / one["teeth"] + math.cos(shafts)) for one, other in ((a, b), (b, a))]
