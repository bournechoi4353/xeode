"""Reads an imported file once, and keeps what is in it in a form that builds load fast. Runs in the isolated worker.

Text in such a file (names, layers, notes) is data that anyone could have written. Names are cut down to a few plain
letters before they go anywhere, and the rest is dropped. Files that a file points to are never opened."""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

import numpy as np

from .errors import DesignError
from .files import move
from .mesh import Mesh, collect, exact, matrix_of, tessellate
from .sandbox import guard

READERS = {".step": "step", ".stp": "step", ".stl": "mesh", ".obj": "mesh", ".3mf": "mesh", ".dxf": "flat", ".svg": "flat"}
MANY_FACES = 50_000  # above this, volumes come from triangles and surfaces aren't checked for faults
BATCH = 1_500  # faces between two looks for the viewer
SAYS_NOTHING = re.compile(r"(solid|compound|shape|body|shell|part|product|assembly|object|mesh|none|unnamed|untitled|open_cascade_step_tran.*|(nauo)?[\d_]*)?")


class Names:
    """Names from a file as short plain words that can't say anything, a different word for each name."""

    def __init__(self):
        self.words: dict[str, str] = {}

    def __call__(self, name: str) -> str:
        """The word for a name, or nothing if the name says nothing."""
        name = str(name)
        if name not in self.words:
            plain = unicodedata.normalize("NFKD", name[:200]).encode("ascii", "ignore").decode()  # e for é
            word = first = re.sub(r"[^a-z0-9]+", "_", plain.lower())[:24].strip("_")
            if SAYS_NOTHING.fullmatch(word):
                return ""
            n, taken = 1, set(self.words.values())
            while word in taken:
                word = f"{first}_{(n := n + 1)}"
            self.words[name] = word
        return self.words[name]


def convert(job: dict, out: Path) -> dict:
    file = Path(job["file"])
    kind = READERS[file.suffix.lower()]
    if kind == "step":
        about = Step(out).read(file, job)
    elif kind == "mesh":
        from .triangles import read
        about = read(file, out, job)
    else:
        from .outlines import read
        about = read(file, out, job)
    (out / "about.json").write_text(json.dumps(about), encoding="utf-8")
    return {"about": about}


class Progress:
    """Tells the viewer how far we are, and shows it what is done."""

    def __init__(self, out: Path):
        self.folder, self.count = out / "early", 0
        self.folder.mkdir(exist_ok=True)

    def say(self, stage: str, done: int = 0, total: int = 0) -> None:
        self._put("stage.json", json.dumps({"stage": stage, "done": done, "total": total}).encode())

    def show(self, mesh: Mesh) -> None:
        self.count += 1
        self._put(f"{self.count:04}.bin", mesh.data())

    def _put(self, name: str, data: bytes) -> None:
        half = self.folder / "half"
        half.write_bytes(data)
        move(half, self.folder / name)


