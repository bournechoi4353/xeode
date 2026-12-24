"""A design folder: its files, building it, and keeping the last good result."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from functools import cache
from pathlib import Path

from . import building, listing, sandbox
from . import scene as scenes
from .errors import DesignError, Linked, ProjectError
from .files import busy, clear, locked, move, read, read_json, read_text, remove, write, write_json
from .fits import THIN
from .history import History
from .materials import printed
from .names import ID, plain
from .printers import printer
from .review import rows as reviewed
from .runner import JobError, Live, run

DEFAULTS = {"title": "", "units": "mm", "up": "z", "process": "fdm", "material": "PLA", "tabs": ["try", "build"]}
OURS = {"model.py", "design.json", "params.json", "sketch.txt", "comments.json", "view.json", "pieces.json", "imports", "exports", "history", "tabs", "tests", ".cache"}


@cache
def tool() -> str:
    """Changes when xeode3d itself does, since the same files can then give another shape."""
    files = sorted(Path(__file__).parent.glob("*.py"))
    return " ".join(f"{f.name} {f.stat().st_size} {f.stat().st_mtime_ns}" for f in files)


class Project:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.cache = self.root / ".cache"
        self.good = self.cache / "build"  # the last build that worked
        self.early = self.cache / "building"  # parts that are done while a build still runs
        self.failed = self.cache / "failed.json"  # why the newest files didn't build
        self.workers = None  # gives out warm workers, in the viewer
        self._inside, self._held = threading.RLock(), False

    @contextmanager
    def lock(self):
        """One job at a time, so that the viewer and the command never build the same thing twice."""
        with self._inside:
            if self._held:
                yield
                return
            self.own()
            with locked(self.cache / "lock"):
                self._held = True
                try:
                    yield
                finally:
                    self._held = False

    def own(self) -> None:
        """Refuse a design with a link where we read or write; see files.py."""
        lost = str(self.root) if os.path.realpath(self.root) != str(self.root) else ""
        for folder in (self.root, self.cache):
            with suppress(FileNotFoundError), os.scandir(folder) as found:
                lost = lost or next((os.path.relpath(e.path, self.root) for e in found if (e.is_symlink() or e.is_junction()) and (folder == self.cache or e.name.lower() in OURS)), "")
        if lost:
            raise Linked(f"{lost} is a link. xeode3d only works with what is in the design's own folder, so put the file or folder itself there")

    def building(self) -> bool:
        """Whether some program is building this design now."""
        return self.early.is_dir() and busy(self.cache / "lock")

    def viewers(self) -> dict[Path, bool]:
        """The note that each viewer of this design left with its address, and whether it still runs."""
        return {note: busy(note.with_suffix(".lock")) for note in sorted((self.cache / "viewers").glob("*.json"))}

    def viewer(self) -> str:
        """The address of a viewer that shows this design, if one runs."""
        return next((url for note, runs in self.viewers().items() if runs and (url := (read_json(note) or {}).get("url"))), "")

    @property
    def readable(self) -> list[Path]:
        return [self.root / "imports", self.good, self.cache / "imports", self.cache / "tests"]

    @property
    def library(self):
        """The imported files."""
        from .library import Library
        return Library(self)

    @classmethod
    def create(cls, folder: Path, title: str = "") -> "Project":
        project = cls(folder)
        if (project.root / "design.json").exists():
            raise ProjectError(f"{project.root.name} is already a design")
        project.root.mkdir(parents=True, exist_ok=True)
        project.fill_in(title)
        return project

    def started(self) -> bool:
        """Whether there is a design in this folder."""
        return any((self.root / name).exists() for name in ("design.json", "model.py", "sketch.txt"))

    def fill_in(self, title: str = "") -> None:
        """Add the files a design needs, if they are missing."""
        if not (self.root / "design.json").exists():
            write_json(self.root / "design.json", DEFAULTS | {"title": title or self.root.name.replace("_", " ").replace("-", " ")})
        if not (self.root / "params.json").exists():
            write_json(self.root / "params.json", {})
        if not (self.root / ".gitignore").exists():
            write(self.root / ".gitignore", b".cache/\nexports/\nhistory/\nlook.png\nview.json\n__pycache__/\n")

    def _json(self, name: str) -> dict:
        try:
            value = json.loads(read(self.root / name))
        except FileNotFoundError:
            return {}
        except (ValueError, UnicodeDecodeError) as e:
            raise ProjectError(f"{name} isn't valid JSON: {e}") from None
        if not isinstance(value, dict):
            raise ProjectError(f"{name} should be an object, like {{}}")
        return value

    @property
    def settings(self) -> dict:
        settings = DEFAULTS | self._json("design.json")
        if settings["units"] != "mm" or str(settings["up"]).lower() != "z":
            raise ProjectError('design.json: units must be "mm" and up must be "z"')
        if not isinstance(settings["tabs"], list):
            raise ProjectError('design.json: tabs must be a list, such as ["try", "build"]')
        return settings

    @property
    def name(self) -> str:
        return plain(self.settings["title"] or self.root.name)[:50] or "design"

    def source(self) -> str:
        try:
            return read_text(self.root / "model.py")
        except FileNotFoundError:
            raise ProjectError("there is no model.py here yet") from None
        except UnicodeDecodeError:
            raise ProjectError("model.py isn't UTF-8 text") from None

    def report(self) -> dict | None:
        """What the last good build measured."""
        return read_json(self.good / "report.json")

    def fingerprint(self) -> str:
        """Changes when anything that affects the geometry does."""
        digest = hashlib.sha256()
        settings = {k: v for k, v in self.settings.items() if k not in ("tabs", "printer")}  # these say nothing about the shape
        for value in (tool(), self.source(), json.dumps(self._json("params.json"), sort_keys=True), json.dumps(settings, sort_keys=True)):
            digest.update(value.encode() + b"\0")
        for name, path in self.library.files().items():
            if self.uses(name):
                stat = path.stat()
                digest.update(f"{path.name} {stat.st_size} {stat.st_mtime_ns}\0".encode())
        return digest.hexdigest()

    def uses(self, name: str) -> bool:
        """Whether model.py uses an imported file, or may do so by a name that it works out."""
        try:
            named = re.findall(r"""\bimported\(\s*(?:["'](\w+)["'])?""", self.source())
        except ProjectError:  # there is no model.py yet
            return False
        return name in named or "" in named

    def run(self, job: dict, progress=None, **limits):
        return run(job | {"cache": str(self.cache / "imports")}, readable=self.readable, progress=progress, worker=self.workers and self.workers.take(), **limits)

    def _imports(self) -> dict:
        """The imported files for a build. Those that model.py names are read now, if that hasn't happened."""
        library = self.library
        for name in library.files():
            if self.uses(name):
                library.about(name)
        return library.job()

    def build(self, picture: dict | None = None, reason: str = "", note: str = "") -> dict:
        """Build model.py, unless these files are built already. Raises JobError and keeps the last good build if it fails.

        picture: views, size, explode, section, hide, only and path, to draw it as well.
        reason: someone's own words for the history. note: ours, for when there are none."""
        self.source()
        with self.lock():
            self.fill_in()
            before = self.report()
            if not before or before["fingerprint"] != self.fingerprint():
                report = self._build(before, picture)
            else:
                report = before | ({"picture": self._draw(before, picture)} if picture else {})
            report["changed"], report["gone"] = differences({p["id"]: p["hash"] for p in before["parts"]} if before else {}, report)
            if not before and not History(self).versions() and not (self.root / "pieces.json").exists():
                write_json(self.root / "pieces.json", {})  # a new design is gone through piece by piece once it stands; see rounds.py
            report["saved"] = History(self).save(reason or note or _what_changed(before, report), report, named=bool(reason))
            return report

    def _build(self, before: dict | None, picture: dict | None) -> dict:
        began, mark, saved = time.monotonic(), self.fingerprint(), self._json("params.json")
        job = {"do": "build", "source": self.source(), "settings": self.settings, "values": self._values(before), "picture": picture and _plain(picture), "imports": self._imports(),
               "from": str(self.good) if before else "", "mark": hashlib.sha256(tool().encode()).hexdigest()}
        clear(self.early)
        self.early.mkdir(parents=True, exist_ok=True)
        try:
            if self.workers and sandbox.kind() == "none":  # nobody is asked before the viewer builds
                raise JobError({"cause": "this system has no sandbox for a design's code, so the viewer doesn't build by itself. It shows what xeode3d build makes"})
            with self.run(job, self._show_early) as (report, out):
                if lost := [p["id"] for p in report["parts"] if not ID.fullmatch(p["id"])]:  # files are called after them
                    raise JobError({"cause": f"a part can't be called {lost[0][:40]!r}"})
                report |= {"fingerprint": mark, "seconds": round(time.monotonic() - began, 1)}
                (out / "result.json").unlink()
                shutil.rmtree(out / "early", ignore_errors=True)
                shot = self._save_picture(out, picture) if picture else None
                write_json(out / "report.json", report)
                self._keep(out)
        except JobError as e:
            write_json(self.failed, {"fingerprint": mark, "info": e.info})
            raise
        finally:
            clear(self.early)
        remove(self.failed)
        self._save_params(report, saved)
        return report | ({"picture": shot} if shot else {})

    def _show_early(self, out: Path) -> None:
        for file in (out / "early").glob("*.bin") if not (out / "early").is_symlink() else ():
            if not (self.early / file.name).exists():
                write(self.early / file.name, read(file))

    def _save_picture(self, out: Path, picture: dict) -> dict:
        """Copy the picture to where it was asked for, and say if it shows nothing new."""
        data = read(out / "picture.png")
        (out / "picture.png").unlink()
        mark, seen = hashlib.sha256(data).hexdigest(), self.cache / "picture"
        new = not seen.exists() or seen.read_text(encoding="utf-8") != mark or not Path(picture["path"]).exists()
        write(Path(picture["path"]), data)
        write(seen, mark.encode())
        return {"path": str(picture["path"]), "new": new}

    def draw(self, picture: dict) -> dict:
        """Draw the design as it is now."""
        with self.lock():
            return self._draw(self.current(), picture)

    def _draw(self, report: dict, picture: dict) -> dict:
        with self.run({"do": "picture", "picture": _plain(picture), "from": str(self.good), "report": report}) as (_, out):
            return self._save_picture(out, picture)

    def draw_load(self, surface: Path, about: dict, picture: dict) -> dict:
        """Draw what a stress test found."""
        with self.lock(), self.run({"do": "picture", "picture": _plain(picture), "surface": str(surface), "about": about}) as (_, out):
            return self._save_picture(out, picture)

    def simulate(self, picture: dict | None = None, seconds: float | None = None) -> dict:
        """Let the scene of the Try it tab go, and see what happens."""
        with self.lock():
            report = self.current()
            scene = scenes.ready(scenes.read(self), report) | ({} if seconds is None else {"seconds": seconds})
            with self.run({"do": "simulate", "scene": scene, "report": report, "from": str(self.good), "picture": picture and _plain(picture)}) as (found, out):
                return found | ({"picture": self._save_picture(out, picture)} if picture else {})

    def play(self) -> Live:
        """The scene of the Try it tab, running, with the last build that worked. Close it when nobody looks any more."""
        with self.lock():
            if not (report := self.report()):
                raise ProjectError("nothing has been built yet")
            scene = scenes.ready(scenes.read(self), report)
            job = {"do": "play", "scene": scene, "report": report, "from": str(self.good), "cache": str(self.cache / "imports")}
            for _ in range(3):
                live = Live(job, readable=self.readable, worker=self.workers and self.workers.take())
                if live.hear():  # it says so when it has read the files, which the next build replaces
                    return live
                live.close()
                if not live.worker.not_begun:
                    break
            raise ProjectError("the simulation didn't start")

    def draw_import(self, name: str, piece: str, picture: dict) -> dict:
        """Draw an imported file, or one piece of it."""
        with self.lock(), self.run({"do": "picture", "picture": _plain(picture), "import": str(self.library.place(name)), "name": name, "piece": piece}) as (_, out):
            return self._save_picture(out, picture)

    def inspect(self, only: list[str]) -> tuple[dict, dict]:
        with self.lock():
            report = self.current()
            self._known(only, report)
            with self.run({"do": "inspect", "only": only, "from": str(self.good), "report": report}) as (result, _):
                return report, result | {"limit": THIN.get(self.settings["process"], .8)}

    def news(self, report: dict) -> dict:
        """The report with what changed since the model last heard, which can include builds the viewer made."""
        file = self.cache / "told.json"
        told = read_json(file, {"parts": {}, "params": {}})
        changed, gone = differences(told["parts"], report)
        values = {p["name"]: p["value"] for p in report["params"]}
        write_json(file, {"parts": {p["id"]: p["hash"] for p in report["parts"]}, "params": values})
        moved = [f"{p['name']} {told['params'][p['name']]} to {p['value']}" for p in report["params"]
                 if p["value"] != p["default"] and told["params"].get(p["name"], p["value"]) != p["value"]]
        return report | {"changed": changed, "gone": gone, "moved": moved, "review": reviewed(report.get("review", {})) + self._large(report)}

    @staticmethod
    def _known(ids, report: dict) -> None:
        if lost := sorted(set(ids or ()) - {p["id"] for p in report["parts"]}):
            raise ProjectError(f"no part called {', '.join(lost)}; there are {', '.join(p['id'] for p in report['parts'])}")

    def _keep(self, folder: Path) -> None:
        self.cache.mkdir(exist_ok=True)
        fresh, old = Path(tempfile.mkdtemp(dir=self.cache, prefix="new-")), self.cache / "old"
        shutil.copytree(folder, fresh, symlinks=True, dirs_exist_ok=True)
        self.own()  # building took a while, and now folders are removed
        clear(old)
        if self.good.exists():
            move(self.good, old)
        move(fresh, self.good)
        clear(old)

    def current(self) -> dict:
        """The build of the files as they are now, reusing the last one if nothing changed."""
        report = self.report()
        return report if report and report["fingerprint"] == self.fingerprint() else self.build()

    # -- parameters ---------------------------------------------------------

    def values(self) -> dict:
        """params.json as it is now, built or not."""
        return self._json("params.json")

    def _values(self, before: dict | None) -> dict:
        """params.json, except values nobody changed, so a new default in model.py takes effect."""
        untouched = {p["name"]: p["default"] for p in (before or {}).get("params", [])}
        return {k: v for k, v in self._json("params.json").items() if not (k in untouched and _same(v, untouched[k]))}

    def _save_params(self, report: dict, before: dict) -> None:
        """Write the values the design really used, unless someone changed them while it was being built."""
        values = {p["name"]: p["value"] for p in report["params"]}
        if values != before and self._json("params.json") == before:
            write_json(self.root / "params.json", values)
            report["fingerprint"] = self.fingerprint()  # writing the file isn't a change to the design
            write_json(self.good / "report.json", report)

    def set_params(self, values: dict) -> dict:
        """Change some values and build. Returns the report."""
        with self.lock():
            known = {p["name"] for p in (self.report() or {"params": []})["params"]}
            if lost := sorted(set(values) - known):
                raise ProjectError(f"no parameter called {', '.join(lost)}")
            write_json(self.root / "params.json", self._json("params.json") | values)
            return self.build()

    # -- export -------------------------------------------------------------

    def _large(self, report: dict) -> list[str]:
        """The printed parts that don't fit the printer."""
        if self.settings["process"] != "fdm":
            return []
        try:
            where = printer(self.settings.get("printer", ""))
        except DesignError as e:
            return [f"CHECK {e.cause}; {e.fix}"]
        large = [p["id"] for p in report["parts"] if p["export"] and printed(p["material"]) and not where.takes(p["size"])]
        return [f"CHECK {', '.join(large)}: too large to print on the {where.about}. Make {'it' if len(large) == 1 else 'them'} smaller, or let xeode3d export 3mf say where to cut; another printer goes into design.json as \"printer\""] if large else []

    def _made(self, only: list[str] | None = None) -> list[dict]:
        """The parts to make, or those that were asked for."""
        report = self.current()
        parts = [p for p in report["parts"] if p["export"]]
        if only:
            self._known(only, report)
            parts = [p for p in report["parts"] if p["id"] in only]
        if not parts:
            raise ProjectError("there is nothing to export")
        from .trials import Trials
        tested = {t["part"]: t["up"] for t in Trials(self).saved().values() if t.get("part") and t.get("up")}  # that is how strong it is, and no other way
        return [p | {"lies": p.get("lies") or tested.get(p["id"], "")} for p in parts]

    def plates(self, machine="", only: list[str] | None = None) -> dict:
        """How the parts would lie on the plates of a printer; see printing.plan."""
        with self.lock():
            parts = self._made(only)
            with self.run({"do": "plates", "from": str(self.good), "parts": parts, "printer": machine or self.settings.get("printer", "")}) as (planned, _):
                return planned

    def _assembly(self, report: dict) -> dict:
        """How the design goes together, step by step, and the pieces of parts that have several. Worked out once for each build."""
        notes = building.read(self, report)["notes"]
        kept = read_json(self.good / "steps.json")
        if not kept or kept["notes"] != notes:
            with self.run({"do": "assemble", "from": str(self.good), "report": report, "notes": notes}) as (found, _):
                kept = found | {"notes": notes}
            write_json(self.good / "steps.json", kept)
        return kept

    def steps(self) -> list[dict]:
        with self.lock():
            return self._assembly(self.current())["steps"]

    def together(self) -> dict:
        """What the Build it tab shows, of the last build that worked."""
        with self.lock():
            if not (report := self.report()):
                raise ProjectError("nothing has been built yet")
            said, found = building.read(self, report), self._assembly(report)
            return {"steps": found["steps"], "pieces": found["pieces"], "buy": listing.shopping(report), "make": listing.making(report), **{k: said[k] for k in ("tools", "first", "last")}}

    def _papers(self, formats: list[str], report: dict, name: str, folder: Path) -> tuple[list[Path], list[str]]:
        """The shopping list and the assembly guide."""
        made, said = [], []
        if "bom" in formats:
            write(folder / f"{name}_bom.csv", listing.table(report).encode("utf-8-sig"))  # with the mark that Excel needs
            made.append(folder / f"{name}_bom.csv")
            said += listing.rows(report)
        if "guide" in formats:
            steps = self.steps()
            job = {"do": "guide", "from": str(self.good), "report": report, "steps": steps, "title": self.settings["title"] or name, "said": building.read(self, report)}
            with self.run(job) as (_, out):
                write(folder / f"{name}_guide.html", read(out / "guide.html"))
            made.append(folder / f"{name}_guide.html")
            said += building.rows(steps)
        return made, said

    def export(self, formats: list[str], only: list[str] | None = None, machine="") -> tuple[list[Path], list[str], list[str]]:
        """Returns the files, the parts that a STEP file can't hold because they are meshes, and what else there is to say."""
        with self.lock():
            folder, name = self.root / "exports", "_".join(only)[:50] if only else self.name
            made, listed = self._papers(formats, self.current(), self.name, folder)
            formats = [f for f in formats if f not in ("bom", "guide")]
            if not formats:
                return made, [], listed
            parts = self._made(only)
            others = [] if only else [p for p in self.report()["parts"] if p["id"] not in {p["id"] for p in parts}]
            job = {"do": "export", "formats": formats, "name": name, "title": self.settings["title"] or name, "from": str(self.good / "parts"), "parts": parts, "others": others,
                   "printer": machine or self.settings.get("printer", "")}
            with self.run(job) as (result, out):
                if "3mf" in formats and folder.is_dir():  # plates of an earlier export, when there were more of them
                    for old in folder.glob("*.3mf"):
                        if re.fullmatch(rf"{re.escape(name)}(_plate\d+)?\.3mf", old.name):
                            remove(old)
                for file in (Path(file).name for file in result["files"]):
                    write(folder / file, read(out / file))
                    made.append(folder / file)
            said = result["said"]
            if "planned" in result:
                from .trials import Trials
                said += Trials(self).otherwise(result["planned"], self.report())
            return made, result["left"], said + listed


def differences(old: dict[str, str], report: dict) -> tuple[list[str], list[str]]:
    """The parts that aren't in `old` with the same shape, and the ones that are gone."""
    now = {p["id"]: p["hash"] for p in report["parts"]}
    return [id for id, mark in now.items() if old.get(id) != mark], [id for id in old if id not in now]


def _plain(picture: dict) -> dict:
    return {k: v for k, v in picture.items() if k != "path"}


def _what_changed(before: dict | None, report: dict) -> str:
    """A reason for the history when none was given."""
    if not before:
        return "first build"
    old = {p["id"] for p in before["parts"]}
    values = {p["name"]: p["value"] for p in before["params"]}
    said = [f"{p['name']} {values[p['name']]} to {p['value']}" for p in report["params"] if p["name"] in values and values[p["name"]] != p["value"]]
    for word, ids in (("added", [i for i in report["changed"] if i not in old]), ("changed", [] if said else [i for i in report["changed"] if i in old]), ("removed", report["gone"])):
        if ids:
            said.append(f"{word} {', '.join(ids)}")
    return "; ".join(said) or "no change to the shape"


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or not all(isinstance(v, (int, float)) for v in (a, b)):
        return type(a) is type(b) and a == b
    return math.isclose(a, b)


__all__ = ["JobError", "Project", "ProjectError"]
