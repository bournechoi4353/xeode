"""Pictures for the model to check its own work. Drawn without a window, in the same isolated process."""
from __future__ import annotations

import functools
import itertools
import math
import sysconfig
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import vtkmodules.vtkRenderingOpenGL2  # noqa: F401  (registers the renderer)
from PIL import Image, ImageDraw, ImageFont
from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPlane, vtkPlaneCollection, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkCleanPolyData, vtkPolyDataNormals
from vtkmodules.vtkFiltersGeneral import vtkClipClosedSurface
from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper, vtkRenderer, vtkRenderWindow, vtkWindowToImageFilter

from .errors import DesignError
from .mesh import Mesh, Surface, shaded

VIEWS = {  # where the camera stands, and which way is up
    "iso": ((1, -1.35, .95), (0, 0, 1)), "back-iso": ((-1, 1.35, .95), (0, 0, 1)), "under": ((1, -1.35, -.95), (0, 0, 1)),
    "front": ((0, -1, 0), (0, 0, 1)), "back": ((0, 1, 0), (0, 0, 1)), "left": ((-1, 0, 0), (0, 0, 1)),
    "right": ((1, 0, 0), (0, 0, 1)), "top": ((0, 0, 1), (0, 1, 0)), "bottom": ((0, 0, -1), (0, 1, 0)),
}
AXES = (("X", (1, 0, 0), "#d33"), ("Y", (0, 1, 0), "#292"), ("Z", (0, 0, 1), "#25d"))
HEAT = ((0, "#dbe4ee"), (.25, "#f6e08b"), (.5, "#f3a043"), (.75, "#d9552b"), (1, "#8f1a1c"))  # from no stress to the most there is
CUTS = {"x": (-1, 0, 0), "y": (0, 1, 0), "z": (0, 0, -1)}  # which half stays: the one farther from the iso camera


@functools.cache
def forgive() -> None:
    """In its containment, Windows ends a program that uses a handle which isn't open any more. NVIDIA's OpenGL driver does that, in a thread of
    its own. So let the program go on, as Windows does elsewhere. This is machine code, since Python itself may be waiting for that thread."""
    if sysconfig.get_platform() != "win-amd64":
        return
    import ctypes
    from ctypes import wintypes as w
    kernel, code = ctypes.WinDLL("kernel32", use_last_error=True), bytes.fromhex(
        "488b01"        # rax = the exception
        "8138080000c0"  # is it 0xC0000008, a handle that isn't valid?
        "b800000000"    # if not, answer 0: look for somebody else to handle it
        "7505"
        "b8ffffffff"    # if so, answer -1: go on
        "c3")
    kernel.VirtualAlloc.argtypes, kernel.VirtualAlloc.restype = [ctypes.c_void_p, ctypes.c_size_t, w.DWORD, w.DWORD], ctypes.c_void_p
    kernel.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, w.DWORD, ctypes.POINTER(w.DWORD)]
    kernel.AddVectoredExceptionHandler.argtypes = [w.ULONG, ctypes.c_void_p]
    if place := kernel.VirtualAlloc(None, len(code), 0x3000, 0x04):  # to write to, and then to run
        ctypes.memmove(place, code, len(code))
        if kernel.VirtualProtect(place, len(code), 0x20, w.DWORD()):
            kernel.AddVectoredExceptionHandler(1, place)


def _rgb(color: str) -> tuple:
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def heat(values: np.ndarray, most: float) -> np.ndarray:
    """A colour for each value, as whole numbers up to 255."""
    at, colors = zip(*HEAT)
    table = np.array([_rgb(c) for c in colors]) * 255
    return np.column_stack([np.interp(values / max(most, 1e-12), at, table[:, i]) for i in range(3)]).round().astype(np.uint8)


def _surface(mesh: Mesh) -> vtkPolyData:
    data, points = vtkPolyData(), vtkPoints()
    points.SetData(numpy_to_vtk(mesh.points, deep=True))
    cells = vtkCellArray()
    cells.SetData(3, numpy_to_vtkIdTypeArray(mesh.triangles.astype(np.int64).ravel(), deep=True))
    data.SetPoints(points)
    data.SetPolys(cells)
    return data


