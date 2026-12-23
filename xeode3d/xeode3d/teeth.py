"""The shape of gear teeth, for module 1. Multiply by the module for mm.

A gear's teeth are what is left when a rack with straight flanks rolls past it, which is how gears are cut. So the foot
has the rounding of a real gear, and with few teeth it is undercut, which leaves room for the tips of the other gear."""
from __future__ import annotations

import math

from .errors import DesignError

TIP, ROOT, CORNER = 1.0, 1.25, .38  # of the rack, as in ISO 53: how far teeth reach out and in, and how round its corners are


def involute(r: float, base: float) -> float:
    """The angle by which an involute has turned away at this radius."""
    return 0.0 if r <= base else math.sqrt((r / base) ** 2 - 1) - math.acos(base / r)


def flank(teeth: float, pressure: float = 20, gap: float = 0, tip: float = TIP, steps: int = 5) -> tuple[list, list]:
    """One side of a tooth as (radius, angle from the tooth's middle): the foot from the root up, then the flank up to the tip.

    teeth: can be a fraction, for the imagined gear that a bevel gear's teeth belong to. gap: how much thinner each tooth is."""
    slope, pitch = math.radians(pressure), teeth / 2
    base, end = pitch * math.cos(slope), pitch + tip
    wide = math.pi / 4 + gap / 2  # half a tooth of the rack, at the pitch line
    room = (wide * math.cos(slope) - ROOT * math.sin(slope)) / (1 - math.sin(slope))
    if room <= .05:
        raise DesignError(f"pressure={pressure:g} is too much", "use 20, or up to 28")
    corner = min(CORNER, .95 * room)
    deep = ROOT - corner
    aside = (wide * math.cos(slope) - corner - deep * math.sin(slope)) / math.cos(slope)
    half = math.pi / 2 / teeth - gap / 2 / pitch + involute(pitch, base)

    def side(r: float) -> float:
        return half - involute(r, base)

    def foot(way: float) -> tuple[float, float]:
        """Where the rack's rounded corner leaves the gear: its normal points through the pitch point then."""
        across, down = aside + corner * math.cos(way), deep + corner * math.sin(way)
        along = down / math.tan(way)
        turned = math.atan2(along, pitch - down) - (along - across) / pitch
        return math.hypot(pitch - down, along), math.pi / teeth - turned

    low, high = slope, math.pi / 2  # the direction of the normal: from the straight flank to the rack's flat tip
    if ROOT - corner * (1 - math.sin(slope)) > pitch * math.sin(slope) ** 2:  # undercut: the foot meets the flank higher up
        for _ in range(50):
            middle = (low + high) / 2
            r, a = foot(middle)
            low, high = (middle, high) if r > base and a > side(r) else (low, middle)
    below = [foot(math.pi / 2 + (low - math.pi / 2) * i / steps) for i in range(steps + 1)]
    start = max(below[-1][0], base)
    if start >= end or side(end) <= 0:
        raise DesignError("these teeth come to a point", "use more teeth")
    above = [(r, side(r)) for r in (start + (end - start) * i / steps for i in range(steps + 1))]
    below[-1] = above[0]
    return below, above
