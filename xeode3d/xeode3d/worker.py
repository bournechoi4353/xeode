"""The isolated side: runs model.py, measures it and writes files. Started by runner.py, never by hand."""
from __future__ import annotations

import ast
import builtins
import contextlib
import io
import json
import os
import re
import struct
import sys
import time
import traceback
from pathlib import Path

from .check import BANNED, MODULES, check, owner
from .errors import DesignError
from .files import move
from .keeping import Kept
from .sandbox import guard


ADDED = "#aeb6c4"  # what a scene adds to the design
PRINTED = 100_000  # characters of what model.py prints that are passed on


def main() -> None:
    global telling
    telling = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # so that nothing a library prints gets into what we tell
    if "--warm" in sys.argv:  # started before there is a job
        import build123d  # noqa: F401

        from . import design, hardware, mesh, shapes  # noqa: F401
    job = json.loads(sys.stdin.readline())
    out = Path(job["out"])
    try:
        result = {"build": build, "picture": picture, "inspect": inspect, "export": export, "convert": convert, "plates": plates, "assemble": assemble, "guide": guide, "stress": stress, "sweep": sweep, "simulate": simulate, "play": play}[job["do"]](job, out)
    except DesignError as e:
        result = {"error": {"cause": e.cause, "fix": e.fix, "line": getattr(e, "line", 0)}}
    (out / "result.json").write_text(json.dumps(result), encoding="utf-8")
    sys.stdout.flush()
    os._exit(0)  # tidying up thousands of small objects takes half a second and helps nobody


def tell(message: dict | bytes) -> None:
    """Send something to whoever started us, while the job goes on; see runner.Live."""
    data = message if isinstance(message, bytes) else json.dumps(message).encode()
    telling.write(struct.pack("<cI", b"b" if isinstance(message, bytes) else b"j", len(data)) + data)
    telling.flush()


# -- running model.py -------------------------------------------------------

def _names() -> dict:
    """Python's own names, less the ones a design has no use for."""
    allowed = {k: v for k, v in vars(builtins).items() if k not in BANNED}

    def importer(name, *args, **kwargs):
        if name.split(".")[0] not in MODULES:
            raise ImportError(f"model.py can't import {name}")
        return builtins.__import__(name, *args, **kwargs)
    return allowed | {"__import__": importer}


def _explain(e: BaseException, tree, source: str) -> dict:
    """What the model needs to fix it, and nothing more."""
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == "model.py"]
    line = frames[-1].lineno if frames else getattr(e, "lineno", 0) or 0
    cause, fix = (e.cause, e.fix) if isinstance(e, DesignError) else (f"{type(e).__name__}: {e}", "")
    if isinstance(e, TypeError) and (match := re.match(r"(?:\w+\.)?(\w+)\(\)", str(e))):
        fix = _usage(match[1])
    elif isinstance(e, NameError) and (name := getattr(e, "name", "")):
        import xeode3d
        fix = f"add {name} to the import from xeode3d" if name in xeode3d.__all__ else ""
    elif isinstance(e, AssertionError):
        cause = "check failed" + (f": {e}" if str(e) else "") + _compared(e, tree, line)
    rows = source.splitlines()
    return {"cause": cause[:4000], "fix": fix, "line": line, "owner": owner(tree, line),
            "code": rows[line - 1].strip() if 0 < line <= len(rows) else ""}


def _compared(e: AssertionError, tree, line: int) -> str:
    """The two values a failed `assert a < b` compared, so the model needn't print them."""
    step = e.__traceback__
    while step.tb_next:
        step = step.tb_next
    test = next((n.test for n in ast.walk(tree) if isinstance(n, ast.Assert) and n.lineno <= line <= n.end_lineno), None)
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return ""
    names = step.tb_frame.f_globals | step.tb_frame.f_locals
    try:
        values = [eval(compile(ast.Expression(side), "model.py", "eval"), names) for side in (test.left, test.comparators[0])]
    except Exception:
        return ""
    return " (" + " against ".join(f"{v:.4g}" if isinstance(v, float) else repr(v)[:40] for v in values) + ")"


