"""How a part bends under a load, and where the stress in it is highest.

One part, of one even material that gives in proportion to the load (linear elasticity). It is filled with tetrahedra, and
scikit-fem gives the shape functions. The equations are put together and solved here in two levels, which takes seconds
where a direct solver takes minutes."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from pathlib import Path

import numpy as np
import scipy.sparse as sparse
from scipy.sparse.linalg import LinearOperator, cg, splu
from scipy.spatial import cKDTree
from skfem import Basis, ElementTetP2, MeshTet

from .errors import DesignError
from .faces import bores
from .tetra import FAILED, Grid, fill, matched, size_for

COUNTS = 3_000, 6_000, 12_000, 24_000  # tetrahedra for each look, until the answer stays the same
STEADY = .02, .05  # how much of the bend and of the highest stress may still change then
FINE = .3, 1.0  # mm; how small they get where the stress is highest
SPOTS = 4  # places that get a finer mesh
ONE_WAY = .5  # this part of what a held hole does across its axis has to go one way, or its screw clamps the part more than it presses on it
ROUNDS = 4  # tries to find where the screws press

EDGES = np.array([(0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3)])  # of a tetrahedron, in scikit-fem's order


class Body:
    """A mesh that bends. Every tetrahedron has a node in each corner and in the middle of each edge."""

    def __init__(self, grid: Grid, stiffness: float, squeeze: float):
        self.grid = grid
        self.first, self.shear = stiffness * squeeze / ((1 + squeeze) * (1 - 2 * squeeze)), stiffness / (2 * (1 + squeeze))  # Lame's two numbers
        mesh = MeshTet(np.ascontiguousarray(grid.points.T), np.ascontiguousarray(grid.cells.T))
        basis = Basis(mesh, ElementTetP2(), intorder=2)
        self.nodes, self.count = basis.element_dofs.T.astype(np.int64), int(basis.N)
        self.slopes = lambda b: np.stack([b.basis[i][0].grad for i in range(10)])  # of each shape function: 10 x 3 x cells x places
        self.matrix = self._matrix(self.slopes(basis), basis.dx)
        ends = np.zeros((3, 4))
        ends[[0, 1, 2], [1, 2, 3]] = 1
        self.at_corners = self.slopes(Basis(mesh, ElementTetP2(), quadrature=(ends, np.full(4, 1 / 24))))
        middles, pairs = self.nodes[:, 4:].ravel(), self.nodes[:, EDGES].reshape(-1, 2)
        middles, once = np.unique(middles, return_index=True)
        self.middles = np.column_stack([middles, np.sort(pairs[once], axis=1)])  # node, and the two corners it is between

    def _matrix(self, slopes: np.ndarray, weight: np.ndarray) -> sparse.bsr_matrix:
        """The force on every node for a small move of every other: one 3 x 3 block for each pair that shares a tetrahedron."""
        pairs = (self.nodes[:, :, None] * self.count + self.nodes[:, None, :]).reshape(len(self.nodes), -1)
        keys, slot = np.unique(pairs, return_inverse=True)
        slot, blocks = slot.reshape(pairs.shape), np.zeros((len(keys), 3, 3))
        for some in np.array_split(np.arange(len(self.nodes)), len(self.nodes) // 6000 + 1):  # a few at a time, to need less memory
            part = slopes[:, :, some]
            both = np.einsum("iaeq,jbeq,eq->abeij", part, part, weight[some], optimize=True)
            trace = both[0, 0] + both[1, 1] + both[2, 2]
            for a, b in product(range(3), repeat=2):
                force = self.first * both[a, b] + self.shear * (both[b, a] + (trace if a == b else 0))
                blocks[:, a, b] += np.bincount(slot[some].ravel(), force.ravel(), len(keys))
        return sparse.bsr_matrix((blocks, keys % self.count, np.append(0, np.cumsum(np.bincount(keys // self.count, minlength=self.count)))), shape=(3 * self.count,) * 2)

    def on(self, triangles: np.ndarray) -> np.ndarray:
        """The nodes in the middles of the edges of some triangles of the skin, three for each."""
        width = len(self.grid.points)
        known = self.middles[:, 1] * width + self.middles[:, 2]
        order = np.argsort(known)
        ends = np.sort(triangles[:, [[0, 1], [1, 2], [2, 0]]], axis=2)
        return self.middles[order[np.searchsorted(known[order], ends[..., 0] * width + ends[..., 1])], 0]

    def load(self, triangles: np.ndarray, pull: np.ndarray) -> np.ndarray:
        """The force on every node when each of these triangles is pulled with so many newtons."""
        out = np.zeros((self.count, 3))
        np.add.at(out, self.on(triangles).ravel(), np.repeat(pull / 3, 3, axis=0))
        return out

    def solve(self, held: np.ndarray, force: np.ndarray) -> np.ndarray:
        """How far every node goes, in mm, when the triangles in `held` can't move."""
        fixed = np.zeros(self.count, bool)
        fixed[held], fixed[self.on(held)] = True, True
        free = np.flatnonzero(~fixed)
        near = np.zeros(self.count, np.int64)
        near[free] = np.arange(len(free))
        matrix = self.matrix.tocsr()[np.repeat(~fixed, 3)][:, np.repeat(~fixed, 3)].tobsr((3, 3))
        # The coarse level has only the corners. The middle of an edge goes the average of its two ends.
        corners = np.flatnonzero(~fixed[:len(self.grid.points)])
        spot = np.zeros(self.count, np.int64)
        spot[corners] = np.arange(len(corners))
        middles = self.middles[~fixed[self.middles[:, 0]]]
        rows = np.concatenate([near[corners], *(near[middles[ok, 0]] for ok in (~fixed[middles[:, 1]], ~fixed[middles[:, 2]]))])
        columns = np.concatenate([spot[corners], *(spot[middles[~fixed[middles[:, i]], i]] for i in (1, 2))])
        weights = np.append(np.ones(len(corners)), np.full(len(rows) - len(corners), .5))
        spread = sparse.kron(sparse.csr_matrix((weights, (rows, columns)), shape=(len(free), len(corners))), np.eye(3), format="csr")
        coarse = splu((spread.T @ matrix @ spread).tocsc(), permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0, options={"SymmetricMode": True})
        found, failed = cg(matrix, force[free].ravel(), rtol=1e-7, maxiter=400, M=_two_levels(matrix, spread, coarse))
        if failed or not np.isfinite(found).all():
            raise DesignError("the equations of this load can't be solved", "check that the held face really holds the part")
        out = np.zeros((self.count, 3))
        out[free] = found.reshape(-1, 3)
        return out

    def stress(self, moved: np.ndarray) -> np.ndarray:
        """The stress in every corner of the mesh, a 3 x 3 matrix in N/mm2, averaged over the tetrahedra around it."""
        slope = np.einsum("eia,ibev->evab", moved[self.nodes], self.at_corners, optimize=True)
        strain = (slope + slope.transpose(0, 1, 3, 2)) / 2
        stress = 2 * self.shear * strain + self.first * np.trace(strain, axis1=2, axis2=3)[..., None, None] * np.eye(3)
        cells, points = self.grid.cells, self.grid.points
        size = np.repeat(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]), 4)
        total = np.bincount(cells.ravel(), size, len(points))
        return np.stack([np.bincount(cells.ravel(), size * stress[..., a, b].ravel(), len(points)) / total for a, b in product(range(3), repeat=2)], axis=1).reshape(-1, 3, 3)