def _lines(segments: np.ndarray) -> vtkPolyData:
    data, points, cells = vtkPolyData(), vtkPoints(), vtkCellArray()
    points.SetData(numpy_to_vtk(segments.reshape(-1, 3).astype(np.float32), deep=True))
    cells.SetData(2, numpy_to_vtkIdTypeArray(np.arange(2 * len(segments), dtype=np.int64), deep=True))
    data.SetPoints(points)
    data.SetLines(cells)
    return data


def _actor(renderer, data, color, *, line: float = 0, shift=(0, 0, 0), colored: bool = False, shine: float = 0):
    """colored: the points have colours of their own. shine: from 0 for plastic to 1 for polished metal."""
    mapper, actor = vtkPolyDataMapper(), vtkActor()
    mapper.SetInputData(data)
    mapper.SetScalarVisibility(colored)
    actor.SetMapper(mapper)
    actor.SetPosition(*shift)
    look = actor.GetProperty()
    look.SetColor(*color)
    if line:
        look.SetLineWidth(line)
        look.LightingOff()
    else:
        mapper.SetResolveCoincidentTopologyToPolygonOffset()
        look.SetAmbient(.25 - .07 * shine)
        look.SetDiffuse(.8 - .1 * shine)
        look.SetSpecular(.08 + .5 * shine)
        look.SetSpecularPower(1 + 24 * shine)
    renderer.AddActor(actor)
    return actor


def _cut(surface: vtkPolyData, axis: str, at: float) -> vtkPolyData:
    clean, planes, plane, clip = vtkCleanPolyData(), vtkPlaneCollection(), vtkPlane(), vtkClipClosedSurface()
    clean.SetInputData(surface)
    plane.SetOrigin(*(at if a == axis else 0 for a in "xyz"))
    plane.SetNormal(*CUTS[axis])
    planes.AddItem(plane)
    clip.SetInputConnection(clean.GetOutputPort())
    clip.SetClippingPlanes(planes)
    normals = vtkPolyDataNormals()
    normals.SetInputConnection(clip.GetOutputPort())
    normals.SetFeatureAngle(30)
    normals.Update()
    return normals.GetOutput()


def _trim(segments: np.ndarray, axis: str, at: float) -> np.ndarray:
    """The pieces of edges on the side of a cut that stays."""
    i = "xyz".index(axis)
    side = CUTS[axis][i]
    a, b = segments[:, :3].copy(), segments[:, 3:].copy()
    da, db = (a[:, i] - at) * side, (b[:, i] - at) * side
    keep = (da > 1e-6) | (db > 1e-6)
    a, b, da, db = a[keep], b[keep], da[keep], db[keep]
    for p, q, dp, dq in ((a, b, da, db), (b, a, db, da)):
        out = dp < 0
        p[out] = p[out] + (q[out] - p[out]) * (dp[out] / (dp[out] - dq[out]))[:, None]
    return np.hstack([a, b])


