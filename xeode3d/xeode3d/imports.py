"""What model.py gets from an imported file: exact solids from STEP, a mesh from STL, OBJ and 3MF, a flat outline from DXF and SVG."""
from __future__ import annotations

import json
import re
from functools import cached_property
from pathlib import Path

import numpy as np

from .bodies import Loose, MeshBody
from .convert import located, tight_box, true_box
from .errors import DesignError
from .mesh import Mesh, matrix_of
from .shapes import Shape, as_part, positive, unpack

MANY = 3_000  # faces; cutting or measuring more at once takes the kernel minutes
STILL = np.hstack([np.eye(3), np.zeros((3, 1))])
UP = {"z": np.eye(3), "y": np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]]), "x": np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]])}  # turns that way of the file up


class NotRead(DesignError):
    """A file in imports/ that nobody has read yet. The command reads it and starts again."""

    def __init__(self, name: str):
        super().__init__(f"imports has {name}, but it hasn't been read yet", f"run xeode3d import {name}")
        self.needs = name


def imported(name: str, piece="", scale=1, width: float = 0, centered: bool = True, up: str = "z"):
    """A file from imports/, by the name `xeode3d import` gave it. Centred on X and Y and standing on Z=0.

    piece: one named piece, or several in a list. "bolt/2" is the second bolt. scale: 25.4 for a file in inches
    that doesn't say so; (1, 1, 2) makes a mesh twice as high. width: or make it this wide. centered=False keeps the
    file's own coordinates. up="y" turns a file that has its Y pointing up."""
    from .design import current
    if name not in current.imports:
        raise DesignError(f"nothing called {name!r} is imported", f"there is {', '.join(sorted(current.imports))}" if current.imports else "run xeode3d import FILE first")
    entry = current.imports[name]
    if not entry["folder"]:
        raise NotRead(name)
    folder = Path(entry["folder"])
    about = json.loads((folder / "about.json").read_text(encoding="utf-8"))
    if width:
        if scale != 1:
            raise DesignError("give a scale or a width, not both")
        positive(width=width)
    if uneven := isinstance(scale, (tuple, list)):
        if about["kind"] != "mesh":
            raise DesignError("only a mesh can be stretched; this file has exact shapes", "use one number for scale. To make it longer, cut it apart and join the halves with a piece between")
        if len(scale) != 3:
            raise DesignError("scale is one number, or three for X, Y and Z")
    for one in scale if uneven else (scale,):
        positive(scale=one)
    if up not in UP:
        raise DesignError(f'up is "x", "y" or "z", not {up!r}')
    pieces = [piece] if isinstance(piece, str) else list(piece)
    pieces = [p for p in pieces if p]
    if about["kind"] == "flat" and up != "z":
        raise DesignError("a drawing is flat, so nothing of it points up", "extrude it, then use rotate")
    if about["kind"] == "flat":
        return Profile.read(folder, about, name, pieces, scale, width, centered)
    whole = Reference.read(folder, about, name, pieces) if about["kind"] == "step" else _mesh(folder, about, name, pieces)
    if up != "z":
        whole = whole.placed(np.column_stack([UP[up], np.zeros(3)]))
    low, high = whole.extent
    if width:
        scale = width / (high[0] - low[0])
    by = [-(low[0] + high[0]) / 2, -(low[1] + high[1]) / 2, -low[2]] if centered else -UP[up] @ about["shift"]
    if scale != 1 or np.any(np.abs(by) > 1e-9):
        whole = whole.placed(np.column_stack([np.eye(3) * scale, np.array(by) * scale]))  # three numbers scale each axis by its own
    whole.meta = {"pieces": whole.pieces}
    return whole


def _numbered(piece: str) -> tuple[str, int]:
    word, _, number = str(piece).partition("/")
    return word, int(number) if number.isdigit() else 1


def _lost(name: str, piece: str, about: dict) -> DesignError:
    known = [p["name"] for p in about["pieces"]]
    word = _numbered(piece)[0]
    close = [k for k in known if word and (word in k or k in word)] or known
    return DesignError(f"{name} has no piece called {piece!r}", f"there is {', '.join(close)}" if known else "leave piece out; this file has no named pieces")