def _usage(name: str) -> str:
    import inspect

    import xeode3d
    from .shapes import Shape
    thing = getattr(xeode3d, name) if name in xeode3d.__all__ else getattr(Shape, name, None)
    if not callable(thing):
        return ""
    plain = [p.replace(annotation=inspect.Parameter.empty) for p in inspect.signature(thing).parameters.values() if p.name != "self"]
    return f"{name}{inspect.Signature(plain)}"


def _kept(value):
    """Stands around each line that only calls a method, such as lid.move(z=5), whose result would be lost."""
    from .shapes import Shape
    if isinstance(value, Shape):
        raise DesignError("this line makes a changed copy and throws it away, so nothing changes",
                          "keep it, as in lid = lid.move(z=5). A part stays where it was named, so place its shape before part(...)")
    return value


def _watched(tree: ast.Module) -> ast.Module:
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute):
            node.value = ast.copy_location(ast.Call(ast.copy_location(ast.Name("_kept", ast.Load()), node.value), [node.value], []), node.value)
    return tree


def build(job: dict, out: Path) -> dict:
    source = job["source"]
    tree = _watched(check(source))
    from . import design, hardware, mesh, shapes  # noqa: F401  (loaded before the guard, which would slow it)
    if job.get("picture"):
        from . import picture  # noqa: F401
    if job.get("imports"):
        from . import imports  # noqa: F401
    if re.search(r"\b(hinge|pivot|slider|gears)\(", source):
        from . import motion  # noqa: F401
    made = design.start(job["settings"], job["values"], job.get("imports"))
    made.on_part, made.kept = Early(out / "early").add, Kept(Path(job["from"]) if job.get("from") else None, out, job.get("mark", ""))
    guard(job["scratch"], job["readable"])
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            exec(compile(tree, "model.py", "exec"), {"__name__": "__main__", "__builtins__": _names(), "_kept": _kept})
        if not made.parts:
            raise DesignError("model.py makes no parts", 'name each finished shape, for example part("base", box(60, 40, 4))')
        if made.export is not None and (lost := [p for p in made.export if made.parts[p].buy]):
            raise DesignError(f"{lost[0]} is bought, so it isn't exported")
    except (Exception, SystemExit) as e:
        return {"error": _explain(e, tree, source) | {"printed": printed.getvalue()[-PRINTED:]}}
    report = measure(made, out) | {"printed": printed.getvalue()[-PRINTED:]}
    made.kept.close()
    if job.get("picture"):
        _picture(job["picture"], report, out, out / "picture.png")
    return report


class Early:
    """Saves each part as soon as it is named, so that a slow design can be watched while it is built."""
    WAIT = .4  # seconds; faster designs are done before anyone could see it

    def __init__(self, folder: Path):
        self.folder, self.began, self.waiting, self.count = folder, time.monotonic(), [], 0

    def add(self, part) -> None:
        self.waiting.append((part.id, part.color, part.shape))
        if time.monotonic() - self.began < self.WAIT:
            return
        self.folder.mkdir(exist_ok=True)
        for id, color, shape in self.waiting:
            data = shape.drawn(coarse=3).data()
            self.count += 1
            half = self.folder / "half"
            half.write_bytes(data)
            move(half, self.folder / f"{self.count:03}-{id}-{color[1:]}.bin")
        self.waiting = []


