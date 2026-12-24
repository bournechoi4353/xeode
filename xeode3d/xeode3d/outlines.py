"""Reads flat drawings, DXF and SVG, as closed outlines.

Both kinds of file come down to segments in mm: ("line", start, end), ("arc", start, middle, end), ("curve", four
points) and ("circle", centre, radius). Lines and arcs stay exact. Where only lines are drawn, an outline inside
another one is a hole. Where shapes are filled, they add up as they do on paper, and white ones take away.
Nothing that a file points to is opened."""
from __future__ import annotations

import io
import json
import math
import re
from collections import Counter, defaultdict
from contextlib import suppress
from itertools import groupby
from pathlib import Path

import numpy as np

from .convert import Names, Progress, ending, short
from .errors import DesignError
from .sandbox import guard
from .telling import left_out

MOST = 200_000  # segments; blocks inside blocks can multiply into billions
GAP = .1  # mm; ends this close were meant to meet
PER_INCH = 96  # SVG units, when the file gives no real size
SHAPES = 50  # more separate shapes than this aren't listed one by one
DXF_UNITS = {1: ("inch", 25.4), 2: ("foot", 304.8), 4: ("mm", 1), 5: ("cm", 10), 6: ("m", 1000), 8: ("microinch", 25.4e-6), 9: ("mil", .0254), 10: ("yard", 914.4), 13: ("micron", .001), 14: ("dm", 100)}
GENERIC = re.compile(r"(path|rect|circle|ellipse|polygon|polyline|line|g|group|layer|svg|use|text|tspan|image|svgid|xmlid|clip|clippath|mask|defs|namedview|page|artboard|background)?[_\d]*")


def read(file: Path, out: Path, job: dict) -> dict:
    kind = {".dxf": _Dxf, ".svg": _Svg}[file.suffix.lower()]
    kind.load()
    from .shapes import Shape
    guard(job["scratch"], job["readable"])
    Progress(out).say("reading")
    drawing = kind(file)
    flat = drawing.finished()
    if not flat["areas"]:
        if drawing.cut:
            raise DesignError("this DXF file ends too early, so it is damaged", "download or export it again")
        there = left_out(drawing.open, drawing.ignored)
        raise DesignError("this drawing has no closed outlines" + (f", only {there}" if there else ""), "close its lines in the drawing program, or export them as polylines")
    found, rough = regions(flat)
    if not found:
        raise DesignError("no outline in this drawing encloses an area")
    size = lambda some: box_of([outer for outer, _ in some])
    low, high = size(found)
    shift = -(low + high) / 2
    made = faces(found, 1, shift)
    mesh = Shape(solid(made, max(float((high - low).max()) / 200, .01))).drawn()
    (out / "mesh.bin").write_bytes(mesh.data())
    (out / "flat.json").write_text(json.dumps(flat), encoding="utf-8")
    pieces, layers = [], list(dict.fromkeys(name for area in flat["areas"] for name in area["names"]))
    for name in [n for n in layers if n and len(layers) > 1]:
        if some := regions(flat, {name})[0]:
            pieces.append({"name": name, "outlines": len(some), "size": short(np.subtract(*size(some)[::-1]), 2)})
    if 1 < len(found) <= SHAPES:
        pieces += [{"name": f"shape_{n + 1}", "outlines": 1, "size": short(np.subtract(*size([one])[::-1]), 2)} for n, one in enumerate(found)]
    holes = [hole for _, inside in found for hole in inside]
    return {"kind": "flat", "unit": drawing.unit, "low": [*short(low + shift), 0.0], "high": [*short(high + shift), 0.0], "shift": [*shift.tolist(), 0.0], "area": round(sum(f.area for f in made), 2),
            "outlines": len(found), "inside": len(holes), "round": sorted(Counter(round(2 * h[0][2], 3) for h in holes if h[0][0] == "circle").items()), "open": drawing.open, "mended": drawing.mended,
            "rough": rough, "cut": drawing.cut, "ignored": dict(drawing.ignored.most_common(6)), "faces": len(mesh.faces) - 1, "triangles": len(mesh.triangles), "pieces": pieces}