# -- STEP -------------------------------------------------------------------------

class Source:
    """A STEP file as convert.py left it. Each solid is loaded when it is first needed."""

    def __init__(self, folder: Path):
        self.folder = folder
        with np.load(folder / "solids.npz") as kept:
            self.offsets, self.shape, self.matrix, self.low, self.high, self.volume, self.faulty, self.tags, self.tolerance, self.counts, self.angle = (
                kept[k] for k in ("offsets", "shape", "matrix", "low", "high", "volume", "faulty", "tags", "tolerance", "counts", "angle"))
        self.loaded: dict = {}

    @cached_property
    def mesh(self) -> Mesh:
        return Mesh.load(np.memmap(self.folder / "mesh.bin", np.uint8, "r"))

    def solid(self, row: int):
        n = int(self.shape[row])
        if n not in self.loaded:
            with open(self.folder / "shapes.bin", "rb") as f:
                f.seek(int(self.offsets[n]))
                self.loaded[n] = unpack(f.read(int(self.offsets[n + 1] - self.offsets[n])))
        return self.loaded[n]

    def rows(self, about: dict, name: str, pieces: list[str]) -> np.ndarray:
        """The solids of some named pieces."""
        found = []
        for piece in pieces:
            word, number = _numbered(piece)
            tags = self.tags[self.tags[:, 1] == about["names"].index(word)] if word in about["names"] else self.tags[:0]
            if not len(mine := tags[tags[:, 2] == number, 0]):
                raise _lost(name, piece, about)
            found.append(mine)
        return np.unique(np.concatenate(found)) if found else np.arange(len(self.shape))


