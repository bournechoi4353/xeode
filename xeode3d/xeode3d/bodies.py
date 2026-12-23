"""Bodies made of triangles, as STL, OBJ and 3MF files hold them.

They can be measured, moved, cut and joined. They have no exact faces or edges, so they can't be rounded, hollowed or
saved as STEP, and nothing about them is parametric."""
from __future__ import annotations

import math

import numpy as np
from manifold3d import Manifold, ManifoldError, Mesh64, OpType

from .errors import DesignError
from .mesh import Mesh, collect, meeting, shaded, tessellate, weld
from .shapes import Shape, as_shape


def _solid(points: np.ndarray, triangles: np.ndarray) -> Manifold | None:
    """A closed body, or None if these triangles don't make one."""
    try:
        made = Manifold(Mesh64(points.astype(np.float64), triangles.astype(np.uint64)))
    except ManifoldError:
        return None
    if made.is_empty():
        return None
    return made if made.volume() > 0 else _solid(points, triangles[:, [0, 2, 1]]) if made.volume() < 0 else None


def tidy(points: np.ndarray, triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Give points at the same place one number, and drop triangles that are nothing or are there twice."""
    first, number = weld(points)
    points, t = points[first].astype(np.float64), number[triangles]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 2] != t[:, 0])]
    _, keep = np.unique(np.sort(t, axis=1), axis=0, return_index=True)
    return points, t[np.sort(keep)]


def close(points: np.ndarray, triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """Put a lid on every hole in a surface whose rim is a simple loop. Returns the new arrays and how many there were."""
    a, b = triangles.ravel(), triangles[:, [1, 2, 0]].ravel()
    ahead = a.astype(np.int64) * len(points) + b
    alone = ~np.isin(ahead, b.astype(np.int64) * len(points) + a)
    after: dict[int, int] = {}
    crossed = set()  # points where two rims meet, so that it isn't clear which way to go
    for p, q in zip(a[alone].tolist(), b[alone].tolist()):
        if p in after:
            crossed.add(p)
        after[p] = q
    lids, middles, seen = [], [], set()
    for start in after:
        loop, at = [], start
        while at in after and at not in seen:
            seen.add(at)
            loop.append(at)
            at = after[at]
        if len(loop) < 3 or at != start or crossed & set(loop):
            continue
        center = len(points) + len(middles)
        middles.append(points[loop].mean(axis=0))
        lids += [(q, p, center) for p, q in zip(loop, loop[1:] + loop[:1])]
    if not lids:
        return points, triangles, 0
    return np.vstack([points, middles]), np.vstack([triangles, lids]), len(middles)


class Loose:
    """Triangles that don't enclose anything. They can be looked at and measured, no more."""

    def __init__(self, points: np.ndarray, triangles: np.ndarray):
        self.points, self.triangles = points, triangles

    def bounding_box(self) -> tuple:
        return (*self.points.min(axis=0), *self.points.max(axis=0))

    def transform(self, matrix) -> "Loose":
        m = np.asarray(matrix)
        return Loose(self.points @ m[:, :3].T + m[:, 3], self.triangles[:, [0, 2, 1]] if np.linalg.det(m[:, :3]) < 0 else self.triangles)

    def rims(self) -> int:
        return len(meeting(self.triangles)[1])


class MeshBody(Shape):
    exact, kind = False, "mesh"

    @classmethod
    def of(cls, points: np.ndarray, triangles: np.ndarray) -> tuple["MeshBody", int]:
        """A body from a file's triangles, and how many holes in its surface had to be closed."""
        points, triangles = tidy(points, triangles)
        if not len(triangles):
            raise DesignError("this file has no triangles in it")
        if made := _solid(points, triangles):
            return cls(made), 0
        try:  # points that should be the same can differ in their last digit
            return cls(Manifold(Mesh64(points, triangles.astype(np.uint64)).merge(float(np.ptp(points, axis=0).max()) * 1e-6))), 0
        except ManifoldError:
            pass
        more, lids, count = close(points, triangles)
        if count and (made := _solid(more, lids)):
            return cls(made), count
        return cls(Loose(points, triangles)), 0

    @classmethod
    def from_exact(cls, shape: Shape, tolerance: float = .01, angle: float = .2) -> "MeshBody":
        """Triangles for an exact shape, fine enough that nobody can print the difference unless told otherwise."""
        tessellate(shape.raw.wrapped, tolerance, angle)
        points, triangles, _ = collect(shape.raw.wrapped)
        first, number = weld(points, 1e-6)
        made = _solid(points[first], _whole(number[triangles]))
        if made is None:
            raise DesignError("this shape's surface is broken, so it can't be combined with a mesh")
        return cls(made, shape.anchors, shape.meta, shape.frame)

    @property
    def closed(self) -> bool:
        return isinstance(self.raw, Manifold)

    def solid(self) -> Manifold:
        if not self.closed:
            raise DesignError(f"this mesh isn't closed ({self.raw.rims()} open edges), so it can't be cut or joined",
                              "repair it in a slicer or mesh program and import it again; as it is, it can only be shown and measured")
        return self.raw

    def arrays(self) -> tuple[np.ndarray, np.ndarray]:
        if not self.closed:
            return self.raw.points, self.raw.triangles
        mesh = self.raw.to_mesh64()
        return np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts).astype(np.int64)

    # -- measuring ----------------------------------------------------------

    @property
    def extent(self) -> tuple[tuple, tuple]:
        if "_extent" not in self.__dict__:
            box = self.raw.bounding_box()
            self._extent = tuple(map(float, box[:3])), tuple(map(float, box[3:]))
        return self._extent

    @property
    def volume(self) -> float:
        return self.raw.volume() if self.closed else 0.0

    @property
    def pieces(self) -> int:
        if "_pieces" not in self.__dict__:
            self._pieces = len(self.raw.decompose()) if self.closed else 1
        return self._pieces

    @property
    def valid(self) -> bool:
        return self.closed

    def spans(self, point, direction) -> list[tuple[float, float]]:
        way = np.array(direction, float) / math.hypot(*direction)
        reach = 2 * math.dist(*self.extent) + math.dist(point, self.extent[0]) + 1
        start, spans, inside = np.array(point, float), [], None
        for hit in self.solid().ray_cast(tuple(start - way * reach), tuple(start + way * reach)):
            at = float((np.array(hit.position) - start) @ way)
            if np.array(hit.normal) @ way < 0:
                inside = at if inside is None else inside
            elif inside is not None:
                spans.append((round(inside, 5), round(at, 5)))
                inside = None
        return spans

    # -- moving and combining -------------------------------------------------

    def _moved(self, location) -> "MeshBody":
        from .mesh import matrix_of
        turn = lambda p: self._turn(location, p)
        frame = self.frame and tuple(map(turn, self.frame)) if not any(location.orientation) else None
        return MeshBody(self.raw.transform(matrix_of(location.wrapped.Transformation())), {k: turn(p) for k, p in self.anchors.items()}, self.meta, frame)

    def placed(self, matrix: np.ndarray) -> "MeshBody":
        """A copy moved, turned or scaled by a 3 x 4 matrix."""
        return MeshBody(self.raw.transform(matrix))

    def _mirrored(self, axis: int, about) -> Manifold | Loose:
        matrix = np.hstack([np.eye(3), np.zeros((3, 1))])
        matrix[axis, axis], matrix[axis, 3] = -1, 2 * about[axis]
        return self.raw.transform(matrix)

    def _with(self, raw) -> "MeshBody":
        return MeshBody(raw, self.anchors, self.meta, self.frame)

    def _combine(self, others, how) -> Manifold:
        return Manifold.batch_boolean([self.solid(), *(meshed(o).solid() for o in others)], how)

    def add(self, *others) -> "MeshBody":
        return self._with(self._combine(others, OpType.Add)) if others else self

    def cut(self, *others) -> "MeshBody":
        if not others:
            return self
        raw = self._combine(others, OpType.Subtract)
        if raw.is_empty():
            raise DesignError("the cut removes the whole shape")
        if abs(raw.volume() - self.volume) < 1e-6:
            from .shapes import _missed
            _missed("cut")
        return self._with(raw)

    def __and__(self, other) -> "MeshBody":
        raw = self._combine([other], OpType.Intersect)
        if raw.is_empty():
            raise DesignError("these shapes don't overlap, so nothing is left")
        return self._with(raw)

    # -- what needs exact faces -------------------------------------------------

    def _edges(self, which):
        raise DesignError("this is an imported mesh, which has no edges to round", "add or cut exact shapes, or rebuild the part from its measurements")

    def hollow(self, wall: float, open="top"):
        raise DesignError("this is an imported mesh, which can't be hollowed", "cut a smaller shape out of it")

    # -- files --------------------------------------------------------------------

    def drawn(self, coarse: float = 1) -> Mesh:
        return shaded(*self.arrays())

    def stored(self) -> bytes:
        points, triangles = self.arrays()
        return np.array([len(points), len(triangles), self.closed], "<i8").tobytes() + points.astype("<f8").tobytes() + triangles.astype("<u4").tobytes()

    @classmethod
    def restored(cls, data: bytes) -> "MeshBody":
        count, corners, closed = np.frombuffer(data, "<i8", 3)
        points = np.frombuffer(data, "<f8", count * 3, 24).reshape(-1, 3)
        triangles = np.frombuffer(data, "<u4", corners * 3, 24 + count * 24).reshape(-1, 3).astype(np.int64)
        return cls((closed and _solid(points, triangles)) or Loose(points, triangles))


def _whole(triangles: np.ndarray) -> np.ndarray:
    return triangles[(triangles[:, 0] != triangles[:, 1]) & (triangles[:, 1] != triangles[:, 2]) & (triangles[:, 2] != triangles[:, 0])]


def meshed(thing, *fineness: float) -> MeshBody:
    """Anything solid, as triangles. fineness: how far they may be from an exact surface in mm, and how much they may bend."""
    shape = as_shape(thing)
    return shape if isinstance(shape, MeshBody) else MeshBody.from_exact(shape, *fineness)
