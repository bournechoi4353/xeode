"""Triangles for drawing. Points belong to one face each, so curved faces shade smoothly and corners stay sharp."""
from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np

SHARP = np.cos(np.radians(32))  # triangles that meet at more than this are on different faces
CREASE = np.cos(np.radians(20))  # and at more than this, the line between two faces is drawn


@dataclass
class Mesh:
    points: np.ndarray  # float32, n x 3
    triangles: np.ndarray  # uint32, n x 3
    faces: np.ndarray  # uint32; the first triangle of each face, then the total
    lines: np.ndarray  # float32, n x 6: straight pieces of the edges

    def data(self) -> bytes:
        """The format the viewer reads: four counts, then the arrays."""
        head = struct.pack("<4I", len(self.points), len(self.triangles), len(self.faces), len(self.lines))
        return head + b"".join(a.tobytes() for a in (self.points, self.triangles, self.faces, self.lines))

    @classmethod
    def load(cls, data: bytes) -> "Mesh":
        n, t, f, l = struct.unpack_from("<4I", data)
        at, out = 16, []
        for kind, shape in (("<f4", (n, 3)), ("<u4", (t, 3)), ("<u4", (f,)), ("<f4", (l, 6))):
            count = int(np.prod(shape))
            out.append(np.frombuffer(data, kind, count, at).reshape(shape))
            at += count * 4
        return cls(*out)

    @classmethod
    def join(cls, meshes: list["Mesh"]) -> "Mesh":
        points = np.cumsum([0] + [len(m.points) for m in meshes])
        triangles = np.cumsum([0] + [len(m.triangles) for m in meshes])
        return cls(_stack([m.points for m in meshes], 3, "<f4"), _stack([m.triangles + int(n) for m, n in zip(meshes, points)], 3, "<u4"),
                   np.concatenate([*(m.faces[:-1] + int(n) for m, n in zip(meshes, triangles)), triangles[-1:]]).astype("<u4"), _stack([m.lines for m in meshes], 6, "<f4"))

    def some(self, counts: np.ndarray, rows) -> "Mesh":
        """Some of the bodies this was joined from. counts: the points, triangles, faces and lines of each body."""
        at = np.vstack([np.zeros((1, 4), int), np.cumsum(counts, axis=0)])
        out = []
        for row in rows:
            (p, t, f, l), (p2, t2, f2, l2) = at[row], at[row + 1]
            out.append(Mesh(self.points[p:p2], self.triangles[t:t2] - np.uint32(p), np.append(self.faces[f:f2] - np.uint32(t), t2 - t).astype("<u4"), self.lines[l:l2]))
        return Mesh.join(out)

    def moved(self, matrix: np.ndarray) -> "Mesh":
        """A copy moved by a 3 x 4 matrix."""
        turn, by = matrix[:, :3], matrix[:, 3]
        triangles = self.triangles[:, [0, 2, 1]] if np.linalg.det(turn) < 0 else self.triangles
        return Mesh((self.points @ turn.T + by).astype("<f4"), triangles, self.faces, (self.lines.reshape(-1, 3) @ turn.T + by).reshape(-1, 6).astype("<f4"))


def _stack(parts: list, width: int, kind: str) -> np.ndarray:
    return np.concatenate(parts).astype(kind) if parts else np.zeros((0, width), kind)


def matrix_of(transformation) -> np.ndarray:
    return np.array([[transformation.Value(i, j) for j in range(1, 5)] for i in range(1, 4)])


@dataclass
class Surface:
    """The skin of a part under a load."""
    points: np.ndarray  # n x 3, before the load
    triangles: np.ndarray  # m x 3
    stress: np.ndarray  # n; von Mises, in N/mm2
    moved: np.ndarray  # n x 3, mm

    def data(self) -> bytes:
        """The format the viewer reads: two counts, then the arrays."""
        arrays = (self.points.astype("<f4"), self.triangles.astype("<u4"), self.stress.astype("<f4"), self.moved.astype("<f4"))
        return struct.pack("<2I", len(self.points), len(self.triangles)) + b"".join(a.tobytes() for a in arrays)

    @classmethod
    def load(cls, data: bytes) -> "Surface":
        n, t = struct.unpack_from("<2I", data)
        at, out = 8, []
        for kind, shape in (("<f4", (n, 3)), ("<u4", (t, 3)), ("<f4", (n,)), ("<f4", (n, 3))):
            count = int(np.prod(shape))
            out.append(np.frombuffer(data, kind, count, at).reshape(shape))
            at += count * 4
        return cls(*out)


