"""Tests in the viewer: the faces that someone clicks for one, and what a test found, told for a person."""
from __future__ import annotations

from .errors import ProjectError
from .faces import face_of
from .materials import MATERIALS, layered
from .mesh import Mesh
from .picks import named, pick
from .project import JobError
from .testing import LIMITS, advice, basis, brief, holds, margin, motion_rows, number, ok, remarks, times
from .testing import told as in_words
from .trials import Trials, about

SEEN = 100  # saved tests


def faces(mesh: Mesh, part: str, word: str, triangle: int | None) -> dict:
    """Faces by name, or the one that was clicked: what a test calls them, what they are, and their triangles.

    like: the word for all holes of the same size, where there are more of them."""
    word, like = (word, "") if triangle is None else named(mesh, part, face_of(mesh, triangle))
    found = pick(mesh, part, word)
    return {"word": word, "about": found.about, "flat": found.flat, "runs": [[int(mesh.faces[f]), int(mesh.faces[f + 1])] for f in found.faces],
            "like": {"word": like, "about": pick(mesh, part, like).about} if like else None}


def told(t: dict) -> dict:
    """What a test found."""
    if t["kind"] in ("teeth", "bearing"):
        return {"kind": t["kind"], "ok": ok(t), "rows": in_words(t), "pose": {}, "parts": about(t)}
    if t["kind"] != "stress":
        worst = t["hits"][0]["worst"] if t["hits"] else (t["stuck"] or t["range"])[1]
        return {"kind": t["kind"], "ok": ok(t), "rows": motion_rows({"motion": [t]}), "pose": t["held"] | {t["joint"]: worst}}
    factor, first = holds(t)
    split = first == "layers"
    weak = t["pull"][t["up"]] if split else t["stress"]
    return {"kind": "stress", "key": t["key"], "ok": ok(t), "factor": times(factor, t["wanted"]), "split": split, "most": weak["most"], "holds": t["across"] if split else t["strength"], "at": weak["at"],
            "hottest": t["stress"]["most"], "bend": t["bend"]["most"], "notes": advice(t) + remarks(t), "basis": basis([t])}


def _short(t: dict) -> str:
    if t["kind"] not in LIMITS:
        return brief(t)
    return f"{'' if ok(t) else 'too weak: '}safety factor {times(margin(t), t['wanted'])}, you want {number(t['wanted'])}"


def choices(settings: dict) -> list[dict]:
    """The materials to choose from, and whether each is printed in layers that hold less than the rest."""
    return [{"name": name, "layered": layered(name, settings)} for name in MATERIALS if not name.endswith(" SLS")]  # that is what PA is where parts are sintered


class Bench:
    def __init__(self, project):
        self.project, self.trials = project, Trials(project)
        self.mark, self.known = None, []

    def _stamp(self, report: dict | None):
        def when(path):
            try:
                return path.stat().st_mtime_ns
            except OSError:
                return 0
        return (report or {}).get("fingerprint"), [(f.name, when(f)) for f in sorted(self.trials.folder.glob("*.json"))], when(self.trials.kept)

    def stamp(self):
        """Changes when the saved tests or their results do."""
        return self._stamp(None)

    def saved(self, report: dict | None) -> list[dict]:
        """The saved tests, and what is known of each. Nothing is run for this. ok: None where nobody knows yet."""
        if not report or (now := self._stamp(report)) == self.mark:
            return self.known if report else []
        self.mark, self.known = now, []
        try:
            tests, done = self.trials.now(report), self.trials.all(report, 0)
        except ProjectError as e:  # a file is damaged
            self.known = [{"name": "", "test": None, "ok": False, "said": str(e)}]
            return self.known
        except OSError:  # another program puts a new build in place right now
            self.mark = None
            return self.known
        for name, found in [*done.items()][:SEEN]:
            good, said = (False, found["problem"]) if "problem" in found else (None, "not run yet") if "late" in found else (ok(found), _short(found))
            self.known.append({"name": name, "test": tests[name], "ok": good, "said": said})
        return self.known

    def run(self, test: dict) -> dict:
        """Run a test on the last good build, unless its answer is known."""
        with self.project.lock():
            if not (report := self.project.report()):
                raise ProjectError("nothing has been built yet")
            try:
                return told(self.trials.run(self.trials.settled(test), report))
            except JobError as e:
                raise ProjectError(e.info["cause"]) from None

    def save(self, name: str, test: dict) -> None:
        self.trials.folder.mkdir(exist_ok=True)
        self.trials.save(name, self.trials.settled(test))