def _picture(options: dict, report: dict, folder: Path, target: Path) -> None:
    from .mesh import Mesh
    ids = {p["id"] for p in report["parts"]}
    for name in [*options.get("hide", ()), *options.get("only", ())]:
        if name not in ids:
            raise DesignError(f"no part called {name}", f"there are {', '.join(sorted(ids))}")
    shown = [p | {"mesh": Mesh.load((folder / "mesh" / f"{p['id']}.bin").read_bytes())} for p in report["parts"]
             if p["id"] not in options.get("hide", ()) and p["id"] in (options.get("only") or ids)]
    if options.get("pose"):
        return _draw(options, _posed(shown, report, options["pose"]), target)
    names = {p["id"] for p in shown}
    _draw(options, shown, target, overlaps=[o for o in report["overlaps"] if {o["a"], o["b"]} <= names])


def _posed(shown: list[dict], report: dict, pose: dict[str, float]) -> list[dict]:
    """The parts where they are when some joints are moved."""
    from .linkage import Linkage, Locked
    if not report.get("linkage"):
        raise DesignError("no joint of this design can be moved")
    try:
        return _placed(shown, Linkage.planned(report["linkage"]).moved(pose))
    except Locked:
        raise DesignError("the joints can't all be there, since they form a loop") from None


def _placed(shown: list[dict], where: dict) -> list[dict]:
    """The parts, each moved by its own matrix."""
    out = []
    for p in shown:
        mesh = p["mesh"].moved(where[p["id"]][:3])
        out.append(p | {"mesh": mesh, "low": mesh.points.min(axis=0).tolist(), "high": mesh.points.max(axis=0).tolist()})
    return out


def _draw(options: dict, shown: list, target: Path, **more) -> None:
    from .picture import draw
    draw(shown, target, views=options["views"] or ["iso"], size=options["size"], explode=options["explode"], section=options["section"], plain=options.get("plain", False), **more)


def picture(job: dict, out: Path) -> dict:
    """Draw the last good build again, without running model.py, or draw an imported file."""
    from . import picture as _  # noqa: F401
    if "import" in job:
        from .imports import shown
        guard(job["scratch"], job["readable"])
        _draw(job["picture"], shown(Path(job["import"]), job["name"], job["piece"]), out / "picture.png")
    elif "surface" in job:
        from .picture import draw_load
        guard(job["scratch"], job["readable"])
        draw_load(Path(job["surface"]).read_bytes(), out / "picture.png", job["picture"], job["about"])
    else:
        guard(job["scratch"], job["readable"])
        _picture(job["picture"], job["report"], Path(job["from"]), out / "picture.png")
    return {}


def measure(made, out: Path) -> dict:
    from .clash import overlaps
    from .materials import look, material
    (out / "parts").mkdir()
    (out / "mesh").mkdir()
    r = lambda values, digits=3: [round(v, digits) + 0.0 for v in values]
    parts, kept = [], made.kept or Kept(None, out, "")
    for p in made.parts.values():
        shape = p.shape
        mark = shape.mark()
        kept.files({f"parts/{p.id}.{shape.kind}": shape.stored, f"mesh/{p.id}.bin": lambda: shape.drawn().data()}, mark)  # these two list the same faces in the same order
        low, high, volume, pieces, valid = kept.value("part", mark, make=lambda: [*map(r, shape.extent), round(shape.volume, 3), shape.pieces, shape.valid])
        parts.append({
            "id": p.id, "low": low, "high": high, "size": r(b - a for a, b in zip(low, high)), "volume": volume,
            "mass": round(p.mass if p.mass is not None else volume * material(p.material, made.settings.get("process", "")).density / 1000, 2), "material": p.material, "color": p.color, "painted": p.painted, "shine": look(p.material)[1], "buy": p.buy, "qty": p.qty, "touching": sorted(p.touching), "lies": made.lies.get(p.id, ""),
            "kind": shape.kind, "pieces": pieces, "expected": shape.meta.get("pieces", 1), "valid": valid, "line": p.line,
            "hash": mark, "export": not p.buy and (made.export is None or p.id in made.export), **({"gear": _teeth(shape, mark, kept)} if "teeth" in shape.meta else {}), **{k: shape.meta[k] for k in ("bearing", "motor") if k in shape.meta}})
    from dataclasses import asdict
    joints = [asdict(j) | {"origin": r(j.origin), "axis": r(j.axis, 6), "origin_b": r(j.origin_b) if j.origin_b else None, "axis_b": r(j.axis_b, 6) if j.axis_b else None} for j in made.joints.values()]
    found, unsure = overlaps(list(made.parts.values()), kept, {p["id"]: p["hash"] for p in parts})
    report = {"parts": parts, "overlaps": found, "joints": joints, "fastened": made.fastened, "gives": made.gives, "notes": made.notes + unsure,
              "params": [asdict(p) for p in made.params.values()]}
    from .imports import Reference
    from .motion import Mover
    from .review import review
    from .turning import plain, riddled
    if joints or not any(isinstance(p.shape, Reference) for p in made.parts.values()):  # finding what touches a large import takes long
        mover = Mover(report, {p.id: p.shape for p in made.parts.values()}, seconds=15, kept=kept)
        slips = lambda p: p.shape.meta.get("bore", "round") == "round" and any(plain(s, *_axle(p.shape)) for s in mover.pieces[p.id])
        report["touch"] = sorted(sorted(pair) for pair in mover.touch)
        report["review"] = review(report, mover.touch, {p.id: slips(p) for p in made.parts.values() if "teeth" in p.shape.meta}, {p.id for p in made.parts.values() if p.shape.meta.get("kind") == "bearing"})
        if joints:
            report |= mover.check()
            report["review"]["riddled"] = riddled(mover)
        report["review"]["thin"] = _thin(made, kept, {p["id"]: p["hash"] for p in parts})
    return report


