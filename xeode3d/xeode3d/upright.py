"""Which way up a part is best printed: little that hangs over, a wide foot, and not too tall.

The costs are rough and only there to compare one way with another."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

STEEP = np.cos(np.radians(44))  # a face that looks down by more than this needs something under it
FOOT = .2  # mm, one layer; what is this close to the plate is on it
SMALL = 100  # mm2; a ceiling smaller than this is mostly bridged
SIDES = {"left": (-1, 0, 0), "right": (1, 0, 0), "front": (0, -1, 0), "back": (0, 1, 0), "bottom": (0, 0, -1), "top": (0, 0, 1)}


@dataclass
class Way:
    """One way to print a part."""
    down: np.ndarray  # the direction in the design that points to the plate
    foot: float  # mm2 on the plate
    hangs: float  # mm2 that hangs over
    tall: float  # mm
    cost: float

    @property
    def turn(self) -> np.ndarray:
        """The rotation that brings it there."""
        return turned(self.down)

    @property
    def side(self) -> str:
        """The side that lies on the plate, or nothing if it is at a slant."""
        return next((name for name, way in SIDES.items() if np.dot(way, self.down) > .9999), "")


def turned(down) -> np.ndarray:
    """A rotation that makes this direction point down, turning the part as little as it can."""
    d = np.array(down, float) / np.linalg.norm(down)
    if d[2] < -1 + 1e-9:
        return np.eye(3)
    if d[2] > 1 - 1e-9:
        return np.diag([1., -1, -1])
    axis = np.cross(d, (0, 0, -1))
    sin, cos = np.linalg.norm(axis), -d[2]
    x, y, z = axis / sin
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + sin * k + (1 - cos) * k @ k


def _ways(points: np.ndarray) -> np.ndarray:
    """Directions worth trying: the axes, and the large flat sides of the hull, on which a part can stand."""
    from scipy.spatial import ConvexHull, QhullError
    tries = [np.array(list(SIDES.values()), float)]
    try:
        hull = ConvexHull(points)
    except QhullError:
        return tries[0]
    normals = hull.equations[:, :3]
    corners = points[hull.simplices]
    area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1) / 2
    _, group = np.unique(np.round(normals, 2), axis=0, return_inverse=True)
    total = np.bincount(group.ravel(), area)
    mean = np.column_stack([np.bincount(group.ravel(), normals[:, i] * area) for i in range(3)])
    best = np.argsort(-total)[:24]
    mean = mean[best] / np.linalg.norm(mean[best], axis=1)[:, None]
    fresh = (mean @ tries[0].T).max(axis=1) < np.cos(np.radians(.5))
    return np.vstack([*tries, mean[fresh]])


def ways(points: np.ndarray, triangles: np.ndarray, only=None) -> list[Way]:
    """The ways to print a body, the best one first. only: directions to choose from.

    points, triangles: a closed surface whose neighbours share their points."""
    corners = points[triangles]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(cross, axis=1)
    keep = size > 1e-9
    corners, triangles, normals, area = corners[keep], triangles[keep], cross[keep] / size[keep][:, None], size[keep] / 2
    volume = abs(np.einsum("ij,ij->", corners[:, 0], cross[keep])) / 6
    found = []
    for down in _ways(points) if only is None else np.array([np.array(d, float) / np.linalg.norm(d) for d in only]):
        up = -(points @ down)
        high = up[triangles] - up.min()
        tall = float(np.ptp(up))
        slope = normals @ down
        foot = (high.max(axis=1) < FOOT) & (slope > .97)
        hangs = (slope > STEEP) & ~foot
        ground = float(area[foot].sum())
        across, middle = area[hangs] * slope[hangs], high[hangs].mean(axis=1)
        cost = 4 * tall
        if hangs.any():
            whole, wide = _regions(points, triangles[hangs])
            each = np.bincount(whole, across)[whole]  # how large the ceiling is that a triangle belongs to
            cost += float((across * np.minimum(each / SMALL, 1) * np.clip((wide[whole] - 1) / 3, 0, 1) * (.25 * middle + 2)).sum())
        cost += 10 * max(.15 * volume / max(tall, .1) - ground, 0) + 100 * max(tall - 6 * ground ** .5, 0)
        straight = max(abs(down))
        cost *= 1 + .02 * (down[2] > -.9999) + .1 * (straight < .9999)  # when nothing else speaks for it, a part stays as it was drawn
        found.append(Way(down, ground, float(across.sum()), tall, cost))
    return sorted(found, key=lambda w: w.cost)


def lying(points: np.ndarray, triangles: np.ndarray) -> np.ndarray:
    """The direction in the design that points to the plate, for the triangles of a picture, whose neighbours don't share points."""
    from .bodies import tidy
    return ways(*tidy(points, triangles))[0].down


def _regions(points: np.ndarray, triangles: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A number for each triangle, the same for those that hang together, and how wide each of these regions is."""
    from .mesh import together
    count = len(points)
    label = together(count, np.vstack([triangles[:, [0, 1]], triangles[:, [1, 2]]]))[triangles[:, 0]]
    label = np.unique(label, return_inverse=True)[1]
    corners = points[triangles]
    area = np.bincount(label, np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1) / 2)
    edges = np.sort(np.vstack([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]]), axis=1)
    _, first, times = np.unique(edges[:, 0].astype(np.int64) * count + edges[:, 1], return_index=True, return_counts=True)
    rim = first[times == 1]  # an edge that only one triangle has is on the rim
    around = np.bincount(np.tile(label, 3)[rim], np.linalg.norm(points[edges[rim, 0]] - points[edges[rim, 1]], axis=1), len(area))
    return label, 2 * area / np.maximum(around, 1e-9)
