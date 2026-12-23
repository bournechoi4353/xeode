"""How thick a part is, measured straight through it: the thinnest wall of all, and the metal under the teeth of a gear."""
from __future__ import annotations

import numpy as np
from vtkmodules.vtkCommonCore import mutable
from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator

from .faces import _basis
from .mesh import Mesh

SAMPLES = 3_000  # points on all of a part, by area
EACH, MOST = 100, 40_000  # points on each of its faces at least, since what is thin can be small, and altogether


def _locator(mesh: Mesh) -> vtkStaticCellLocator:
    from .picture import _surface
    locator = vtkStaticCellLocator()
    locator.SetDataSet(_surface(mesh))
    locator.BuildLocator()
    return locator


def behind(mesh: Mesh, start, end, feet: float, skip: float, out: bool) -> float | None:
    """The least metal under the teeth of a gear in mm, measured from the circle on which they stand to whatever comes first: its
    bore, a keyway, or any other opening. start, end: on its axis, where the teeth begin and end. feet: the radius of that circle.
    skip: how far inside the metal to begin. out: away from the axis, for a ring."""
    start, end = np.array(start, float), np.array(end, float)
    one, two = _basis((end - start) / np.linalg.norm(end - start))
    count = min(max(120, round(2 * np.pi * feet)), 2_000)  # every 3 degrees, or every mm
    turn, way = 2 * np.pi * (np.arange(count) + .37) / count, 1 if out else -1
    ways = way * (np.outer(np.cos(turn), one) + np.outer(np.sin(turn), two))
    a, b, c = (mesh.points[mesh.triangles[:, i]].astype(float) for i in range(3))
    normals, locator = np.cross(b - a, c - a), _locator(mesh)
    reach = float(np.linalg.norm(np.ptp(mesh.points, axis=0))) + 1
    best, t, where, inside, sub, cell = None, mutable(0.0), [0.0] * 3, [0.0] * 3, mutable(0), mutable(0)
    for part in (.1, .5, .9):
        for go in ways:
            begin = start + part * (end - start) + (way * feet + skip) * go
            if locator.IntersectWithLine(begin, begin + reach * go, 1e-6, t, where, inside, sub, cell) and normals[int(cell)] @ go > 0:  # or else it began in an opening
                thick = float(np.linalg.norm(where - begin)) + skip
                best = thick if best is None else min(best, thick)
    return best and round(best, 2)


def thinnest(mesh: Mesh) -> dict | None:
    """The smallest thickness between two roughly parallel surfaces, and where."""
    a, b, c = (mesh.points[mesh.triangles[:, i]].astype(float) for i in range(3))
    cross = np.cross(b - a, c - a)
    area = np.linalg.norm(cross, axis=1)
    good = area > 1e-9
    if not good.any():
        return None
    normals = np.zeros_like(cross)
    normals[good] = cross[good] / area[good][:, None]
    pick = np.random.default_rng(0)  # the same points every time
    upto = np.append(0, np.cumsum(np.where(good, area, 0)))
    low, high = upto[mesh.faces[:-1]], upto[mesh.faces[1:]]
    low, high = low[high > low], high[high > low]
    each = min(EACH, MOST // len(low))
    along = np.concatenate([np.full(SAMPLES, upto[-1]) * pick.random(SAMPLES), np.repeat(low, each) + np.repeat(high - low, each) * pick.random(len(low) * each)])
    chosen = np.minimum(np.searchsorted(upto, along, "right") - 1, len(area) - 1)
    u, v = pick.random((2, len(chosen)))
    flip = u + v > 1
    u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
    starts = a[chosen] + (b[chosen] - a[chosen]) * u[:, None] + (c[chosen] - a[chosen]) * v[:, None]
    reach = float(np.linalg.norm(np.ptp(mesh.points, axis=0))) + 1
    locator = _locator(mesh)
    best, t, where, inside, sub, cell = None, mutable(0.0), [0.0] * 3, [0.0] * 3, mutable(0), mutable(0)
    begins, ways = (starts - normals[chosen] * 1e-3).tolist(), normals[chosen].tolist()
    for start, begin, way in zip(starts, begins, ways):
        far = reach if best is None else best["mm"] + .01  # nothing thicker matters from here on
        end = [p - far * n for p, n in zip(begin, way)]
        if locator.IntersectWithLine(begin, end, 1e-6, t, where, inside, sub, cell) and np.dot(normals[int(cell)], way) < -.95:
            thick = float(np.linalg.norm(np.array(where) - start))
            if thick > .01 and (best is None or thick < best["mm"]):
                best = {"mm": round(thick, 2), "at": [round(float(x), 1) + 0.0 for x in (start + where) / 2]}
    return best
