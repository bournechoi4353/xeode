"""How far each part can move along a line before it meets another one. It is found with many parallel lines through the parts."""
from __future__ import annotations

import numpy as np

from .mesh import Mesh, together, weld

FINE, COARSE = .15, 1.5  # mm; the distance between the lines, for the smallest and the largest parts
ACROSS = 24  # lines across the narrower side of a part
FAR = 1e9
RIM = .6  # mm; what is in the way by less than twice this can be pressed or snapped over


class Body:
    """One piece of a part."""

    def __init__(self, id: str, piece: int, points: np.ndarray, triangles: np.ndarray, rows: np.ndarray):
        self.id, self.piece, self.points, self.triangles = id, piece, points, triangles
        self.rows = rows  # which triangles of its part it is made of
        self.low, self.high = points.min(axis=0), points.max(axis=0)

    def drawn(self, whole: Mesh) -> Mesh:
        """This piece out of the mesh of its part."""
        ends = whole.lines.reshape(-1, 2, 3)
        near = ((ends > self.low - .01) & (ends < self.high + .01)).all(axis=(1, 2))
        return Mesh(whole.points, whole.triangles[self.rows], np.array([0, len(self.rows)], "<u4"), whole.lines[near])


def bodies(parts: list[dict], meshes: dict[str, Mesh]) -> list[Body]:
    """The pieces of all parts: a set of four screws is four bodies."""
    out = []
    for p in parts:
        first, number = weld(meshes[p["id"]].points, 1e-4)
        points, triangles = meshes[p["id"]].points.astype(float)[first], number[meshes[p["id"]].triangles]
        label = together(len(points), np.vstack([triangles[:, :2], triangles[:, 1:]]))[triangles[:, 0]]
        found = np.unique(label)
        if p["pieces"] < 2 or len(found) != p["pieces"]:  # a hollow part has two surfaces, but is one piece
            out.append(Body(p["id"], 0, points, triangles, np.arange(len(triangles))))
            continue
        for k, own in enumerate(found):
            rows = np.flatnonzero(label == own)
            used, corners = np.unique(triangles[rows], return_inverse=True)
            out.append(Body(p["id"], k, points[used], corners.reshape(-1, 3), rows))
    return out


def owners(bodies: list[Body], meshes: dict[str, Mesh]) -> dict[str, list[int]]:
    """For every part in several pieces: which piece each of its faces belongs to."""
    out = {}
    for body in bodies:
        if body.piece:
            faces = meshes[body.id].faces
            out.setdefault(body.id, np.zeros(len(faces) - 1, int))[np.searchsorted(faces, body.rows, side="right") - 1] = body.piece
    return {id: found.tolist() for id, found in out.items()}


def _rows(first: np.ndarray, count: np.ndarray):
    """For counts of 2 and 3 with firsts 7 and 4: 0 0 1 1 1, and 7 8 4 5 6."""
    which = np.repeat(np.arange(len(count)), count)
    return which, np.arange(len(which)) - np.repeat(np.cumsum(count) - count, count) + first[which]