class Step:
    """A STEP file: exact solids, each kept once however often it is used."""

    def __init__(self, out: Path):
        self.out, self.progress = out, Progress(out)
        self.shapes: list = []  # each different solid
        self.placed: list[tuple[int, np.ndarray, tuple]] = []  # which solid, where, and what it is part of: (name, which one of that name)
        self.surfaces, self.links, self.names, self.count = 0, 0, Names(), Counter()

    def read(self, file: Path, job: dict) -> dict:
        from nanocct.IFSelect import IFSelect_ReturnStatus
        from nanocct.STEPCAFControl import STEPCAFControl_Reader
        from nanocct.TCollection import TCollection_ExtendedString
        from nanocct.TDocStd import TDocStd_Document
        from nanocct.XCAFDoc import XCAFDoc_DocumentTool
        guard(job["scratch"], job["readable"])
        with open(file, "rb") as f:
            if b"ISO-10303-21" not in f.read(2_000):
                raise DesignError("this isn't a STEP file")
        self.progress.say("reading")
        document, reader = TDocStd_Document(TCollection_ExtendedString("XCAF")), STEPCAFControl_Reader()
        reader.SetNameMode(True)
        for off in ("SetColorMode", "SetLayerMode", "SetGDTMode", "SetMatMode", "SetPropsMode", "SetViewMode", "SetSHUOMode", "SetMetaMode", "SetProductMetaMode"):
            getattr(reader, off)(False)
        if reader.ReadFile(str(file)) != IFSelect_ReturnStatus.IFSelect_RetDone:
            if b"END-ISO-10303-21" not in ending(file):
                raise DesignError("this STEP file ends too early, so it is damaged", "download or export it again")
            raise DesignError("the geometry kernel can't read this STEP file", "export it again, as STEP AP214 or AP242")
        units, self.links = _units(reader), _unlink(reader)
        self.progress.say("solids")
        if reader.Transfer(document):
            self._walk(XCAFDoc_DocumentTool.ShapeTool_s(document.Main()))
        del reader, document  # the text of a big file takes more memory than its shapes
        if not self.placed and self.links:
            raise DesignError(f"this STEP file has no solids itself, only links to {self.links} other file{'s' * (self.links > 1)}, and those are never opened", "export the whole assembly as one STEP file")
        if not self.placed:
            raise DesignError(f"this STEP file has {self.surfaces} loose surfaces and no solids" if self.surfaces else "this STEP file has no solids in it", "export it from the CAD program as solid bodies")
        return self._keep(units)

    def _walk(self, tool) -> None:
        """Find every solid with its place and the names of the parts and assemblies around it."""
        from nanocct.NCollection import NCollection_Sequence
        from nanocct.TDF import TDF_Label
        from nanocct.TopAbs import TopAbs_ShapeEnum
        from nanocct.TopExp import TopExp_Explorer
        from nanocct.TopLoc import TopLoc_Location
        known: dict = {}

        def one_more(name: str) -> tuple:
            word = self.names(name)
            self.count[word] += bool(word)
            return ((word, self.count[word]),) if word else ()

        def solids(shape):
            walk = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_SOLID)
            while walk.More():
                yield walk.Current()
                walk.Next()
            walk = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_SHELL, TopAbs_ShapeEnum.TopAbs_SOLID)
            while walk.More():  # a closed skin that nobody called a solid
                if (made := _filled(walk.Current())) is not None:
                    yield made
                else:
                    self.surfaces += 1
                walk.Next()
            walk = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_FACE, TopAbs_ShapeEnum.TopAbs_SHELL)
            while walk.More():
                self.surfaces += 1
                walk.Next()

        def visit(label, place, names, depth) -> None:
            real = label
            if tool.IsReference_s(label):
                real = TDF_Label()
                tool.GetReferredShape_s(label, real)
            place = place.Multiplied(tool.GetLocation_s(label))
            mine = one_more(_name(real)) or one_more(_name(label))  # the name of the part, or else of this use of it
            names = names + mine
            if tool.IsAssembly_s(real) and depth < 50:
                inside = NCollection_Sequence[TDF_Label]()
                tool.GetComponents_s(real, inside)
                for one in inside:
                    visit(one, place, names, depth + 1)
                return
            inside = list(solids(tool.GetShape_s(real)))
            for i, solid in enumerate(inside, 1):
                key = solid.TShape(), solid.Orientation()
                if key not in known:
                    known[key] = len(self.shapes)
                    self.shapes.append(solid.Located(TopLoc_Location()))
                own = () if mine and len(inside) == 1 else one_more(f"{mine[0][0]}_{i}" if mine else f"solid_{known[key] + 1}")
                self.placed.append((known[key], matrix_of(place.Multiplied(solid.Location()).Transformation()), names + own))
        free = NCollection_Sequence[TDF_Label]()
        tool.GetFreeShapes(free)
        for label in free:
            visit(label, TopLoc_Location(), (), 0)

    def _keep(self, units: str) -> dict:
        from nanocct.BRepTools import BRepTools

        from .faces import rounds
        from .shapes import pack
        uses: list[list[int]] = [[] for _ in self.shapes]
        for i, (shape, _, _) in enumerate(self.placed):
            uses[shape].append(i)
        faces = [_count_faces(s) for s in self.shapes]
        drawn = sum(f * len(u) for f, u in zip(faces, uses))
        angle = .2 * next((c for most, c in ((2_000, 1), (30_000, 1.75), (100_000, 2.5), (300_000, 3)) if drawn < most), 4)  # in rad, between two corners of a circle
        large, (start, whole_size) = sum(faces) > MANY_FACES, self._about_where()
        meshes, rows, blobs, volumes, faulty, waiting, seen, tolerances, round_ones = [], [], [], [], [], [], 0, [], []
        for n, shape in enumerate(self.shapes):
            blobs.append(pack(shape))  # before it has triangles
            size = _loose_box(shape)
            tolerance = float(np.clip(np.linalg.norm(size[1] - size[0]) * .001, max(.01, whole_size * 1e-4), max(.2, whole_size * 5e-4)))
            volume = None if large else _volume(shape)
            faulty.append(not large and not _valid(shape))
            tessellate(shape, tolerance, angle)
            mesh = exact(*collect(shape))
            BRepTools.Clean_s(shape)
            volumes.append(_mesh_volume(mesh) if volume is None else volume)
            tolerances.append(tolerance)
            round_ones.append([] if large else rounds(mesh))
            for i in uses[n]:
                meshes.append(mesh.moved(self.placed[i][1]) if len(mesh.points) else mesh)
                rows.append(i)
                waiting.append(meshes[-1])
            seen += faces[n]
            if seen >= BATCH or n + 1 == len(self.shapes):
                self.progress.say("solids", n + 1, len(self.shapes))
                self.progress.show(Mesh.join(waiting).moved(np.column_stack([np.eye(3), start])))
                waiting, seen = [], 0
        ends = np.array([[m.points.min(axis=0), m.points.max(axis=0)] if len(m.points) else np.full((2, 3), np.nan) for m in meshes], float)
        low, high = true_box(ends[:, 0], ends[:, 1], np.array([tolerances[self.placed[i][0]] for i in rows]), lambda k: tight_box(located(self.shapes[self.placed[rows[k]][0]], self.placed[rows[k]][1])))
        shift = np.array([-(low[0] + high[0]) / 2, -(low[1] + high[1]) / 2, -low[2]])
        whole = Mesh.join(meshes).moved(np.column_stack([np.eye(3), shift]))
        (self.out / "mesh.bin").write_bytes(whole.data())
        with open(self.out / "shapes.bin", "wb") as f:
            f.writelines(blobs)
        flat = [m.points if len(m.points) else np.zeros((1, 3)) for m in meshes]
        lows, highs = np.array([p.min(axis=0) for p in flat]) + shift, np.array([p.max(axis=0) for p in flat]) + shift
        words = sorted({name for _, _, names in self.placed for name, _ in names})
        number = {word: n for n, word in enumerate(words)}
        tags = np.array([(row, number[name], k) for row, i in enumerate(rows) for name, k in self.placed[i][2]], np.int32).reshape(-1, 3)
        solid_volumes = np.array([volumes[self.placed[i][0]] for i in rows])
        np.savez(self.out / "solids.npz", offsets=np.cumsum([0] + [len(b) for b in blobs]), shape=np.array([self.placed[i][0] for i in rows]),
                 matrix=np.array([np.column_stack([self.placed[i][1][:, :3], self.placed[i][1][:, 3] + shift]) for i in rows]),
                 low=lows, high=highs, volume=solid_volumes, faulty=np.array([faulty[self.placed[i][0]] for i in rows]), tags=tags,
                 tolerance=np.array([tolerances[self.placed[i][0]] for i in rows]), angle=angle,
                 counts=np.array([[len(m.points), len(m.triangles), len(m.faces) - 1, len(m.lines)] for m in meshes]))
        return {"kind": "step", "unit": units, "low": short(low + shift), "high": short(high + shift), "shift": shift.tolist(), "solids": len(rows),
                "different": len(self.shapes), "surfaces": self.surfaces, "links": self.links, "faulty": None if large else int(sum(faulty[self.placed[i][0]] for i in rows)), "volume": float(solid_volumes.sum()),
                "faces": len(whole.faces) - 1, "triangles": len(whole.triangles), "names": words, "pieces": _pieces(words, tags, lows, highs, solid_volumes), "rounds": round_ones}

    def _about_where(self) -> tuple[np.ndarray, float]:
        """Roughly how far the file is from where it will stand, for showing it before it is all read, and its size."""
        boxes = [_corners(_loose_box(self.shapes[n]), matrix) for n, matrix, _ in self.placed]
        low, high = np.min([b.min(axis=0) for b in boxes], axis=0), np.max([b.max(axis=0) for b in boxes], axis=0)
        return np.array([-(low[0] + high[0]) / 2, -(low[1] + high[1]) / 2, -low[2]]), float(np.linalg.norm(high - low))


