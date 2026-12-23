"""Laying parts out on the plates of a printer.

Each part is seen from above as cells of 1 mm, so parts of any outline fit into each other's corners. A plate fills from
its middle, where every slicer keeps the layout when it opens the file."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .printers import Printer
from .upright import SIDES, Way, ways

GAP = 5  # mm between parts, with room for a brim
TURNS = (0, 90, 45, 135)  # degrees
FINE = tuple(range(0, 180, 3))  # for a part that only fits at a slant


@dataclass
class Item:
    """One thing to print."""
    id: str
    points: np.ndarray  # as in the design
    triangles: np.ndarray
    group: str  # only things of one group share a plate, such as those of one material and colour
    ways: list[Way] = field(default_factory=list)
    way: Way | None = None

    def standing(self, way: Way) -> np.ndarray:
        return self.points @ way.turn.T


@dataclass
class Placed:
    item: Item
    matrix: np.ndarray  # 3 x 4: from the design to the plate
    size: tuple[float, float, float]


@dataclass
class Plate:
    group: str
    placed: list[Placed]


def outline(points: np.ndarray, triangles: np.ndarray, angle: float) -> tuple[np.ndarray, np.ndarray]:
    """The cells that a standing body covers, seen from above and turned by an angle, and where the corner of the first cell is."""
    from PIL import Image, ImageDraw
    a = np.radians(angle)
    flat = points[:, :2] @ np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])
    low = np.floor(flat.min(axis=0) * 2) / 2
    wide, deep = (np.ceil(flat.max(axis=0) - low - 1e-6).astype(int) + 1)
    image = Image.new("1", (int(wide) * 4, int(deep) * 4))
    draw = ImageDraw.Draw(image)
    corners = ((flat - low) * 4)[triangles]
    for one in corners.reshape(-1, 6).tolist():
        draw.polygon(one, fill=1)
    cells = np.asarray(image).reshape(int(deep), 4, int(wide), 4).any(axis=(1, 3)).T
    keep_x, keep_y = np.flatnonzero(cells.any(axis=1)), np.flatnonzero(cells.any(axis=0))
    return cells[: keep_x[-1] + 1, : keep_y[-1] + 1], low


def _grown(cells: np.ndarray, by: int) -> np.ndarray:
    """With a border around it, as wide as the room it needs."""
    from scipy.ndimage import distance_transform_edt
    wide = np.pad(cells, by)
    return distance_transform_edt(~wide) <= by if by else wide


class _Bed:
    def __init__(self, printer: Printer):
        x0, y0, x1, y1 = printer.area
        self.low, self.printer = np.array([x0, y0]), printer
        self.free = np.zeros((int(x1 - x0), int(y1 - y0)), bool)  # True where something stands
        for a, b, c, d in printer.apart:
            self.free[max(int(a - x0), 0): max(int(np.ceil(c - x0)), 0), max(int(b - y0), 0): max(int(np.ceil(d - y0)), 0)] = True
        self.taken = np.zeros_like(self.free)
        self.placed: list = []  # (item, way, angle, cells, low, where)

    def place(self, item: Item, looks: list, near) -> bool:
        """Put it where it is closest to the others, if there is room."""
        from scipy.signal import fftconvolve
        best = None
        for way, angle, cells, low in looks:
            if cells.shape[0] > self.free.shape[0] or cells.shape[1] > self.free.shape[1]:
                continue
            wide = _grown(cells, GAP)
            room = np.pad(self.taken, GAP)  # the gap may lie outside the plate, but not on another part
            hits = fftconvolve(room.astype(np.float32), wide[::-1, ::-1].astype(np.float32), mode="valid") > .5
            if self.free.any():
                hits |= fftconvolve(self.free.astype(np.float32), cells[::-1, ::-1].astype(np.float32), mode="valid") > .5
            open_ = np.argwhere(~hits)
            if not len(open_):
                continue
            middle = open_ + np.array(cells.shape) / 2
            far = np.hypot(*(middle - near).T)
            i = int(far.argmin())
            if best is None or far[i] < best[0] - 2:  # a turn has to be worth it
                best = far[i], open_[i], way, angle, cells, low
            if not self.taken.any():
                break
        if best is None:
            return False
        _, at, way, angle, cells, low = best
        self.taken[at[0]: at[0] + cells.shape[0], at[1]: at[1] + cells.shape[1]] |= cells
        self.placed.append((item, way, angle, cells, low, at))
        return True

    def done(self) -> list[Placed]:
        """Everything where it stands, moved together to the middle of the plate if that is free."""
        xs, ys = np.flatnonzero(self.taken.any(axis=1)), np.flatnonzero(self.taken.any(axis=0))
        want = np.array(self.printer.middle) - self.low - np.array([xs[0] + xs[-1] + 1, ys[0] + ys[-1] + 1]) / 2
        step = np.round(want).astype(int)
        step = np.clip(step, [-xs[0], -ys[0]], [self.free.shape[0] - 1 - xs[-1], self.free.shape[1] - 1 - ys[-1]])
        moved = np.zeros_like(self.taken)
        moved[xs[0] + step[0]: xs[-1] + 1 + step[0], ys[0] + step[1]: ys[-1] + 1 + step[1]] = self.taken[xs[0]: xs[-1] + 1, ys[0]: ys[-1] + 1]
        if (moved & self.free).any():
            step = np.zeros(2, int)
        out = []
        for item, way, angle, cells, low, at in self.placed:
            a = np.radians(angle)
            turn = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]]) @ way.turn
            there = item.points @ turn.T
            by = np.append(self.low + at + step - low, -there[:, 2].min())
            out.append(Placed(item, np.column_stack([turn, by]), tuple(np.ptp(there, axis=0))))
        return out


def fitting(item: Item, printer: Printer) -> list[Way]:
    """The ways of printing it that fit the printer, the best one first."""
    x0, y0, x1, y1 = printer.area
    wide, deep = x1 - x0, y1 - y0
    good = []
    for way in item.ways:
        if way.tall > printer.height:
            continue
        flat = item.standing(way)[:, :2]
        for angle in FINE:
            a = np.radians(angle)
            span = np.ptp(flat @ np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]]), axis=0)
            if span[0] <= wide and span[1] <= deep:
                good.append(way)
                break
    return good


def lay_out(items: list[Item], printer: Printer) -> tuple[list[Plate], list[Item]]:
    """Plates with everything on them that fits, and what doesn't fit the printer in any way."""
    left, plates = [], []
    groups: dict[str, list[Item]] = {}
    for item in items:
        good = fitting(item, printer)
        if not good:
            left.append(item)
            continue
        item.way = good[0]
        groups.setdefault(item.group, []).append(item)
    for group, those in groups.items():
        beds: list[_Bed] = []
        looks: dict[str, list] = {}
        for item in those:
            if item.id not in looks:
                standing = item.standing(item.way)
                made = [(item.way, angle, *outline(standing, item.triangles, angle)) for angle in TURNS]
                size = _Bed(printer).free.shape
                if not any(c.shape[0] <= size[0] and c.shape[1] <= size[1] for _, _, c, _ in made):
                    made = [(item.way, angle, *outline(standing, item.triangles, angle)) for angle in FINE]
                looks[item.id] = made
        for item in sorted(those, key=lambda i: -looks[i.id][0][2].sum()):
            for bed in beds:
                near = np.mean([np.array(at) + np.array(c.shape) / 2 for *_, c, _, at in bed.placed], axis=0)
                if bed.place(item, looks[item.id], near):
                    break
            else:
                bed = _Bed(printer)
                if not bed.place(item, looks[item.id], np.array(printer.middle) - bed.low):
                    left.append(item)
                    continue
                beds.append(bed)
        plates += [Plate(group, bed.done()) for bed in beds]
    return plates, left


