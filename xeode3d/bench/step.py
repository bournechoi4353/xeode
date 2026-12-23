"""How long a large STEP file takes to import, and how much memory it needs.

    uv run python xeode3d/bench/step.py [MB ...]        default: 20 100 400

It makes files of these sizes in a temporary folder, out of five kinds of parts whose every copy is a solid of its own,
and puts them through the same steps as the command does."""
from __future__ import annotations

import platform
import re
import sys
import tempfile
import time
from pathlib import Path

import psutil

from xeode3d import box, gear, grid, pipe, revolved, text
from xeode3d.errors import ProjectError
from xeode3d.project import Project

SIZES = (20, 100, 400)


def parts() -> dict:
    block = box(40, 30, 25).hollow(3).fillet(2, "vertical").hole(8, "front")
    return {
        "plate": box(80, 60, 6, round=5).fillet(1, "top").hole(4, at=grid(8, 6, 9, 9), countersink=6),
        "block": block.add(text("XEODE", 7, 2).on_side(box(40, 30, 25), "front", at=(0, 6))),
        "wheel": gear(36, module=1.5, h=8, bore=10),
        "duct": pipe([(0, 0, 0), (30, 0, 0), (30, 30, 0), (30, 30, 30)], 10, bend=8, inside=6),
        "knob": revolved([(4, 0), (14, 0), (14, 5), (9, 9), (9, 30), (6, 34), (4, 34)])}


class Copies:
    """The text of one part, which can be written again and again with other numbers and at other places."""

    def __init__(self, name: str, shape, folder: Path):
        import build123d as bd
        file, raw = folder / f"{name}.step", shape.raw
        raw.label = name
        bd.export_step(raw, file)
        self.head, body = file.read_text().split("DATA;", 1)
        # every second piece is a number of an entity, or the X and Y of a point
        self.pieces = re.split(r"#(\d+)|(?<=CARTESIAN_POINT\('',\()([^,()]+),([^,()]+)(?=,[^,()]+\))", body.split("ENDSEC;")[0].replace(f"'{name}'", "'NAME'"))
        self.name, self.most = name, max(int(n) for n in self.pieces[1::4] if n)

    def write(self, file, n: int, offset: int) -> int:
        dx, dy, out = n % 40 * 100, n // 40 * 100, []
        for i in range(0, len(self.pieces) - 1, 4):
            before, number, x, y = self.pieces[i:i + 4]
            out += (before, f"#{int(number) + offset}") if number else (before, f"{float(x) + dx:.6f},{float(y) + dy:.6f}")
        return file.write("".join([*out, self.pieces[-1]]).replace("'NAME'", f"'{self.name}_{n}'"))


def make(copies: list[Copies], size: float, target: Path) -> None:
    with open(target, "w") as f:
        written, offset, n = f.write(copies[0].head + "DATA;"), 0, 0
        while written < size * 1e6:
            one = copies[n % len(copies)]
            written += one.write(f, n, offset)
            offset, n = offset + one.most, n + 1
        f.write("ENDSEC;\nEND-ISO-10303-21;\n")


def measure(copies: list[Copies], size: float, folder: Path) -> str:
    project, file = Project.create(folder / f"design{size:g}"), folder / "big.step"
    make(copies, size, file)
    library, took = project.library, {}

    def timed(what, work):
        began = time.monotonic()
        result = work()
        took[what] = time.monotonic() - began
        return result
    try:
        name = library.add(file)
        file.unlink()  # imports/ has it now
        about = timed("read", lambda: library.about(name))
    except ProjectError as e:
        return f"{size:5g} MB  not read: {e}"
    timed("again", lambda: library.about(name))
    (project.root / "model.py").write_text('from xeode3d import *\npart("big", imported("big"), buy="big")\npart("mine", box(60, 60, 20).move(z=20))\n')
    report = timed("build", project.build)
    viewer = (project.good / "mesh" / "big.bin").stat().st_size
    return (f"{size:5g} MB  {about['solids']:6} solids  {about['faces']:7,} faces  {about['triangles']:9,} triangles   read {took['read']:6.1f} s, {about['memory'] / 1e9:4.1f} GB   "
            f"again {took['again']:4.2f} s   build beside it {took['build']:4.1f} s, {report['peak'] / 1e9:3.1f} GB   viewer loads {viewer / 1e6:4.0f} MB")


def main() -> None:
    sizes = [float(a) for a in sys.argv[1:]] or SIZES
    print(f"{platform.platform()}, {psutil.cpu_count()} cores, {psutil.virtual_memory().total / 1e9:.0f} GB of memory, {psutil.virtual_memory().available / 1e9:.1f} GB free")
    with tempfile.TemporaryDirectory(prefix="xeode3d-bench-") as folder:
        copies = [Copies(name, shape, Path(folder)) for name, shape in parts().items()]
        for size in sizes:
            with tempfile.TemporaryDirectory(dir=folder) as inner:
                print(measure(copies, size, Path(inner)), flush=True)


if __name__ == "__main__":
    main()