def _thin(made, kept: Kept, marks: dict) -> dict:
    """The parts to make that have a wall too thin for that, and the place of the thinnest."""
    from .fits import THIN
    from .imports import Reference
    from .walls import thinnest
    limit = THIN.get(made.settings.get("process", ""), .8)
    own = [p for p in made.parts.values() if not p.buy and p.shape.meta.get("pieces", 1) == 1 and not isinstance(p.shape, Reference)]
    found = {p.id: kept.value("thin", marks[p.id], make=lambda: thinnest(p.shape.drawn())) for p in own}
    return {"limit": limit, "parts": [[id, one["mm"], one["at"]] for id, one in found.items() if one and one["mm"] < limit]}


def _teeth(shape, mark: str, kept: Kept) -> dict:
    """What a gear is, where its teeth begin and end along its axis, and how much metal there is under them (rim)."""
    from .teeth import ROOT
    from .walls import behind
    at = {name: [round(v, 3) + 0.0 for v in shape.anchor(anchor)] for name, anchor in (("from", "axis"), ("to", "axis_end"))}
    gear = {k: v for k, v in shape.meta.items() if k in ("kind", "teeth", "module", "pressure", "width", "mate", "shafts")} | at
    ring, module = gear["kind"] == "ring", gear["module"]
    feet = module * (gear["teeth"] / 2 + (ROOT if ring else -ROOT))
    measured = lambda: behind(shape.drawn(), at["from"], at["to"], feet, .1 * module, ring)
    return gear | {"rim": None if gear["kind"] == "bevel" else kept.value("behind", mark, feet, *at.values(), ring, make=measured)}


def _axle(shape) -> tuple[tuple, tuple]:
    """Where the axis of something round begins, and which way it goes."""
    start, end = shape.anchor("axis"), shape.anchor("axis_end")
    return tuple(start), tuple(b - a for a, b in zip(start, end))


def _part(job: dict, folder: Path, p: dict):
    """The shape of a part of the last good build."""
    from .imports import restore
    return restore(p["kind"], (folder / f"{p['id']}.{p['kind']}").read_bytes(), Path(job["cache"]))


def _kernel(shape):
    """What the geometry kernel has of an exact shape."""
    from .imports import Reference
    return shape.loaded() if isinstance(shape, Reference) else shape.raw