# -- from exact shapes --------------------------------------------------------

def tessellate(wrapped, tolerance: float, angle: float) -> None:
    """Let the geometry kernel make triangles no farther than `tolerance` mm from the surface. They stay with the shape."""
    from nanocct.BRepMesh import BRepMesh_IncrementalMesh
    from nanocct.TopAbs import TopAbs_ShapeEnum
    solids = list(_each(wrapped, TopAbs_ShapeEnum.TopAbs_SOLID))
    # One at a time, since the kernel holds some 100 kB for each face until it is done with all it was given.
    for one in [*solids, *_each(wrapped, TopAbs_ShapeEnum.TopAbs_FACE, TopAbs_ShapeEnum.TopAbs_SOLID)] if len(solids) > 1 else [wrapped]:
        BRepMesh_IncrementalMesh(one, tolerance, False, angle, True)


def _each(wrapped, *kinds):
    """The parts of a shape that are of one kind, perhaps leaving out those inside another kind."""
    from nanocct.TopExp import TopExp_Explorer
    walk = TopExp_Explorer(wrapped, *kinds)
    while walk.More():
        yield walk.Current()
        walk.Next()


def collect(wrapped) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The points, the triangles, and the first triangle of each face, of a tessellated shape."""
    from nanocct.BRep import BRep_Tool
    from nanocct.TopAbs import TopAbs_Orientation, TopAbs_ShapeEnum
    from nanocct.TopExp import TopExp_Explorer
    from nanocct.TopLoc import TopLoc_Location
    from nanocct.TopoDS import Face
    points, triangles, starts, offset, count = [], [], [0], 0, 0
    walk = TopExp_Explorer(wrapped, TopAbs_ShapeEnum.TopAbs_FACE)
    while walk.More():
        face, location = Face(walk.Current()), TopLoc_Location()
        walk.Next()
        if (poly := BRep_Tool.Triangulation_s(face, location)) is not None:
            nodes, corners = np.array(poly.InternalNodes()), np.array(poly.InternalTriangles()) - 1 + offset
            if not location.IsIdentity():
                m = matrix_of(location.Transformation())
                nodes = nodes @ m[:, :3].T + m[:, 3]
            points.append(nodes)
            triangles.append(corners[:, [0, 2, 1]] if face.Orientation() == TopAbs_Orientation.TopAbs_REVERSED else corners)
            offset, count = offset + len(nodes), count + len(corners)
        starts.append(count)
    return _stack(points, 3, "f8"), _stack(triangles, 3, "i8"), np.array(starts)


def weld(points: np.ndarray, grain: float = 0) -> tuple[np.ndarray, np.ndarray]:
    """Points at the same place get the same number. Returns one index of a point for each number, and each point's number.

    grain: how close is the same place; 0 means exactly equal."""
    whole = np.round(points / grain).astype(np.int64) if grain else (points.astype(np.float64) + 0.0).view(np.int64).reshape(-1, 3)
    mixed = np.zeros(len(points), np.uint64)
    for column, factor in zip(whole.T.astype(np.uint64), (0x9E3779B97F4A7C15, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9)):
        mixed = (mixed ^ (column * np.uint64(factor)))
        mixed = (mixed ^ (mixed >> np.uint64(29))) * np.uint64(0xBF58476D1CE4E5B9)
    _, first, number = np.unique(mixed, return_index=True, return_inverse=True)
    return first, number


def _borders(points: np.ndarray, triangles: np.ndarray, starts: np.ndarray) -> np.ndarray:
    """The edges between faces. The seam of a cylinder has the same face on both sides, so it isn't one."""
    if not len(triangles):
        return np.zeros((0, 6))
    _, place = weld(points, 1e-5)
    face = np.repeat(np.repeat(np.arange(len(starts) - 1), np.diff(starts)), 3)
    a, b = triangles.ravel(), triangles[:, [1, 2, 0]].ravel()
    low, high = np.minimum(place[a], place[b]), np.maximum(place[a], place[b])
    pair = low * (int(place.max()) + 1) + high
    order = np.lexsort((pair, face))
    same = (np.diff(pair[order]) == 0) & (np.diff(face[order]) == 0)
    alone = order[~(np.append(same, False) | np.append(False, same))]
    alone = alone[low[alone] != high[alone]]
    keep = alone[np.unique(pair[alone], return_index=True)[1]]  # both faces have it, and it is drawn once
    return np.hstack([points[a[keep]], points[b[keep]]])


