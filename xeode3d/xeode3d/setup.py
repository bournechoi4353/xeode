"""Puts the xeode3d command where a CLI can find it, and proves that it works here."""
from __future__ import annotations

import compileall
import os
import shlex
import sys
import tempfile
from pathlib import Path

from .errors import ProjectError
from .project import Project

SAMPLE = 'from xeode3d import *\nbase = part("base", box(60, 40, 20).hollow(2))\nlid = part("lid", box(60, 40, 3).on_top_of(base))\nhinge("lid_hinge", base, lid)\n'


MARK = "xeode3d launcher"


def launcher(home: Path) -> Path:
    """Write the command into ~/.local/bin, which is also where uv puts tools.

    -I keeps PYTHONPATH and the user's own packages out, since those belong to another Python and can break ours.
    """
    folder, windows = home / ".local" / "bin", os.name == "nt"
    file = folder / ("xeode3d.cmd" if windows else "xeode3d")
    if file.is_symlink() or file.exists() and MARK not in file.read_text(errors="replace"):
        raise ProjectError(f"{file} already exists and isn't ours, so it was left alone")
    folder.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    file.write_text(f'@rem {MARK}\r\n@"{python}" -I -m xeode3d.cli %*\r\n' if windows else
                    f'#!/bin/sh\n# {MARK}\nexec {shlex.quote(python)} -I -m xeode3d.cli "$@"\n')
    file.chmod(0o755)
    return file


def setup(home: Path) -> str:
    # Commands run in a sandbox that can't save compiled files, so without this every start would be slow.
    compileall.compile_path(skip_curdir=True, quiet=2, legacy=False)
    compileall.compile_dir(Path(__file__).parent, quiet=2)
    with tempfile.TemporaryDirectory() as folder:
        project = Project.create(Path(folder) / "check")
        (project.root / "model.py").write_text(SAMPLE)
        report = project.build({"views": ["iso"], "size": 512, "explode": 0, "section": "", "hide": [], "only": [], "path": project.root / "look.png"})
        project.export(["step", "stl"])
    command = launcher(home)
    rows = [f"xeode3d works: it built, drew and exported a hinged box ({len(report['parts'])} parts).", f"command: {command}"]
    if str(command.parent) not in os.environ.get("PATH", "").split(os.pathsep):
        rows.append(f"Add {command.parent} to your PATH, then open a new terminal.")
    rows.append("xeode finds it by itself. In another CLI, tell the model: to design a 3D object, first run `xeode3d --help modeling`.")
    return "\n".join(rows)
