"""Cuts a part into convex pieces, since the physics engine only collides shapes that bulge everywhere.

A part made of flat faces comes out exact. Round hollows get as many sides as it takes, and dents too small to matter are
filled, unless something else is near them."""
from __future__ import annotations

import time

import numpy as np
from manifold3d import Manifold

from .mesh import meeting

MOST = 40  # pieces of one part
MORE = 80  # and when something sits in one of its small holes
FILL = .02  # of a part's volume; a smaller dent is filled in, unless
OPEN = 8  # mm; it is wider than this, so that something could get in. Holes for screws are filled
FLAT = .02  # a corner that bends inward by less than this sine counts as flat
GENTLE = .65  # and by less than this, it is one of the many small ones around something round
TRIES = 12  # places to cut that are compared for each cut
THIN = .03  # mm; a film like this is left over where a cut follows a face, and is dropped
HEAVY = 30_000  # triangles; scans and the like, which have no flat faces to follow
SECONDS = 4  # for one part


def _gap(piece: Manifold) -> float:
    """The volume between a piece and the skin that would be stretched around it."""
    return max(0.0, piece.hull().volume() - piece.volume())


def _dent(piece: Manifold, whole: float, near: np.ndarray | None) -> tuple[float, np.ndarray]:
    """The largest hollow of a piece that matters: its volume, or 0 if there is none, and the box around it."""
    best, where, around = 0.0, np.zeros((2, 3)), np.array(piece.bounding_box()).reshape(2, 3)
    middle, size = around.mean(axis=0), np.maximum(np.ptp(around, axis=0), .1)
    # A bit smaller than the skin, or else films along the flat sides, thinner than a hair, join one hollow to the next.
    skin = piece.hull().translate(tuple(-middle)).scale(tuple(np.maximum(1 - .1 / size, .5))).translate(tuple(middle))
    for dent in (skin - piece).decompose() if _gap(piece) > 1e-6 * whole else ():
        box = np.array(dent.bounding_box()).reshape(2, 3)
        close = near is not None and (box[0] < near[1]).all() and (box[1] > near[0]).all() and 2 * dent.volume() > THIN * dent.surface_area()
        if dent.volume() > best and (close or dent.volume() > FILL * whole or np.sort(np.ptp(box, axis=0))[1] > OPEN):
            best, where = dent.volume(), box
    return best, where