def ready(id: str, points: np.ndarray, triangles: np.ndarray, group: str, down=None) -> Item:
    """A part with the ways it can be printed. down: the direction in the design that has to point to the plate, or its axis, if that is fixed."""
    only = None if down is None else [SIDES[down]] if down in SIDES else [v for v in SIDES.values() if v["xyz".index(down)]]
    return Item(id, points, triangles, group, ways(points, triangles, only))


def halves(points: np.ndarray, printer: Printer) -> tuple[str, list[float]]:
    """Where to cut something that is too large: the axis, and the places on it. A single cut goes near the middle, where little is in the way."""
    size = np.ptp(points, axis=0)
    i, room = int(size.argmax()), max(printer.room)
    count = max(int(np.ceil(size[i] / room)), 2)
    low = float(points[:, i].min())
    if count > 2:
        return "xyz"[i], [round(low + float(size[i]) * n / count, 1) for n in range(1, count)]
    middle = low + float(size[i]) / 2
    slack = min(max(room - size[i] / 2 - 1, 0), size[i] / 4)
    tries = np.arange(middle - slack, middle + slack + .1, 1)
    busy = np.array([(np.abs(points[:, i] - t) < 6).sum() for t in tries])
    return "xyz"[i], [round(float(tries[np.lexsort((np.abs(tries - middle), busy))[0]]), 1)]