class _Drawing:
    def __init__(self, file: Path):
        self.unit, self.names = "", Names()
        self.filled: list[dict] = []  # painted shapes in order: loops, names, rule, white
        self.closed: list[tuple[str, list]] = []  # outlines that the file itself closes, with the layer or label they are on
        self.loose: dict[str, list] = defaultdict(list)  # other segments by layer, to be joined where their ends meet
        self.ignored: Counter = Counter()  # what isn't an outline, such as text
        self.count = self.open = self.mended = 0
        self.cut = False  # whether the file ends too early
        self.parse(file)

    def called(self, name: str) -> str:
        """The plain word for a layer or a label, or nothing if the program made it up."""
        word = self.names(name) if not GENERIC.fullmatch(re.sub(r"[^a-z0-9]+", "_", str(name).lower())) else ""
        return f"layer_{word}" if word.isdigit() else word

    def tick(self) -> None:
        self.count += 1
        if self.count > MOST:
            raise DesignError(f"this drawing has more than {MOST:,} lines", "export only the outline you need")

    def finished(self) -> dict:
        """Everything that encloses something: loops, and the areas they make."""
        drawn, seen, joined, left = [], set(), [], {}
        for name, segments in self.loose.items():
            loops, left[name] = _chained(segments, self)
            joined += [(name, loop) for loop in loops]
        left = {name: some for name, some in left.items() if some}
        if len(left) > 1:  # an outline can be drawn on several layers
            loops, rest = _chained([s for some in left.values() for s in some], self)
            joined += [(max(left, key=lambda name: (bool(name), len(left[name]))), loop) for loop in loops]
            left = {"": rest}
        self.open = sum(map(len, left.values()))
        for name, loop in self.closed + joined:
            ring = _points(loop)
            mark = tuple(np.round([*ring.min(axis=0), *ring.max(axis=0), abs(_area(ring))], 3))
            if mark not in seen:  # the same line is often there twice, on two layers
                seen.add(mark)
                drawn.append((name, loop))
        areas = [*self.filled, *([{"loops": [loop for _, loop in drawn], "names": [name for name, _ in drawn], "rule": "lines", "white": False}] if drawn else [])]
        for area in areas:
            keep = [i for i, loop in enumerate(area["loops"]) if abs(_area(_points(loop))) > 1e-6]
            area["loops"], area["names"] = [area["loops"][i] for i in keep], [area["names"][i] for i in keep]
        return {"areas": [area for area in areas if area["loops"]]}