def _crossings(points, triangles, start, cell: float, shape) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Where lines along Z go into and out of a closed surface: the line, the height, and 1 for in or -1 for out. The lines stand on a grid."""
    flat = (points[:, :2] - start) / cell
    a, b, c = (flat[triangles[:, k]] for k in range(3))
    turn = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    low, high = np.minimum(np.minimum(a, b), c), np.maximum(np.maximum(a, b), c)
    seen = (np.abs(turn) > 1e-12) & (high >= 0).all(axis=1) & (low <= np.array(shape) - 1).all(axis=1)
    triangles, a, b, c, turn, low, high = (v[seen] for v in (triangles, a, b, c, turn, low, high))
    first = np.maximum(np.ceil(low[:, 1]), 0).astype(int)
    t, row = _rows(first, np.maximum(np.minimum(np.floor(high[:, 1]), shape[1] - 1).astype(int) - first + 1, 0))
    left, right = np.full(len(t), np.inf), np.full(len(t), -np.inf)
    for u, v in ((a, b), (b, c), (c, a)):
        u, v = u[t], v[t]
        cross = (u[:, 1] < row) != (v[:, 1] < row)
        with np.errstate(divide="ignore", invalid="ignore"):
            x = u[:, 0] + (row - u[:, 1]) * (v[:, 0] - u[:, 0]) / (v[:, 1] - u[:, 1])
        left[cross], right[cross] = np.minimum(left, x)[cross], np.maximum(right, x)[cross]
    good = right >= left
    t, row, left, right = t[good], row[good], left[good], right[good]
    first = np.maximum(np.ceil(left), 0).astype(int)
    r, column = _rows(first, np.maximum(np.minimum(np.floor(right), shape[0] - 1).astype(int) - first + 1, 0))
    t, row = t[r], row[r]
    z, u, v = points[triangles, 2], column - a[t, 0], row - a[t, 1]
    s = (u * (c[t, 1] - a[t, 1]) - v * (c[t, 0] - a[t, 0])) / turn[t]
    w = (v * (b[t, 0] - a[t, 0]) - u * (b[t, 1] - a[t, 1])) / turn[t]
    height = np.clip(z[t, 0] + s * (z[t, 1] - z[t, 0]) + w * (z[t, 2] - z[t, 0]), z[t].min(axis=1), z[t].max(axis=1))
    return row * shape[0] + column, height, np.where(turn[t] < 0, 1, -1)


def _spans(points, triangles, start, cell, shape) -> np.ndarray:
    """What of each line is inside: line, from and to, in order."""
    line, z, way = _crossings(points, triangles, start, cell, shape)
    order = np.lexsort((-way, z, line))
    line, z, way = line[order], z[order], way[order]
    if not len(line):
        return np.zeros((0, 3))
    begins = np.flatnonzero(np.append(True, line[1:] != line[:-1]))
    whole = np.repeat(np.add.reduceat(way, begins) == 0, np.diff(np.append(begins, len(line))))  # a line along an edge can miss one side
    line, z, way = line[whole], z[whole], way[whole]
    depth = np.cumsum(way)
    ins, outs = np.flatnonzero((way > 0) & (depth == 1)), np.flatnonzero((way < 0) & (depth == 0))
    return np.column_stack([line[ins], z[ins], z[outs]])


def _meet(mine: np.ndarray, theirs: np.ndarray):
    """For every line that goes through both: the line, how far apart they are on it, whether theirs is above, and whether they fill the same space there."""
    none = np.zeros(0), np.zeros(0), np.zeros(0, bool), np.zeros(0, bool)
    if not len(mine) or not len(theirs):
        return none
    lines, start, count = np.unique(theirs[:, 0], return_index=True, return_counts=True)
    at = np.searchsorted(lines, mine[:, 0])
    at[at == len(lines)] = 0
    hit = lines[at] == mine[:, 0]
    mine, at = mine[hit], at[hit]
    which, there = _rows(start[at], count[at])
    a, b = mine[which, 1:], theirs[there, 1:]
    both = np.minimum(a[:, 1], b[:, 1]) - np.maximum(a[:, 0], b[:, 0])
    thin = np.minimum(a[:, 1] - a[:, 0], b[:, 1] - b[:, 0])
    return mine[which, 0], np.maximum(-both, 0), a.sum(axis=1) < b.sum(axis=1), both > np.minimum(.3 * thin, 1.5)


def _turned(axis) -> np.ndarray:
    """Rows of a rotation that brings an axis to Z."""
    z = np.array(axis, float) / np.linalg.norm(axis)
    x = np.cross(z, np.eye(3)[np.abs(z).argmin()])
    x /= np.linalg.norm(x)
    return np.array([x, np.cross(z, x), z])


class Reach:
    """The distances between bodies along X, Y and Z, all at once, and along any other axis when it is asked for."""

    def __init__(self, bodies: list[Body]):
        self.bodies, n = bodies, len(bodies)
        self.gap = np.full((3, n, n), FAR)  # gap[k, a, b]: how far a can go up along axis k before it meets b, or b down before it meets a
        self.inside = np.zeros((n, n), bool)  # whether two bodies fill the same space somewhere, as a press fit does
        low, high = np.array([b.low for b in bodies]), np.array([b.high for b in bodies])
        for k in range(3):
            flat = [(k + 1) % 3, (k + 2) % 3]
            points = [b.points[:, [*flat, k]] for b in bodies]
            size = np.clip((high - low)[:, flat].min(axis=1) / ACROSS, FINE, COARSE)
            over = (low[:, None, flat] <= high[None, :, flat]).all(axis=2)
            over &= over.T
            for a in np.argsort(size, kind="stable"):
                others = [b for b in np.flatnonzero(over[a]) if (size[b], b) > (size[a], a)]
                if not others:
                    continue
                start, shape = self._grid(low[a][flat], high[a][flat], size[a])
                mine = _spans(points[a], bodies[a].triangles, start, size[a], shape)
                for b in others:
                    _, gap, above, both = _meet(mine, _spans(points[b], bodies[b].triangles, start, size[a], shape))
                    self.gap[k, a, b] = gap[above & ~both].min(initial=FAR)
                    self.gap[k, b, a] = gap[~above & ~both].min(initial=FAR)
                    if both.any():
                        self.inside[a, b] = self.inside[b, a] = True

    @staticmethod
    def _grid(low, high, cell: float):
        start = low + cell * np.array([.4142, .3178])  # not along the edges of the part
        return start, tuple(np.maximum(np.ceil((high - start) / cell).astype(int), 1))

    def along(self, a: int, axis) -> tuple[np.ndarray, np.ndarray]:
        """How far one body can go along its own axis, and back along it, before it meets each of the others."""
        turn, up, down = _turned(axis), np.full(len(self.bodies), FAR), np.full(len(self.bodies), FAR)
        points = self.bodies[a].points @ turn.T
        low, high = points.min(axis=0)[:2], points.max(axis=0)[:2]
        cell = float(np.clip((high - low).min() / ACROSS, FINE, COARSE))
        start, shape = self._grid(low, high, cell)
        mine = _spans(points, self.bodies[a].triangles, start, cell, shape)
        for b, body in enumerate(self.bodies):
            theirs = body.points @ turn.T
            if b != a and (theirs.min(axis=0)[:2] <= high).all() and (theirs.max(axis=0)[:2] >= low).all():
                _, gap, above, both = _meet(mine, _spans(theirs, body.triangles, start, cell, shape))
                up[b], down[b] = gap[above & ~both].min(initial=FAR), gap[~above & ~both].min(initial=FAR)
        return up, down

    def crosses(self, a: int, point, way) -> bool:
        """Whether a line goes through a body."""
        turn = _turned(way)
        return len(_spans(self.bodies[a].points @ turn.T, self.bodies[a].triangles, (turn @ point)[:2] + [.0113, .0071], 1, (1, 1))) > 0

    def rim(self, a: int, b: int, way, need: float) -> bool:
        """Whether b is only a narrow edge in the way of a, as the hook of a snap or the groove of a clip."""
        turn = _turned(way)
        mine, theirs = self.bodies[a].points @ turn.T, self.bodies[b].points @ turn.T
        low, high = np.maximum(mine.min(axis=0), theirs.min(axis=0))[:2] - 1, np.minimum(mine.max(axis=0), theirs.max(axis=0))[:2] + 1
        cell = max(RIM / 3, float((high - low).max()) / 1200)
        start, shape = self._grid(low, high, cell)
        line, gap, above, both = _meet(_spans(mine, self.bodies[a].triangles, start, cell, shape), _spans(theirs, self.bodies[b].triangles, start, cell, shape))
        there = np.zeros(shape[0] * shape[1], bool)
        there[line[above & ~both & (gap < need)].astype(int)] = True
        from scipy.ndimage import distance_transform_edt
        return cell < 2 * RIM and float(distance_transform_edt(np.pad(there.reshape(shape[1], shape[0]), 1)).max()) * cell <= RIM + cell
