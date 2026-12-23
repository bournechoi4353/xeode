"""The files in imports/, and what was read from them. The files themselves are never changed."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import suppress
from functools import cache
from pathlib import Path

import psutil

from .convert import READERS
from .errors import ProjectError
from .files import busy, read, read_json, write, write_json
from .runner import MEMORY, TIMEOUT

# Memory that reading takes: a fixed amount, and so many bytes for each byte of the file. For STEP see bench/step.py; the rest
# was measured the same way. A drawing's size says little about it, so there the limit on the worker does the work.
NEEDS = {".step": (300_000_000, 10.5), ".stp": (300_000_000, 10.5), ".stl": (250_000_000, 21), ".obj": (250_000_000, 22), ".3mf": (300_000_000, 30), ".dxf": (300_000_000, 60), ".svg": (300_000_000, 60)}
SLOW = 100_000_000  # bytes; from here on it is worth saying how long it takes
SPEED = 5_000_000  # bytes of a STEP file read in a second
CODE = ("convert", "triangles", "outlines", "mesh", "faces", "bodies", "shapes")


@cache
def _reader() -> str:
    """Changes when the code that reads files does."""
    files = [Path(__file__).with_name(f"{name}.py") for name in CODE]
    return hashlib.sha256(" ".join(f"{f.stat().st_size} {f.stat().st_mtime_ns}" for f in files).encode()).hexdigest()[:8]


def word(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower())[:40].strip("_") or "file"


def amount(size: float) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.0f} MB" if size >= 1e6 else f"{size / 1e3:.0f} kB"


def _free() -> int:
    """Memory that a new program can get. macOS makes room by packing up what other programs don't use now, which slows them."""
    memory = psutil.virtual_memory()
    if sys.platform == "darwin":
        import ctypes
        percent, size = ctypes.c_int(), ctypes.c_size_t(4)
        if ctypes.CDLL(None).sysctlbyname(b"kern.memorystatus_level", ctypes.byref(percent), ctypes.byref(size), None, 0) == 0:
            return max(memory.available, memory.total * percent.value // 100)
    return memory.available


def _digest(file: Path) -> str:
    with open(file, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Library:
    def __init__(self, project):
        self.project, self.folder, self.cache = project, project.root / "imports", project.cache / "imports"
        self.live = project.cache / "importing"  # what is there of a file while it is being read, for the viewer
        self.added: tuple = ()  # the copy that add() made, and what it replaced: where that was, and where it is now

    def files(self) -> dict[str, Path]:
        """Every file in imports/ that can be read, by the name model.py uses for it."""
        found: dict[str, Path] = {}
        for file in sorted(self.folder.glob("*")) if self.folder.is_dir() else ():
            if file.suffix.lower() in READERS and file.is_file() and not file.is_symlink():
                name = word(file.stem)
                found[f"{name}_{file.suffix[1:].lower()}" if name in found else name] = file
        return found

    def _key(self, file: Path, known_only: bool = False) -> str:
        """Stands for what is in a file and for the code that reads it. known_only: nothing for a new file, as its content must be read for that."""
        stat, index = file.stat(), read_json(self.cache / "index.json", {})
        mark, known = [stat.st_size, stat.st_mtime_ns], index.get(file.name)
        if not known or known["mark"] != mark:
            if known_only:
                return ""
            index[file.name] = known = {"mark": mark, "sha": _digest(file)}
            write_json(self.cache / "index.json", index)
        return f"{known['sha'][:16]}-{_reader()}"

    def place(self, name: str) -> Path | None:
        """Where what was read from a file is kept, if it was read."""
        folder = self.cache / self._key(self.files()[name])
        return folder if (folder / "about.json").exists() else None

    def listed(self) -> list[dict]:
        """Every file for the viewer: its place if it was read, whether model.py uses it, and whether it came after the last build."""
        built, rows = self.project.good / "report.json", []
        built = built.stat().st_mtime_ns if built.exists() else 0
        for name, file in self.files().items():
            with suppress(OSError):  # it may go while we look
                key = self._key(file, known_only=True)
                about = self.cache / key / "about.json"
                read = bool(key) and about.exists()
                rows.append({"name": name, "file": file.name, "key": key if read else "", "used": self.project.uses(name), "new": read and about.stat().st_mtime_ns > built})
        return rows

    def reading(self) -> dict | None:
        """The file that some program reads now, how far that is, and the pieces that are there."""
        file = read_json(self.live / "file.json")
        if not file or not busy(self.project.cache / "lock"):
            return None
        with suppress(OSError):
            return file | read_json(self.live / "stage.json", {}) | {"early": sorted(p.name for p in self.live.glob("*.bin"))}
        return None

    def job(self) -> dict:
        """What model.py can use. A file that nobody has read yet has no folder."""
        return {name: {"folder": str(self.place(name) or "")} for name in self.files()}

    # -- adding -----------------------------------------------------------------

    def add(self, source: Path, called: str = "", replace: bool = False) -> str:
        """Copy a file into imports/ and return the name model.py uses for it."""
        source = Path(os.path.expanduser(source))
        known = self.files()
        if not source.is_file():
            if str(source) in known and not called:
                return str(source)
            raise ProjectError(f"there is no file {source}" + (f"; imports has {', '.join(known)}" if known else ""))
        kind = source.suffix.lower()
        if kind not in READERS:
            raise ProjectError(f"{kind or 'this kind of'} files can't be imported; use STEP, STL, OBJ, 3MF, DXF or SVG")
        if not source.stat().st_size:
            raise ProjectError(f"{source.name} is empty")
        if source.resolve().parent == self.folder.resolve():
            return next(name for name, file in known.items() if file.name == source.name)
        name = word(called or source.stem)
        if name in known:
            if known[name].stat().st_size == source.stat().st_size and _digest(known[name]) == _digest(source):
                return name  # the same file again
            if not replace:
                raise ProjectError(f"imports/{known[name].name} is a different file. Add --replace to use this one instead, or --as NAME to keep both")
        self._room(source, on_disk=True)
        self.folder.mkdir(parents=True, exist_ok=True)
        handle, half = tempfile.mkstemp(dir=self.folder, prefix=".tmp-")
        os.close(handle)
        try:
            shutil.copyfile(source, half)
            os.chmod(half, 0o644)
            old = ()
            if name in known:  # the old one may be the only copy, so it is kept
                (self.cache / "replaced").mkdir(parents=True, exist_ok=True)
                old = known[name], self.cache / "replaced" / f"{_digest(known[name])[:8]}-{known[name].name}"
                known[name].replace(old[1])
            os.replace(half, self.folder / f"{name}{kind}")
            self.added = self.folder / f"{name}{kind}", *old
        finally:
            Path(half).unlink(missing_ok=True)
        return name

    def take_back(self) -> None:
        """Undo add(). A file that can't be read doesn't stay, so a better one can have its name."""
        if self.added:
            copy, *old = self.added
            copy.unlink(missing_ok=True)
            if old:
                old[1].replace(old[0])
            self.added = ()

    # -- reading ------------------------------------------------------------------

    def about(self, name: str) -> dict:
        """What is in a file. The first time, that takes a while."""
        files = self.files()
        if name not in files:
            if link := next((f.name for f in self.folder.glob("*") if f.is_symlink() and word(f.stem) == name), ""):
                raise ProjectError(f"imports/{link} is a link, and only the file itself can be read. Add it with xeode3d import FILE")
            raise ProjectError(f"nothing called {name} is imported" + (f"; there is {', '.join(files)}" if files else ""))
        if not self.place(name):
            with self.project.lock():
                if not self.place(name):  # another program may have read it while we waited
                    self._read(name, files[name])
        return json.loads(read(self.place(name) / "about.json"))

    def slow(self, name: str) -> str:
        """What to say before a file is read, if that takes long. Nothing if it was read already."""
        size = (file := self.files()[name]).stat().st_size
        if size < SLOW or self.place(name):
            return ""
        need = self._room(file)
        crowded = f" It needs {amount(need)} of memory and less is unused, so other programs may slow down." if need > psutil.virtual_memory().available else ""
        return f"reading {amount(size)} takes about {size / SPEED:.0f} s, more on a slow computer; give this command {max(5, math.ceil(size / SPEED / 60 * 3))} minutes.{crowded}"

    def _room(self, file: Path, on_disk: bool = False) -> float:
        """Refuse a file that this computer can't read now, before trying. Returns the memory it will take."""
        size, (fixed, each) = file.stat().st_size, NEEDS[file.suffix.lower()]
        need, free, whole = fixed + each * size, _free(), psutil.virtual_memory().total
        if need > min(free, whole * .8):
            advice = "Close other programs, or export" if need < whole * .8 else "Export"
            raise ProjectError(f"{file.name} is {amount(size)}, and reading it takes about {amount(need)} of memory. This computer has {amount(whole)}, of which {amount(free)} can be used now. "
                               f"{advice} only the parts you need from the program it came from")
        self.project.cache.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.project.cache).free
        if free < size * (3 if on_disk else 2) + 200_000_000:
            raise ProjectError(f"{file.name} is {amount(size)}, and only {amount(free)} is free on this disk; reading it needs about {amount(size * 3 + 200_000_000)}")
        return need

    def _read(self, name: str, file: Path) -> None:
        size, need, began = file.stat().st_size, self._room(file), time.monotonic()
        shutil.rmtree(self.live, ignore_errors=True)
        write_json(self.live / "file.json", {"name": name, "file": file.name, "began": time.time(), "takes": round(size / SPEED)})
        try:
            with self.project.run({"do": "convert", "file": str(file)}, self._show, timeout=TIMEOUT + size / 1e6 * 2,
                                  memory=int(min(max(MEMORY, need * 1.6), psutil.virtual_memory().total * .85))) as (result, out):
                shutil.rmtree(out / "early", ignore_errors=True)
                (out / "result.json").unlink()
                write_json(out / "about.json", read_json(out / "about.json") | {"seconds": round(time.monotonic() - began, 1), "memory": result["peak"]})
                self.cache.mkdir(parents=True, exist_ok=True)
                fresh, target = Path(tempfile.mkdtemp(dir=self.cache, prefix="new-")), self.cache / self._key(file)
                for made in out.iterdir():
                    shutil.move(made, fresh / made.name)
                shutil.rmtree(target, ignore_errors=True)
                fresh.rename(target)
        finally:
            shutil.rmtree(self.live, ignore_errors=True)
        self._tidy()

    def _show(self, out: Path) -> None:
        for file in (out / "early").glob("*.*") if not (out / "early").is_symlink() else ():
            if file.suffix == ".json" or not (self.live / file.name).exists():
                write(self.live / file.name, read(file))

    def _tidy(self) -> None:
        """Forget what was read from files that are gone, unless the last good build still shows them."""
        keep = {self._key(file) for file in self.files().values()}
        for part in (self.project.good / "parts").glob("*.import"):
            keep.add(json.loads(read(part))["from"])
        for folder in self.cache.glob("*-*"):
            if folder.is_dir() and folder.name not in keep and folder.name != "replaced":
                shutil.rmtree(folder, ignore_errors=True)