class _Dxf(_Drawing):
    @staticmethod
    def load() -> None:
        import ezdxf.path
        import ezdxf.recover
        import ezdxf.upright  # noqa: F401

    def parse(self, file: Path) -> None:
        import ezdxf
        from ezdxf import recover
        try:
            document, _ = recover.readfile(file)
        except (ezdxf.DXFError, OSError, ValueError):
            raise DesignError("this DXF file can't be read", "save it again, as DXF R2000 or newer") from None
        self.unit, self.scale = DXF_UNITS.get(document.header.get("$INSUNITS", 0), ("", 1))
        self.cut = b"EOF" not in ending(file, 200)
        self.hidden = {layer.dxf.name.lower() for layer in document.layers if layer.is_off() or layer.is_frozen()} | {"defpoints"}
        self.walk(document.modelspace(), "", 0)

    def walk(self, entities, outer: str, depth: int) -> None:
        from ezdxf.upright import upright
        for one in entities:
            self.tick()
            kind, layer = one.dxftype(), one.dxf.get("layer", "0")
            layer = outer if layer == "0" and outer else layer  # a block's layer 0 means the layer it is placed on
            if layer.lower() in self.hidden or one.dxf.get("invisible", 0):
                continue
            if kind == "INSERT":
                if depth > 20:
                    raise DesignError("this drawing's blocks are nested too deeply")
                if (block := one.block()) is None or block.block.is_xref or block.block.is_xref_overlay:
                    self.ignored["missing blocks" if block is None else "linked drawings"] += 1  # kept in another file, which is never opened
                    continue
                for copy in one.multi_insert() if one.mcount > 1 else (one,):
                    self.walk(copy.virtual_entities(), layer, depth + 1)
            elif kind == "LWPOLYLINE" or kind == "POLYLINE" and one.is_2d_polyline:
                self.walk(one.virtual_entities(), layer, depth + 1)
            elif kind in ("LINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE"):
                upright(one)  # seen from below, a circle's X runs the other way
                self.add(self.called(layer), *self.segments(kind, one))
            elif kind not in ("POINT", "ATTDEF", "ATTRIB", "VIEWPORT"):
                self.ignored[_WORDS.get(kind, re.sub("[^a-z ]", "", kind.lower().replace("_", " ")))] += 1

    def add(self, name: str, *segments) -> None:
        for one in segments:
            if one[0] == "circle":
                self.closed.append((name, [one]))
            else:
                self.loose[name].append(one)

    def segments(self, kind: str, one):
        s, d = self.scale, one.dxf
        flat = lambda p: (p[0] * s, p[1] * s)
        if kind == "LINE":
            yield "line", flat(d.start), flat(d.end)
        elif abs(abs(d.extrusion.normalize().z) - 1) > 1e-6:
            self.ignored["tilted curves"] += 1
        elif kind == "CIRCLE":
            yield "circle", flat(d.center), abs(d.radius) * s
        elif kind == "ARC":
            sweep, at = (d.end_angle - d.start_angle) % 360, lambda a: flat((d.center.x + d.radius * math.cos(math.radians(a)), d.center.y + d.radius * math.sin(math.radians(a))))
            if sweep < 1e-9 or sweep > 360 - 1e-9:
                yield "circle", flat(d.center), abs(d.radius) * s
            else:
                yield "arc", at(d.start_angle), at(d.start_angle + sweep / 2), at(d.end_angle)
        else:
            from ezdxf.path import Command, make_path
            path = make_path(one)
            start = path.start
            for step in path.commands():
                self.tick()
                if step.type == Command.LINE_TO:
                    yield "line", flat(start), flat(step.end)
                elif step.type == Command.CURVE3_TO:
                    yield "curve", flat(start), flat(start + (step.ctrl - start) * (2 / 3)), flat(step.end + (step.ctrl - step.end) * (2 / 3)), flat(step.end)
                elif step.type == Command.CURVE4_TO:
                    yield "curve", flat(start), flat(step.ctrl1), flat(step.ctrl2), flat(step.end)
                start = step.end


_WORDS = {"TEXT": "texts", "MTEXT": "texts", "HATCH": "hatches", "3DSOLID": "solid bodies", "MESH": "meshes", "3DFACE": "3D faces", "POLYLINE": "3D polylines", "BODY": "solid bodies", "IMAGE": "pictures"} | {
    k: "dimensions" for k in ("DIMENSION", "ARC_DIMENSION", "LARGE_RADIAL_DIMENSION", "LEADER", "MULTILEADER", "TOLERANCE")} | {k: "endless lines" for k in ("RAY", "XLINE")}


