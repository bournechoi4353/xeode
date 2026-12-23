"""The round holes that a shape has already, so that screws can use them."""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

import build123d as bd
import numpy as np

from .errors import DesignError
from .shapes import At, as_shape, side_of

NEAR = .3  # mm that a screw may stand beside the middle of a hole and still count as going through it


@dataclass
class Hole:
    d: float
    start: np.ndarray  # its axis runs from here
    end: np.ndarray

    @property
    def way(self) -> np.ndarray:
        return (self.end - self.start) / np.linalg.norm(self.end - self.start)


def _round(face) -> tuple | None:
    """The axis of a face that is part of a round hole, and how much of the way around it goes."""
    axis = face.axis_of_rotation
    at, way = np.array(tuple(axis.position)), np.array(tuple(axis.direction))
    rim = [np.array(tuple(v)) for v in face.vertices()]
    along = [float((p - at) @ way) for p in rim]
    low, high = min(along), max(along)
    if high - low < 1e-3:
        return None
    out = rim[0] - at - way * along[0]
    if np.array(tuple(face.normal_at(tuple(rim[0])))) @ out > 0:
        return None  # a pin
    return at, way, low, high, face.area / (2 * math.pi * face.radius * (high - low))


def found(shape) -> list[Hole]:
    """Every round hole in a shape. One that goes through two walls counts as two."""
    shape = as_shape(shape)
    if "_holes" not in shape.__dict__:
        groups: dict[tuple, list] = {}
        for face in shape.raw.faces() if shape.exact else ():
            if face.geom_type == bd.GeomType.CYLINDER and (one := _round(face)):
                at, way, low, high, share = one
                if way[np.abs(way).argmax()] < 0:
                    way, low, high = -way, -high, -low
                foot = at - way * (at @ way)
                low, high = low + at @ way, high + at @ way
                key = (*np.round(foot, 2) + 0.0, *np.round(way, 3) + 0.0, round(face.radius, 3), round(low, 2), round(high, 2))
                groups.setdefault(key, []).append((foot, way, low, high, share, 2 * face.radius))
        shape._holes = [Hole(d, foot + way * low, foot + way * high) for group in groups.values() if sum(g[4] for g in group) > .9
                        for foot, way, low, high, _, d in group[:1]]
    return shape._holes


def width_at(shape, place, way) -> float:
    """How wide the round hole is that a line runs down, or 0. Of a hole and its counterbore, the narrower one."""
    place, way = np.asarray(place, float), np.asarray(way, float)
    apart = lambda h: np.linalg.norm(np.cross(place - h.start, way))
    return min((h.d for h in found(shape) if abs(h.way @ way) > .9999 and apart(h) < NEAR), default=0.0)


def through(shape, place, way) -> tuple[list[tuple[float, float]], float]:
    """Where a line runs through a shape, and how wide the hole is that it runs down. With a hole, what counts is the material around it."""
    shape = as_shape(shape)
    d = width_at(shape, place, way)
    if not d:
        return shape.spans(place, way), 0.0
    a, b = (np.roll(np.abs(np.round(way)), k) for k in (1, 2))
    around = [shape.spans(tuple(np.asarray(place) + (d / 2 + .3) * v), way) for v in (a, b, -a, -b)]
    common = Counter(tuple((round(s, 2), round(e, 2)) for s, e in one) for one in around if one).most_common(1)
    return ([list(one) for one in around if tuple((round(s, 2), round(e, 2)) for s, e in one) == common[0][0]][0] if common else []), d


def open_between(shape, place, way, low: float, high: float) -> bool:
    """Whether there is nothing in the way of a screw between two places on its line."""
    return not any(e > low + .01 and s < high - .01 for s, e in as_shape(shape).spans(place, way))