def convert(job: dict, out: Path) -> dict:
    """Read an imported file once, and keep what is in it."""
    from . import bodies, faces, shapes  # noqa: F401  (loaded before the guard, which would slow it)
    from .convert import convert as read
    try:
        read(job, out)
    except (DesignError, MemoryError):
        raise
    except Exception as e:  # its text could repeat what the file says, so only the kind of error is passed on
        raise DesignError(f"this {Path(job['file']).suffix[1:].upper()} file can't be read ({type(e).__name__})", "save it again from the program it came from") from None
    return {}


# -- inspect ----------------------------------------------------------------

def inspect(job: dict, out: Path) -> dict:
    """Gaps between parts, and the thinnest wall of each."""
    from . import walls
    from .clash import NEAR, gap
    from .mesh import Mesh
    guard(job["scratch"], job["readable"])
    folder, parts = Path(job["from"]), job["report"]["parts"]
    wanted = set(job["only"] or [p["id"] for p in parts])
    shapes = {p["id"]: _part(job, folder / "parts", p) for p in parts}
    thin = {}
    for p in parts:
        if p["id"] in wanted and not p["buy"] and p["expected"] == 1:  # an assembly has walls that touch each other
            thin[p["id"]] = walls.thinnest(Mesh.load((folder / "mesh" / f"{p['id']}.bin").read_bytes()))
    gaps = []
    for i, a in enumerate(parts):
        for b in parts[i + 1:]:
            if not {a["id"], b["id"]} & wanted or (a["buy"] and b["buy"]):
                continue
            if any(a["low"][k] - b["high"][k] > NEAR or b["low"][k] - a["high"][k] > NEAR for k in range(3)):
                continue
            if found := gap(shapes[a["id"]], shapes[b["id"]]):
                distance, near, far = found
                gaps.append({"a": a["id"], "b": b["id"], "gap": round(distance, 3), "from": [round(v, 2) + 0.0 for v in near], "to": [round(v, 2) + 0.0 for v in far]})
    return {"thin": thin, "gaps": gaps}


# -- tests --------------------------------------------------------------------

def sweep(job: dict, out: Path) -> dict:
    """Move one joint, perhaps with others somewhere else than in the model."""
    from .motion import Mover
    guard(job["scratch"], job["readable"])
    report = job["report"]
    shapes = {p["id"]: _part(job, Path(job["from"]) / "parts", p) for p in report["parts"]}
    return Mover(report, shapes).sweep(job["joint"], job["held"], job["range"] and tuple(job["range"]))


def simulate(job: dict, out: Path) -> dict:
    """Let a scene go for some seconds. A picture shows how it ends."""
    from .bodies import MeshBody
    from .mesh import Mesh
    from .physics import Scene, run
    if job["picture"]:
        from . import picture as _  # noqa: F401
    guard(job["scratch"], job["readable"])
    report, folder = job["report"], Path(job["from"])
    scene = Scene(report, {p["id"]: _part(job, folder / "parts", p) for p in report["parts"]}, job["scene"])
    found = run(scene, job["scene"]["seconds"])
    if options := job["picture"]:
        shown = [p | {"mesh": Mesh.load((folder / "mesh" / f"{p['id']}.bin").read_bytes())} for p in report["parts"]]
        shown += [{"id": name, "color": ADDED, "mesh": MeshBody(body).drawn()} for name, body in scene.extra.items()]
        where = scene.matrices()
        _draw(options, _placed([p for p in shown if p["id"] in where and p["id"] not in options["hide"] and p["id"] in (options["only"] or where)], where), out / "picture.png")
    return found


def play(job: dict, out: Path) -> dict:
    """Keep the scene of the Try it tab going, until nobody wants it any more."""
    from .physics import Scene
    from .playing import Player, serve
    guard(job["scratch"], job["readable"])
    report = job["report"]
    shapes = {p["id"]: _part(job, Path(job["from"]) / "parts", p) for p in report["parts"]}
    tell({"read": True})  # from here on the files may change
    try:
        serve(Player(Scene(report, shapes, job["scene"])), sys.stdin, tell)
    except DesignError as e:
        tell({"problem": e.cause, "fix": e.fix})
    except OSError:  # nobody listens any more
        pass
    return {}