class _Svg(_Drawing):
    @staticmethod
    def load() -> None:
        import svgelements  # noqa: F401

    def parse(self, file: Path) -> None:
        from xml.etree.ElementTree import ParseError

        from svgelements import SVG
        data = file.read_bytes()
        if re.search(rb"<!ENTITY[^>]*\s(SYSTEM|PUBLIC)\s", data):
            raise DesignError("this SVG file asks for other files, so it isn't opened", "save it again as a plain SVG")
        try:
            drawing = SVG.parse(io.BytesIO(data), reify=True, ppi=PER_INCH)
        except (ParseError, ValueError, RecursionError, KeyError):
            raise DesignError("this SVG file can't be read", "save it again as a plain SVG") from None
        if not isinstance(drawing, SVG):
            raise DesignError("this isn't an SVG drawing")
        width = re.fullmatch(r"\s*[\d.]+\s*(mm|cm|in|pt|pc|Q)\s*", str(drawing.values.get("width") or ""))
        self.unit = {"in": "inch"}.get(width[1], width[1]) if width else ""
        self.scale = 25.4 / PER_INCH
        self.page = tuple(float(v or 0) * self.scale for v in (drawing.width, drawing.height))
        self.walk(drawing, "")

    def walk(self, group, name: str) -> None:
        from svgelements import Group, Image, Path as SvgPath, Shape, Text, Use
        for one in group:
            self.tick()
            mine = getattr(one, "values", None) or {}
            mine = mine.get("attributes") or {}
            called = self.called(mine.get("{http://www.inkscape.org/namespaces/inkscape}label") or mine.get("id") or "") or name
            if isinstance(one, Use) and not len(one):  # what it repeats isn't here; other files are never opened
                link = str(mine.get("href") or mine.get("{http://www.w3.org/1999/xlink}href") or "")
                self.ignored["missing symbols" if link.startswith("#") else "linked shapes"] += 1
            elif isinstance(one, Group):
                self.walk(one, called)
            elif isinstance(one, (Text, Image)):
                self.ignored["texts" if isinstance(one, Text) else "pictures"] += 1
            elif isinstance(one, Shape):
                fill = one.fill if one.fill is not None and one.fill.value is not None and one.fill.alpha > 0 else None
                rule = str((one.values or {}).get("fill-rule") or "nonzero")
                self.draw(SvgPath(one), called, "" if fill is None else "evenodd" if rule == "evenodd" else "nonzero", fill is not None and min(fill.red, fill.green, fill.blue) >= 250)

    def draw(self, path, name: str, rule: str, white: bool) -> None:
        """The outlines of one element. If it is filled, by this rule, its outlines count as closed, as they do on the screen."""
        flat = lambda p: (p.x * self.scale, -p.y * self.scale)
        run: list = []
        loops: list = []

        def finish(closed: bool) -> None:
            if run and (closed or rule or run[0][0] == "circle"):
                a, b = run[0][1], run[-1][-1]
                loops.append([*run, ("line", b, a)] if run[0][0] != "circle" and math.dist(a, b) > 1e-6 else [*run])
            else:
                self.loose[name].extend(run)
            run.clear()
        for step in path:
            self.tick()
            kind = type(step).__name__
            if kind == "Move":
                finish(False)
            elif kind == "Close":
                finish(True)
            elif step.start is None or step.end is None:
                continue
            elif kind == "Arc" and abs(abs(step.rx) - abs(step.ry)) < 1e-6 * abs(step.rx):
                middle = step.point(.5)
                run.append(("arc", flat(step.start), flat(middle), flat(step.end)) if step.start != step.end else ("circle", flat(step.center), abs(step.rx) * self.scale))
            else:
                curves = step.as_cubic_curves() if kind == "Arc" else [step]
                for c in curves:
                    a, z = c.start, c.end
                    if kind == "Line":
                        run.append(("line", flat(a), flat(z)))
                    elif kind == "QuadraticBezier":
                        run.append(("curve", flat(a), flat(a + (c.control - a) * (2 / 3)), flat(z + (c.control - z) * (2 / 3)), flat(z)))
                    else:
                        run.append(("curve", flat(a), flat(c.control1), flat(c.control2), flat(z)))
        finish(False)
        loops = [_circle(loop) for loop in loops]
        if not rule:
            self.closed += [(name, loop) for loop in loops]
        elif loops:
            self.filled.append({"loops": loops, "names": [name] * len(loops), "rule": rule, "white": white})

    def finished(self) -> dict:
        """Without a rectangle that is the page itself, which many programs draw behind everything."""
        def is_page(area) -> bool:
            loop = area["loops"][0]
            return len(area["loops"]) == 1 and len(loop) == 4 and all(s[0] == "line" for s in loop) and all(b and abs(a - b) < .005 * b for a, b in zip(np.ptp(_points(loop), axis=0), self.page))
        if self.filled and is_page(self.filled[0]) and (len(self.filled) > 1 or self.closed or self.loose):
            self.filled.pop(0)
            self.ignored["page background"] += 1
        return super().finished()