def holes(shape, side: str = "top", size=None, under=None, count: int | None = None) -> list[At]:
    """Where the round holes are that open on a side, as places for `at`, from left to right."""
    from .threads import thread
    shape, (axis, sign) = as_shape(shape), side_of(side)
    level = shape.bounds[sign > 0][axis]
    t = thread(size) if size else None
    places, wide = {}, {}
    for h in found(shape):
        if abs(h.way[axis]) < .9999 or t and not t.tap - .1 <= h.d <= 1.4 * t.d + .3:
            continue
        near = max((h.start, h.end), key=lambda p: sign * p[axis])
        way = np.zeros(3)
        way[axis] = -sign
        place = near.copy()
        place[axis] = level
        if abs(near[axis] - level) < .01 or open_between(shape, tuple(place), tuple(way), 0, abs(near[axis] - level)):
            key = tuple(np.round(np.delete(place, axis), 2))
            places[key], wide[key] = place, min(h.d, wide.get(key, math.inf))
    if not places:
        raise DesignError(f"there are no {'holes for ' + t.name if t else 'round holes'} open on the {side}", "check the side, or drill them with hole(...)")
    order = sorted(places)
    if under is not None:
        room = t.heads["socket"][0] / 2 if t else 0
        there = _covered(as_shape(under), axis, [(places[k], room or .9 * wide[k]) for k in order])
        order = [k for k, inside in zip(order, there) if inside]
        if not order:
            raise DesignError(f"none of the holes on the {side} is under {getattr(under, 'id', 'that shape')} with room for a screw head", "move it over the holes, or make it larger")
    if count and count < len(order):
        order = _spread(order, count)
    return [At(float(v) for v in places[k]) for k in order]


def _covered(shape, axis: int, spots: list[tuple[np.ndarray, float]]) -> list[bool]:
    """For each place and the room it needs around it: whether a shape is there, seen along an axis."""
    mesh = shape.drawn()
    corner = np.delete(np.asarray(mesh.points, float), axis, 1)[np.asarray(mesh.triangles, int)]
    first, one, two = corner[:, 0], corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0]
    area = one[:, 0] * two[:, 1] - one[:, 1] * two[:, 0]
    flat = np.abs(area) > 1e-9
    first, one, two, area = first[flat], one[flat], two[flat], area[flat]
    turns = np.linspace(0, 2 * math.pi, 12, endpoint=False)
    out = []
    for place, room in spots:
        rim = np.delete(place, axis) + room * np.column_stack([np.cos(turns), np.sin(turns)])
        d = rim[:, None] - first[None]
        u = (d[..., 0] * two[:, 1] - d[..., 1] * two[:, 0]) / area
        v = (one[:, 0] * d[..., 1] - one[:, 1] * d[..., 0]) / area
        out.append(bool(((u > -1e-6) & (v > -1e-6) & (u + v < 1 + 1e-6)).any(axis=1).all()))
    return out


def _spread(keys: list[tuple], count: int) -> list[tuple]:
    """Some of these places, as one would choose them for screws: evenly around a ring, or the corners first, then along the long sides."""
    p = np.array(keys)
    low, high = p.min(axis=0), p.max(axis=0)
    out = p - (low + high) / 2
    reach = np.linalg.norm(out, axis=1)
    if len(p) > 2 and np.ptp(reach) < .05 * reach.max():
        around = np.argsort(np.arctan2(out[:, 1], out[:, 0]))
        return sorted(keys[around[int(i * len(p) / count + .5) % len(p)]] for i in range(count))
    long = int((high - low).argmax())
    at = lambda along, across: low + (high - low) * (np.array([along, across]) if long == 0 else np.array([across, along]))
    if (high - low)[1 - long] < 1e-3 or count == 1:
        wanted = [at(s, .5) for s in (np.linspace(0, 1, count) if count > 1 else [.5])]
    elif count < 4:
        wanted = [at(0, 0), at(1, 1)] if count == 2 else [at(0, 0), at(1, 0), at(.5, 1)]
    else:
        wanted = [at(s, t) for s in np.linspace(0, 1, count // 2) for t in (0, 1)] + [at(.5, .5)] * (count % 2)
    left = list(range(len(p)))
    chosen = [left.pop(int(np.linalg.norm(p[left] - w, axis=1).argmin())) for w in wanted]
    return sorted(keys[i] for i in chosen)