def _planes(piece: Manifold, box: np.ndarray) -> list[tuple[float, np.ndarray, float]]:
    """Where a cut would help the hollow in this box: along the faces at corners that bend inward, and through those corners, halfway
    between the faces. Each is (how much corner it cuts, its normal, its place along that)."""
    mesh = piece.to_mesh64()
    points, triangles = np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts).astype(np.int64)
    pairs, _ = meeting(triangles)
    one, two, ends = pairs[:, 0], pairs[:, 1], pairs[:, 2:]
    a, b, c = (points[triangles[:, i]] for i in range(3))
    normal = np.cross(b - a, c - a)
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-12)[:, None]
    apex = triangles[two].sum(axis=1) - ends.sum(axis=1)
    away = points[apex] - points[ends[:, 0]]
    along = points[ends[:, 1]] - points[ends[:, 0]]
    bend = np.linalg.norm(np.cross(normal[one], normal[two]), axis=1)
    inward = (np.einsum("ij,ij->i", away, normal[one]) > 1e-9) & ((bend > FLAT) | (np.einsum("ij,ij->i", normal[one], normal[two]) < 0))
    center = (points[ends[:, 0]] + points[ends[:, 1]]) / 2
    inward &= ((center > box[0] - 1e-3) & (center < box[1] + 1e-3)).all(axis=1)
    if not inward.any():
        return []
    one, two, ends = one[inward], two[inward], ends[inward]
    weight = np.linalg.norm(along[inward], axis=1) * np.minimum(bend[inward], 1)
    middle = normal[one] + normal[two]
    across = np.cross(along[inward], middle)
    size = np.linalg.norm(across, axis=1)
    fine, gentle = size > 1e-9, bend[inward] < GENTLE
    found: list[tuple[float, np.ndarray, float]] = []
    for normals, where, heavy, most in (
            (np.vstack([normal[one], normal[two]]), np.append(ends[:, 0], ends[:, 0]), np.append(weight, weight), 2 * TRIES // 3),
            (across[fine] / size[fine][:, None], ends[fine, 0], (weight * np.where(gentle, 1.1, .4))[fine], TRIES // 3)):
        if not len(normals):
            continue
        first = np.abs(normals).argmax(axis=1)
        normals = normals * np.sign(normals[np.arange(len(normals)), first])[:, None]
        at = np.einsum("ij,ij->i", normals, points[where])
        keys, slot = np.unique(np.round(np.column_stack([normals * 200, at * 20])).astype(np.int64), axis=0, return_inverse=True)
        total = np.bincount(slot.ravel(), heavy)
        best = np.argsort(-total, kind="stable")
        strong = best[total[best] > .5 * total[best[0]]]  # around a round hole all are alike, so take some from all sides
        chosen = [*strong[np.unique(np.linspace(0, len(strong) - 1, most).astype(int))]] if len(strong) > most else best[:most]
        for k in chosen:
            i = int(np.flatnonzero(slot.ravel() == k)[0])
            found.append((float(total[k]), normals[i], float(at[i])))
    return found


def _cut(piece: Manifold, box: np.ndarray, until: float) -> list[Manifold]:
    """What is left after the best cut there is. The first cut of a tube or a tray doesn't bring it closer to its skin, but it makes the next ones do so."""
    now, best = _gap(piece), None
    split = lambda normal, at: [p for half in piece.split_by_plane(tuple(normal), at) if not half.is_empty() for p in half.decompose()]
    for corner, normal, at in _planes(piece, box):
        if time.monotonic() > until:
            break
        if len(halves := split(normal, at)) > 1:
            left = sum(map(_gap, halves))
            score = (left < .95 * now, -left if left < .95 * now else corner)
            if best is None or score > best[0]:
                best = score, halves
    if best:
        return best[1]
    i = int(np.ptp(box, axis=0).argmax())  # no corner to start from, so through the middle of the hollow
    return split(np.eye(3)[i], float(box[:, i].mean()))


def convex(body: Manifold, near: np.ndarray | None = None) -> list[np.ndarray]:
    """The corners of each convex piece. near: the lowest and highest corner of a box in which small hollows matter too."""
    whole, until, most = body.volume(), time.monotonic() + SECONDS, MOST if near is None else MORE
    size = float(np.ptp(np.array(body.bounding_box()).reshape(2, 3), axis=0).max())
    if body.num_tri() > HEAVY:
        body = body.simplify(size * .001)  # this tilts flat faces a little, and a cut can't follow those
    done, left = [], [(*_dent(p, whole, near), p) for p in body.decompose()]
    while left:
        left.sort(key=lambda g: g[0])
        dent, box, piece = left.pop()
        if not dent or len(done) + len(left) + 1 >= most or time.monotonic() > until or len(halves := _cut(piece, box, until)) < 2:
            done.append(piece)
        else:
            left += [(*_dent(p, whole, near), p) for p in halves if 2 * p.volume() > THIN * p.surface_area()]
    corners = [np.asarray(p.hull().to_mesh64().vert_properties)[:, :3] for p in done if p.volume() > 1e-4 * whole or len(done) == 1]
    return [c for c in corners if np.ptp(c, axis=0).min() > 1e-3]


def weight(body: Manifold) -> tuple[float, np.ndarray, np.ndarray]:
    """The volume, its middle, and how it resists turning about that middle (3 x 3, for a density of 1)."""
    mesh = body.to_mesh64()
    points, triangles = np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts).astype(np.int64)
    corners = points[triangles]
    volume = np.linalg.det(corners) / 6  # of the tetrahedron from the origin to each triangle
    whole = volume.sum()
    middle = (volume[:, None] * corners.sum(axis=1) / 4).sum(axis=0) / whole
    corners = corners - middle
    volume = np.linalg.det(corners) / 6
    both = corners.sum(axis=1)
    spread = (np.einsum("n,ni,nj->ij", volume, both, both) + np.einsum("n,nki,nkj->ij", volume, corners, corners)) / 20
    return float(whole), middle, np.trace(spread) * np.eye(3) - spread