# -- outlines -------------------------------------------------------------------

def _arc(a, m, b) -> tuple[np.ndarray, float, float, float]:
    """Centre, radius, start angle and sweep of the arc through three points."""
    (ax, ay), (bx, by) = np.subtract(a, m), np.subtract(b, m)
    across = 2 * (ax * by - ay * bx)
    if abs(across) < 1e-12 * max(1, ax * ax + ay * ay):
        return np.array(m, float), math.inf, 0, 0
    u, v = ax * ax + ay * ay, bx * bx + by * by
    center = np.array([m[0] + (by * u - ay * v) / across, m[1] + (ax * v - bx * u) / across])
    angle = lambda p: math.atan2(p[1] - center[1], p[0] - center[0])
    start, sweep = angle(a), (angle(b) - angle(a)) % (2 * math.pi)
    if (angle(m) - start) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    return center, math.dist(center, a), start, sweep


def _along(segment, count: int = 24) -> np.ndarray:
    """Points along a segment, with both ends."""
    kind = segment[0]
    if kind == "line":
        return np.array(segment[1:], float)
    t = np.linspace(0, 1, count + 1)
    if kind == "circle":
        turn = 2 * math.pi * np.linspace(0, 1, 4 * count + 1)
        return np.array(segment[1]) + segment[2] * np.column_stack([np.cos(turn), np.sin(turn)])
    if kind == "arc":
        center, radius, start, sweep = _arc(*segment[1:])
        if not math.isfinite(radius):
            return np.array(segment[1:], float)
        points = center + radius * np.column_stack([np.cos(start + sweep * t), np.sin(start + sweep * t)])
        points[0], points[-1] = segment[1], segment[3]
        return points
    p, t = np.array(segment[1:], float), t[:, None]
    return (1 - t) ** 3 * p[0] + 3 * t * (1 - t) ** 2 * p[1] + 3 * t ** 2 * (1 - t) * p[2] + t ** 3 * p[3]


def _points(loop, count: int = 24) -> np.ndarray:
    return np.vstack([_along(tuple(s), count)[:-1] for s in loop])


def _area(ring: np.ndarray) -> float:
    ring = ring - ring[0]
    x, y = ring.T
    return float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2


def _chained(segments: list, drawing: _Drawing) -> tuple[list[list], list]:
    """Join segments where their ends meet. Returns the closed loops, and the segments that are part of none."""
    if not segments:
        return [], []
    size = max(float(np.ptp([p for s in segments for p in (s[1], s[-1])], axis=0).max()), 1e-9)
    loops, left = _chain(segments, max(size * 1e-6, 1e-5))
    if left:
        more, left = _chain(left, min(GAP, size * .01))
        drawing.mended += len(more)
        loops += more
    return loops, left