def stress(job: dict, out: Path) -> dict:
    """Load one part. Writes its surface too, with the stress at every point and where it goes."""
    import build123d as bd
    import numpy as np

    import trimesh.triangles  # noqa: F401

    from .design import AXES
    from .tetra import program
    from .mesh import Mesh, Surface
    from .stress import Load, bend
    guard(job["scratch"], job["readable"], str(program()))
    p, folder, here = job["part"], Path(job["from"]), Path(job["scratch"])
    shape = _part(job, folder / "parts", p)
    if not shape.exact:
        raise DesignError(f"a stress test needs exact faces, and {p['id']} is a mesh", "make the part again from its measurements, and test that")
    raw = _kernel(shape)
    bd.export_step(raw, here / "part.step")
    mesh = Mesh.load((folder / "mesh" / f"{p['id']}.bin").read_bytes())
    load = Load(job["held"], [tuple(one) for one in job["pushed"]])
    up, way = job["up"]
    bent = bend(here, raw.volume, raw.area, mesh, load, job["stiffness"], job["squeeze"], way)
    stress, far = bent.mises, np.linalg.norm(bent.moved, axis=1)

    def most(value) -> dict:
        i = int(value.argmax())
        return {"most": float(value[i]), "at": [round(float(v), 1) + 0.0 for v in bent.grid.points[i]], "corner": bent.at_corner(i)}
    used, triangles = np.unique(bent.grid.skin, return_inverse=True)
    (out / "surface.bin").write_bytes(Surface(bent.grid.points[used], triangles.reshape(-1, 3), stress[used], bent.moved[used]).data())
    return {"stress": most(stress), "bend": most(far), "pull": {name: most(bent.pull(axis)) for name, axis in (AXES | {up: way}).items()}, "change": bent.change, "cells": len(bent.grid.cells)}


# -- export -----------------------------------------------------------------

def plates(job: dict, out: Path) -> dict:
    """Where every part goes on the plates of a printer."""
    from .bodies import tidy
    from .mesh import Mesh
    from .printers import printer
    from .printing import plan, rows
    guard(job["scratch"], job["readable"])
    meshes = {p["id"]: Mesh.load((Path(job["from"]) / "mesh" / f"{p['id']}.bin").read_bytes()) for p in job["parts"]}
    planned = plan(job["parts"], {id: tidy(m.points, m.triangles) for id, m in meshes.items()}, printer(job["printer"]))
    return planned | {"said": rows(planned, job["parts"])}


def _meshes(job: dict) -> dict:
    """The parts of the last good build as they are drawn."""
    from .mesh import Mesh
    return {p["id"]: Mesh.load((Path(job["from"]) / "mesh" / f"{p['id']}.bin").read_bytes()) for p in job["report"]["parts"]}


def assemble(job: dict, out: Path) -> dict:
    """In which order the parts go together."""
    from .assembly import steps
    from .reach import Reach, bodies, owners
    guard(job["scratch"], job["readable"])
    meshes = _meshes(job)
    pieces = bodies(job["report"]["parts"], meshes)
    return {"steps": steps(job["report"], Reach(pieces), job["notes"]), "pieces": owners(pieces, meshes)}


def guide(job: dict, out: Path) -> dict:
    """The assembly guide, with a picture for each step."""
    from . import picture as _  # noqa: F401
    from .guide import draw_step, page
    from .reach import bodies
    guard(job["scratch"], job["readable"])
    meshes, parts = _meshes(job), {p["id"]: p for p in job["report"]["parts"]}
    pieces, pictures = bodies(job["report"]["parts"], meshes) if job["steps"] else [], []
    for step in job["steps"]:
        pictures.append(out / f"step{step['n']}.png")
        draw_step(step, pieces, meshes, parts, pictures[-1])
    (out / "guide.html").write_text(page(job["title"], job["report"], job["steps"], pictures, job["said"]), encoding="utf-8")
    return {}