def _two_levels(matrix: sparse.bsr_matrix, spread: sparse.csr_matrix, coarse) -> LinearOperator:
    """A quick rough solution, for conjugate gradients to start each step from: smooth, solve for the corners alone, smooth again."""
    size = matrix.shape[0] // 3
    row = np.repeat(np.arange(size), np.diff(matrix.indptr))
    on = matrix.indices == row
    own = np.zeros((size, 3, 3))
    own[row[on]] = matrix.data[on]
    own = np.linalg.inv(own)
    each = lambda v: np.einsum("nab,nb->na", own, v.reshape(-1, 3)).ravel()
    v = np.random.default_rng(1).random(3 * size)
    for _ in range(12):
        v = each(matrix @ v)
        most = np.linalg.norm(v)
        v /= most
    middle, half = 1.1 * most * 7 / 12, 1.1 * most * 5 / 12  # Chebyshev steps for the upper five sixths of the spectrum

    def smooth(x, b):
        left = b if x is None else b - matrix @ x
        step = each(left) / middle
        x = step if x is None else x + step
        ahead = 1 / (2 * middle / half - half / middle)
        return x + ahead * half / middle * step + 2 * ahead / half * each(b - matrix @ x)

    def rough(b):
        x = smooth(None, b)
        x = x + spread @ coarse.solve(spread.T @ (b - matrix @ x))
        return smooth(x, b)
    return LinearOperator(matrix.shape, rough)