def _chain(segments: list, near: float) -> tuple[list[list], list]:
    """Closed loops of segments whose ends are this near, and the segments that are part of none."""
    from scipy.spatial import cKDTree

    from .mesh import together
    ends = np.array([p for s in segments for p in (s[1], s[-1])], float)
    pairs = cKDTree(ends).query_pairs(near, output_type="ndarray")
    node = together(len(ends), pairs) if len(pairs) else np.arange(len(ends))
    place = np.column_stack([np.bincount(node, ends[:, i]) for i in (0, 1)]) / np.bincount(node)[:, None]
    lines: dict[int, tuple] = {}
    known = set()
    for i, s in enumerate(segments):
        a, b = int(node[2 * i]), int(node[2 * i + 1])
        middle = _along(s, 2)[1] if s[0] != "line" else (place[a] + place[b]) / 2
        key = min(a, b), max(a, b), *np.round(middle / max(near, 1e-4)).astype(int)
        if key in known or (a == b and s[0] == "line"):
            continue  # there twice, or shorter than a gap
        known.add(key)
        lines[i] = a, b
    at: dict[int, set] = defaultdict(set)
    for i, (a, b) in lines.items():
        at[a].add(i)
        at[b].add(i)
    alone = lambda n: len(at[n]) == 1 and lines[next(iter(at[n]))][0] != lines[next(iter(at[n]))][1]
    loose, ends_left = [], [n for n in at if alone(n)]
    while ends_left:  # an end that meets nothing can't be part of an outline
        n = ends_left.pop()
        if len(at[n]) != 1 or not alone(n):
            continue
        i = at[n].pop()
        a, b = lines.pop(i)
        other = b if a == n else a
        at[other].discard(i)
        loose.append(segments[i])
        if alone(other):
            ends_left.append(other)

    def turned(i: int, start: int):
        """Segment i as it is walked from one of its ends, with both ends exactly on the shared points."""
        s, (a, b) = segments[i], lines[i]
        p = list(s[1:]) if a == start else list(s[1:])[::-1]
        p[0], p[-1] = tuple(map(float, place[start])), tuple(map(float, place[b if a == start else a]))
        return (s[0], *p)

    def cycle(first: int, start: int, following) -> list[tuple[int, int]]:
        steps, i, n = [], first, start
        while (i, n) not in used:
            used.add((i, n))
            steps.append((i, n))
            a, b = lines[i]
            n = b if a == n else a
            i = following(i, n)
        return steps
    used: set = set()
    loops, done = [], set()
    for first in list(lines):
        if first in done:
            continue
        group, queue = {first}, [first]  # everything joined to this segment
        while queue:
            for n in lines[queue.pop()]:
                for i in at[n] - group:
                    group.add(i)
                    queue.append(i)
        done |= group
        if all(len(at[n]) == 2 for i in group for n in lines[i] if lines[i][0] != lines[i][1]):
            found = [cycle(first, lines[first][0], lambda i, n: next(iter(at[n] - {i}), i))]
        else:  # lines also cross the inside, so walk around the outside
            found = [c for c in _around(group, lines, at, turned, cycle) if _area(np.vstack([_along(turned(i, n))[:-1] for i, n in c])) < 0]
        for steps in found:
            for simple in _simple(steps, lines):
                loops.append([turned(i, n) for i, n in simple])
    return [_circle(loop) for loop in loops], loose


def _around(group, lines, at, turned, cycle) -> list:
    """Every way around that keeps to the same hand. The one with a negative area goes around the outside."""
    lean = {}
    for i in group:
        for n in set(lines[i]):
            p = _along(turned(i, n))
            lean[i, n] = math.atan2(*(p[1] - p[0])[::-1])
    order = {n: sorted(at[n], key=lambda i: lean[i, n]) for n in {n for i in group for n in lines[i]}}

    def following(i, n):
        here = order[n]
        return here[here.index(i) - 1]
    return [c for i in sorted(group) for n in lines[i] if (c := cycle(i, n, following))]


def _simple(steps: list, lines) -> list[list]:
    """Cut a way around into loops that pass each point once."""
    out, way, seen = [], [], {}
    for i, n in steps:
        if n in seen:
            out.append(way[seen[n]:])
            way = way[:seen[n]]
            seen = {m: k for m, k in seen.items() if k < len(way)}
        seen[n] = len(way)
        way.append((i, n))
    return [w for w in [*out, way] if len(w) > 1 or w and lines[w[0][0]][0] == lines[w[0][0]][1]]