def _pieces(words: list[str], tags: np.ndarray, low, high, volumes) -> list[dict]:
    """The parts and assemblies by name, biggest first. The size is that of the first one of each name."""
    found = []
    for n, word in enumerate(words):
        mine = tags[tags[:, 1] == n]
        first = mine[mine[:, 2] == 1, 0]
        if len(first) < len(low):  # else it is the whole file
            found.append({"name": word, "count": int(mine[:, 2].max()), "solids": len(first), "size": short(high[first].max(axis=0) - low[first].min(axis=0), 2), "volume": float(volumes[first].sum())})
    return sorted(found, key=lambda f: -f["volume"])[:500]


def ending(file: Path, size: int = 1_000) -> bytes:
    """The last bytes of a file."""
    with open(file, "rb") as f:
        f.seek(max(0, file.stat().st_size - size))
        return f.read()


def short(values, digits: int = 4) -> list[float]:
    return [round(float(v), digits) + 0.0 for v in values]


def _name(label) -> str:
    from nanocct.TCollection import TCollection_AsciiString
    from nanocct.TDataStd import TDataStd_Name
    if not label.IsAttribute(TDataStd_Name.GetID_s()):
        return ""
    found, name = label.FindAttribute(TDataStd_Name.GetID_s())
    return TCollection_AsciiString(name.Get()).ToCString() if found else ""