def make(raw, coarse: float = 1) -> Mesh:
    size = raw.bounding_box(optimal=False).diagonal
    tessellate(raw.wrapped, min(max(size * .0005, .01), .2) * coarse, .2 * coarse)
    return exact(*collect(raw.wrapped))


def exact(points: np.ndarray, triangles: np.ndarray, starts: np.ndarray) -> Mesh:
    return Mesh(points.astype("<f4"), triangles.astype("<u4"), starts.astype("<u4"), _borders(points, triangles, starts).astype("<f4"))


# -- from files that only hold triangles ----------------------------------------

def together(count: int, pairs: np.ndarray) -> np.ndarray:
    """Numbers things so that those linked by pairs share a number."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    return connected_components(coo_matrix((np.ones(len(pairs), bool), pairs.T), (count, count)), directed=False)[1]


def meeting(triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pairs of triangles that share an edge with that edge's points, as (n x 2, n x 2), and the edges that don't have exactly two (m x 2)."""
    a, b = triangles.ravel(), triangles[:, [1, 2, 0]].ravel()
    low, high = np.minimum(a, b).astype(np.int64), np.maximum(a, b).astype(np.int64)
    pair = low * (int(triangles.max(initial=0)) + 1) + high
    order = np.argsort(pair, kind="stable")
    _, first, count = np.unique(pair[order], return_index=True, return_counts=True)
    twos, others = first[count == 2], first[count != 2]
    owner, ends = order // 3, np.column_stack([low, high])
    return np.hstack([np.column_stack([owner[twos], owner[twos + 1]]), ends[order[twos]]]), ends[order[others]]


def shaded(points: np.ndarray, triangles: np.ndarray) -> Mesh:
    """Triangles from a file have no faces, so find them: flat areas, and curved ones that bend gently."""
    count = len(triangles)
    corners = points[triangles]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(cross, axis=1)
    normals = cross / np.maximum(size, 1e-300)[:, None]
    links, rims = meeting(triangles)
    one, two, ends = links[:, 0], links[:, 1], links[:, 2:]
    bend = np.einsum("ij,ij->i", normals[one], normals[two])
    bend[(size[one] < 1e-12) | (size[two] < 1e-12)] = 1  # a sliver without area belongs to its neighbours
    level = together(count, links[bend > np.cos(np.radians(.6)), :2])
    areas = np.bincount(level, size)
    mean = np.column_stack([np.bincount(level, cross[:, i]) for i in range(3)])
    mean /= np.maximum(np.linalg.norm(mean, axis=1), 1e-300)[:, None]
    lean = np.ones(len(areas))
    np.minimum.at(lean, level[size > 1e-12], np.einsum("ij,ij->i", normals, mean[level])[size > 1e-12])
    # The strips of a cylinder are flat too, but they bend gently into strips as large as themselves.
    beside, gentle = np.zeros(len(areas)), (bend > SHARP) & (level[one] != level[two])
    np.maximum.at(beside, level[one[gentle]], areas[level[two[gentle]]])
    np.maximum.at(beside, level[two[gentle]], areas[level[one[gentle]]])
    flat = ((areas > 3 * beside) & (lean > np.cos(np.radians(1.5))))[level]
    joined = (bend > SHARP) & ~flat[one] & ~flat[two] | (level[one] == level[two]) & flat[one]
    face = together(count, links[joined, :2])
    order = np.argsort(face, kind="stable")
    starts = np.append(np.unique(face[order], return_index=True)[1], count)
    # Points on the line between two faces are doubled, so that each face is shaded by itself.
    own = np.repeat(face, 3) * len(points) + triangles.ravel()
    used, number = np.unique(own, return_inverse=True)
    drawn = ends[(face[one] != face[two]) & (bend < CREASE)]
    drawn = np.concatenate([drawn, rims])
    return Mesh(points[used % len(points)].astype("<f4"), number.reshape(-1, 3)[order].astype("<u4"), starts.astype("<u4"),
                np.hstack([points[drawn[:, 0]], points[drawn[:, 1]]]).astype("<f4"))