def _circle(loop: list) -> list:
    """A loop of arcs around one centre is a circle."""
    if not all(s[0] == "arc" for s in loop):
        return loop
    arcs = [_arc(*s[1:]) for s in loop]
    center, radius = np.mean([a[0] for a in arcs], axis=0), float(np.mean([a[1] for a in arcs]))
    if not math.isfinite(radius) or abs(abs(sum(a[3] for a in arcs)) - 2 * math.pi) > 1e-3:
        return loop
    if any(np.abs(a[0] - center).max() > 1e-4 * radius or abs(a[1] - radius) > 1e-4 * radius for a in arcs):
        return loop
    return [("circle", tuple(map(float, center)), radius)]


def box_of(loops: list) -> tuple[np.ndarray, np.ndarray]:
    rings = [_points(loop) for loop in loops]
    return np.min([r.min(axis=0) for r in rings], axis=0), np.max([r.max(axis=0) for r in rings], axis=0)


def nest(loops: list) -> list[tuple[int, list[int]]]:
    """Which loops are outlines, largest first, and which loops are holes in each."""
    rings = [_points(loop) for loop in loops]
    areas = np.array([abs(_area(r)) for r in rings])
    low, high = np.array([r.min(axis=0) for r in rings]), np.array([r.max(axis=0) for r in rings])
    order = np.argsort(-areas, kind="stable")
    rank = np.empty(len(order), int)
    rank[order] = np.arange(len(order))
    around: dict[int, list[int]] = {}
    for i in order.tolist():
        bigger = np.flatnonzero((rank < rank[i]) & (low <= low[i] + 1e-9).all(axis=1) & (high >= high[i] - 1e-9).all(axis=1))
        around[i] = [j for j in bigger[np.argsort(rank[bigger])].tolist() if _inside(rings[i], rings[j])]
    outer = {i: [] for i in order.tolist() if len(around[i]) % 2 == 0}
    for i in order.tolist():
        if i not in outer:
            outer[next(j for j in reversed(around[i]) if j in outer)].append(i)
    return list(outer.items())