def draw_load(data: bytes, path: Path, options: dict, about: dict) -> None:
    """A part under a load, in colours for the stress in it, and bent so far that it can be seen."""
    from scipy.spatial import cKDTree
    if options["section"]:
        raise DesignError("a stress picture shows the outside only", "leave out --section")
    skin = Surface.load(data)
    far, length, most = np.linalg.norm(skin.moved, axis=1).max(), np.ptp(skin.points, axis=0).max(), float(skin.stress.max())
    by = next((n for n in (1000, 500, 200, 100, 50, 20, 10, 5, 2) if n * far < .1 * length), 1)
    points = (skin.points + by * skin.moved).astype(float)
    mesh = shaded(points, skin.triangles)
    colors = heat(skin.stress[cKDTree(points).query(mesh.points)[1]], most)
    i = int(skin.stress.argmax())
    beside = skin.triangles[(skin.triangles == i).any(axis=1)]
    out = np.cross(points[beside[:, 1]] - points[beside[:, 0]], points[beside[:, 2]] - points[beside[:, 0]]).sum(axis=0)
    seen = max(("iso", "back-iso", "under"), key=lambda v: np.dot(VIEWS[v][0], out) / np.linalg.norm(VIEWS[v][0]))  # from where the hottest place shows
    part = {"id": about["id"], "color": HEAT[0][1], "low": skin.points.min(axis=0), "high": skin.points.max(axis=0), "mesh": mesh, "colors": colors}
    draw([part], path, views=options["views"] or [seen], size=options["size"], overlaps=[{"at": points[i], "size": [.03 * length] * 3}],
         scale=(most, f"stress, N/mm2; it holds {about['strength']:g}" + (f"; bend drawn {by} x" if by > 1 else "")))


