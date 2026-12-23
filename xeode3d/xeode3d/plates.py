"""Plates as in real machines: an outline that wraps around what is fastened to them, and pockets that take away weight and leave ribs."""
from __future__ import annotations

import math

import build123d as bd
import numpy as np

from .errors import DesignError
from .shapes import Shape, positive, side_of


def _wrapped(circles) -> list[int]:
    """Which circles a belt around all of them touches, in order."""
    from scipy.spatial import ConvexHull
    turns = np.linspace(0, 2 * math.pi, 180, endpoint=False)
    rim = np.array([(x + r * math.cos(a), y + r * math.sin(a)) for x, y, r in circles for a in turns])
    order = [int(i) // len(turns) for i in ConvexHull(rim).vertices]
    order = [c for i, c in enumerate(order) if c != order[i - 1]]
    return order or [0]


def plate(spots, h: float, waist: float = 0) -> Shape:
    """A flat plate that wraps around circles, like a belt around pulleys. spots: (x, y, diameter) for each. `at` of its holes
    and screws is in the same coordinates.

    waist: how far the sides between the circles are drawn in, so that the outline bulges around each."""
    positive(h=h)
    circles = [(float(x), float(y), d / 2) for x, y, d in spots]
    for *_, r in circles:
        positive(diameter=r)
    if len(circles) == 1:
        x, y, r = circles[0]
        return Shape(bd.extrude(bd.Pos(x, y) * bd.Circle(r), h), {"zero": (0, 0, 0)})
    order = _wrapped(circles)
    if len(order) == 1:
        raise DesignError("one of these circles covers all the others", "give each spot as (x, y, diameter)")
    leaves, lands, sides = {}, {}, []
    for n, i in enumerate(order):  # counter-clockwise; the plate is to the left of each side
        j = order[(n + 1) % len(order)]
        a, b = np.array(circles[i][:2]), np.array(circles[j][:2])
        ra, rb = circles[i][2], circles[j][2]
        far = np.linalg.norm(b - a)
        along = (b - a) / far
        tilt = (ra - rb) / far
        out = np.array([along[1], -along[0]]) * math.sqrt(max(0, 1 - tilt * tilt)) + along * tilt  # the way out of the plate, square to this side
        way = np.array([-out[1], out[0]])
        p, q = a + ra * out, b + rb * out
        long, path = float(np.dot(q - p, way)), []
        depth = min(waist, .9 * ra, .9 * rb, .35 * long)
        if depth > .05:
            for _ in range(12):
                bend = max(3.0, 1.5 * depth)  # the radius of the hollow curves
                x = [math.sqrt(depth * (2 * (r + bend) - depth)) for r in (ra, rb)]
                if x[0] + x[1] <= long - .5:
                    break
                depth *= .8
            else:
                depth = 0
        if depth > .05:
            middle = [p + way * x[0] + out * (bend - depth), q - way * x[1] + out * (bend - depth)]
            foot = [a + (middle[0] - a) * ra / (ra + bend), b + (middle[1] - b) * rb / (rb + bend)]
            flat = [m - out * bend for m in middle]
            bow = [m + bend * _unit(_unit(f - m) + _unit(g - m)) for m, f, g in zip(middle, foot, flat)]
            path = [bd.ThreePointArc(foot[0], bow[0], flat[0]), bd.Line(flat[0], flat[1]), bd.ThreePointArc(flat[1], bow[1], foot[1])]
            p, q = foot
        else:
            path = [bd.Line(tuple(p), tuple(q))]
        leaves[n], lands[(n + 1) % len(order)] = p, q
        sides.append(path)
    edges = []
    for n, i in enumerate(order):
        c, r = np.array(circles[i][:2]), circles[i][2]
        start, end = lands[n] - c, leaves[n] - c
        turn = (math.atan2(end[1], end[0]) - math.atan2(start[1], start[0])) % (2 * math.pi)
        if turn > 1e-6 and turn < 2 * math.pi - 1e-6:
            half = math.atan2(start[1], start[0]) + turn / 2
            edges.append(bd.ThreePointArc(tuple(lands[n]), tuple(c + r * np.array([math.cos(half), math.sin(half)])), tuple(leaves[n])))
        edges += sides[n]
    return Shape(bd.extrude(bd.make_face(bd.Wire(edges)), h), {"zero": (0, 0, 0)})


def _unit(v) -> np.ndarray:
    return v / np.linalg.norm(v)


def _holes(face, axes) -> list[tuple[float, float, float]]:
    """A circle around each opening in a flat face."""
    circles = []
    for wire in face.inner_wires():
        edges = wire.edges()
        if all(e.geom_type == bd.GeomType.CIRCLE for e in edges):
            c, r = tuple(edges[0].arc_center), edges[0].radius
            if all(math.dist(tuple(e.arc_center), c) < 1e-3 and abs(e.radius - r) < 1e-3 for e in edges):
                circles.append((c[axes[0]], c[axes[1]], r))
                continue
        around = np.array([tuple(wire @ t) for t in np.linspace(0, 1, 60, endpoint=False)])[:, axes]
        middle = (around.min(axis=0) + around.max(axis=0)) / 2
        circles.append((*middle, float(np.linalg.norm(around - middle, axis=1).max())))
    return circles


def _grown(piece, by: float):
    """A flat shape without hollow corners, made larger all around, which rounds its corners. Its hollow arcs get tighter."""
    left = []
    for e in piece.outer_wire().edges():
        if e.length > 1e-3:
            left.append((*(np.array(tuple(e @ t))[:2] for t in (0, 1, .5)), np.array(tuple(e.arc_center))[:2] if e.geom_type == bd.GeomType.CIRCLE else None))
    path = [left.pop(0)]
    while left:  # in order, each from where the last one ends
        end = path[-1][1]
        i = min(range(len(left)), key=lambda i: min(np.linalg.norm(left[i][0] - end), np.linalg.norm(left[i][1] - end)))
        start, stop, middle, center = left.pop(i)
        path.append((start, stop, middle, center) if np.linalg.norm(start - end) <= np.linalg.norm(stop - end) else (stop, start, middle, center))
    around = np.array([p for start, _, middle, _ in path for p in (start, middle)])
    if (around[:, 0] * np.roll(around[:, 1], -1) - around[:, 1] * np.roll(around[:, 0], -1)).sum() < 0:  # to counter-clockwise
        path = [(stop, start, middle, center) for start, stop, middle, center in reversed(path)]
    moved = []
    for start, stop, middle, center in path:
        if center is None:
            out = _unit(np.array([(stop - start)[1], -(stop - start)[0]])) * by
            moved.append((start + out, None, stop + out))
        else:
            tight = 1 - by / np.linalg.norm(start - center)
            moved.append(tuple(center + (p - center) * tight for p in (start, middle, stop)))
    edges = []
    for (start, middle, stop), (_, corner, _, _), (following, *_) in zip(moved, path, moved[1:] + moved[:1]):
        edges.append(bd.Line(tuple(start), tuple(stop)) if middle is None else bd.ThreePointArc(tuple(start), tuple(middle), tuple(stop)))
        if np.linalg.norm(following - stop) > 1e-4:
            bow = corner + by * _unit(_unit(stop - corner) + _unit(following - corner))
            edges.append(bd.ThreePointArc(tuple(stop), tuple(bow), tuple(following)))
    return bd.make_face(bd.Wire(edges))


def lighten(shape: Shape, wall: float = 4, rib: float = 4, side: str = "top", depth: float | None = None, round: float = 3) -> Shape:
    """Pockets in a flat plate that leave a wall around every hole and along the edge, and straight ribs between the holes."""
    from scipy.spatial import Delaunay, QhullError
    positive(wall=wall, rib=rib, round=round)
    axis, sign = side_of(side)
    faces = sorted(shape._faces(side), key=lambda f: -f.area)
    if not faces:
        raise DesignError(f"no flat face on the {side} to lighten")
    face, axes = faces[0], [i for i in range(3) if i != axis]
    level = shape.bounds[sign > 0][axis]
    circles = _holes(face, axes)
    if len(circles) < 3:
        raise DesignError("pockets need at least 3 holes to put ribs between", "make the holes first, then lighten")
    centers = np.array([c[:2] for c in circles])
    try:
        nets = Delaunay(centers).simplices
    except QhullError:
        raise DesignError("all holes lie on one line, so there is nothing to put ribs between") from None
    outer = np.array([tuple(face.outer_wire() @ t) for t in np.linspace(0, 1, 721)[:-1]])[:, axes]
    pockets = []
    for net in nets:
        corner = centers[net]
        if _area(corner) < 0:
            corner = corner[::-1]
        inner = _inset(corner, rib / 2 + round)  # where the middle of a round cutter may go
        if inner is None:
            continue
        flat = bd.make_face(bd.Polyline(*[tuple(p) for p in inner], close=True))
        near = [bd.Pos(x, y) * bd.Circle(r + wall + round) for x, y, r in circles if _reach(inner, (x, y)) < r + wall + round]
        flat = flat - near if near else flat
        for piece in flat.faces() if flat else []:
            around = np.array([tuple(piece.outer_wire() @ t) for t in np.linspace(0, 1, 90, endpoint=False)])[:, :2]
            if piece.area < round or min(np.linalg.norm(outer - p, axis=1).min() for p in around) < wall + round - .15 or not _inside(outer, around[0]):
                continue
            pockets.append(_grown(piece, round))
    if not pockets:
        raise DesignError("there is no room for pockets", f"use a smaller wall or rib than {wall:g} and {rib:g} mm")
    deep = shape.size[axis] + 2 if depth is None else depth
    if depth is not None and depth > shape.size[axis] - .8:
        raise DesignError(f"pockets {depth:g} mm deep leave no floor in {shape.size[axis]:.1f} mm", "leave depth out to go through")
    tools = []
    for f in pockets:
        tool = bd.extrude(f, deep + .02)
        turn = {2: bd.Location(), 0: bd.Location((0, 0, 0), (0, 90, 90)), 1: bd.Location((0, 0, 0), (90, 0, 0))}[axis]  # its X and Y onto the two directions of the side
        tool = tool.moved(turn)
        box = tool.bounding_box()
        low, high = tuple(box.min)[axis], tuple(box.max)[axis]
        shift = [0.0, 0.0, 0.0]
        shift[axis] = level + .01 - high if sign > 0 else level - .01 - low
        tools.append(Shape(tool.moved(bd.Location(tuple(shift)))))
    return shape.cut(*tools)


def _area(corner: np.ndarray) -> float:
    """Of a triangle; negative if it is listed clockwise."""
    (ax, ay), (bx, by), (cx, cy) = corner
    return ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) / 2