def mises(stress: np.ndarray) -> np.ndarray:
    """One number for stress in several directions at once, to compare with what the material holds (von Mises)."""
    even = stress - np.trace(stress, axis1=1, axis2=2)[:, None, None] / 3 * np.eye(3)
    return np.sqrt(1.5 * np.einsum("nab,nab->n", even, even))


# -- a test ------------------------------------------------------------------------

@dataclass
class Load:
    held: list[int]  # faces of the design that can't move
    pushed: list[tuple[list[int], tuple | float]]  # faces, and the force on them in N: a direction, or a number that pushes into them

    def on(self, body: Body, face: np.ndarray, holes: list, press: dict) -> tuple[np.ndarray, np.ndarray]:
        """The triangles that are held, and the force on every node. face: which one each triangle of the skin is on.
        press: which way its screw pushes the part, for held holes where it does. It is thinner than its hole, so it touches a third of it."""
        grid, force = body.grid, np.zeros((body.count, 3))
        fixed, outward = np.isin(face, self.held), grid.outward()
        area = np.linalg.norm(outward, axis=1)
        for i, way in press.items():
            fixed &= ~np.isin(face, holes[i][0]) | (-outward @ way > .5 * area)
        for faces, push in self.pushed:
            some = np.isin(face, faces)
            if not some.any() or not fixed.any():
                raise DesignError("the mesh lost a face that is held or pushed", FAILED)
            pull = (-push * outward if isinstance(push, (int, float)) else area[:, None] * np.array(push, float)) / area[some].sum()
            for hole, axis, _ in holes if isinstance(push, tuple | list) else ():
                if set(hole) <= set(faces):
                    mine = np.isin(face, hole)
                    pull[mine] = _pin(outward[mine], pull[mine].sum(axis=0), axis)
            force += body.load(grid.skin[some], pull[some])
        return grid.skin[fixed], force

    def press(self, body: Body, face: np.ndarray, holes: list, back: np.ndarray, known: dict) -> dict:
        """Which way the screw in each held hole pushes the part, where that is most of what it does. back: the force of what holds the part, on every node."""
        out = {}
        for i, (hole, axis, _) in enumerate(holes):
            if set(hole) <= set(self.held):
                skin = body.grid.skin[np.isin(face, hole)]
                mine = back[np.union1d(skin, body.on(skin))]
                mine = mine - np.outer(mine @ axis, axis)
                size = np.linalg.norm(whole := mine.sum(axis=0))
                if size > (0 if i in known else ONE_WAY) * np.linalg.norm(mine, axis=1).sum():
                    out[i] = whole / size
        return out


def _pin(outward: np.ndarray, push: np.ndarray, axis: np.ndarray) -> np.ndarray:
    """The force on each triangle of a hole. What pushes it across is round itself, so it presses on the half that is in its way, hardest in the middle."""
    area, along = np.linalg.norm(outward, axis=1), (push @ axis) * axis
    size = np.linalg.norm(across := push - along)
    if size < 1e-6 * np.linalg.norm(push):
        return area[:, None] / area.sum() * push
    lean = np.maximum(0, -outward @ across / size)
    press = -outward * (lean / area)[:, None]
    press *= size ** 2 / (press @ across).sum()
    return press + area[:, None] / area.sum() * along + lean[:, None] / lean.sum() * (across - press.sum(axis=0))