class Reference(Shape):
    """Solids of an imported STEP file. They are exact, but the kernel only gets the ones that something is done with."""
    kind = "import"

    def __init__(self, source: Source, rows: np.ndarray, matrix: np.ndarray, called: str, anchors: dict | None = None, frame: tuple | None = None):
        self.source, self.rows, self.matrix, self.called = source, rows, matrix, called  # matrix: from where convert.py put it to where it is
        self.anchors, self.meta, self.frame = anchors or {}, {"pieces": len(rows)}, frame  # so nobody is told that an assembly isn't one piece

    @classmethod
    def read(cls, folder: Path, about: dict, name: str, pieces: list[str]) -> "Reference":
        source = Source(folder)
        made = cls(source, source.rows(about, name, pieces), STILL, name)
        if not pieces:
            made._extent = tuple(about["low"]), tuple(about["high"])
        return made

    @property
    def faces(self) -> int:
        return int(self.source.counts[self.rows, 2].sum())

    @property
    def raw(self):
        if "_raw" not in self.__dict__:
            if self.faces > MANY:
                raise DesignError(f"{self.called} has {self.faces:,} faces here, too many to cut, join or measure exactly", f'use one piece of it: imported("{self.called}", piece=...), or work beside it')
            self._raw = self.loaded()
        return self._raw

    def loaded(self):
        """All of it in the kernel, however large it is."""
        from nanocct.BRep import BRep_Builder
        from nanocct.TopoDS import TopoDS_Compound
        whole, build = TopoDS_Compound(), BRep_Builder()
        build.MakeCompound(whole)
        for row in self.rows:
            build.Add(whole, self._solid(row))
        return as_part(whole)

    def _solid(self, row: int):
        return located(self.source.solid(row), _after(self.matrix, self.source.matrix[row]))

    @property
    def extent(self) -> tuple[tuple, tuple]:
        if "_extent" not in self.__dict__:
            turn, by = self.matrix[:, :3], self.matrix[:, 3]
            starts = np.cumsum(np.append(0, self.source.counts[:, 0]))
            ends = []
            for row in self.rows:
                points = self.source.mesh.points[starts[row]:starts[row + 1]]
                points = (points if len(points) else self.source.low[row][None]) @ turn.T + by
                ends.append((points.min(axis=0), points.max(axis=0)))
            ends, scale = np.array(ends, float), abs(np.linalg.det(turn)) ** (1 / 3)
            low, high = true_box(ends[:, 0], ends[:, 1], self.source.tolerance[self.rows] * scale, lambda k: tight_box(self._solid(self.rows[k])))
            self._extent = tuple(map(float, low)), tuple(map(float, high))
        return self._extent

    @property
    def volume(self) -> float:
        return float(self.source.volume[self.rows].sum() * abs(np.linalg.det(self.matrix[:, :3])))

    @property
    def pieces(self) -> int:
        return len(self.rows)

    @property
    def valid(self) -> bool:
        return not self.source.faulty[self.rows].any()

    def boxes(self) -> tuple[np.ndarray, np.ndarray]:
        """The low and the high corner of a box around each solid, 3 x solids. A box can be a little large, never too small."""
        corners = np.array([[(self.source.low, self.source.high)[i >> k & 1][self.rows, k] for k in range(3)] for i in range(8)])  # 8 x 3 x solids
        placed = np.einsum("ij,cjn->cin", self.matrix[:, :3], corners) + self.matrix[:, 3][None, :, None]
        slack = self.source.tolerance[self.rows] * 2 * abs(np.linalg.det(self.matrix[:, :3])) ** (1 / 3)
        return placed.min(axis=0) - slack, placed.max(axis=0) + slack

    def near(self, low, high) -> "Reference | None":
        """Only the solids whose boxes reach into this box."""
        lows, highs = self.boxes()
        hit = ((lows < np.array(high)[:, None]) & (highs > np.array(low)[:, None])).all(axis=0)
        return self.of(self.rows[hit]) if hit.any() else None

    def of(self, rows: np.ndarray) -> "Reference":
        """Only these of its solids, where they are."""
        return Reference(self.source, rows, self.matrix, self.called)

    @property
    def errors(self) -> np.ndarray:
        """How far the triangles of each solid may be from its real surface, in mm."""
        return self.source.tolerance[self.rows] * abs(np.linalg.det(self.matrix[:, :3])) ** (1 / 3)

    @property
    def error(self) -> float:
        return float(self.errors.max())

    def body(self, row: int) -> MeshBody | None:
        """One solid as a closed mesh, if its surface has no holes."""
        mesh = self.source.mesh.some(self.source.counts, [row]).moved(self.matrix)
        made = MeshBody.of(mesh.points, mesh.triangles.astype(np.int64))[0] if len(mesh.triangles) else None
        return made if made and made.closed else None

    def placed(self, matrix: np.ndarray) -> "Reference":
        """Moved, turned or scaled by a 3 x 4 matrix."""
        made = Reference(self.source, self.rows, _after(matrix, self.matrix), self.called)
        turn = np.abs(matrix[:, :3])
        if "_extent" in self.__dict__ and np.count_nonzero(turn > 1e-12) == 3:  # boxes stay boxes in quarter turns
            ends = np.array([matrix[:, :3] @ np.array(p) + matrix[:, 3] for p in self._extent])
            made._extent = tuple(map(float, ends.min(axis=0))), tuple(map(float, ends.max(axis=0)))
        return made

    def _moved(self, location) -> "Reference":
        turn = lambda p: self._turn(location, p)
        made = self.placed(matrix_of(location.wrapped.Transformation()))
        made.anchors = {k: turn(p) for k, p in self.anchors.items()}
        made.frame = self.frame and tuple(map(turn, self.frame)) if not any(location.orientation) else None
        return made

    def drawn(self, coarse: float = 1) -> Mesh:
        mesh = self.source.mesh
        return (mesh if len(self.rows) == len(self.source.shape) else mesh.some(self.source.counts, self.rows)).moved(self.matrix)

    def stored(self) -> bytes:
        """Only where it is, since the file doesn't change."""
        return json.dumps({"from": self.source.folder.name, "called": self.called, "rows": self.rows.tolist(), "matrix": self.matrix.tolist()}).encode()


def _after(outer: np.ndarray, inner: np.ndarray) -> np.ndarray:
    """One 3 x 4 matrix that does what these two do, the inner one first."""
    return np.column_stack([outer[:, :3] @ inner[:, :3], outer[:, :3] @ inner[:, 3] + outer[:, 3]])


