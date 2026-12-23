"""Says what a clicked face is, such as "hole, 4.2 mm across", in words that suit both a person and a model."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .mesh import Mesh

SIDES = (("right", (1, 0, 0)), ("left", (-1, 0, 0)), ("back", (0, 1, 0)), ("front", (0, -1, 0)), ("top", (0, 0, 1)), ("bottom", (0, 0, -1)))


def face_of(mesh: Mesh, triangle: int) -> int:
    """Which face a triangle belongs to."""
    if not 0 <= triangle < len(mesh.triangles):
        raise IndexError(triangle)
    return int(np.searchsorted(mesh.faces, triangle, side="right")) - 1


def _mm(value: float) -> str:
    return f"{round(float(value), 1 if value >= 10 else 2):.2f}".rstrip("0").rstrip(".")


def _circle(points: np.ndarray) -> tuple[np.ndarray, float, float]:
    """The circle nearest to points in a plane: its centre, its radius, and the largest miss."""
    middle = points.mean(axis=0)
    p = points - middle
    a = np.column_stack([2 * p, np.ones(len(p))])
    (x, y, c), *_ = np.linalg.lstsq(a, (p ** 2).sum(axis=1), rcond=None)
    radius = float(np.sqrt(max(c + x * x + y * y, 0)))
    miss = float(np.abs(np.hypot(p[:, 0] - x, p[:, 1] - y) - radius).max())
    return middle + (x, y), radius, miss


def _basis(axis: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Two directions across `axis`, level with the world where that is possible."""
    level = np.cross((0, 0, 1), axis)
    level = np.array((1.0, 0, 0)) if np.linalg.norm(level) < 1e-6 else level / np.linalg.norm(level)
    return level, np.cross(axis, level)


def describe(mesh: Mesh, face: int) -> dict:
    """`about` in words, with the numbers behind it."""
    if not 0 <= face < len(mesh.faces) - 1:
        raise IndexError(face)
    triangles = mesh.triangles[mesh.faces[face]:mesh.faces[face + 1]]
    if not len(triangles):
        return {"about": "face", "kind": "other"}
    corners = mesh.points[triangles].astype(float)
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(cross, axis=1)
    good = size > 1e-9
    if not good.any():
        return {"about": "face", "kind": "other"}
    normals, points = cross[good] / size[good][:, None], np.unique(corners.reshape(-1, 3), axis=0)
    whole = cross.sum(axis=0)
    mean = whole / np.linalg.norm(whole) if np.linalg.norm(whole) > 1e-9 else normals[0]
    if (normals @ mean > .9999).all():
        return _flat(points, mean, float(size.sum() / 2))
    # Around a cylinder every normal lies in one plane, and the direction across that plane is its axis.
    *_, turns = np.linalg.svd(normals * size[good][:, None], full_matrices=False)
    axis = turns[2]
    if np.abs(normals @ axis).max() < .02:
        return _round(points, corners[good], normals, axis)
    return {"about": "curved face", "kind": "curved"}


def _flat(points: np.ndarray, normal: np.ndarray, area: float) -> dict:
    side = next((name for name, way in SIDES if np.dot(way, normal) > .9999), "")
    level, up = _basis(normal)
    across, along = np.ptp(points @ level), np.ptp(points @ up)
    if side in ("top", "bottom"):
        across, along = np.ptp(points[:, 0]), np.ptp(points[:, 1])
    tilt = "" if side else f", {np.degrees(np.arccos(np.clip(abs(normal[2]), 0, 1))):.0f}° from level"
    return {"about": f"{side or 'sloped'} face{tilt}, flat, {_mm(across)} x {_mm(along)} mm", "kind": "flat", "side": side, "area": round(area, 2)}


@dataclass
class Tube:
    """A piece of a cylinder's wall."""
    axis: np.ndarray
    center: np.ndarray  # on the axis, at the middle of the piece
    radius: float
    inward: bool  # it faces its own axis, as the wall of a hole does
    sweep: float  # degrees around the axis
    length: float


def _tube(points, corners, normals, axis) -> Tube | None:
    level, up = _basis(axis)
    flat = np.column_stack([points @ level, points @ up])
    center, radius, miss = _circle(flat)
    if radius < 1e-6 or miss > max(radius * .03, .02):
        return None
    out = np.column_stack([corners.mean(axis=1) @ level, corners.mean(axis=1) @ up]) - center
    inward = float(np.median(np.einsum("ij,ij->i", out, np.column_stack([normals @ level, normals @ up])))) < 0
    angles = np.sort(np.arctan2(*(flat - center).T[::-1]))
    sweep = 360 - np.degrees(max(np.diff(angles).max(initial=0), angles[0] + 2 * np.pi - angles[-1]))
    along = points @ axis
    return Tube(axis, level * center[0] + up * center[1] + axis * (along.min() + along.max()) / 2, radius, inward, float(sweep), float(np.ptp(along)))


def _round(points, corners, normals, axis) -> dict:
    tube = _tube(points, corners, normals, axis)
    if not tube:
        return {"about": "curved face", "kind": "curved"}
    if tube.sweep < 200:
        return {"about": f"rounded {'inside corner' if tube.inward else 'edge'}, radius {_mm(tube.radius)} mm", "kind": "round", "radius": round(tube.radius, 3)}
    return _full(tube, tube.length)