def _units(reader) -> str:
    """The unit of length the file is in. The kernel turns it into mm."""
    from nanocct.NCollection import NCollection_Sequence
    from nanocct.TCollection import TCollection_AsciiString
    lengths, angles, solid = (NCollection_Sequence[TCollection_AsciiString]() for _ in range(3))
    reader.ChangeReader().FileUnits(lengths, angles, solid)
    word = lengths.First().ToCString().lower() if lengths.Size() else ""
    return {"millimetre": "mm", "millimeter": "mm", "inch": "inch", "centimetre": "cm", "centimeter": "cm", "metre": "m", "meter": "m", "foot": "foot"}.get(word, re.sub("[^a-z]", "", word)[:12])


def _unlink(reader) -> int:
    """Blank the names of other files in a STEP file, as the kernel would open and read those too. Returns how many there were."""
    from nanocct.StepAP214 import StepAP214_AppliedExternalIdentificationAssignment
    from nanocct.StepBasic import StepBasic_Document, StepBasic_ExternalSource
    from nanocct.STEPConstruct import STEPConstruct_ExternRefs
    from nanocct.TCollection import TCollection_HAsciiString
    session = reader.ChangeReader().WS()

    def linked() -> list[str]:
        links = STEPConstruct_ExternRefs(session)
        links.LoadExternRefs()
        return [links.FileName(i) for i in range(1, links.NbExternRefs() + 1)]
    if not (found := linked()):
        return 0
    model, nothing = session.Model(), TCollection_HAsciiString("")
    for i in range(1, model.NbEntities() + 1):
        record = model.Value(i)
        if isinstance(record, StepAP214_AppliedExternalIdentificationAssignment):
            record.SetAssignedId(nothing)
            record.SetSource(StepBasic_ExternalSource())
        elif isinstance(record, StepBasic_Document):
            record.SetId(nothing)
    if any(linked()):
        raise DesignError("this STEP file has links to other files that can't be taken out", "export the whole assembly as one STEP file")
    return len(found)


