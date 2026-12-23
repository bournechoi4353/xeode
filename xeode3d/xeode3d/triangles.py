"""Reads the files that hold only triangles: STL, OBJ and 3MF. Nothing that they point to is opened."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np

from .bodies import MeshBody
from .convert import Names, Progress, ending, short
from .errors import DesignError
from .faces import rounds
from .mesh import Mesh
from .sandbox import guard

UNPACKED = 3_000_000_000  # bytes; a small zip file can be made to unpack into far more than any real design
SPLIT = 50  # a body in more pieces than this is a texture or a lattice, so its pieces aren't worth naming
UNITS = (("micron", .001), ("mm", 1), ("cm", 10), ("inch", 25.4), ("foot", 304.8), ("m", 1000))  # as 3MF counts them


def read(file: Path, out: Path, job: dict) -> dict:
    import trimesh  # noqa: F401  (loaded before the guard, which would slow it)
    if file.suffix.lower() == ".3mf":
        import lib3mf  # noqa: F401
    guard(job["scratch"], job["readable"])
    progress, names = Progress(out), Names()
    progress.say("reading")
    unit, found = {".stl": _stl, ".obj": _obj, ".3mf": _three}[file.suffix.lower()](file)
    found = [(name, points, triangles) for name, points, triangles in found if len(triangles)]
    if not found:
        raise DesignError("there are no triangles in this file")
    if any(not np.isfinite(points).all() for _, points, _ in found):
        raise DesignError("this file has points that aren't numbers")
    progress.say("solids", 0, len(found))
    bodies = _bodies(found, file.suffix.lower() == ".obj")
    low = np.min([b.extent[0] for _, b, _ in bodies], axis=0)
    high = np.max([b.extent[1] for _, b, _ in bodies], axis=0)
    shift = np.array([-(low[0] + high[0]) / 2, -(low[1] + high[1]) / 2, -low[2]])
    blobs, meshes, rows, count, at = [], [], [], {}, 0
    for name, body, lids in bodies:
        body = body.placed(np.column_stack([np.eye(3), shift]))
        blobs.append(body.stored())
        meshes.append(body.drawn())
        progress.show(meshes[-1])
        word = names(name) or f"piece_{len(rows) + 1}"
        count[word] = count.get(word, 0) + 1
        rows.append({"name": word, "number": count[word], "at": [at, at := at + len(blobs[-1])], "size": short(np.subtract(*body.extent[::-1]), 2), "low": short(body.extent[0]), "high": short(body.extent[1]), "volume": body.volume,
                     "open": 0 if body.closed else body.raw.rims(), "lids": lids})
    whole = Mesh.join(meshes)
    (out / "mesh.bin").write_bytes(whole.data())
    with open(out / "bodies.bin", "wb") as f:
        f.writelines(blobs)
    pieces = [{"name": r["name"], "count": count[r["name"]], "solids": 1, "size": r["size"], "volume": r["volume"]} for r in rows if r["number"] == 1]
    return {"kind": "mesh", "unit": unit, "low": short(low + shift), "high": short(high + shift), "shift": shift.tolist(), "solids": len(rows), "volume": float(sum(r["volume"] for r in rows)),
            "faces": len(whole.faces) - 1, "triangles": len(whole.triangles), "pieces": sorted(pieces, key=lambda p: -p["volume"]), "bodies": rows, "rounds": [rounds(m) for m in meshes]}


def _bodies(found, one_surface: bool) -> list[tuple[str, MeshBody, int]]:
    """Each named object as a body, with how many holes in it had to be closed.

    one_surface: the names may only mark areas of one body, as OBJ files use them for colours."""
    made = [(name, *MeshBody.of(points, triangles)) for name, points, triangles in found]
    if one_surface and len(made) > 1 and not all(body.closed and not lids for _, body, lids in made):
        starts = np.cumsum([0] + [len(points) for _, points, _ in found])
        whole = MeshBody.of(np.vstack([points for _, points, _ in found]), np.vstack([t + n for (_, _, t), n in zip(found, starts)]))
        if whole[0].closed:
            made = [("", *whole)]
    if len(made) == 1 and made[0][1].closed and 1 < made[0][1].pieces <= SPLIT:
        _, body, lids = made[0]
        return [("", MeshBody(one), lids if not i else 0) for i, one in enumerate(sorted(body.raw.decompose(), key=lambda m: -m.volume()))]
    return made


def _stl(file: Path) -> tuple[str, list]:
    from trimesh.exchange.stl import load_stl
    try:
        with open(file, "rb") as f:
            if (found := _surfaces(load_stl(f))) and len(found[0][2]):
                return "", found
    except (IndexError, ValueError):
        pass
    size, start = file.stat().st_size, file.read_bytes()[:84]
    should, there = int.from_bytes(start[80:], "little"), max(0, size - 84) // 50  # as a binary STL file counts its triangles
    if start.lstrip().startswith(b"solid") and b"endsolid" not in ending(file) or there < should < 1_000 * there:
        raise DesignError("this STL file ends too early, so it is damaged" + (f": it should have {should:,} triangles and stops after {there:,}" if there < should < 1_000 * there else ""), "download or export it again")
    raise DesignError("this isn't an STL file, or there are no triangles in it")


def _obj(file: Path) -> tuple[str, list]:
    from trimesh.exchange.obj import load_obj
    try:  # from memory, since an open file's own path would be used as a name
        return "", _surfaces(load_obj(io.BytesIO(file.read_bytes()), resolver=None, group_material=False, skip_materials=True, split_objects=True))
    except (IndexError, ValueError):
        raise DesignError("this OBJ file is damaged: a face uses a point that isn't there") from None


def _surfaces(loaded: dict) -> list:
    """What trimesh read, as (name, points, triangles)."""
    many = loaded.get("geometry") if "geometry" in loaded else {"": loaded}
    out = []
    for name, one in many.items():
        points, faces = np.asarray(one["vertices"], float).reshape(-1, 3), np.asarray(one["faces"], np.int64)
        if faces.ndim == 2 and faces.shape[1] == 4:  # quads
            faces = np.vstack([faces[:, [0, 1, 2]], faces[:, [0, 2, 3]]])
        out.append((name, points, faces.reshape(-1, 3)))
    return out


# -- 3MF ------------------------------------------------------------------------

def _three(file: Path) -> tuple[str, list]:
    """Everything placed on the plate, at its place and in mm."""
    import lib3mf
    names, extras = _slicer_notes(file)
    model = lib3mf.get_wrapper().CreateModel()
    reader = model.QueryReader("3mf")
    reader.SetStrictModeActive(False)
    try:
        reader.ReadFromFile(str(file))
    except lib3mf.ELib3MFException:
        raise DesignError("this 3MF file can't be read", "save it again from the slicer or the CAD program") from None
    unit, scale = UNITS[int(model.GetUnit())]
    found = []

    def visit(thing, place, name, depth) -> None:
        if int(thing.GetType()) in (2, 3) or depth > 50 or len(found) > 10_000:  # supports
            return
        name = names.get(thing.GetModelResourceID()) or thing.GetName() or name if depth == 0 else name or thing.GetName()
        if thing.IsMeshObject():
            points = np.frombuffer(b"".join(map(bytes, thing.GetVertices())), "<f4").reshape(-1, 3).astype(float)
            triangles = np.frombuffer(b"".join(map(bytes, thing.GetTriangleIndices())), "<u4").reshape(-1, 3).astype(np.int64)
            if np.linalg.det(place[:, :3]) < 0:
                triangles = triangles[:, [0, 2, 1]]
            found.append((name, points @ place[:, :3].T + place[:, 3], triangles))
        elif thing.IsComponentsObject():
            whole = thing.GetModelResourceID()
            for i in range(thing.GetComponentCount()):
                part = thing.GetComponent(i)
                inner = part.GetObjectResource()
                called, kind = extras.get((whole, inner.GetModelResourceID()), ("", "normal_part"))
                if kind == "normal_part":  # not a cutter, a support blocker or an area with other settings
                    visit(inner, _within(place, _matrix(part.GetTransform()) if part.HasTransform() else None), called if thing.GetComponentCount() > 1 and called else name, depth + 1)
    items = model.GetBuildItems()
    while items.MoveNext():
        item = items.GetCurrent()
        start = np.column_stack([np.eye(3) * scale, np.zeros(3)])
        visit(item.GetObjectResource(), _within(start, _matrix(item.GetObjectTransform()) if item.HasObjectTransform() else None), "", 0)
    return unit, found


def _matrix(transform) -> np.ndarray:
    return np.array([[transform.Fields[row][column] for row in range(4)] for column in range(3)], float)


def _within(outer: np.ndarray, inner: np.ndarray | None) -> np.ndarray:
    return outer if inner is None else outer @ np.vstack([inner, [0, 0, 0, 1]])


def _slicer_notes(file: Path) -> tuple[dict, dict]:
    """The names of objects, and the names and kinds of their parts, which Bambu Studio and OrcaSlicer keep in a file of their own."""
    from xml.etree import ElementTree
    try:
        with zipfile.ZipFile(file) as z:
            if sum(i.file_size for i in z.infolist()) > min(UNPACKED, max(100_000_000, 100 * file.stat().st_size)):
                raise DesignError("this 3MF file unpacks into far more than a design needs, so it isn't opened")
            for item in z.infolist():
                if item.filename.lower().endswith((".model", ".config", ".rels", ".xml")):
                    with z.open(item) as f:
                        if b"<!DOCTYPE" in f.read(4_000):
                            raise DesignError("this 3MF file has a document type in it, which the 3MF standard forbids, so it isn't opened")
            try:
                notes = ElementTree.fromstring(z.read("Metadata/model_settings.config"))
            except (KeyError, ElementTree.ParseError):
                return {}, {}
    except zipfile.BadZipFile:
        raise DesignError("this isn't a 3MF file, or only a part of one", "download or export it again") from None
    name = lambda node: next((m.get("value") or "" for m in node.findall("metadata") if m.get("key") == "name"), "")
    number = lambda node: int(node.get("id")) if (node.get("id") or "").isdigit() else -1
    objects = notes.findall("object")
    return {number(o): name(o) for o in objects}, {(number(o), number(p)): (name(p), p.get("subtype") or "normal_part") for o in objects for p in o.findall("part")}
