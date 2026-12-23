"""Where parts overlap, and how close they come, whatever they are made of.

Two exact parts are compared exactly. A large import only brings the solids near the other part. Where one side is
a mesh, or too much is near, triangles are compared, and overlaps thinner than their error don't count. Parts that are
made to touch, such as a screw and what holds it, may bite into each other a little, and more where the thread is."""
from __future__ import annotations

import numpy as np

from .bodies import MeshBody, meshed
from .imports import Reference
from .shapes import Shape

SPECK = .01  # mm3; smaller overlaps are rounding
SKIN = .02  # mm; an overlap of meshes thinner than this is the difference between a curve and its triangles
BITE = .1  # mm; how deep a part may sink into the one that it is mounted on, as in a tight fit
MANY = 600  # faces of an import near another part; with more, triangles are much quicker
NEAR = 5  # mm; parts farther apart than this aren't worth mentioning


def _apart(a: Shape, b: Shape, by: float = 0) -> bool:
    (la, ha), (lb, hb) = a.extent, b.extent
    return any(ha[k] <= lb[k] + 1e-6 - by or hb[k] <= la[k] + 1e-6 - by for k in range(3))


def _nearby(a: Shape, b: Shape, by: float = 0) -> tuple[Shape | None, Shape | None]:
    """The same two shapes, but of an import only the solids that are near the other one."""
    grown = lambda s: tuple(tuple(v + sign * by for v in p) for p, sign in zip(s.extent, (-1, 1)))
    if isinstance(a, Reference):
        a = a.near(*grown(b))
    if a is not None and isinstance(b, Reference):
        b = b.near(*grown(a))
    return a, b


class _Side:
    """A shape as what it is best compared by: exact solids, or meshes for the rest."""

    def __init__(self, shape: Shape):
        self.exact, self.off, self.lost, self._bodies = shape if shape.exact else None, 0.0, 0, [] if shape.exact else [shape]
        if isinstance(shape, Reference):
            broken = shape.source.faulty[shape.rows]
            sound = shape.of(shape.rows[~broken]) if not broken.all() else None
            if sound and sound.faces > MANY:
                sound, broken = None, np.ones_like(broken)
            self.exact, self._bodies = sound, [shape.body(row) for row in shape.rows[broken]]
            self.lost = sum(body is None for body in self._bodies)  # their surfaces have holes, so there is no telling what is inside
            self._bodies = [body for body in self._bodies if body]
            self.off = shape.error if self._bodies else 0.0

    def meshes(self) -> list[MeshBody]:
        return ([meshed(self.exact)] if self.exact else []) + self._bodies

    def pairs(self, other: "_Side"):
        """Every pair of meshes to compare, leaving out what both sides have exactly."""
        mine, theirs = (([meshed(s.exact)] if s.exact else []) for s in (self, other)) if self._bodies or other._bodies else ([], [])
        yield from ((x, y) for x in self._bodies for y in theirs + other._bodies)
        yield from ((x, y) for x in mine for y in other._bodies)


def shared(a: _Side, b: _Side) -> list[tuple[float, tuple, tuple]]:
    """What two shapes both fill: the volume of each piece, and its box."""
    found = []
    if a.exact and b.exact:
        for piece in (s for item in (a.exact.raw.intersect(b.exact.raw) or []) for s in item.solids()):
            box = piece.bounding_box()
            found.append((piece.volume, tuple(box.min), tuple(box.max)))
    skin = max(SKIN, 2 * (a.off + b.off))
    for x, y in a.pairs(b):
        if _apart(x, y):
            continue
        both = x.raw ^ y.raw
        for piece in both.decompose() if not both.is_empty() else ():
            if 2 * piece.volume() > skin * piece.surface_area():
                box = piece.bounding_box()
                found.append((piece.volume(), tuple(box[:3]), tuple(box[3:])))
    return found


def _sunk(a: _Side, b: _Side, bites: list[Shape]) -> list[tuple[float, tuple, tuple]]:
    """As shared(), for parts that are made to touch. bites: where the thread or the knurl of one cuts into the other."""
    found, left_out = [], [meshed(bite).raw for bite in bites]
    for x, y in ((x, y) for x in a.meshes() for y in b.meshes() if not _apart(x, y)):
        both = x.raw ^ y.raw
        for bite in left_out:
            both -= bite
        for piece in both.decompose() if not both.is_empty() else ():
            if 2 * piece.volume() > BITE * piece.surface_area():
                box = piece.bounding_box()
                found.append((piece.volume(), tuple(box[:3]), tuple(box[3:])))
    return found


