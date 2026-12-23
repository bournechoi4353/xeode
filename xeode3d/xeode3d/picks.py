"""Faces of a part by name, as a test names them: top, holes, hole:4.5, or a point on the face such as 10,0,25."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product

import numpy as np

from .errors import ProjectError
from .faces import SIDES, _bore, bores, describe, whole
from .mesh import Mesh
from .testing import number, point

REACH = .5  # mm; how far from a face a point may be
KEPT = 24  # holes of one size that a test remembers
HELP = "use top, bottom, left, right, front, back, holes, hole:DIAMETER, or a point on the face: x,y,z"


@dataclass
class Pick:
    faces: list[int]
    about: str  # what they are, in words
    flat: bool


def pick(mesh: Mesh, part: str, words: str) -> Pick:
    """words: one name, or several joined with +."""
    found = [_one(mesh, part, word.strip()) for word in words.split("+")]
    return Pick(sorted({f for p in found for f in p.faces}), " and ".join(p.about for p in found), all(p.flat for p in found))


def _one(mesh: Mesh, part: str, word: str) -> Pick:
    if word in dict(SIDES):
        return _side(mesh, part, word)
    kind, _, size = word.partition(":")
    try:
        if kind == "holes" and not size:
            return _holes(mesh, part, None)
        if kind == "hole" and size:
            return _holes(mesh, part, float(size))
        at = [float(v) for v in word.split(",")]
        if len(at) == 3 and np.isfinite(at).all():
            return _nearest(mesh, part, np.array(at))
    except ValueError:
        pass
    raise ProjectError(f"{word!r} doesn't name a face; {HELP}")


def _pick(mesh: Mesh, faces: list[int]) -> Pick:
    found = [describe(mesh, f) for f in faces]
    about = found[0]["about"] if len(found) == 1 else f"{len(found)} faces: {', '.join(dict.fromkeys(f['about'] for f in found))}"
    return Pick(faces, about, all(f["kind"] == "flat" for f in found))


def _side(mesh: Mesh, part: str, side: str) -> Pick:
    """The flat faces farthest out on one side."""
    way, found = np.array(dict(SIDES)[side]), {}
    for face in range(len(mesh.faces) - 1):
        if describe(mesh, face).get("side") == side:
            found[face] = float((mesh.points[mesh.triangles[mesh.faces[face]]] @ way).max())
    if not found:
        raise ProjectError(f"{part} has no flat face at its {side}; name a point on the face you mean instead: x,y,z")
    return _pick(mesh, [f for f, place in found.items() if place > max(found.values()) - .01])


def _holes(mesh: Mesh, part: str, size: float | None) -> Pick:
    found = [(faces, tubes[0].radius * 2) for faces, tubes in bores(mesh) if tubes[0].inward and sum(t.sweep for t in tubes) > 300]
    mine = [(faces, d) for faces, d in found if size is None or abs(d - size) < .05 + .01 * size]
    if not mine:
        sizes = sorted({round(d, 1) for _, d in found})
        raise ProjectError(f"{part} has no {'holes' if size is None else f'{number(size, 2)} mm hole'}" + (f"; its holes are {', '.join(number(d) for d in sizes)} mm" if sizes else ""))
    sizes = sorted({round(d, 2) for _, d in mine})
    return Pick([f for faces, _ in mine for f in faces], f"{len(mine)} hole{'s' * (len(mine) > 1)}, {', '.join(number(d, 2) for d in sizes)} mm across", False)


def named(mesh: Mesh, part: str, face: int) -> tuple[str, str]:
    """The word for a face that someone clicked, and the one for all holes like it where there are more.

    A side or the size of a hole still means the same after the design has changed, so these come before a point."""
    mine, said = whole(mesh, face)
    word = said.get("side") or (f"hole:{number(said['diameter'], 2)}" if said["kind"] == "hole" else "")
    found = pick(mesh, part, word).faces if word else []
    if found == mine:
        return word, ""
    corners = mesh.points[mesh.triangles[mesh.faces[face]:mesh.faces[face + 1]]].astype(float)
    size = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
    middle = np.average(corners.mean(axis=1), axis=0, weights=size)  # of the face, unless that is in a hole of it or off its curve
    if _away(corners, middle).min() > .005:
        middle = corners[size.argmax()].mean(axis=0)
    return ",".join(number(v, 2) for v in middle), word if said["kind"] == "hole" else ""


def _away(corners: np.ndarray, at: np.ndarray) -> np.ndarray:
    """How far a point is from each triangle."""
    from trimesh.triangles import closest_point
    return np.linalg.norm(closest_point(corners, np.tile(at, (len(corners), 1))) - at, axis=1)


def _nearest(mesh: Mesh, part: str, at: np.ndarray) -> Pick:
    away = _away(mesh.points[mesh.triangles].astype(float), at)
    starts = mesh.faces[:-1][np.diff(mesh.faces.astype(np.int64)) > 0].astype(np.int64)
    far = np.minimum.reduceat(away, starts)
    beside = [int(np.searchsorted(mesh.faces, starts[i], side="right")) - 1 for i in np.flatnonzero(far < far.min() + .01)]
    if far.min() > REACH:
        raise ProjectError(f"no face of {part} is at {point(at)}; the nearest is {number(far.min())} mm away, the {describe(mesh, beside[0])['about']}")
    mine, said = whole(mesh, beside[0])
    if not set(beside) <= set(mine):
        raise ProjectError(f"{point(at)} is where {', '.join(describe(mesh, f)['about'] for f in beside)} of {part} meet; name a point inside one of them")
    return Pick(mine, said["about"], said["kind"] == "flat")


# -- finding a face again after the part got other sizes ------------------------------

def remember(mesh: Mesh, part: str, word: str) -> dict:
    """What a saved test keeps about one of its faces: which way it looks, or where the hole is, how big it is and how big the part was. Words such as top need nothing."""
    if word in dict(SIDES) or word == "holes":
        return {}
    (face, *more), near = _one(mesh, part, word).faces, lambda values: [round(float(v), 3) + 0.0 for v in values]
    box = {"box": near((*mesh.points.min(axis=0), *mesh.points.max(axis=0)))}
    if (said := describe(mesh, face))["kind"] == "flat":
        return box | {"way": near(_looks(mesh, face)), "size": said["area"]}
    if not (tube := _bore(mesh, face)):
        return {}
    middles = [tubes[0].center for faces, tubes in bores(mesh) if not {face, *more}.isdisjoint(faces)] if word.startswith("hole:") else [tube.center]
    return box | {"axis": near(tube.axis), "middle": near(np.concatenate(middles[:KEPT])), "hollow": bool(tube.inward), "size": round(2 * tube.radius, 3)}


def again(mesh: Mesh, part: str, word: str, was: dict) -> str:
    """The word for the same face in the part as it is now. If it can't be told, the word stays as it is."""
    old, now = np.reshape(was["box"], (2, 3)), np.array((mesh.points.min(axis=0), mesh.points.max(axis=0)))
    grown = float(np.prod(np.maximum(np.ptp(now, axis=0), .01) / np.maximum(np.ptp(old, axis=0), .01)))
    fits = lambda size: max(size, .01) / max(was["size"], .01) < 3 * max(grown, 1) and max(was["size"], .01) / max(size, .01) < 3 * max(1 / grown, 1)  # else it is some other face
    if "middle" in was:
        return _bored(mesh, part, word, was, old, now, fits)
    if word.count(",") != 2:
        return word
    at, corners = np.array([float(v) for v in word.split(",")]), mesh.points[mesh.triangles].astype(float)
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    alike = corners[cross @ was["way"] > .999 * np.maximum(np.linalg.norm(cross, axis=1), 1e-9)]  # what looks the same way
    for spot in (at, *_moved(at, old, now)):
        if len(alike) and _away(alike, spot).min() <= REACH:
            try:
                face = _nearest(mesh, part, spot).faces[0]
                if _looks(mesh, face) @ was["way"] > .999 and fits(describe(mesh, face).get("area", 0)):
                    return word if spot is at else ",".join(number(v, 2) for v in spot)
            except ProjectError:  # it lies on an edge
                pass
    return word