@dataclass
class Bent:
    """A part under a load. Everything is by the corners of its mesh.

    What holds a real part gives a little. Here it can't, and at the edge of such a hold the stress has no limit: the finer
    the mesh, the higher. So the stress just beside what is held says nothing about the part, and isn't counted."""
    grid: Grid
    size: float  # mm; the largest tetrahedra
    beside: np.ndarray  # whether it is held, or just beside what is
    moved: np.ndarray  # mm
    stress: np.ndarray  # N/mm2: a 3 x 3 matrix
    change: float = 0  # how much the last, finer mesh still changed the answer, as a part of 1

    def at_corner(self, i: int, reach: float = 1) -> bool:
        """Whether a point is on a sharp inner corner, or as good as."""
        corners = self.grid.points[self.grid.corners()]
        return bool((np.linalg.norm(corners - self.grid.points[i], axis=1) < reach).any())

    @property
    def mises(self) -> np.ndarray:
        """The von Mises stress, or 0 where it isn't counted."""
        return np.where(self.beside, 0, mises(self.stress))

    def pull(self, way) -> np.ndarray:
        """What splits printed layers that lie across one direction: how hard they are pulled apart, and pushed along each other. Makers
        only measure the pull they hold. Along each other they count as holding 1/sqrt(3) of it, which is so in any even material."""
        on = self.stress @ np.asarray(way, float)
        apart = on @ way
        along = np.maximum((on ** 2).sum(axis=1) - apart ** 2, 0)
        return np.where(self.beside, 0, np.sqrt(np.maximum(apart, 0) ** 2 + 3 * along))

    def most(self, up) -> list[float]:
        """The farthest that it bends, the highest stress, and the hardest pull on the layers where that matters."""
        pull, mises = self.pull(up).max(), self.mises.max()
        return [np.linalg.norm(self.moved, axis=1).max(), mises, max(pull, .3 * mises)]

    def spots(self, up) -> np.ndarray:
        """Where the stress is highest."""
        points = self.grid.points
        return points[sorted({*_highest(points, self.mises, 3 * self.size, SPOTS - 1), *_highest(points, self.pull(up), 3 * self.size, 1)})]


def _highest(points: np.ndarray, value: np.ndarray, apart: float, most: int) -> list[int]:
    """The points with the highest values that aren't close to one another."""
    left, out = value.copy(), []
    while len(out) < most and left.max(initial=0) > .6 * value.max():
        out.append(int(left.argmax()))
        left[np.linalg.norm(points - points[out[-1]], axis=1) < apart] = 0
    return out


def bend(folder: Path, volume: float, area: float, mesh, load: Load, stiffness: float, squeeze: float, up=(0, 0, 1)) -> Bent:
    """Load the part in part.step, with an even mesh first. Then again with a finer one, finest where the stress was highest, until the answer stays the same."""
    usual, found, press = size_for(volume, area, COUNTS[-1]), None, {}
    holes = [(faces, tubes[0].axis, 2 * tubes[0].radius) for faces, tubes in bores(mesh) if tubes[0].inward and sum(t.sweep for t in tubes) > 300]
    small = min(max(usual / 3, FINE[0]), FINE[1])  # the same each time: at a sharp corner, the stress goes up with every finer mesh
    for count in COUNTS:
        grid, size = fill(folder, volume, area, count, [(p, small) for p in found.spots(up)] if found else ())
        body = Body(grid, stiffness, squeeze)
        face = matched(grid, mesh)
        for _ in range(ROUNDS):
            held, force = load.on(body, face, holes, press)
            moved, before = body.solve(held, force), press
            press = load.press(body, face, holes, (body.matrix @ moved.ravel()).reshape(-1, 3) - force, before)
            if press.keys() == before.keys() and all(press[i] @ before[i] > .98 for i in press):
                break
        nodes, room = np.unique(held), np.full(len(grid.points), np.inf)
        for i in press:
            room[grid.skin[np.isin(face, holes[i][0])]] = .25 * holes[i][2]  # the highest stress is at the hole's side, .26 diameters from where the screw touches it
        away, near = cKDTree(grid.points[nodes]).query(grid.points)
        beside = away <= np.minimum(min(1.3 * usual, .1 * away.max()), room[nodes[near]])
        last, found = found, Bent(grid, size, beside, moved[:len(grid.points)], body.stress(moved))
        if last:
            bend, *others = (abs(float(new / max(old, 1e-30) - 1)) for old, new in zip(last.most(up), found.most(up)))
            found.change = max(bend, *others)
            if bend < STEADY[0] and max(others) < STEADY[1]:
                break
    return found
