"""Writing 3MF files for a slicer: every part an object of its own, with its name, standing where it is to be printed."""
from __future__ import annotations

import ctypes
from pathlib import Path

import numpy as np

from .errors import DesignError


def write(path: Path, title: str, bodies: list[dict]) -> None:
    """bodies: id, points and triangles, color, material, and place: where on the plate it goes."""
    import lib3mf
    wrapper = lib3mf.get_wrapper()
    model = wrapper.CreateModel()
    model.SetUnit(lib3mf.ModelUnit.MilliMeter)
    about = model.GetMetaDataGroup()
    for key, value in (("Title", title), ("Application", "xeode3d")):
        about.AddMetaData("", key, value, "xs:string", True)
    materials = model.AddBaseMaterialGroup()
    known: dict[tuple, int] = {}
    for body in bodies:
        look = body["material"], body["color"]
        if look not in known:
            known[look] = materials.AddMaterial(body["material"], wrapper.RGBAToColor(*(int(body["color"][i:i + 2], 16) for i in (1, 3, 5)), 255))
        mesh = model.AddMeshObject()
        mesh.SetName(body["id"])
        points, triangles = np.ascontiguousarray(body["points"], "<f4"), np.ascontiguousarray(body["triangles"], "<u4")
        wrapper.checkError(mesh, wrapper.lib.lib3mf_meshobject_setgeometry(  # as mesh.SetGeometry does, but without a Python object for each point
            mesh._handle, ctypes.c_uint64(len(points)), (lib3mf.Position * len(points)).from_buffer_copy(points.tobytes()),
            ctypes.c_uint64(len(triangles)), (lib3mf.Triangle * len(triangles)).from_buffer_copy(triangles.tobytes())))
        if not mesh.IsManifoldAndOriented():
            raise DesignError(f"the surface of {body['id']} isn't closed, so it can't be printed as it is", "for an imported mesh, repair it where it came from")
        mesh.SetObjectLevelProperty(materials.GetUniqueResourceID(), known[look])
        model.AddBuildItem(mesh, wrapper.GetTranslationTransform(*map(float, body["place"]))).SetPartNumber(body["id"])
    model.QueryWriter("3mf").WriteToFile(str(path))


def read(path: Path) -> list[dict]:
    """What a slicer gets from such a file: the name and the size of every object where it stands."""
    import lib3mf
    model = lib3mf.get_wrapper().CreateModel()
    reader = model.QueryReader("3mf")
    reader.SetStrictModeActive(True)
    reader.ReadFromFile(str(path))
    found, items = [], model.GetBuildItems()
    while items.MoveNext():
        item = items.GetCurrent()
        thing, move = item.GetObjectResource(), item.GetObjectTransform()
        mesh = model.GetMeshObjectByID(thing.GetUniqueResourceID())
        points = np.array([tuple(p.Coordinates) for p in mesh.GetVertices()])
        turn = np.array([[move.Fields[j][i] for i in range(3)] for j in range(4)])
        points = points @ turn[:3] + turn[3]
        found.append({"id": mesh.GetName(), "low": points.min(axis=0), "high": points.max(axis=0), "triangles": mesh.GetTriangleCount()})
    return found
