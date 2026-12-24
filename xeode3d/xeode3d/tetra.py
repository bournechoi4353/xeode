"""Filling a part with small tetrahedra, for a stress test.

gmsh does it. That is a program of its own under the GPL, so it is run, and never imported."""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .errors import DesignError
from .mesh import meeting
from .start import PYTHON

MOST = 45_000  # tetrahedra; more would take over 3 GB to calculate with
SHARP = np.cos(np.radians(40))  # an inner corner that bends more than this, without a fillet
FAILED = "very thin slivers and faces that almost touch often cause this; simplify the shape there"


def program() -> Path | None:
    """gmsh, if it is installed with this Python."""
    return next((p for folder in ("bin", "Scripts") if (p := Path(sys.prefix, folder, "gmsh")).is_file()), None)


WIDE = {15: 6, 1: 7, 2: 8, 4: 9}  # numbers in a line of the file, for a point, a line, a triangle and a tetrahedron


@dataclass
class Grid:
    points: np.ndarray  # n x 3
    cells: np.ndarray  # m x 4: the corners of each tetrahedron
    skin: np.ndarray  # k x 3: the triangles around it, facing outward
    surface: np.ndarray  # k: which surface of the shape each is on, by gmsh's number

    @classmethod
    def read(cls, text: str) -> "Grid":
        """From gmsh's file format 2.2, which is plain text."""
        between = lambda name: text[text.index(f"${name}\n") + len(name) + 2:text.index(f"$End{name}")].split("\n", 1)[1]
        nodes = np.array(between("Nodes").split(), float).reshape(-1, 4)
        rows, found, at = np.array(between("Elements").split(), np.int64), {}, 0
        while at < len(rows):
            kind, rest = int(rows[at + 1]), rows[at:]
            same = rest[:len(rest) // WIDE[kind] * WIDE[kind]].reshape(-1, WIDE[kind])
            other = np.flatnonzero(same[:, 1] != kind)
            same = same[:other[0]] if len(other) else same
            found.setdefault(kind, []).append(same)
            at += same.size
        if 4 not in found:
            raise DesignError("this part can't be filled with a mesh", FAILED)
        cells, outside = np.concatenate(found[4])[:, 5:], np.concatenate(found[2])
        used, cells = np.unique(cells, return_inverse=True)
        number = np.zeros(int(nodes[:, 0].max()) + 1, np.int64)
        number[nodes[:, 0].astype(np.int64)] = np.arange(len(nodes))
        points, cells = nodes[number[used], 1:], cells.reshape(-1, 4)
        side = points[cells[:, 1:]] - points[cells[:, :1]]
        turned = np.linalg.det(side) < 0
        cells[turned] = cells[turned][:, [0, 2, 1, 3]]
        # The skin is every side that only one tetrahedron has.
        sides = cells[:, [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]]].reshape(-1, 3)
        key = lambda t: (t := np.sort(t, axis=1))[:, 0] * len(used) ** 2 + t[:, 1] * len(used) + t[:, 2]
        keys, first, count = np.unique(key(sides), return_index=True, return_counts=True)
        keys, skin = keys[count == 1], sides[first[count == 1]]
        place = np.full(len(number), -1)
        place[used] = np.arange(len(used))
        known = outside[(place[outside[:, 5:]] >= 0).all(axis=1)]
        theirs = key(place[known[:, 5:]])
        order = np.argsort(theirs)
        spot = np.minimum(np.searchsorted(theirs[order], keys), len(order) - 1)
        surface = np.where(theirs[order][spot] == keys, known[order][spot, 4], 0)
        return cls(points, cells, skin, surface)

    @property
    def volume(self) -> float:
        return float(np.linalg.det(self.points[self.cells[:, 1:]] - self.points[self.cells[:, :1]]).sum() / 6)

    def outward(self) -> np.ndarray:
        """For each triangle of the skin, its normal, as long as twice its area."""
        a, b, c = (self.points[self.skin[:, i]] for i in range(3))
        return np.cross(b - a, c - a)

    def corners(self) -> np.ndarray:
        """Whether each point lies on a sharp inner corner."""
        pairs, _ = meeting(self.skin)
        one, two, ends = pairs[:, 0], pairs[:, 1], pairs[:, 2:]
        normal = self.outward()
        normal /= np.linalg.norm(normal, axis=1)[:, None]
        apex = self.skin[two].sum(axis=1) - ends.sum(axis=1)  # the corner of the second triangle that isn't on the edge
        above = np.einsum("ij,ij->i", self.points[apex] - self.points[ends[:, 0]], normal[one]) > 0
        bent = np.einsum("ij,ij->i", normal[one], normal[two]) < SHARP
        out = np.zeros(len(self.points), bool)
        out[ends[above & bent]] = True
        return out


