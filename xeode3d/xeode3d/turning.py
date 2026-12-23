"""What someone should know about round parts that turn: whether holes were made in them to save weight, and whether their shafts turn them."""
from __future__ import annotations

import math

import numpy as np

from .motion import Mover, Solid, _upright

OPENING = 38  # mm2; smaller ones are holes for screws, up to M6
LOOKS = 24  # heights at which a bore is looked at


def _area(outline: np.ndarray) -> float:
    """Less than nothing for the outline of an opening."""
    x, y = outline.T
    return float(x @ np.roll(y, -1) - y @ np.roll(x, -1)) / 2


def _around(outline: np.ndarray) -> bool:
    """Whether an outline goes around the axis, which is at 0, 0."""
    after = np.roll(outline, -1, axis=0)
    turned = np.arctan2(outline[:, 0] * after[:, 1] - outline[:, 1] * after[:, 0], (outline * after).sum(axis=1)).sum()
    return abs(turned) > math.pi


def _even(outline: np.ndarray) -> float:
    """The least distance to the axis by the greatest: 1 for a circle, .87 for a hexagon, .71 for a square."""
    middles = (outline + np.roll(outline, 1, axis=0)) / 2
    return float(np.linalg.norm(middles, axis=1).min() / np.linalg.norm(outline, axis=1).max())


def plain(s: Solid, origin, axis) -> bool:
    """Whether a bore goes through something that is round at every height, so that nothing keeps it from slipping on its shaft:
    no key, no flat, no hole for a set screw or pin."""
    if not s.raw:
        return False
    body = s.light.transform(_upright(origin, axis)[:3])
    _, _, low, _, _, high = body.bounding_box()
    for z in np.linspace(low, high, LOOKS + 2)[1:-1]:
        outlines = [np.asarray(c) for c in body.slice(float(z)).to_polygons()]
        around = [c for c in outlines if _around(c)]
        if outlines and (len(around) % 2 or not around or _even(min(around, key=lambda c: abs(_area(c)))) < .97):
            return False  # solid there, open to one side, or not round
    return True


def riddled(mover: Mover) -> list[tuple[str, int]]:
    """Round parts that turn, that someone made lighter with a ring of openings, and how many each has."""
    if not mover.links:
        return []  # the check of the joints tells why
    ours, found = {p["id"] for p in mover.report["parts"] if not p["buy"]}, {}
    for link in mover.links.links:
        if link.kind != "hinge":
            continue
        axis = _upright(link.origin, link.axis)
        for id in ours & {i for body in (link.a, link.b) if body for i in mover.links.parts(body)}:
            if len(mover.pieces[id]) == 1 and mover.pieces[id][0].raw and (count := _openings(mover, mover.pieces[id][0], axis)):
                found[id] = count
    return sorted(found.items())


def _openings(mover: Mover, s: Solid, axis: np.ndarray) -> int:
    """How many equal openings go right through something round, in a ring around its axis, with nothing in them."""
    reach = np.linalg.norm((s.corners @ axis[:3, :3].T + axis[:3, 3])[:, :2], axis=1)
    if np.ptp(reach) > .1 * reach.max() or reach.max() < 12:
        return 0  # it isn't centred on this axis, or too small
    body = s.light.transform(axis[:3])
    outlines = [np.asarray(c) for c in body.project().to_polygons()]
    if _even(max(outlines, key=_area)) < .8:
        return 0  # not round: a square, or an arm
    found = [(-_area(c), c.mean(axis=0)) for c in outlines if _area(c) < -OPENING and not _around(c)]
    alike = lambda a, b: abs(a[0] - b[0]) < .05 * a[0] and abs(np.hypot(*a[1]) - np.hypot(*b[1])) < .5
    ring = max(([f for f in found if alike(one, f)] for one in found), key=len, default=[])
    if len(ring) < 3:
        return 0
    _, _, low, _, _, high = body.bounding_box()
    for other in (o for id, pieces in mover.pieces.items() if id != s.part for o in pieces):
        corners = other.corners @ axis[:3, :3].T + axis[:3, 3]
        a, b = corners.min(axis=0), corners.max(axis=0)
        if a[2] < high and b[2] > low and any((a[:2] < at).all() and (at < b[:2]).all() and (b - a)[:2].max() < 3 * math.sqrt(size) for size, at in ring):
            return 0  # a pin, a rubber bush or the like
    return len(ring)