def _inset(corner: np.ndarray, by: float) -> np.ndarray | None:
    """A triangle, listed counter-clockwise, with each side moved inwards."""
    a, b, c = corner
    sides = [np.linalg.norm(c - b), np.linalg.norm(a - c), np.linalg.norm(b - a)]
    inside = 2 * _area(corner) / sum(sides)  # the radius of the circle that fits in
    if inside <= by + .5:
        return None
    middle = (sides[0] * a + sides[1] * b + sides[2] * c) / sum(sides)
    return middle + (corner - middle) * (1 - by / inside)


def _reach(polygon: np.ndarray, point) -> float:
    """How near a point is to a polygon; 0 inside."""
    p = np.array(point)
    if _inside(polygon, p):
        return 0.0
    a, b = polygon, np.roll(polygon, -1, axis=0)
    t = np.clip(((p - a) * (b - a)).sum(axis=1) / ((b - a) ** 2).sum(axis=1), 0, 1)
    return float(np.linalg.norm(a + t[:, None] * (b - a) - p, axis=1).min())


def _inside(polygon: np.ndarray, p) -> bool:
    a, b = polygon, np.roll(polygon, -1, axis=0)
    crossing = (a[:, 1] > p[1]) != (b[:, 1] > p[1])
    with np.errstate(divide="ignore", invalid="ignore"):
        x = a[:, 0] + (p[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    return bool((crossing & (p[0] < x)).sum() % 2)