def draw(parts: list[dict], path: Path, *, views=("iso",), size: int = 512, explode: float = 0, section: str = "", plain: bool = False, overlaps=(), scale=None, paths=(), named=None, letters: int = 12) -> None:
    """parts: id, color, low, high, mesh, and perhaps how much it shines, a colour for each point and one for its edges. Several views go on one sheet.

    plain: without any words. scale: the value of the hottest colour, and what the colours mean. paths: dashed lines, from and to.
    named: the only parts to name, and then no other words; the first view that shows them all is taken, or the one that shows most. letters: how large the names are."""
    if bad := [v for v in views if v not in VIEWS and isinstance(v, str)]:
        raise DesignError(f"no view {bad[0]!r}", f"use {', '.join(VIEWS)}")
    if not parts:
        raise DesignError("nothing left to draw")
    low, high = np.min([p["low"] for p in parts], axis=0), np.max([p["high"] for p in parts], axis=0)
    middle = (low + high) / 2
    axis, _, at = section.partition("=")
    if axis and axis not in CUTS:
        raise DesignError(f"can't cut along {axis!r}", "use x, y or z, for example --section y or --section y=12")
    try:
        at = float(at) if at else (middle["xyz".index(axis)] if axis else 0)
    except ValueError:
        raise DesignError(f"{section!r} isn't a place to cut", "use for example y=12") from None
    forgive()
    renderer, window = vtkRenderer(), vtkRenderWindow()
    renderer.SetBackground(.97, .97, .98)
    window.SetOffScreenRendering(1)
    window.SetMultiSamples(8)
    window.SetSize(size, size)
    window.AddRenderer(renderer)
    from vtkmodules.vtkRenderingCore import vtkLight
    for where, strength in (((-.5, .6, 1), .95), ((1, .1, .4), .4), ((.1, -1, .6), .5)):  # they follow the camera; the last one is for what is seen from below
        light = vtkLight()
        light.SetLightTypeToCameraLight()
        light.SetPosition(*where)
        light.SetIntensity(strength)
        renderer.AddLight(light)
    corners, solids, lines_ = [], [], []
    for p in parts:
        shift = ((np.array(p["low"]) + p["high"]) / 2 - middle) * explode
        surface, lines = _surface(p["mesh"]), p["mesh"].lines
        corners += [np.array([(p["low"], p["high"])[k][i] for i, k in enumerate(pick)]) + shift for pick in itertools.product((0, 1), repeat=3)]
        if axis:
            surface, lines = _cut(surface, axis, at), _trim(lines, axis, at)
        if "colors" in p:
            surface.GetPointData().SetScalars(numpy_to_vtk(p["colors"], deep=True))
        solids.append(_actor(renderer, surface, _rgb(p["color"]), shift=shift, colored="colors" in p, shine=p.get("shine", 0)))
        if len(lines):
            lines_.append(_actor(renderer, _lines(lines), p.get("ink", (.13, .15, .2)), line=1.4, shift=shift))
    if len(paths):
        lines_.append(_actor(renderer, _lines(_dashed(paths, float(np.linalg.norm(high - low)) / 70)), (.12, .37, .82), line=2))
    for o in () if explode else overlaps:
        c, h = np.array(o["at"]), np.array(o["size"]) / 2 + .2
        corner = [c + h * (x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
        edges = [(i, j) for i in range(8) for j in range(i + 1, 8) if bin(i ^ j).count("1") == 1]
        lines_.append(_actor(renderer, _lines(np.array([np.hstack([corner[i], corner[j]]) for i, j in edges])), (.9, .05, .1), line=4))
    def stand(view) -> tuple:
        (x, y, z), up = VIEWS[view] if isinstance(view, str) else view
        camera = renderer.GetActiveCamera()
        camera.SetFocalPoint(*middle)
        camera.SetPosition(*(middle + np.array((x, y, z)) * 100))
        camera.SetViewUp(*up)
        camera.SetParallelProjection(isinstance(view, str) and view not in ("iso", "back-iso", "under"))
        camera.SetViewAngle(22)
        camera.SetWindowCenter(0, 0)
        renderer.ResetCamera()
        _fit(renderer, camera, corners, .9 if plain else .68 if len(parts) > 1 else .84)
        renderer.ResetCameraClippingRange()
        return (x, y, z), up

    if named is not None:
        fresh = {i for i, p in enumerate(parts) if p["id"] in named and "ink" not in p}

        with _flat(renderer, solids, lines_):
            window.SetSize(400, 400)
            best = None
            for view in views:
                stand(view)
                number = _numbers(window, len(solids))
                count = np.bincount(number.ravel(), minlength=len(parts) + 1)[1:]
                shows = len({parts[i]["id"] for i in fresh if count[i] > 60}), sum(int(count[i]) for i in fresh)
                if best is None or shows > best[0]:
                    best = shows, view, number
                if shows[0] == len(named):
                    break
        window.SetSize(size, size)
        stand(best[1])
        seen = _places(best[2], small=.5, only=fresh)
        first: dict[str, int] = {}
        for i in sorted(seen, key=lambda i: -seen[i][2]):
            first.setdefault(parts[i]["id"], i)  # one of several alike
        tile = Image.fromarray(_pixels(window))
        _names(tile, [p["id"] for p in parts], {i: seen[i] for i in first.values()}, letters)
        return tile.save(path)
    tiles = []
    for view in views:
        toward, up = stand(view)
        tile = Image.fromarray(_pixels(window))
        tile = tile if tile.width == size else tile.resize((size, size))
        if plain:
            tiles.append(tile)
            continue
        if len(parts) > 1:
            with _flat(renderer, solids, lines_):
                number = _numbers(window, len(solids))
            _names(tile, [p["id"] for p in parts], _places(number))  # the largest ones
        else:
            ImageDraw.Draw(tile).text((8, 6), parts[0]["id"], fill="#222", font=ImageFont.load_default(13))
        _label(tile, view, high - low, toward, up)
        tiles.append(tile)
        if scale:
            _legend(tiles[-1], *scale)
    across = math.ceil(math.sqrt(len(tiles)))  # as square as it gets, since a long strip is made smaller when it is looked at
    sheet = Image.new("RGB", (size * across, size * math.ceil(len(tiles) / across)), "#f7f7fa")
    for i, tile in enumerate(tiles):
        sheet.paste(tile, (i % across * size, i // across * size))
    sheet.save(path, optimize=True)


def _dashed(paths: np.ndarray, long: float) -> np.ndarray:
    """Short pieces of straight lines, with room between them."""
    out = []
    for path in paths:
        a, b = path[:3], path[3:]
        count = max(int(np.linalg.norm(b - a) / long), 1)
        at = np.linspace(0, 1, 2 * count)[:, None]
        out.append(np.hstack([a + (b - a) * at[::2], a + (b - a) * at[1::2]]))
    return np.concatenate(out)


def _pixels(window) -> np.ndarray:
    window.Render()
    grab = vtkWindowToImageFilter()
    grab.SetInput(window)
    grab.ReadFrontBufferOff()
    grab.Update()
    pixels = grab.GetOutput()
    w, h, _ = pixels.GetDimensions()
    return vtk_to_numpy(pixels.GetPointData().GetScalars()).reshape(h, w, -1)[::-1, :, :3].copy()


@contextmanager
def _flat(renderer, solids, lines):
    """Meanwhile, every part has a flat colour that stands for its number."""
    from vtkmodules.vtkRenderingCore import vtkProperty
    before, ground = [(a, a.GetProperty(), a.GetMapper().GetScalarVisibility()) for a in solids], renderer.GetBackground()
    renderer.SetBackground(0, 0, 0)
    for a in lines:
        a.VisibilityOff()
    for i, a in enumerate(solids, 1):
        a.GetMapper().ScalarVisibilityOff()
        plain = vtkProperty()
        plain.LightingOff()
        plain.SetColor((i >> 8) * 16 / 255, (i >> 4 & 15) * 16 / 255, (i & 15) * 16 / 255)
        a.SetProperty(plain)
    yield
    for a, look, colored in before:
        a.SetProperty(look)
        a.GetMapper().SetScalarVisibility(colored)
    for a in lines:
        a.VisibilityOn()
    renderer.SetBackground(*ground)


def _numbers(window, count: int) -> np.ndarray:
    """For each place in a flat picture, which part shows there: 1 for the first one, and 0 for none."""
    flat = _pixels(window).astype(int)
    exact = (flat % 16 == 0).all(axis=2)  # the rest lies between two parts
    number = np.where(exact, (flat[..., 0] // 16 << 8) + (flat[..., 1] // 16 << 4) + flat[..., 2] // 16, 0)
    return np.where(number <= count, number, 0)


def _places(number: np.ndarray, small: float = 1.5, only=None) -> dict[int, tuple[float, float, int]]:
    """For each part that shows, the place in the picture that is deepest inside what shows of it, as shares of the width and height, and how much shows.

    small: what is narrower than twice this many pixels, in a picture 512 wide, doesn't count. only: look at these parts."""
    from scipy.ndimage import distance_transform_edt
    high, wide = number.shape
    found = {}
    for i in np.unique(number[number > 0]):
        if only is not None and i - 1 not in only:
            continue
        rows, columns = np.nonzero(number == i)
        top, left = rows.min(), columns.min()
        own = np.pad(number[top:rows.max() + 1, left:columns.max() + 1] == i, 1)
        inside = distance_transform_edt(own)
        y, x = np.unravel_index(inside.argmax(), inside.shape)
        if inside[y, x] >= small * wide / 512:
            found[int(i) - 1] = ((left + x - .5) / wide, (top + y - .5) / high, len(rows))
    return found


def largest(places: dict, size: int) -> dict:
    """The parts to name in a picture this wide: those that show most."""
    return {i: place[:2] for i, place in sorted(places.items(), key=lambda e: -e[1][2])[:max(6, size // 32)]}


def _names(tile, names: list[str], places: dict[int, tuple[float, float, int]], letters: int = 12) -> None:
    """Names at both edges, each with a line to its part. Only of the parts that show most, so that the names don't hide the design."""
    size, step = tile.width, round(1.25 * letters)
    places = largest(places, size)
    font = ImageFont.load_default(letters)
    over = Image.new("RGBA", (size * 2, size * 2))  # drawn twice as large, for smooth lines
    pen, words = ImageDraw.Draw(over), ImageDraw.Draw(tile)
    room = (size - 26 - 70) // step
    texts = []
    for right in (False, True):
        side = sorted(((y * size, x * size, names[i]) for i, (x, y) in places.items() if (x >= .5) == right))
        if len(side) > room:  # as many as fit, from the whole height
            side = [side[round(i * (len(side) - 1) / (room - 1))] for i in range(room)]
        rows = []
        for y, _, _ in side:
            rows.append(max(y, rows[-1] + step if rows else 26 + step / 2))
        last = size - (24 if right else 76)
        for i in reversed(range(len(rows))):
            rows[i] = min(rows[i], last)
            last = rows[i] - step
        for (y, x, name), row in zip(side, rows):
            name = name if len(name) <= 24 else name[:23] + "…"
            long = font.getlength(name)
            start = size - 9 - long if right else 9 + long
            pen.line((2 * start, 2 * row, 2 * x, 2 * y), fill=(255, 255, 255, 150), width=5)
            pen.line((2 * start, 2 * row, 2 * x, 2 * y), fill=(35, 38, 48, 255), width=2)
            pen.ellipse((2 * x - 5, 2 * y - 5, 2 * x + 5, 2 * y + 5), fill=(35, 38, 48, 255), outline=(255, 255, 255, 255))
            texts.append((size - 6 if right else 6, row, name, "rm" if right else "lm"))
    over = over.resize((size, size), Image.Resampling.LANCZOS)
    tile.paste(over, (0, 0), over)
    for x, y, name, side in texts:
        words.text((x, y), name, fill="#1d2028", font=font, anchor=side, stroke_width=2, stroke_fill="#f7f7fa")


def _fit(renderer, camera, corners, wide: float) -> None:
    """Fill the picture, leaving a margin, and room for the names. wide: the share of the width to fill."""
    for _ in range(3):  # each step changes the perspective a little
        seen = []
        for corner in corners:
            renderer.SetWorldPoint(*corner, 1)
            renderer.WorldToView()
            seen.append(renderer.GetViewPoint()[:2])
        low, high = np.min(seen, axis=0), np.max(seen, axis=0)
        center = camera.GetWindowCenter()
        camera.SetWindowCenter(*(center[i] + (low[i] + high[i]) / 2 for i in range(2)))
        zoom = min(wide / max((high[0] - low[0]) / 2, 1e-6), .84 / max((high[1] - low[1]) / 2, 1e-6))
        camera.SetWindowCenter(*(c * zoom for c in camera.GetWindowCenter()))
        camera.Zoom(zoom)


def _legend(tile, most: float, about: str) -> None:
    pen, font, size = ImageDraw.Draw(tile), ImageFont.load_default(12), tile.width
    left, right, low = size - 190, size - 12, size - 34
    for x, color in zip(range(left, right), heat(np.linspace(0, 1, right - left), 1)):
        pen.line((x, low, x, low + 10), fill=tuple(int(c) for c in color))
    pen.rectangle((left, low, right, low + 10), outline="#555")
    for x, value, side in ((left, 0, "la"), ((left + right) / 2, most / 2, "ma"), (right, most, "ra")):
        pen.text((x, low + 13), f"{value:.3g}" if value < 1000 else f"{value:.0f}", fill="#222", font=font, anchor=side)
    pen.text((right, low - 5), about, fill="#222", font=font, anchor="rb")


def _label(tile, view, whole, toward, up) -> None:
    """The size and the directions, written on the picture so they cost no extra tokens."""
    pen, font = ImageDraw.Draw(tile), ImageFont.load_default(13)
    size = tile.width
    pen.text((size - 8, 6), f"{view}  {' x '.join(f'{v:.4g}' for v in whole)} mm", fill="#222", font=font, anchor="ra")
    toward = np.array(toward, float) / math.hypot(*toward)
    right = np.cross(up, toward)
    right /= np.linalg.norm(right)
    above = np.cross(toward, right)
    x0, y0 = 34, size - 34
    for name, axis, color in sorted(AXES, key=lambda a: np.dot(a[1], toward)):
        dx, dy = np.dot(axis, right) * 24, -np.dot(axis, above) * 24
        if math.hypot(dx, dy) > 3:
            pen.line((x0, y0, x0 + dx, y0 + dy), fill=color, width=3)
            pen.text((x0 + dx * 1.35, y0 + dy * 1.35), name, fill=color, font=font, anchor="mm")