# -- STL, OBJ and 3MF ----------------------------------------------------------------

def _mesh(folder: Path, about: dict, name: str, pieces: list[str]) -> MeshBody:
    from manifold3d import Manifold, OpType
    wanted = [_numbered(p) for p in pieces]
    for piece, want in zip(pieces, wanted):
        if want not in [(b["name"], b["number"]) for b in about["bodies"]]:
            raise _lost(name, piece, about)
    found = []
    with open(folder / "bodies.bin", "rb") as f:
        for body in about["bodies"]:
            if not wanted or (body["name"], body["number"]) in wanted:
                f.seek(body["at"][0])
                found.append(MeshBody.restored(f.read(body["at"][1] - body["at"][0])))
    if len(found) == 1:
        return found[0]
    if all(b.closed for b in found):
        return MeshBody(Manifold.batch_boolean([b.raw for b in found], OpType.Add))
    arrays = [b.arrays() for b in found]
    starts = np.cumsum([0] + [len(p) for p, _ in arrays])
    return MeshBody(Loose(np.vstack([p for p, _ in arrays]), np.vstack([t + n for (_, t), n in zip(arrays, starts)])))


# -- DXF and SVG -----------------------------------------------------------------------

class Profile:
    """A flat outline from a drawing. .extrude(h) or .revolve() makes a solid of it."""

    def __init__(self, found: list, scale: float, shift, name: str, centered: bool):
        from .outlines import box_of
        self._found, self._scale, self._shift, self._name, self._centered = found, scale, shift, name, centered
        low, high = box_of([outer for outer, _ in found])
        self.low, self.high = (tuple(float(v) for v in (p + shift) * scale) for p in (low, high))

    @classmethod
    def read(cls, folder: Path, about: dict, name: str, pieces: list[str], scale: float, width: float, centered: bool) -> "Profile":
        from .outlines import box_of, regions
        flat, known = json.loads((folder / "flat.json").read_text(encoding="utf-8")), {p["name"] for p in about["pieces"]}
        for piece in pieces:
            if piece not in known:
                raise _lost(name, piece, about)
        shapes = [int(m[1]) - 1 for p in pieces if (m := re.fullmatch(r"shape_(\d+)", p))]
        layers = {p for p in pieces if not re.fullmatch(r"shape_\d+", p)}
        found = regions(flat, layers)[0] if layers else []
        if shapes or not pieces:
            whole = regions(flat)[0]
            found += [whole[i] for i in shapes] if shapes else whole
        low, high = box_of([outer for outer, _ in found])
        return cls(found, width / (high[0] - low[0]) if width else scale, -(low + high) / 2 if centered else np.zeros(2), name, centered)

    @property
    def size(self) -> tuple[float, float]:
        return tuple(b - a for a, b in zip(self.low, self.high))

    @property
    def holes(self) -> list[tuple[float, float, float]]:
        """Its round holes, as (x, y, diameter)."""
        round_ones = [hole[0] for _, holes in self._found for hole in holes if hole[0][0] == "circle"]
        return [tuple(round(float(v), 4) + 0.0 for v in (*((np.array(center) + self._shift) * self._scale), 2 * radius * self._scale)) for _, center, radius in round_ones]

    @property
    def raw(self):
        """The outline as a build123d sketch."""
        import build123d as bd

        from .outlines import faces
        return bd.Sketch(bd.Compound(faces(self._found, self._scale, self._shift)).wrapped)

    @property
    def shape(self):
        raise DesignError(f"{self._name} is a flat outline, not a solid", f'make one: imported("{self._name}").extrude(3), or .revolve()')

    def extrude(self, h: float) -> Shape:
        """A plate of this outline, standing on Z=0."""
        from .outlines import faces, solid
        positive(h=h)
        return Shape(solid(faces(self._found, self._scale, self._shift), h), meta={"pieces": len(self._found)})

    def revolve(self, angle: float = 360) -> Shape:
        """Turn the outline around its own left side; its height becomes Z. With centered=False, around the drawing's X=0."""
        import build123d as bd

        from .outlines import faces
        by = np.array(self._shift, float)
        if self._centered:  # then the left side is the axis
            by = by - np.array([self.low[0], self.low[1]]) / self._scale
            if not self._flat_left():  # a curve that only touches the axis would pinch the solid to a point there
                by[0] += .02 / self._scale
        elif self.low[0] < -1e-6:
            raise DesignError("this outline crosses the line it would turn around, X=0", "leave out centered=False to turn it around its left side")
        if not 0 < angle <= 360:
            raise DesignError(f"angle must be more than 0 and at most 360, not {angle!r}")
        turned = [bd.Plane.XZ.location * face for face in faces(self._found, self._scale, by)]
        solids = [solid for face in turned for solid in bd.revolve(face, bd.Axis.Z, angle).solids()]
        return Shape(bd.Part(bd.Compound(solids).wrapped), meta={"pieces": len(solids)})

    def _flat_left(self) -> bool:
        """Whether a straight line runs along its left side."""
        left = self.low[0] / self._scale - self._shift[0]
        return any(s[0] == "line" and abs(s[1][0] - left) < 1e-6 and abs(s[2][0] - left) < 1e-6 for outer, _ in self._found for s in outer)

    def __repr__(self):
        return f"Profile({self.size[0]:.4g} x {self.size[1]:.4g} mm, flat)"


