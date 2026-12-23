"""How much a ball bearing takes before its balls dent their rings.

That is what its maker's static rating is for. ISO 76 says how much a load along the axis counts. How long a bearing lasts
under a smaller load that is always there is another question, and hardly ever the first one in a small machine."""
from __future__ import annotations

import math


def factor(static: dict, radial: float, axial: float, tilt: float) -> tuple[float, str]:
    """How many times a load a bearing holds, and what limits it: the load "across" its axis, "along" it, or "all" together.

    static: its ratings in N, and in N m for tilting if it is made for that. radial, axial: N. tilt: N m."""
    if "tilt" in static:  # each rating is for one kind of load alone, so their shares added up are on the safe side
        return 1 / (radial / static["radial"] + axial / static["axial"] + tilt / static["tilt"]), "all"
    across = static["radial"] / max(radial, .6 * radial + .5 * axial)
    return min((across, "across"), (static["axial"] / axial if axial else math.inf, "along"))
