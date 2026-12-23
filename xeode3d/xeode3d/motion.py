"""Moves each joint through its range, and finds what it runs into on the way.

While there is a gap between two parts, the next look is as far ahead as that allows, and STRIDE at most beyond it. So parts
that never meet take few looks, and nothing that is as thick as STRIDE with the other part is jumped over. What is round
takes the same room however far it turns, so its turning is left out. For anything else, the round room that it sweeps is
tried first."""
from __future__ import annotations

import math
import time
from functools import cached_property, partial

import numpy as np
from manifold3d import CrossSection

from .bodies import meshed
from .clash import SKIN, SPECK
from .errors import DesignError
from .imports import Reference
from .linkage import Link, Linkage, Locked, back

STRIDE = .5  # mm
MOST = 1440  # looks along one joint's way that are worked out ahead; more are taken between them where parts are close
TURN = 10  # degrees that a hinge turns at most between two of those
TOUCH = .05  # mm; parts this close hold together, unless a joint is between them
CLOSE = .5  # mm; passing something this closely is worth mentioning
ASKED = 24  # places where it is measured how closely two parts pass
REACH = 4  # mm; how far to look for the other part, since looking farther takes much longer
OFF = .03  # mm that a gap may be measured too large, since shapes are simplified for it
COARSE = 8  # looks; at first, only one of so many is taken, to find the parts that come near each other at all
LAYERS, SIDES = 60, 64  # of the round room that something sweeps
ROUND = .05  # mm; how much farther from the axis one corner of a circle may be than another
CIRCLE, CHORD = math.radians(15.1), .1  # a circle drawn with fewer corners than this angle gives is no circle, unless its sides are this close to it, in mm
CUTS = 200  # heights at which something is looked at to see if it is round
SECONDS = 80  # for all joints together
ALIKE = .002  # mm; teeth that differ by less than this are the same
BLOCK = 3000  # triangles; a body with more is cut into blocks, so that only those near something are looked at


class Solid:
    """One closed body of a part as triangles, where it is in the model. An import makes them when something comes near.

    circle and off: the angle between two corners of a circle, and how far they may be from the real surface, where a large file was drawn coarsely."""

    def __init__(self, part: str, low, high, make, circle: float = CIRCLE, off: float = 0):
        self.part, self.low, self.high, self._make, self.circle, self.off = part, np.array(low, float), np.array(high, float), make, max(circle, CIRCLE), off
        self.corners = np.array([[(self.low, self.high)[i >> k & 1][k] for k in range(3)] for i in range(8)])
        self._rungs: dict[bytes, tuple] = {}
        self._round: dict[bytes, bool] = {}

    @cached_property
    def raw(self):
        """None if the surface has holes, so that there is no telling what is inside."""
        return self._make()

    @cached_property
    def blocks(self) -> tuple[list, np.ndarray, np.ndarray]:
        """The body in blocks, with the corners of the box around each, and its lowest and highest corner."""
        found, left = [], [(self.raw, 7)]
        while left:
            body, more = left.pop()
            box = np.array(body.bounding_box()).reshape(2, 3)
            axis = int(np.argmax(box[1] - box[0]))
            if body.num_tri() <= BLOCK or not more or (box[1] - box[0])[axis] < 1:
                found.append((body, box))
            else:
                halves = body.split_by_plane([float(axis == k) for k in range(3)], float(box[:, axis].mean()))
                left += [(half, more - 1) for half in halves if not half.is_empty()]
        low, high = (np.array([box[i] for _, box in found]) for i in (0, 1))
        corners = np.array([[[(a, b)[i >> k & 1][k] for k in range(3)] for i in range(8)] for a, b in zip(low, high)])
        return [body for body, _ in found], corners, np.array([low, high])

    @cached_property
    def light(self):
        """With fewer triangles, for measuring gaps."""
        return self.raw.simplify(.01)

    @cached_property
    def corners3(self) -> np.ndarray:
        """The corners of its triangles, n x 3 x 3."""
        mesh = self.raw.to_mesh()
        return np.asarray(mesh.vert_properties, float)[:, :3][np.asarray(mesh.tri_verts)]

    def rings(self, axis: np.ndarray) -> tuple[np.ndarray, ...]:
        """See _rings."""
        key = axis.round(6).tobytes()
        if key not in self._rungs:
            self._rungs[key] = _rings(self, axis)
        return self._rungs[key]

    def round(self, axis: np.ndarray) -> bool:
        """Whether turning it around an axis changes nothing: at every height it is bounded by circles around the axis.
        axis: a 4 x 4 matrix that makes the axis Z."""
        key = axis.round(6).tobytes()
        if key not in self._round:
            self._round[key] = bool(self.raw) and self._faces_axis(axis) and self._circles(axis)
        return self._round[key]

    def _circles(self, axis: np.ndarray) -> bool:
        body, heights = self.raw.transform(axis[:3]), np.unique(np.round(self.corners3 @ axis[2, :3] + axis[2, 3], 3))
        if len(heights) > CUTS:
            heights = np.linspace(heights[0], heights[-1], CUTS)
        cut = lambda z: [np.asarray(c, float) for c in body.slice(float(z)).simplify(.002).to_polygons()]
        for low, high in zip(heights[:-1], heights[1:]):
            if high - low < .01:
                continue
            for at in cut((low + high) / 2):
                if np.ptp(at, axis=0).max() < ROUND:
                    continue  # a speck
                after, away = np.roll(at, -1, axis=0), np.linalg.norm(at, axis=1)
                turned = np.arctan2(at[:, 0] * after[:, 1] - at[:, 1] * after[:, 0], (at * after).sum(axis=1))
                widest = np.abs(turned).max()
                chord = away.max() * (1 - math.cos(widest / 2)) if widest > self.circle else 0
                if abs(turned.sum()) < math.pi:
                    return False
                if (np.ptp(away) > ROUND + self.off or chord > CHORD) and max(np.ptp(away) / (ROUND + self.off), chord / CHORD) > self._slant(cut, low, high):
                    return False
        return True

    @staticmethod
    def _slant(cut, low: float, high: float) -> float:
        """How much farther it is along a level to a slanting surface than straight to it. On one that is nearly flat, a circle can be off by a lot and still be close."""
        sizes = [sorted(np.linalg.norm(c, axis=1).mean() for c in cut(low + (high - low) * part)) for part in (.25, .75)]
        if len(sizes[0]) != len(sizes[1]):
            return 1
        return math.hypot(1, max((abs(a - b) for a, b in zip(*sizes)), default=0) / ((high - low) / 2))

    def _faces_axis(self, axis: np.ndarray) -> bool:
        """Whether no bit of its surface clearly faces to the side, seen from the axis. This is quick, and tells most of what isn't round."""
        middle = axis[:3, :3] @ (self.low + self.high) / 2 + axis[:3, 3]
        if np.hypot(*middle[:2]) > .1 * np.linalg.norm(self.high - self.low):
            return False
        t = self.corners3 @ axis[:3, :3].T + axis[:3, 3]
        out = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        at, size = t.mean(axis=1)[:, :2], np.linalg.norm(out, axis=1)
        away = np.linalg.norm(at, axis=1)
        real = (size > 1e-6) & (away > .01)
        aside = np.abs(out[real, 1] * at[real, 0] - out[real, 0] * at[real, 1])
        lean = aside / (size[real] * away[real])  # slivers can lean a lot and mean nothing
        return not ((lean > max(.15, math.sin(self.circle / 2))) & (lean * np.sqrt(size[real]) > CHORD + 4 * self.off)).any()