def _bored(mesh: Mesh, part: str, word: str, was: dict, old: np.ndarray, now: np.ndarray, fits) -> str:
    """The same for holes or a round pin, which may have another diameter now."""
    mine = [(faces, tubes) for faces, tubes in bores(mesh) if tubes[0].inward == was["hollow"] and abs(tubes[0].axis @ was["axis"]) > .999 and fits(2 * tubes[0].radius)]

    def there(middle: np.ndarray) -> tuple[list[int], float] | None:
        for spot in (middle, *_moved(middle, old, now)):
            for faces, tubes in mine:
                off, axis = spot - tubes[0].center, tubes[0].axis
                if np.linalg.norm(off - axis * (off @ axis)) <= REACH and any(abs((spot - t.center) @ axis) <= t.length / 2 + REACH for t in tubes):
                    return faces, 2 * tubes[0].radius
        return None
    found = [hole for middle in np.reshape(was["middle"], (-1, 3)) if (hole := there(middle))]
    if not found:
        return word
    if word.startswith("hole:"):
        sizes = {number(d, 2) for _, d in found if abs(d - was["size"]) >= .05 + .01 * was["size"]}
        return "+".join([word] * any(abs(d - was["size"]) < .05 + .01 * was["size"] for _, d in found) + [f"hole:{d}" for d in sorted(sizes, key=float)])
    try:
        if not set(_one(mesh, part, word).faces).isdisjoint(found[0][0]):
            return word
    except ProjectError:  # the point isn't on it any more
        pass
    return named(mesh, part, found[0][0][0])[0]


def _moved(at: np.ndarray, old: np.ndarray, now: np.ndarray) -> list[np.ndarray]:
    """Where a point of a part may be now, the likeliest first: as far as before from the nearest side, from the middle, or from the other side."""
    ways = []
    for v, (low, high), (left, right) in zip(at, old.T, now.T):
        off = v - (low + high) / 2
        ways.append([(v - low, left + v - low), (high - v, right - high + v), (abs(off), (left + right) / 2 + off)])
    spots = sorted(product(*ways), key=lambda three: sum(abs(far) for far, _ in three))
    return [np.array(spot) for spot in dict.fromkeys(tuple(round(float(place), 3) for _, place in three) for three in spots)]


def _looks(mesh: Mesh, face: int) -> np.ndarray:
    """The direction that a face looks in, on average."""
    corners = mesh.points[mesh.triangles[mesh.faces[face]:mesh.faces[face + 1]]].astype(float)
    way = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]).sum(axis=0)
    return way / max(np.linalg.norm(way), 1e-9)


def names(mesh: Mesh) -> list[str]:
    """The faces that have a name, for someone who has to choose."""
    out = []
    for side, _ in SIDES:
        try:
            out.append(f"{side}: {_side(mesh, '', side).about}")
        except ProjectError:
            pass
    sizes: dict[str, int] = {}
    for _, tubes in bores(mesh):
        if tubes[0].inward and sum(t.sweep for t in tubes) > 300:
            size = number(tubes[0].radius * 2, 2)
            sizes[size] = sizes.get(size, 0) + 1
    return out + [f"hole:{size}: {count} of them" for size, count in sizes.items()]