def _fine(shape) -> tuple:
    """Points and triangles as close to the shape as a print can show."""
    from .bodies import tidy
    from .mesh import collect, tessellate
    if not shape.exact:
        return tidy(*shape.arrays())
    raw = _kernel(shape)
    tessellate(raw.wrapped, .01, .1)
    points, triangles, _ = collect(raw.wrapped)
    return tidy(points.round(6), triangles)


def export(job: dict, out: Path) -> dict:
    """Write the last good build as files, then open each one again to check its size."""
    import build123d as bd
    import trimesh
    if "3mf" in job["formats"]:
        import lib3mf  # noqa: F401

        from . import printers, printing
    guard(job["scratch"], job["readable"])
    shapes = [(p, _part(job, Path(job["from"]), p)) for p in job["parts"]]
    files, off = [], lambda a, b: max(abs(x - y) for x, y in zip(a, b))

    def kernel(p, shape):
        raw = _kernel(shape)
        raw.label, raw.color = p["id"], bd.Color(p["color"])
        return raw

    def confirm(name, low, high, parts):
        error = max(off(low, [min(p["low"][i] for p in parts) for i in range(3)]), off(high, [max(p["high"][i] for p in parts) for i in range(3)]))
        if error > .05:
            raise DesignError(f"{name} came back {error:.2f} mm off after saving")
        files.append(name)
    if "step" in job["formats"]:
        exact = [(p, s) for p, s in shapes if s.exact]
        if not exact:
            raise DesignError("a STEP file needs exact faces, and these parts are meshes", "export stl instead")
        bought = [(p, s) for p, s in ((p, _part(job, Path(job["from"]), p)) for p in job["others"]) if s.exact]
        for name, those in ((f"{job['name']}.step", exact), (f"{job['name']}_assembly.step", exact + bought if bought else [])):  # what to make, and all of it in its place
            if not those:
                continue
            bd.export_step(bd.Compound(label=job["name"], children=[kernel(p, s) for p, s in those]), out / name)
            again = bd.import_step(out / name)
            box = again.bounding_box()
            confirm(name, box.min, box.max, [p for p, _ in those])
            names = {c.label for c in again.children} or {again.label}
            if len(those) > 1 and names != {p["id"] for p, _ in those}:
                raise DesignError("the STEP file lost its part names")
    if "stl" in job["formats"]:
        for p, shape in shapes:
            name = f"{p['id']}.stl"
            if shape.exact:
                bd.export_stl(kernel(p, shape), out / name, tolerance=.01, angular_tolerance=.1)
            else:
                trimesh.Trimesh(*shape.arrays(), process=False).export(out / name)
            mesh = trimesh.load_mesh(out / name)
            if not mesh.is_watertight:
                raise DesignError(f"{name} has holes in its surface" + ("" if shape.valid else ", as the file it was imported from does"))
            confirm(name, *mesh.bounds, [p])
    said, more = [], {}
    if "3mf" in job["formats"]:
        bodies = {p["id"]: _fine(shape) for p, shape in shapes}
        planned = printing.plan(job["parts"], bodies, printers.printer(job["printer"]))
        files += printing.save(planned, job["parts"], bodies, out, job["name"])
        said, more = printing.rows(planned, job["parts"]), {"planned": planned}
    if {"dxf", "svg", "pdf"} & set(job["formats"]):
        from .flat import templates
        made, about = templates(shapes, job["formats"], out, job["name"], job["title"])
        files, said = files + made, said + about
    return more | {"files": files, "said": said, "left": [p["id"] for p, s in shapes if not s.exact] if "step" in job["formats"] else []}


if __name__ == "__main__":
    main()