def _rings(p: Solid, axis: np.ndarray) -> tuple[np.ndarray, ...]:
    """For each triangle, from which to which height along an axis it goes, and from which to which distance to it. Then the
    heights between which the axis itself runs inside the body. axis: a 4 x 4 matrix that makes the axis Z."""
    t = p.corners3 @ axis[:3, :3].T + axis[:3, 3]
    flat, z = t[:, :, :2], t[:, :, 2]
    away = np.linalg.norm(flat, axis=2)
    near = away.min(axis=1)
    for i in range(3):
        a, along = flat[:, i], flat[:, (i + 1) % 3] - flat[:, i]
        part = np.clip(-(a * along).sum(axis=1) / np.maximum((along ** 2).sum(axis=1), 1e-30), 0, 1)
        near = np.minimum(near, np.linalg.norm(a + part[:, None] * along, axis=1))
    # Just beside the axis, so as not to run along an edge.
    a, b, c = (flat[:, i] - (1.3e-4, 2.1e-4) for i in range(3))
    cross = lambda u, v: u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
    ab, bc, ca = cross(a, b), cross(b, c), cross(c, a)
    inside = ((ab > 0) & (bc > 0) & (ca > 0)) | ((ab < 0) & (bc < 0) & (ca < 0))
    whole = ab + bc + ca
    through = np.sort((bc[inside] * z[inside, 0] + ca[inside] * z[inside, 1] + ab[inside] * z[inside, 2]) / whole[inside])
    return z.min(axis=1), z.max(axis=1), np.where(inside, 0, near), away.max(axis=1), through[:len(through) // 2 * 2].reshape(-1, 2)


def _room(p: Solid, axis: np.ndarray) -> Solid | None:
    """The round body that p sweeps when it turns around an axis, or a little more. axis: a 4 x 4 matrix that makes it Z."""
    if not p.raw:
        return None
    low, high, *_ = rings = p.rings(axis)
    edges = np.unique(np.round(np.concatenate([low, high]), 3))
    if len(edges) > LAYERS:
        edges = np.linspace(edges[0], edges[-1], LAYERS)
    edges[0], edges[-1] = low.min() - 1e-4, high.max() + 1e-4
    near, far = _covered(rings, edges)
    kind, wider = type(p.raw), 1 / math.cos(math.pi / SIDES)
    shapes = [[(a, low), (b * wider, low), (b * wider, high), (a, high)] for a, b, low, high in zip(near.tolist(), far.tolist(), edges.tolist(), edges[1:].tolist()) if b > a and high > low]
    body = CrossSection(shapes).revolve(SIDES).transform(back(axis)[:3])
    if body.is_empty():
        return None
    box = body.bounding_box()
    return Solid(p.part, box[:3], box[3:], lambda: body)


def _covered(rings: tuple, edges: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """From which to which distance to the axis a body reaches in each layer between these heights."""
    low, high, near, far, through = rings
    count = len(edges) - 1
    first, last = np.searchsorted(edges, low + 1e-6), np.searchsorted(edges, high - 1e-6)
    first = np.maximum(np.where(edges[np.minimum(first, count)] > low + 1e-5, first - 1, first), 0)
    keep = last > first
    first, last, near, far = first[keep], np.minimum(last[keep], count), near[keep], far[keep]
    levels = int(np.log2(count)) + 1
    inner, outer = np.full((levels, count), np.inf), np.full((levels, count), -np.inf)
    level = np.log2(np.maximum(last - first, 1)).astype(int)
    for start in (first, last - (1 << level)):
        np.minimum.at(inner, (level, start), near)
        np.maximum.at(outer, (level, start), far)
    for k in range(levels - 1, 0, -1):
        half = 1 << (k - 1)
        for table, best in ((inner, np.minimum), (outer, np.maximum)):
            table[k - 1] = best(table[k - 1], table[k])
            table[k - 1, half:] = best(table[k - 1, half:], table[k, :count - half])
    inner, outer = inner[0], outer[0]
    for a, b in through:
        inner[np.searchsorted(edges, a - 1e-6):np.searchsorted(edges, b - 1e-6)] = 0
    return inner, outer


def _swept_apart(p: Solid, q: Solid, axis_p: np.ndarray, axis_q: np.ndarray, room: float = 0) -> bool:
    """Whether p stays clear of q, by this much, however far it turns around an axis: they never have the same distance to it at the same height."""
    one, two = p.rings(axis_p), q.rings(axis_q)
    if room:
        one = one[0] - room, one[1] + room, np.maximum(one[2] - room, 0), one[3] + room, one[4] + np.array([-room, room]) if len(one[4]) else one[4]
    edges = np.unique(np.round(np.concatenate([one[0], one[1], two[0], two[1]]), 4))
    if len(edges) < 2:
        return False
    (a, b), (c, d) = _covered(one, edges), _covered(two, edges)
    meet = np.minimum(b, d) - np.maximum(a, c) > SKIN
    tall = np.diff(edges)
    run = 0.0
    for hit, height in zip(meet.tolist(), tall.tolist()):  # layers can be very thin, so add up those that follow each other
        run = run + height if hit else 0.0
        if run > SKIN:
            return False
    return True


def _one_axis(between: np.ndarray, rest: int) -> np.ndarray | None:
    """If all these motions only turn around one axis, a matrix that makes it Z, as seen where the first body moves."""
    turned = np.array([m @ back(between[rest]) for m in between])
    angles = np.arccos(np.clip((np.trace(turned[:, :3, :3], axis1=1, axis2=2) - 1) / 2, -1, 1))
    m = turned[int(np.argmin(np.abs(angles - 1.5)))]
    way = np.array([m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1]])
    if np.linalg.norm(way) < 1e-3:
        return None
    way /= np.linalg.norm(way)
    point = np.linalg.lstsq(np.eye(3) - m[:3, :3], m[:3, 3], rcond=1e-9)[0]
    for at in (point, point + 50 * way):
        if np.abs(turned[:, :3, :3] @ at + turned[:, :3, 3] - at).max() > 1e-6:
            return None
    return _upright(point, way)


def _turned(between: np.ndarray, axis: np.ndarray) -> np.ndarray:
    """How far these motions have turned around their one axis at each look, in radians, also beyond a whole turn."""
    step = between[1:, :3, :3] @ between[:-1, :3, :3].transpose(0, 2, 1)
    around = np.stack([step[:, 2, 1] - step[:, 1, 2], step[:, 0, 2] - step[:, 2, 0], step[:, 1, 0] - step[:, 0, 1]], axis=1) @ axis[2, :3] / 2
    return np.append(0, np.cumsum(np.arctan2(around, (np.trace(step, axis1=1, axis2=2) - 1) / 2)))


def _upright(origin, axis) -> np.ndarray:
    """The 4 x 4 matrix that makes this axis Z."""
    way = np.array(axis, float) / np.linalg.norm(axis)
    side = np.cross(way, (1, 0, 0) if abs(way[0]) < .9 else (0, 1, 0))
    side /= np.linalg.norm(side)
    out = np.eye(4)
    out[:3, :3] = side, np.cross(way, side), way
    out[:3, 3] = -out[:3, :3] @ np.array(origin, float)
    return out


def _within_reach(gear: Solid, frame: np.ndarray, teeth: int, other: Solid, theirs: np.ndarray) -> Solid | None:
    """The ring of a gear that another one can touch while both turn: not its bore or its hub, which needn't be alike all the
    way round. frame and theirs: the matrices that make their axes Z."""
    points = other.corners3.reshape(-1, 3) @ theirs[:3, :3].T + theirs[:3, 3]
    points = np.unique(np.column_stack([np.linalg.norm(points[:, :2], axis=1), points[:, 2]]).round(2), axis=0)
    turns = np.linspace(0, 2 * np.pi, 120, endpoint=False)
    around = np.stack([np.outer(points[:, 0], np.cos(turns)), np.outer(points[:, 0], np.sin(turns)), np.repeat(points[:, 1:], len(turns), axis=1)], axis=2)
    m = frame @ back(theirs)
    away = np.linalg.norm((around @ m[:3, :3].T + m[:3, 3])[..., :2], axis=2)
    near, far = float(away.min()) - .1, float(away.max()) + .1
    body = gear.raw.transform(frame[:3])
    low, high = body.bounding_box()[2] - 1, body.bounding_box()[5] + 1
    sides = teeth * math.ceil(120 / teeth)
    post = lambda r: type(body).cylinder(high - low, r, r, sides).translate((0, 0, low))
    if far < math.hypot(*np.abs(np.array(body.bounding_box())[[0, 1, 3, 4]].reshape(2, 2)).max(axis=0)):
        body ^= post(far / math.cos(math.pi / sides))
    if near > .2:
        body -= post(near)
    if body.is_empty():
        return None
    body = (body.simplify(ALIKE) if body.num_tri() > 30_000 else body).transform(back(frame)[:3])
    box = body.bounding_box()
    return Solid(gear.part, box[:3], box[3:], lambda: body)


def _all_teeth(solid: Solid, teeth: int, origin, axis) -> Solid | None:
    """A gear as large as itself in every place that it takes after some teeth. Holes are filled by that, so all teeth are alike."""
    step = Link("", "hinge", 0, 1, np.array(origin, float), np.array(axis, float), (0, 0))
    body, have = solid.raw, 1
    turned = body.transform(step.motion(360 / teeth)[:3])
    if body.volume() - (body ^ turned).volume() > ALIKE * body.surface_area():
        while have < teeth:
            more = min(have, teeth - have)
            body = (body + body.transform(step.motion(360 / teeth * more)[:3])).simplify(.002)
            have += more
        if body.volume() > 1.8 * solid.raw.volume():
            return None
    box = body.bounding_box()
    return Solid(solid.part, box[:3], box[3:], lambda: body)


def _backs(m: np.ndarray) -> np.ndarray:
    """The motions that undo these, as back() does for one."""
    out = np.tile(np.eye(4), (len(m), 1, 1))
    out[:, :3, :3] = m[:, :3, :3].transpose(0, 2, 1)
    out[:, :3, 3] = -np.einsum("kij,kj->ki", out[:, :3, :3], m[:, :3, 3])
    return out


class Way:
    """How one body moves, seen from another, at each look. rest: the look where they are as modelled."""

    def __init__(self, one: np.ndarray, two: np.ndarray, rest: int):
        self.between, self.rest = np.einsum("kij,kjl->kil", _backs(two), one), rest
        self.still = np.abs(self.between - self.between[0]).max() < 1e-9
        self._level: list | None = None

    @cached_property
    def axis(self) -> np.ndarray | None:
        return _one_axis(self.between, self.rest)

    def level(self, ways: np.ndarray) -> list[tuple]:
        """Those of these directions along which the one body never moves: each as the other sees it, as the one sees it, and how far on it is."""
        if self._level is None:
            seen, on = np.einsum("kij,ni->nkj", self.between[:, :3, :3], ways), np.einsum("ki,ni->nk", self.between[:, :3, 3], ways)
            held = (np.abs(seen - seen[:, :1]).max(axis=(1, 2)) < 1e-9) & (np.ptp(on, axis=1) < 1e-6)
            self._level = [(ways[n], seen[n, 0], on[n, 0]) for n in np.flatnonzero(held)]
        return self._level


def _over(p: Solid, q: Solid, level: list[tuple]) -> float:
    """How far apart two bodies always are along a direction in which they don't move against each other: a wheel that turns
    right above another one never gets into it."""
    best = -math.inf
    for theirs, ours, on in level:
        square = max(abs(theirs)) > 1 - 1e-9 and max(abs(ours)) > 1 - 1e-9  # then the boxes around them say it exactly
        for one, two in ((p.corners, q.corners), *(() if square or not p.raw or not q.raw else ((p.corners3.reshape(-1, 3), q.corners3.reshape(-1, 3)),))):
            a, b = one @ ours + on, two @ theirs
            best = max(best, a.min() - b.max(), b.min() - a.max())
    return best


def solids(part: str, shape) -> list[Solid]:
    if isinstance(shape, Reference):
        (low, high), error = shape.boxes(), shape.errors
        return [Solid(part, low[:, k], high[:, k], partial(lambda row: (body := shape.body(row)) and body.raw, row), 1.1 * float(shape.source.angle), float(error[k])) for k, row in enumerate(shape.rows)]
    body = meshed(shape)
    if not body.closed:
        return [Solid(part, *body.extent, lambda: None)]
    return [Solid(part, box[:3], box[3:], lambda one=one: one) for one in body.raw.decompose() for box in [one.bounding_box()]]


def touching(pieces: dict[str, list[Solid]]) -> set[frozenset]:
    """The pairs of parts that touch or overlap in the model."""
    found, names = set(), list(pieces)
    low = {n: np.min([s.low for s in pieces[n]], axis=0) for n in names}
    high = {n: np.max([s.high for s in pieces[n]], axis=0) for n in names}
    near = lambda la, ha, lb, hb: (la <= hb + TOUCH).all() and (lb <= ha + TOUCH).all()
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if near(low[a], high[a], low[b], high[b]) and any(near(p.low, p.high, q.low, q.high) and p.raw and q.raw and p.raw.min_gap(q.raw, 2 * TOUCH) <= TOUCH
                                                              for p in pieces[a] for q in pieces[b]):
                found.add(frozenset((a, b)))
    return found


def _shared(p: Solid, between: np.ndarray, q: Solid, gives=()) -> tuple[float, np.ndarray, np.ndarray] | None:
    """The volume that two bodies both fill, with p moved, and the box around the largest piece of it. Slivers and places that bend don't count."""
    found = []
    (ours, corners, _), (theirs, _, (low, high)) = p.blocks, q.blocks
    corners = corners @ between[:3, :3].T + between[:3, 3]
    near = (corners.min(axis=1)[:, None] <= high).all(axis=2) & (corners.max(axis=1)[:, None] >= low).all(axis=2)
    for i in np.flatnonzero(near.any(axis=1)):
        moved = ours[i].transform(between[:3])
        for j in np.flatnonzero(near[i]):
            both = moved ^ theirs[j]
            for piece in both.decompose() if not both.is_empty() else ():
                if 2 * piece.volume() > SKIN * piece.surface_area():
                    box = np.array(piece.bounding_box()).reshape(2, 3)
                    if not any((box[0] >= a).all() and (box[1] <= b).all() for a, b in gives):
                        found.append((piece.volume(), *box))
    if len(found) > 1 and len(ours) * len(theirs) > 1:
        found = _joined(found)
    volume = sum(f[0] for f in found)
    return (volume, *max(found, key=lambda f: f[0])[1:]) if volume > SPECK else None


def _joined(pieces: list[tuple]) -> list[tuple]:
    """Pieces whose boxes touch as one, since blocks may have cut what is one piece."""
    out: list[tuple] = []
    for piece in pieces:
        for other in [o for o in out if (o[1] <= piece[2] + 1e-6).all() and (piece[1] <= o[2] + 1e-6).all()]:
            out = [o for o in out if o is not other]
            piece = piece[0] + other[0], np.minimum(piece[1], other[1]), np.maximum(piece[2], other[2])
        out.append(piece)
    return out


class Run:
    """The way of one joint, and where all others are then. It ends where that joint or one that it takes along has its end.
    span: from where to where to go, whatever the ranges say. by: the joint that keeps this one from its whole range."""

    def __init__(self, links: Linkage, driver: int, held: dict[str, float], span: tuple[float, float] | None = None):
        self.links, self.driver, self.known = links, driver, {links.index(id): float(v) for id, v in held.items()}
        self.low, self.high, self._short = (*span, "") if span else links.span(driver)
        self.locked, self.by = False, self._short
        self.start = min(max(0.0, self.low), self.high)  # near how it was modelled, which any loop is sure to fit
        self.ends = {} if span else {i: l for i, l in enumerate(links.links) if i != driver and not l.endless}

    def state(self, value: float, guess: np.ndarray) -> np.ndarray:
        return self.links.settle(self.known | {self.driver: value}, guess)

    def _walk(self, values: np.ndarray) -> list[np.ndarray]:
        """The state of all joints at each of these places. It stops early where a loop locks or another joint is at its end."""
        out = []
        beyond = lambda i, v: max(self.ends[i].range[0] - v, v - self.ends[i].range[1], 0)
        for v in values:
            try:
                state = self.state(v, out[-1] if out else np.zeros(len(self.links.links)))
            except Locked:
                self.locked = True
                break
            # A range is often rounded, and a part may be modelled outside of it.
            if past := [i for i, l in self.ends.items() if beyond(i, state[i]) > max(.5, .02 * (l.range[1] - l.range[0])) + beyond(i, (out or [state])[0][i])]:
                self.by = self.links.named(past[0])
                break
            out.append(state)
        return out

    def places(self, count: int) -> tuple[np.ndarray, list[np.ndarray]]:
        """About `count` places along the way with the states there, the start among them, taken from there outward so that each is near the one before."""
        self.locked, self.by = False, self._short
        first = round((count - 1) * (self.start - self.low) / max(self.high - self.low, 1e-9))
        first = min(max(first, self.start > self.low), count - 1 - (self.start < self.high))
        values = np.append(np.linspace(self.low, self.start, first, endpoint=False), np.linspace(self.start, self.high, count - first))
        up, down = self._walk(values[first:]), self._walk(values[first::-1])
        return values[first - len(down) + 1:first + len(up)] if down else values[:0], [*down[:0:-1], *up]


class Mover:
    """A design whose joints can be moved."""

    def __init__(self, report: dict, shapes: dict, seconds: float = SECONDS, kept=None):
        self.report, self.pieces = report, {id: solids(id, shape) for id, shape in shapes.items()}
        over = {frozenset((o["a"], o["b"])) for o in report["overlaps"]}  # a fault, so it says nothing about what holds together
        self.touch = touching(self.pieces) - over
        self.allowed = {frozenset((p["id"], other)) for p in report["parts"] for other in p["touching"]}
        self.known = over  # the build tells of these already
        self.deadline = time.monotonic() + seconds
        self.rooms: dict[tuple[int, int], tuple[Solid, int]] = {}  # by solid and body: the room it sweeps, and what carries that
        self.links: Linkage | None = None  # once check() has worked it out
        self.kept, self.marks = kept, {p["id"]: p["hash"] for p in report["parts"]} if kept else {}  # see keeping.py

    def linkage(self, first: str = "") -> Linkage:
        return Linkage(self.report["parts"], self.report["joints"], self.touch | self.allowed, self.report["fastened"], first)

    def sweep(self, joint: str, held: dict[str, float] | None = None, span: tuple[float, float] | None = None) -> dict:
        """Move one joint as far as its range and those of the joints that it takes along allow, or through `span`. The others
        stay where the model has them, or as in `held`."""
        links, self.rooms = self.linkage(joint), {}
        run = Run(links, links.index(joint), held or {}, span)
        moving = links.links[run.driver]
        result = {"joint": joint, "kind": moving.kind, "range": [run.low, run.high], "cut": None, "out": sorted(links.out), "stuck": None, "moves": [], "with": {}, "hits": [], "close": None, "skipped": []}
        turning = [i for i, link in enumerate(links.links) if link.kind == "hinge"]
        turns = lambda states: np.abs(np.diff(np.array(states)[:, turning], axis=0)).sum(axis=0).max(initial=0)
        values, states = run.places(49)
        if len(states) < 2:
            return result | {"stuck": [run.start, run.start]}
        values, states = run.places(max(49, math.ceil(turns(states) / 30) + 1))
        ends = [self._corners(links, n) for n in range(links.count)]
        poses = np.array([links.poses(s) for s in states])
        far = max((self._travel(poses[:, n], ends[n]).sum() for n in range(links.count) if len(ends[n])), default=0)
        values, states = run.places(max(int(min(max(math.ceil(far / STRIDE), 24), MOST)), math.ceil(turns(states) / TURN)) + 1)
        poses = np.array([links.poses(s) for s in states])
        reached = [float(values[0]), float(values[-1])]
        if run.locked:
            result["stuck"] = reached
        elif run.by:
            result |= {"range": reached, "cut": [*moving.range, run.by]}
        moves = [n for n in range(links.count) if self._travel(poses[:, n], ends[n]).sum() > 1e-6]
        result["moves"] = [[id for id in links.parts(n) if id not in links.out] for n in moves]
        low, high = np.min(states, axis=0), np.max(states, axis=0)
        result["with"] = {link.id: [round(float(low[i]), 2) + 0.0, round(float(high[i]), 2) + 0.0] for i, link in enumerate(links.links) if i != run.driver and ":" not in link.id and high[i] - low[i] > 1e-6}
        at = lambda v, k: links.poses(run.state(v, states[k]))
        hits, close, skipped = [], None, set()  # skipped: two parts, and the one whose surface is broken, or "" if they overlap in the model
        geared = {frozenset((j["a"], j["b"])): j for j in self.report["joints"] if j["kind"] == "gears"}
        axes = np.unique(np.round([*np.eye(3), *(link.axis / np.linalg.norm(link.axis) for link in links.links)], 12), axis=0)
        for p, q, way, bodies, gives in self._pairs(links, poses, values, moves, skipped):
            pair = geared.get(frozenset((p.part, q.part)))
            if pair and self._run_well(p, q, pair, links, values, states, at):
                continue
            over = _over(p, q, way.level(axes))
            room = max(over, SKIN + 1e-6) if over > -SKIN / 2 else self._least(p, q, bodies, poses, way.rest, links, moves)
            if room > CLOSE:
                continue
            found = self._tight(p, q, way.between, values) if room > SKIN else self._meet(p, q, way, bodies, values, at, gives)
            if isinstance(found, list):
                hits += found
            elif found and "broken" in found:
                skipped.add((p.part, q.part, found["broken"]))
            elif found and (close is None or found["gap"] < close["gap"]):
                close = found
        hits = [h | {"along": links.along(h["a"])} for h in _merged(hits)]
        return result | {"hits": hits, "close": close, "skipped": sorted(map(list, skipped))}

    def check(self) -> dict:
        """Move every joint by itself, as a build does. What is wrong with a joint doesn't stop the build."""
        try:
            links = self.links = self.linkage()
        except DesignError as e:
            return {"motion": [{"joint": "", "problem": e.cause}], "linkage": None, "doubts": []}
        done = []
        for group in links.groups():
            joint = links.named(group[0])
            try:
                joint = self._leader(links, group)
                done.append(self.sweep(joint))
                done += self._short(links.links[group[0]], done[-1])
            except TimeoutError:
                done.append({"joint": joint, "problem": f"moving {joint} took too long to check"})
            except DesignError as e:
                done.append({"joint": joint, "problem": e.cause})
            except Exception as e:  # a check that fails mustn't take the design with it
                done.append({"joint": joint, "problem": f"moving {joint} couldn't be checked ({type(e).__name__})"})
        return {"motion": done, "linkage": links.plan(), "doubts": self.doubts(links)}

    def _leader(self, links: Linkage, group: list[int]) -> str:
        """The joint to move a group by. Among gears that is one with an end, or else the slowest, since a motor's range says
        nothing about the arm behind it. In a loop it is one that gets through its whole range: a crank does, but what it moves
        to and fro turns back halfway. If none does, it is one whose range was given, as that isn't what the loop allows."""
        ends = [not links.links[i].endless for i in range(len(links.links))]
        if not set(links.loops) & set(group):
            spans = {i: links.span(i) for i in group} if len(group) > 1 else {}  # of several with an end, the one that can't get there tells more
            return links.named(min(group, key=lambda i: (not ends[i], not spans[i][2], 0 if ends[i] else spans[i][1] - spans[i][0]) if spans else 0))
        tried, still = [], lambda i: 0 in (links.links[i].a, links.links[i].b)  # a crank turns on what stands still
        for i in sorted((i for i in group if ":" not in links.links[i].id), key=lambda i: (ends[i], not still(i))):
            run = Run(self.linkage(links.named(i)), i, {})
            values, _ = run.places(49)
            if len(values) and not run.locked and not run.by:
                return links.named(i)
            tried.append((not ends[i], 0 if ends[i] else -np.ptp(values) if len(values) else 0, i))
        return links.named(min(tried)[2] if tried else group[0])

    @staticmethod
    def _short(first: Link, test: dict) -> list[dict]:
        """The joint that was listed first, if a loop doesn't let it go as far as its range says, though another joint got through."""
        low, high = test["with"].get(first.id, first.range)
        if first.endless or test["cut"] or max(low - first.range[0], first.range[1] - high) <= max(.5, .02 * (first.range[1] - first.range[0])):
            return []
        return [test | {"joint": first.id, "kind": first.kind, "range": list(first.range), "stuck": [low, high], "with": {}, "hits": [], "close": None, "skipped": []}]

    def doubts(self, links: Linkage) -> list[dict]:
        """Parts that touch both sides of a joint, so that it isn't sure which side they belong to."""
        out = []
        for id, mine, other in links.unclear:
            between = [l for l in links.links if {l.a, l.b} == {links.body[id], links.body[other]}]
            if between and not any(self._round(id, l) for l in between):
                out.append({"part": id, "with": mine, "or": other})
        return out

    def _round(self, id: str, link) -> bool:
        """Whether turning a part on a hinge changes nothing, as for a pin."""
        if link.kind != "hinge" or not all(s.raw for s in self.pieces[id]):
            return False
        whole = sum((s.raw for s in self.pieces[id][1:]), self.pieces[id][0].raw)
        return (whole ^ whole.transform(link.motion(37)[:3])).volume() > .97 * whole.volume()

    def _corners(self, links: Linkage, body: int) -> np.ndarray:
        found = [s.corners for id in links.parts(body) for s in self.pieces[id]]
        return np.concatenate(found) if found else np.zeros((0, 3))

    @staticmethod
    def _travel(poses: np.ndarray, corners: np.ndarray) -> np.ndarray:
        """How far the farthest of some points goes from each look to the next, in mm."""
        if not len(corners):
            return np.zeros(len(poses) - 1)
        at = np.einsum("kij,nj->kni", poses[:, :3, :3], corners) + poses[:, None, :3, 3]
        return np.linalg.norm(np.diff(at, axis=0), axis=2).max(axis=1)

    def _pairs(self, links: Linkage, poses: np.ndarray, values: np.ndarray, moves: list[int], skipped: set):
        """The pairs of solids that move against each other and come near each other, with how they do and the two bodies that
        carry them. The first is the one that moves, or that moves more freely."""
        rest = int(np.argmin(np.abs(values)))  # as modelled, or as near to it as the joint gets
        ways: dict[tuple[int, int], Way] = {}
        homes: dict[int, list[Solid]] = {}
        for id, pieces in self.pieces.items():
            for s in pieces if id not in links.out else ():
                homes.setdefault(self._home(s, links, moves), []).append(s)
        first = lambda id: (links.body[id] in moves, links.body[id])
        gives: dict[tuple[str, str], list] = {}
        for g in self.report["gives"]:
            gives.setdefault((g["a"], g["b"]), []).append((np.array(g["low"]) - .01, np.array(g["high"]) + .01))
        for i, j in [(i, j) for i in homes for j in homes if i < j]:
            way = Way(poses[:, j], poses[:, i], rest)
            if way.still:
                continue
            ways[j, i] = way
            some = way.between[np.unique(np.append(np.arange(0, len(values), COARSE), len(values) - 1))]
            others = homes[i]
            low, high = np.array([s.low for s in others]), np.array([s.high for s in others])
            for s in homes[j]:
                slack = CLOSE + COARSE / 2 * self._travel(way.between, s.corners).max(initial=0)
                corners = np.einsum("kij,nj->kni", some[:, :3, :3], s.corners) + some[:, None, :3, 3]
                beside = np.maximum(0, np.maximum(low - corners.max(axis=1)[:, None], corners.min(axis=1)[:, None] - high))
                for n in np.flatnonzero((np.linalg.norm(beside, axis=2) <= slack).any(axis=0)):
                    p, q, bodies = s, others[n], (j, i)
                    if first(p.part) < first(q.part):
                        p, q, bodies = q, p, (i, j)
                        if bodies not in ways:
                            ways[bodies] = Way(poses[:, i], poses[:, j], rest)
                    both = frozenset((p.part, q.part))
                    if len(both) < 2 or links.body[p.part] == links.body[q.part] or both in self.allowed:
                        continue
                    if both in self.known:
                        skipped.add((p.part, q.part, ""))
                        continue
                    yield p, q, ways[bodies], bodies, gives.get((p.part, q.part), [])

    @staticmethod
    def _home(s: Solid, links: Linkage, moves: list[int], body: int | None = None) -> int:
        """The body that says where a solid takes room. For one that is round about the hinge it turns on, that is what carries it."""
        body = links.body[s.part] if body is None else body
        while body and body in moves:
            i, start = next((i, start) for i, start, moved, _ in links.tree if moved == body)
            link = links.links[i]
            if link.kind != "hinge" or not s.round(_upright(link.origin, link.axis)):
                break
            body = start
        return body

    def _least(self, p: Solid, q: Solid, bodies: tuple[int, int], poses: np.ndarray, rest: int, links: Linkage, moves: list[int]) -> float:
        """The gap that is always left between the round rooms that two solids sweep on their own hinges, or a smaller number. 0 says nothing."""
        rooms, homes = [], []
        for s, body in zip((p, q), bodies):
            if (id(s), body) not in self.rooms:
                link = next((links.links[i] for i, _, moved, _ in links.tree if moved == body), None) if body in moves else None
                room = _room(s, _upright(link.origin, link.axis)) if link and link.kind == "hinge" else None
                self.rooms[id(s), body] = (room, self._home(room, links, moves, body)) if room else (s, body)
            room, home = self.rooms[id(s), body]
            rooms.append(room)
            homes.append(home)
        if homes == list(bodies) or not p.raw or not q.raw:
            return 0
        one, two = rooms
        way = Way(poses[:, homes[0]], poses[:, homes[1]], rest)
        gap = lambda k: one.light.transform(way.between[k][:3]).min_gap(two.light, REACH / 2) - OFF
        if way.still or way.axis is not None and (two.round(way.axis) or one.round(way.axis @ way.between[rest])):
            return gap(rest)
        if way.axis is not None:
            return next((room + 1e-6 for room in (CLOSE, SKIN) if _swept_apart(one, two, way.axis @ way.between[rest], way.axis, room)), 0)
        gone, k, least, over = np.append(0, np.cumsum(self._travel(way.between, one.corners))), 0, math.inf, 0.0
        while k < len(gone) and least - over / 2 > SKIN:
            room, here = gap(k), k
            least = min(least, max(room / 2, min(room, 2 * CLOSE)))
            k = max(k + 1, int(np.searchsorted(gone, gone[k] + room - least)))
            over = max(over, gone[min(k, len(gone) - 1)] - gone[here] - room + least)  # farther than that gap allows, so they may have been closer in between
        return least - over / 2

    def _meet(self, p: Solid, q: Solid, way: Way, bodies: tuple[int, int], values: np.ndarray, at, gives) -> list[dict] | dict | None:
        """Where p runs into q, seen from q, on the way up and on the way down. If it doesn't, how closely it passes, where that is close."""
        between, rest, axis = way.between, way.rest, way.axis
        apart = self._beside(p, q, between)
        if apart.min() > CLOSE:
            return None
        if not p.raw or not q.raw:
            return {"broken": (p if not p.raw else q).part}
        if axis is not None and (q.round(axis) or p.round(axis @ between[rest])):
            return None  # it stays as it is in the model
        if axis is not None and _swept_apart(p, q, axis @ between[rest], axis):
            if _swept_apart(p, q, axis @ between[rest], axis, CLOSE):
                return None
            return self._tight(p, q, between, values)
        gone, turned = np.append(0, np.cumsum(self._travel(between, p.corners))), None if axis is None else _turned(between, axis)

        def seen(value: float, look: int) -> np.ndarray:
            """Where p is, seen from q, at a place near this look."""
            poses = at(value, look)
            return back(poses[bodies[1]]) @ poses[bodies[0]]

        def walk(order: np.ndarray) -> dict | None:
            """Look at these places in turn, and say where p first runs into q."""
            if turned is not None and (again := np.flatnonzero(np.abs(turned[order] - turned[rest]) >= 2 * np.pi)).size:
                order = order[:again[0] + 1]  # after a whole turn, all of it would come again
            first, worst, last, clear, reach = None, (0, 0, None), 0, None, REACH / 2
            far, k, more = np.abs(gone[order] - gone[order[0]]), 0, 0.0  # more: how far it has gone on from look k, in mm
            while k < len(order):
                if time.monotonic() > self.deadline:
                    raise TimeoutError
                look, step = order[k], far[k + 1] - far[k] if k + 1 < len(order) else 0
                value = float(values[look] + (values[order[k + 1]] - values[look]) * more / step) if more else float(values[look])
                m, room = (seen(value, look), 0) if more else (between[look], apart[look])
                if room <= 0:
                    room = max(p.light.transform(m[:3]).min_gap(q.light, reach) - OFF, 0)
                    reach = min(max(2 * room, 2 * CLOSE), REACH)
                if room <= 0 and (found := _shared(p, m, q, gives)):
                    first, worst, last = first or (value, look, clear, found), max(worst, (found[0], value, found), key=lambda w: w[0]), value
                    k, more = max(k + 1, min(k + len(order) // 30, len(order) - 1)), 0  # it is stuck here anyway, so look less closely
                    continue
                clear, safe = value, far[k] + more + room  # nothing can happen before that
                if (after := int(np.searchsorted(far, safe + STRIDE, "right")) - 1) > k:
                    before = min(int(np.searchsorted(far, safe, "right")), after) - 1
                    clear = float(values[order[before]]) if before > k else value
                    k, more = after, 0
                elif more + room + STRIDE < step:  # looks are far apart here, so take one in between
                    more += room + STRIDE
                else:
                    k, more = k + 1, 0
            if not first:
                return None
            begin, look, clear, found = first
            for _ in range(6 if clear is not None else 0):  # find the place more exactly
                middle = (clear + begin) / 2
                both = _shared(p, seen(middle, look), q, gives)
                clear, begin, found = (clear, middle, both) if both else (middle, begin, found)
            r = lambda v, digits=1: [round(float(x), digits) + 0.0 for x in v]
            return {"a": p.part, "b": q.part, "from": begin, "to": last, "at": r((found[1] + found[2]) / 2),
                    "volume": round(worst[2][0], 2), "size": r(worst[2][2] - worst[2][1], 2), "worst": worst[1]}
        hits = [walk(np.arange(rest, len(values))), walk(np.arange(rest, -1, -1)) if rest else None]
        if hits[0] and hits[1] and hits[0]["from"] == hits[1]["from"]:  # they are in each other's way from the start
            hits = [max(hits, key=lambda h: h["volume"])]
        return [hit for hit in hits if hit] or self._tight(p, q, between, values)

    def _run_well(self, p: Solid, q: Solid, pair: dict, links: Linkage, values: np.ndarray, states: list, at) -> bool:
        """Whether two meshed gears turn past each other. All teeth do the same, so looking at one is enough."""
        if len(self.pieces[p.part]) + len(self.pieces[q.part]) > 2 or not p.raw or not q.raw or not pair["teeth"]:
            return False
        turning, other = links.meshes[pair["id"]][0], round(pair["teeth"] / abs(pair["ratio"]))
        rate = sum(way * (states[-1][i] - states[0][i]) for i, way in turning.items()) / max(values[-1] - values[0], 1e-9)
        if abs(rate) < 1e-9 or 360 / pair["teeth"] / abs(rate) > values[-1] - values[0]:
            return False
        one, two = (p, q) if p.part == pair["a"] else (q, p)
        rest = int(np.argmin(np.abs(values)))
        way = 1 if values[-1] - values[rest] >= values[rest] - values[0] else -1
        between = []
        for part in np.linspace(0, way * 360 / pair["teeth"] / abs(rate), 24, endpoint=False):
            poses = at(values[rest] + part, rest)
            between.append(back(poses[links.body[two.part]]) @ poses[links.body[one.part]])
        places = (pair["origin"], pair["axis"]), (pair["origin_b"], pair.get("axis_b") or pair["axis"])
        turn = lambda: self._turn(one, two, places, (pair["teeth"], other), between)
        if not self.kept:
            return turn()
        return self.kept.value("teeth", self.marks[one.part], self.marks[two.part], places, other, (np.round(between, 4) + 0.0).tobytes().hex(), make=turn)

    def _turn(self, one: Solid, two: Solid, places: tuple, teeth: tuple[int, int], between: list[np.ndarray]) -> bool:
        """Whether two gears are free of each other at each of these places of the first, seen from the second."""
        frames = [_upright(*place) for place in places]
        rims = _within_reach(one, frames[0], teeth[0], two, frames[1]), _within_reach(two, frames[1], teeth[1], one, frames[0])
        if None in rims:
            return False
        one, two = (_all_teeth(rim, count, *place) for rim, count, place in zip(rims, teeth, places))
        if not one or not two:
            return False
        for m in between:
            if time.monotonic() > self.deadline:
                raise TimeoutError
            if _shared(one, m, two):
                return False
        return True

    @staticmethod
    def _beside(p: Solid, q: Solid, between: np.ndarray) -> np.ndarray:
        """The distance between the boxes around p and q at each look."""
        corners = np.einsum("kij,nj->kni", between[:, :3, :3], p.corners) + between[:, None, :3, 3]
        return np.linalg.norm(np.maximum(0, np.maximum(q.low - corners.max(axis=1), corners.min(axis=1) - q.high)), axis=1)

    def _tight(self, p: Solid, q: Solid, between: np.ndarray, values: np.ndarray) -> dict | None:
        """How closely p passes q, if that is close, and closer than where they were modelled."""
        near = np.flatnonzero(self._beside(p, q, between) <= CLOSE)
        if not len(near):
            return None
        gap = lambda k: p.light.transform(between[k][:3]).min_gap(q.light, CLOSE)
        rest = gap(int(np.argmin(np.abs(values))))
        if rest <= TOUCH:
            return None
        found = min((gap(int(k)), int(k)) for k in near[np.unique(np.linspace(0, len(near) - 1, ASKED).astype(int))])
        return {"a": p.part, "b": q.part, "gap": round(found[0], 2), "value": float(values[found[1]])} if found[0] < min(CLOSE, rest - TOUCH) else None


def _merged(hits: list[dict]) -> list[dict]:
    """One line for each pair of parts and direction, the first to meet first."""
    best: dict[tuple, dict] = {}
    for h in hits:
        key = h["a"], h["b"], h["from"] < 0
        old = best.setdefault(key, h)
        early, big = min(old, h, key=lambda x: abs(x["from"])), max(old, h, key=lambda x: x["volume"])
        best[key] = early | {"to": max(old["to"], h["to"], key=abs), "volume": big["volume"], "size": big["size"], "worst": big["worst"]}
    return sorted(best.values(), key=lambda h: (abs(h["from"]), -h["volume"]))