def _both(a: Shape, b: Shape, bites: list[Shape] | None = None) -> list:
    """The volume of what two shapes both fill, the middle and the size of its largest piece, and how many solids of each can't
    be checked. bites: for two parts that are made to touch; see _sunk."""
    near = _nearby(a, b)
    if None in near:
        return [0, None, None, 0, 0]
    one, two = map(_Side, near)
    pieces = shared(one, two) if bites is None else _sunk(one, two, bites)
    volume = sum(p[0] for p in pieces)
    if volume <= SPECK:
        return [0, None, None, one.lost, two.lost]
    _, low, high = max(pieces)
    return [round(volume, 2), [round((p + q) / 2, 1) + 0.0 for p, q in zip(low, high)], [round(q - p, 2) for p, q in zip(low, high)], one.lost, two.lost]


def overlaps(parts, kept=None, marks: dict | None = None) -> tuple[list[dict], list[str]]:
    """Every pair of parts that fills the same space, and what couldn't be checked. kept: see keeping.py; marks: what it knows each part by."""
    found, unsure = [], []
    for i, a in enumerate(parts):
        for b in parts[i + 1:]:
            if _apart(a.shape, b.shape):
                continue
            bites = [bite for p, other in ((a, b), (b, a)) if other.id in p.touching for bite in p.bites] if b.id in a.touching or a.id in b.touching else None
            compare = lambda: _both(a.shape, b.shape, bites)
            volume, at, size, *lost = kept.value("overlap" if bites is None else "sunk", marks[a.id], marks[b.id], make=compare) if kept else compare()
            if volume:
                found.append({"a": a.id, "b": b.id, "volume": volume, "at": at, "size": size})
            for part, other, count in ((a, b, lost[0]), (b, a, lost[1])):
                if count:
                    unsure.append(f"{count} solid{'s' * (count > 1)} of {part.id} near {other.id} {'have broken surfaces' if count > 1 else 'has a broken surface'}, so overlap there isn't checked")
    return found, unsure


def gap(a: Shape, b: Shape) -> tuple[float, tuple, tuple] | None:
    """The shortest distance between two shapes and a point on each, if it is small enough to mention."""
    if _apart(a, b, NEAR):
        return None
    a, b = _nearby(a, b, NEAR)
    if a is None or b is None:
        return None
    one, two = _Side(a), _Side(b)
    best = None
    if one.exact and two.exact:
        near, far = one.exact.raw.closest_points(two.exact.raw)
        best = (far - near).length, tuple(near), tuple(far)
    close = None
    for x, y in one.pairs(two):
        if not _apart(x, y, NEAR) and (distance := x.raw.min_gap(y.raw, NEAR)) < (close or best or (NEAR,))[0]:
            close = distance, x, y
    if close:
        distance, x, y = close
        (p, q), (r, s) = _closest(x, y), _closest(y, x)
        near, far = (p, q) if np.linalg.norm(q - p) <= np.linalg.norm(s - r) else (s, r)
        best = distance, tuple(map(float, near)), tuple(map(float, far))
    return best if best and best[0] <= NEAR else None


def _closest(a: MeshBody, b: MeshBody) -> tuple[np.ndarray, np.ndarray]:
    """The corner of one mesh that is nearest to the other, and the point there."""
    from scipy.spatial import cKDTree
    from vtkmodules.vtkCommonCore import mutable
    from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator

    from .picture import _surface
    points, surface = a.arrays()[0], b.drawn()
    middle = np.array(b.extent, float)
    beside = np.linalg.norm(np.maximum(0, np.maximum(middle[0] - points, points - middle[1])), axis=1)
    points = points[beside <= beside.min() + NEAR]
    if len(points) > 2_000:
        points = points[np.argsort(cKDTree(surface.points).query(points)[0])[:2_000]]
    locator = vtkStaticCellLocator()
    locator.SetDataSet(_surface(surface))
    locator.BuildLocator()
    best, at, cell, sub, square = None, [0.0] * 3, mutable(0), mutable(0), mutable(0.0)
    for p in points:
        locator.FindClosestPoint(p, at, cell, sub, square)
        if best is None or float(square) < best[0]:
            best = float(square), p, np.array(at)
    return best[1], best[2]