def size_for(volume: float, area: float, count: int) -> float:
    """How large tetrahedra are, in mm, when about `count` of them fill a shape. The two factors were fitted to a dozen different parts."""
    low, high = 1e-3, volume + area
    for _ in range(60):
        middle = (low * high) ** .5
        low, high = (middle, high) if 2.3 * volume / middle ** 3 + 3.2 * area / middle ** 2 > count else (low, middle)
    return low


def _fill(folder: Path, size: float, around: int, spots=()) -> Grid | None:
    """Fill part.step with tetrahedra. around: how many go around a full circle. spots: (point, size there). None if that needs too many."""
    balls = [f"Field[{i}] = Ball; " + " ".join(f"Field[{i}].{k} = {v:.6g};" for k, v in {
        "XCenter": x, "YCenter": y, "ZCenter": z, "Radius": 2 * small, "Thickness": 3 * size, "VIn": small, "VOut": size}.items())
        for i, ((x, y, z), small) in enumerate(spots, 1)]
    if balls:
        last = len(balls) + 1
        balls.append(f"Field[{last}] = Min; Field[{last}].FieldsList = {{{', '.join(map(str, range(1, last)))}}}; Background Field = {last};")
    (folder / "part.geo").write_text("\n".join([
        'SetFactory("OpenCASCADE");', 'Geometry.OCCTargetUnit = "MM";', 'Merge "part.step";', f"Mesh.MeshSizeMax = {size:.6g};",
        f"Mesh.MeshSizeFromCurvature = {around};", "Mesh.MeshSizeExtendFromBoundary = 0;", *balls]) + "\n", encoding="utf-8")
    file = folder / "part.msh"
    file.unlink(missing_ok=True)
    try:
        # With one thread it makes the same mesh every time, so that the same question gets the same answer.
        done = subprocess.run([*PYTHON, str(program()), "part.geo", "-3", "-format", "msh2", "-nt", "1", "-v", "1", "-o", file.name],
                              cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
    except subprocess.TimeoutExpired:
        return None
    if done.returncode or not file.exists():
        raise DesignError("this part can't be filled with a mesh", FAILED)
    text = file.read_text(encoding="utf-8")
    if text.count("\n") > 3 * MOST:  # a line for each point, triangle and tetrahedron
        return None
    grid = Grid.read(text)
    return grid if len(grid.cells) <= MOST else None


def fill(folder: Path, volume: float, area: float, count: int, spots=()) -> tuple[Grid, float]:
    """The mesh, and the size of its largest tetrahedra. Shapes with much fine detail get a coarser one than asked for."""
    size = size_for(volume, area, count)
    for around, larger in ((12, 1), (10, 1.2), (8, 1.5), (6, 2)):
        if grid := _fill(folder, size * larger, around, [(p, min(s, size * larger)) for p, s in spots]):
            if abs(grid.volume / volume - 1) > .05:
                raise DesignError("this part can't be filled with a mesh", FAILED)
            return grid, size * larger
    raise DesignError("this part has too much fine detail for a stress test", "test a simpler version of it, without text, threads or small holes")


def matched(grid: Grid, mesh) -> np.ndarray:
    """The face of the design that each triangle of the skin lies on, or -1. mesh: the design's own, fine triangles.

    gmsh numbers the faces in the same order as a rule, so that guess is tried first. All corners must lie on the face."""
    from trimesh.triangles import closest_point
    count, reach = len(mesh.faces) - 1, float(np.linalg.norm(np.ptp(mesh.points, axis=0)))
    near = 2 * min(max(reach * .0005, .01), .2) + .001  # the two sets of triangles lie this close; see mesh.make

    def far(points: np.ndarray, face: int) -> float:
        some = mesh.points[mesh.triangles[mesh.faces[face]:mesh.faces[face + 1]]].astype(float)
        if not len(some):
            return np.inf
        each = np.repeat(points, len(some), axis=0)
        return float(np.linalg.norm(closest_point(np.tile(some, (len(points), 1, 1)), each) - each, axis=1).reshape(len(points), -1).min(axis=1).max())
    out = np.full(len(grid.skin), -1)
    for number in np.unique(grid.surface[grid.surface > 0]):
        mine = grid.surface == number
        points = grid.points[np.unique(grid.skin[mine])]
        some = points[np.unique([*points.argmin(axis=0), *points.argmax(axis=0), *np.linspace(0, len(points) - 1, 8).astype(int)])]
        if number <= count and far(some, number - 1) < near:
            out[mine] = number - 1
            continue
        best = min(range(count), key=lambda face: far(some, face))
        if far(some, best) < 3 * near:
            out[mine] = best
    return out
