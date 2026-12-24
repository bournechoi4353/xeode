"""Gets a new install ready for its first design, and proves that it works."""
from __future__ import annotations

import ast
import importlib
import subprocess
import sysconfig
import tempfile
from contextlib import suppress
from pathlib import Path

from . import tetra
from .project import Project
from .start import PYTHON

SAMPLE = 'from xeode3d import *\nbase = part("base", box(60, 40, 20).hollow(2))\nlid = part("lid", box(60, 40, 3).on_top_of(base))\nhinge("lid_hinge", base, lid)\n'


def libraries() -> set[str]:
    """All that our own files import, also those that a function imports only when it needs them."""
    found = set()
    for file in Path(__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                found.add(node.module)
    return found


def setup() -> str:
    """Load all that a design can need once, where nothing is cut short. macOS and Windows check a library when it is first loaded, and
    for these that takes about a minute in all: longer than a build, a stress test or the viewer may take."""
    # Commands run in a sandbox that can't save compiled files, so without this every start would be slow.
    subprocess.run([*PYTHON, "-m", "compileall", "-q", "-j", "0", sysconfig.get_path("purelib"), str(Path(__file__).parent)], capture_output=True)
    for name in libraries():
        with suppress(ImportError):  # some are for another system, and there is no MuJoCo for a Mac with an Intel chip
            importlib.import_module(name)
    if gmsh := tetra.program():
        subprocess.run([*PYTHON, str(gmsh), "-version"], capture_output=True)
    with tempfile.TemporaryDirectory() as folder:
        project = Project.create(Path(folder) / "check")
        (project.root / "model.py").write_text(SAMPLE, encoding="utf-8")
        report = project.build({"views": ["iso"], "size": 512, "explode": 0, "section": "", "hide": [], "only": [], "path": project.root / "look.png"})
        project.export(["step", "stl", "3mf"])
    return (f"xeode3d works: it built, drew and exported a hinged box ({len(report['parts'])} parts).\n"
            "xeode finds it by itself. In another CLI, tell the model: to design a 3D object, first run `xeode3d --help modeling`.")