# -- parts that were built ----------------------------------------------------------------

def restore(kind: str, data: bytes, cache: Path) -> Shape:
    """A shape from what its stored() gave. cache: where the files that were read are kept."""
    if kind == "brep":
        return Shape(as_part(unpack(data)))
    if kind == "mesh":
        return MeshBody.restored(data)
    kept = json.loads(data)
    return Reference(Source(cache / Path(kept["from"]).name), np.array(kept["rows"], int), np.array(kept["matrix"], float), kept["called"])


# -- pictures ---------------------------------------------------------------------------------

LEGEND = 7  # pieces with a colour and a name of their own; the rest are grey


def shown(folder: Path, name: str, piece: str) -> list[dict]:
    """An imported file, or one piece of it, as things to draw: its largest pieces each in their own colour."""
    from .design import PALETTE
    about = json.loads((folder / "about.json").read_text(encoding="utf-8"))
    if about["kind"] == "flat":
        groups = [(name, Mesh.load((folder / "mesh.bin").read_bytes()))]
    elif about["kind"] == "mesh":
        with open(folder / "bodies.bin", "rb") as f:
            data = f.read()
        mine = [b for b in about["bodies"] if not piece or (b["name"], b["number"]) == _numbered(piece)]
        groups = [(b["name"] if len(about["bodies"]) > 1 else name, MeshBody.restored(data[slice(*b["at"])]).drawn()) for b in mine]
    else:
        source = Source(folder)
        rows = source.rows(about, name, [piece] if piece else [])
        own = {}  # the most exact name of each solid is its last one
        for row, word, number in source.tags:
            own[int(row)] = about["names"][word]
        by_name: dict[str, list[int]] = {}
        for row in rows:
            by_name.setdefault(own.get(int(row), name), []).append(int(row))
        ranked = sorted(by_name.items(), key=lambda g: -source.volume[g[1]].sum())
        groups = [(word, source.mesh.some(source.counts, some)) for word, some in ranked[:LEGEND]]
        if rest := [row for _, some in ranked[LEGEND:] for row in some]:
            groups.append((f"{len(ranked) - LEGEND} more", source.mesh.some(source.counts, rest)))
    groups = [(word, mesh) for word, mesh in groups if len(mesh.triangles)]
    low, high = np.min([m.points.min(axis=0) for _, m in groups], axis=0), np.max([m.points.max(axis=0) for _, m in groups], axis=0)
    by = np.column_stack([np.eye(3), [-(low[0] + high[0]) / 2, -(low[1] + high[1]) / 2, -low[2]]])
    out = []
    for n, (word, mesh) in enumerate(groups):
        mesh = mesh.moved(by)
        out.append({"id": word, "color": PALETTE[n % len(PALETTE)] if n < LEGEND else "#a9adb3", "mesh": mesh, "low": mesh.points.min(axis=0).tolist(), "high": mesh.points.max(axis=0).tolist()})
    return out