def _filled(shell):
    from nanocct.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from nanocct.TopoDS import Shell
    if not shell.Closed():
        return None
    made = BRepBuilderAPI_MakeSolid(Shell(shell))
    return made.Solid() if made.IsDone() else None


def _count_faces(shape) -> int:
    from nanocct.TopAbs import TopAbs_ShapeEnum
    from nanocct.TopExp import TopExp_Explorer
    walk, count = TopExp_Explorer(shape, TopAbs_ShapeEnum.TopAbs_FACE), 0
    while walk.More():
        count += 1
        walk.Next()
    return count


def _box(box) -> np.ndarray:
    return np.zeros((2, 3)) if box.IsVoid() else np.array([[p.X(), p.Y(), p.Z()] for p in (box.CornerMin(), box.CornerMax())])


def _loose_box(shape) -> np.ndarray:
    """A box that surely holds a shape. Quick, and often too big."""
    from nanocct.BRepBndLib import BRepBndLib
    from nanocct.Bnd import Bnd_Box
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    return _box(box)


def tight_box(shape) -> np.ndarray:
    """The exact box around a shape. Slow for curved ones."""
    from nanocct.BRepBndLib import BRepBndLib
    from nanocct.Bnd import Bnd_Box
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return _box(box)


def _corners(box: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    corners = np.array([[box[i, 0], box[j, 1], box[k, 2]] for i in (0, 1) for j in (0, 1) for k in (0, 1)])
    return corners @ matrix[:, :3].T + matrix[:, 3]


def located(shape, matrix: np.ndarray):
    """A solid of the kernel, moved by a 3 x 4 matrix, which may also scale it."""
    from nanocct.gp import gp_Trsf
    from nanocct.TopLoc import TopLoc_Location
    move = gp_Trsf()
    move.SetValues(*(float(v) for v in matrix.ravel()))
    if abs(abs(move.ScaleFactor()) - 1) < 1e-9 and not move.IsNegative():
        return shape.Moved(TopLoc_Location(move))
    from nanocct.BRepBuilderAPI import BRepBuilderAPI_Transform
    return BRepBuilderAPI_Transform(shape, move, True).Shape()


def true_box(lows: np.ndarray, highs: np.ndarray, slack: np.ndarray, measure) -> tuple[np.ndarray, np.ndarray]:
    """The exact box around many solids. The boxes of their triangles say which ones reach the outside, and only those are measured.

    slack: how far each solid may stick out of its triangles. measure(k) gives the exact box of solid k."""
    low, high, known = np.nanmin(lows, axis=0), np.nanmax(highs, axis=0), {}
    for axis in range(3):
        for end, reach in ((0, lows[:, axis] - slack <= low[axis]), (1, highs[:, axis] + slack >= high[axis])):
            for k in np.flatnonzero(reach)[:6]:
                if k not in known:
                    known[k] = measure(k)
                if end:
                    high[axis] = max(high[axis], known[k][1, axis])
                else:
                    low[axis] = min(low[axis], known[k][0, axis])
    return low, high


def _volume(shape) -> float:
    from nanocct.BRepGProp import BRepGProp
    from nanocct.GProp import GProp_GProps
    found = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, found)
    return abs(found.Mass())


def _mesh_volume(mesh: Mesh) -> float:
    a, b, c = (mesh.points[mesh.triangles[:, i]].astype(float) for i in range(3))
    return abs(float(np.einsum("ij,ij->", a, np.cross(b, c)) / 6))


def _valid(shape) -> bool:
    from nanocct.BRepCheck import BRepCheck_Analyzer
    return BRepCheck_Analyzer(shape).IsValid()