def _inside(ring: np.ndarray, other: np.ndarray) -> bool:
    """Whether most of a ring lies in another one. They may touch."""
    a, b = other, np.roll(other, -1, axis=0)
    probes, count = ring[:: max(1, len(ring) // 9)], 0
    for x, y in probes:
        cross = (a[:, 1] > y) != (b[:, 1] > y)
        p, q = a[cross], b[cross]
        count += int((x < (q[:, 0] - p[:, 0]) * (y - p[:, 1]) / (q[:, 1] - p[:, 1]) + p[:, 0]).sum() % 2)
    return count * 2 > len(probes)


def regions(flat: dict, names: set | None = None) -> tuple[list[tuple[list, list[list]]], bool]:
    """What a drawing encloses, or only some of its layers: an outline and its holes, for each separate region, largest first.

    Outlines that cross are merged. A merged outline is made of short straight lines, and then the second value is True."""
    from manifold3d import CrossSection, OpType
    whole, loops, drawn = CrossSection(), [], []
    for area in flat["areas"]:
        mine = [loop for loop, name in zip(area["loops"], area["names"]) if names is None or name in names]
        if not mine:
            continue
        loops += mine
        rings = [np.ascontiguousarray(_points(loop, 48)) for loop in mine]
        if area["rule"] == "lines":
            straight = [r if _area(r) > 0 else np.ascontiguousarray(r[::-1]) for r in rings]
            some = CrossSection.batch_boolean([CrossSection.non_zero([straight[i]]) - CrossSection.non_zero([straight[j] for j in holes]) if holes else CrossSection.non_zero([straight[i]])
                                               for i, holes in nest(mine)], OpType.Add)
        else:
            some = (CrossSection.even_odd if area["rule"] == "evenodd" else CrossSection.non_zero)(rings)
        drawn.append((area["white"], some))
    for white, run in groupby(drawn, key=lambda d: d[0]):  # merging many at once is far quicker than one by one
        run = CrossSection.batch_boolean([some for _, some in run], OpType.Add)
        whole = whole - run if white else whole + run
    if whole.is_empty():
        return [], False
    box = lambda ring: np.array([*ring.min(axis=0), *ring.max(axis=0), abs(_area(ring))])
    known = np.array([box(_points(loop, 48)) for loop in loops])
    span = max(np.ptp([whole.bounds()[:2], whole.bounds()[2:]], axis=0))
    found, kept = [], set()
    for ring in whole.to_polygons():
        if len(ring) < 3 or not (area := abs(_area(ring))):
            continue
        same = np.flatnonzero((np.abs(known - box(ring)) < [*[1e-6 * span] * 4, 2e-4 * area]).all(axis=1))
        if len(same):
            kept.add(int(same[0]))
            found.append(loops[same[0]])
        elif area > 1e-6 * span * span:  # else a speck between outlines that nearly touch
            ring = _straightened(ring, span * 5e-5)
            found.append([("line", tuple(map(float, p)), tuple(map(float, q))) for p, q in zip(ring, np.roll(ring, -1, axis=0))])
    rough = len(found) > len(kept) and any(s[0] != "line" for n, loop in enumerate(loops) if n not in kept for s in loop)
    return [(found[i], [found[j] for j in holes]) for i, holes in nest(found)], rough


def _straightened(ring: np.ndarray, slack: float) -> np.ndarray:
    """Without the points that a straight line passes this close to."""
    from manifold3d import CrossSection
    way = ring if _area(ring) > 0 else ring[::-1]
    simple = CrossSection.non_zero([np.ascontiguousarray(way)]).simplify(slack).to_polygons()
    return simple[0] if len(simple) == 1 and len(simple[0]) > 2 else ring


# -- exact faces ------------------------------------------------------------------

def faces(found: list, scale: float, shift) -> list:
    """Regions as exact flat faces with their holes, moved and then scaled."""
    return [_face([_moved(s, scale, shift) for s in outer], [[_moved(s, scale, shift) for s in hole] for hole in holes]) for outer, holes in found]


def _moved(segment, scale: float, shift) -> tuple:
    kind, *p = segment
    size = [p.pop() * scale] if kind == "circle" else []
    return kind, *(((q[0] + shift[0]) * scale, (q[1] + shift[1]) * scale) for q in p), *size


def _face(outer: list, holes: list[list]):
    import build123d as bd
    up = lambda q: (*q, 0)

    def wire(loop):
        if loop[0][0] == "circle":
            return bd.Wire.make_circle(loop[0][2], bd.Plane(up(loop[0][1])))
        edges = []
        for kind, *p in loop:
            if kind == "arc" and not math.isfinite(_arc(*p)[1]):
                kind, p = "line", [p[0], p[-1]]
            p = [up(q) for q in p]
            edges.append(bd.Edge.make_line(*p) if kind == "line" else bd.Edge.make_three_point_arc(*p) if kind == "arc" else bd.Edge.make_bezier(*p))
        return bd.Wire(edges)
    for turn in ([outer, *holes], [_straight(loop) for loop in (outer, *holes)]):
        with suppress(Exception):  # the kernel's own errors have many types
            face = bd.Face(wire(turn[0]), [wire(loop) for loop in turn[1:]])
            if face.is_valid and face.area > 1e-12:
                return face if face.normal_at().Z > 0 else -face
    raise DesignError("an outline in this drawing is too tangled to make a face of", "simplify it in the drawing program")


def _straight(loop: list) -> list:
    ring = _points(loop)
    return [("line", tuple(p), tuple(q)) for p, q in zip(ring, np.roll(ring, -1, axis=0))]


def solid(flat: list, h: float):
    """Faces that don't overlap, pulled up from Z=0."""
    import build123d as bd
    return bd.Part(bd.Compound([bd.Solid.extrude(face, bd.Vector(0, 0, h)) for face in flat]).wrapped)