def _full(tube: Tube, length: float) -> dict:
    return {"about": f"{'hole' if tube.inward else 'round face'}, {_mm(2 * tube.radius)} mm across, {_mm(length)} mm long", "kind": "hole" if tube.inward else "round",
            "diameter": round(2 * tube.radius, 3)}


def whole(mesh: Mesh, face: int) -> tuple[list[int], dict]:
    """A face with those that make one hole or pin with it, since CAD programs often split these into halves. And what that is, as `describe` tells it."""
    said = describe(mesh, face)
    if "radius" not in said or not (tube := _bore(mesh, face)):
        return [face], said
    away = mesh.points - tube.center
    away = np.linalg.norm(away - np.outer(away @ tube.axis, tube.axis), axis=1)
    on = (np.abs(away - tube.radius) < _off(tube))[mesh.triangles].all(axis=1)  # triangles with every corner on the same cylinder
    count = np.diff(mesh.faces.astype(np.int64))
    kept = np.bincount(np.repeat(np.arange(len(count)), count)[on], minlength=len(count)) == count
    mates = [(f, t) for f in np.flatnonzero(kept & (count > 0)).tolist() if (t := _bore(mesh, f)) and _together(tube, t)]
    if sum(t.sweep for _, t in mates) < 300:
        return [face], said
    ends = [t.center @ tube.axis + way * t.length / 2 for _, t in mates for way in (-1, 1)]
    return [f for f, _ in mates], _full(tube, max(ends) - min(ends))


# -- everything round, for the report about an imported file -----------------------

MOST_FACES = 20_000  # looking at more takes too long


def _bore(part: "Mesh", face: int) -> Tube | None:
    """The cylinder one face lies on."""
    corners = part.points[part.triangles[part.faces[face]:part.faces[face + 1]]].astype(float)
    if len(corners) < 4:
        return None
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(cross, axis=1)
    good = size > 1e-9
    if good.sum() < 4:
        return None
    normals = cross[good] / size[good][:, None]
    *_, turns = np.linalg.svd(normals * size[good][:, None], full_matrices=False)
    spread = np.linalg.svd(normals, compute_uv=False)
    if spread[1] < 1e-2 or np.abs(normals @ turns[2]).max() > .02:  # flat, or not a cylinder
        return None
    axis = turns[2] * (1 if turns[2][np.abs(turns[2]).argmax()] > 0 else -1)
    axis = np.round(axis, 6) + 0.0
    return _tube(np.unique(corners.reshape(-1, 3), axis=0), corners[good], normals, axis / np.linalg.norm(axis))


def _off(tube: Tube) -> float:
    """How far a point may be from where it should be on a cylinder, in mm."""
    return .005 + .001 * tube.radius


def _together(one: Tube, other: Tube) -> bool:
    """Whether two pieces of a cylinder's wall are of the same hole or pin."""
    apart = one.center - other.center
    return bool(one.inward == other.inward and abs(one.radius - other.radius) < _off(other) and one.axis @ other.axis > .9999
                and np.linalg.norm(apart - other.axis * (apart @ other.axis)) < .02 and abs(apart @ other.axis) < (one.length + other.length) / 2 - 1e-3)


def bores(mesh: Mesh) -> list[tuple[list[int], list[Tube]]]:
    """The faces that lie on one cylinder, for each cylinder. CAD programs often split a hole into two halves."""
    found: list[tuple[list[int], list[Tube]]] = []
    for face in np.flatnonzero(np.diff(mesh.faces.astype(np.int64)) >= 4).tolist():
        if not (tube := _bore(mesh, face)):
            continue
        for faces, group in found:
            if _together(tube, group[0]):
                faces.append(face)
                group.append(tube)
                break
        else:
            found.append(([face], [tube]))
    return found


def rounds(mesh: Mesh) -> tuple[list[dict], list[dict]]:
    """The holes and the round pins of a body. Each has d, length, axis and center; holes have `open`, the ends you can get in at."""
    if len(mesh.faces) - 1 > MOST_FACES:
        return [], []
    holes, pins = [], []
    free = _sight(mesh)
    for _, group in bores(mesh):
        if sum(t.sweep for t in group) < 300:
            continue
        axis = group[0].axis
        ends = [(t.center @ axis - t.length / 2, t.center @ axis + t.length / 2) for t in group]
        low, high = min(e[0] for e in ends), max(e[1] for e in ends)
        line = group[0].center - axis * (group[0].center @ axis)
        one = {"d": round(2 * group[0].radius, 3), "length": round(float(high - low), 3), "axis": [round(float(v), 4) + 0.0 for v in axis],
               "center": [round(float(v), 3) + 0.0 for v in line + axis * (low + high) / 2]}
        if not group[0].inward:
            pins.append(one)
        elif ways := [way for way, end in ((1, high), (-1, low)) if free(line + axis * (end + way * 1e-3), axis * way)]:
            holes.append(one | {"open": ways})
    return holes, pins


def _sight(mesh: Mesh):
    """A test for whether nothing is in the way from a point in a direction."""
    from vtkmodules.vtkCommonCore import mutable
    from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator

    from .picture import _surface
    locator = vtkStaticCellLocator()
    locator.SetDataSet(_surface(mesh))
    locator.BuildLocator()
    reach = float(np.linalg.norm(np.ptp(mesh.points, axis=0))) + 1
    t, where, inside, sub, cell = mutable(0.0), [0.0] * 3, [0.0] * 3, mutable(0), mutable(0)
    return lambda start, way: not locator.IntersectWithLine(start, start + way * reach, 1e-6, t, where, inside, sub, cell)
