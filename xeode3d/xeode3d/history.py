"""A copy of the design's text files after every good build, so any version can come back."""
from __future__ import annotations

import difflib
import json
import time
from pathlib import Path

from .errors import ProjectError
from .files import read, write, write_json

FILES = ("model.py", "params.json", "design.json")


class History:
    def __init__(self, project):
        self.project, self.folder = project, project.root / "history"

    def versions(self) -> list[int]:
        return sorted(int(p.name) for p in self.folder.glob("[0-9]*") if p.name.isdigit() and not p.is_symlink() and (p / "about.json").exists())

    def about(self, n: int) -> dict:
        return json.loads(read(self._at(n) / "about.json"))

    def _at(self, n: int) -> Path:
        return self.folder / f"{n:04}"

    def _files(self, folder: Path) -> dict[str, bytes]:
        return {name: read(folder / name) for name in FILES if (folder / name).exists()}

    def save(self, reason: str, report: dict | None = None, named: bool = False) -> int:
        """Keep the files as they are now, unless the newest version already has them. Returns the version's number.

        named: the reason was given by someone, so it replaces an automatic one."""
        versions, files = self.versions(), self._files(self.project.root)
        same = bool(versions) and self._files(self._at(versions[-1])) == files
        n = versions[-1] + (not same) if versions else 1
        if same and not named:
            return n
        for name, data in ({} if same else files).items():
            write(self._at(n) / name, data)
        about = {"reason": " ".join(reason.split())[:1000], "time": int(time.time()), "built": report is not None,
                 "parts": [p["id"] for p in report["parts"]] if report else []}
        # Written last: a version without it is unfinished and is ignored.
        write_json(self._at(n) / "about.json", about | ({"time": self.about(n)["time"]} if same else {}))
        return n

    def revert(self, n: int) -> dict:
        """Bring a version back and build it. The files as they were are kept as a version too."""
        if n not in self.versions():
            raise ProjectError(f"there is no version {n}; see xeode3d history")
        with self.project.lock():
            self.save(f"unbuilt work, before going back to {n}")  # does nothing if the newest version has it
            for name, data in self._files(self._at(n)).items():
                write(self.project.root / name, data)
            return self.project.build(note=f"back to version {n}: {self.about(n)['reason']}")

    def diff(self, n: int, other: int | None = None) -> str:
        """What changed from version n to another version, or to the files as they are now."""
        for v in (n, other):
            if v is not None and v not in self.versions():
                raise ProjectError(f"there is no version {v}; see xeode3d history")
        old, new = self._files(self._at(n)), self._files(self._at(other) if other else self.project.root)
        rows = []
        for name in FILES:
            a, b = (f.get(name, b"").decode("utf-8", "replace").splitlines() for f in (old, new))
            changes = [row for row in difflib.unified_diff(a, b, n=0, lineterm="") if not row.startswith(("---", "+++"))]
            rows += [name, *changes] if changes else []
        return "\n".join(rows)
