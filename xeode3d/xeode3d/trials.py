"""The tests a design keeps in tests/, and running them.

A test is about faces and joints by name, so it still means the same after the design has changed. For a face that is
named by a point or a diameter, the test keeps what finds it again when the sizes change. A result is kept until the part
it is about changes."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

from . import bearingload, gearload
from .errors import ProjectError
from .files import read, read_json, write, write_json
from .fits import GAPS
from .tetra import program
from .marks import Marks
from .materials import NAMES, kind_of, layered, material
from .mesh import Mesh
from .names import plain
from .picks import again, names, pick, remember
from .project import JobError, tool
from .testing import DENTS, FACTOR, SLANT, brief, number, standing

NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
KEPT = 40  # results
PATIENCE = 60  # seconds a build may spend on tests
ABREAST = 3  # tests that run at the same time; a stress test can take a few hundred megabytes and more than one core


class Trials:
    def __init__(self, project):
        self.project = project
        self.folder, self.kept = project.root / "tests", project.cache / "tests"

    # -- what is saved ----------------------------------------------------------

    def saved(self) -> dict[str, dict]:
        found = {}
        for file in sorted(self.folder.glob("*.json")):
            try:
                found[file.stem] = _checked(json.loads(read(file)))
            except (OSError, ValueError, ProjectError) as e:
                raise ProjectError(f"tests/{file.name}: {e}") from None
        return found

    def save(self, name: str, test: dict) -> None:
        if not NAME.fullmatch(name):
            raise ProjectError(f"{name!r} can't be a test's name; use small letters, digits and _, such as shelf_load")
        if "part" in test:
            was = {}
            try:
                mesh = self._mesh(test["part"])
                for word in _words(test):
                    if found := remember(mesh, test["part"], word):
                        was[word] = found
            except (OSError, ProjectError):  # there is no such part or face, and running the test says so
                pass
            test = {k: v for k, v in test.items() if k != "was"} | ({"was": was} if was else {})
        self.project.own()
        write_json(self.folder / f"{name}.json", test)

    def now(self, report: dict) -> dict[str, dict]:
        """The saved tests, with the words that name the same faces in this build."""
        out, parts = {}, {p["id"] for p in report["parts"]}
        for name, test in self.saved().items():
            if test.get("was") and test["part"] in parts:
                mesh, was = self._mesh(test["part"]), test["was"]
                place = lambda words: "+".join(again(mesh, test["part"], w, was[w]) if w in was else w for w in map(str.strip, words.split("+")))
                new = {"fix": [place(w) for w in test["fix"]], "push": {place(w): push for w, push in test["push"].items()}}
                if len(new["push"]) == len(test["push"]):  # no two of them have become one
                    test = test | new
            out[name] = {k: v for k, v in test.items() if k != "was"}
        return out

    def _mesh(self, part: str) -> Mesh:
        return Mesh.load((self.project.good / "mesh" / f"{part}.bin").read_bytes())

    def remove(self, name: str) -> None:
        if name not in self.saved():
            raise ProjectError(f"no saved test called {name}")
        self.project.own()
        (self.folder / f"{name}.json").unlink()

    def settled(self, test: dict) -> dict:
        """The test with places in place of words that will mean something else tomorrow, such as "selected"."""
        test = _checked(test)
        if "part" not in test:
            return test
        place = lambda word: "+".join(self._place(test["part"], w.strip()) for w in word.split("+"))
        return test | {"fix": [place(w) for w in test["fix"]], "push": {place(w): push for w, push in test["push"].items()}}

    def _place(self, part: str, word: str) -> str:
        marks = Marks(self.project)
        if word == "selected":
            found = [s for s in marks.look().get("selected", []) if s.get("part") == part]
            missing = f"nothing is selected on {part}; ask the user to click the face in the viewer"
        elif word.startswith("comment:"):
            found = [c for c in marks.all() if str(c["id"]) == word[8:] and c.get("part") == part]
            missing = f"there is no comment {word[8:]} on {part}"
        else:
            return word
        if not (points := [s["point"] for s in found if s.get("point")]):
            raise ProjectError(missing)
        return "+".join(",".join(number(v, 2) for v in p) for p in points)

    # -- running ------------------------------------------------------------------

    def run(self, test: dict, report: dict, fresh: bool = True) -> dict | None:
        """What a test finds in this build. fresh: if it hasn't run on this shape yet, run it now. Otherwise the answer is None."""
        found = self._run(test, report, fresh, self.project.lock)
        self._tidy()
        return found

    def _run(self, test: dict, report: dict, fresh: bool, lock=nullcontext) -> dict | None:
        if "gears" in test or "bearing" in test:  # a few sums, so nothing is kept
            return (self._teeth if "gears" in test else self._bearing)(test, report)
        job, about, mark = (self._stress if "part" in test else self._motion)(test, report)
        key = hashlib.sha256(json.dumps([mark, {k: v for k, v in job.items() if k not in ("from", "report")}], sort_keys=True).encode()).hexdigest()[:20]
        file = self.kept / f"{key}.json"
        if (found := read_json(file)) is None:
            if not fresh:
                return None
            with lock(), self.project.run(job) as (result, out):
                found = {k: v for k, v in result.items() if k not in ("isolation", "peak")}
                if (surface := out / "surface.bin").exists():
                    write(self.kept / f"{key}.bin", read(surface))
                write_json(file, found)
        return found | about | {"key": key}

    def all(self, report: dict, seconds: float = math.inf) -> dict[str, dict]:
        """Every saved test, several at a time. One that can't run tells why, as {"problem"}. No new one starts after so many seconds; those are {"late"}."""
        began = time.monotonic()

        def one(test: dict) -> dict:
            try:
                return self._run(test, report, time.monotonic() - began < seconds) or {"late": True}
            except ProjectError as e:
                return {"problem": str(e)}
            except JobError as e:
                return {"problem": e.info["cause"]}
        before, tests = self.saved(), self.now(report)
        with self.project.lock(), ThreadPoolExecutor(ABREAST) as pool:
            done = dict(zip(tests, pool.map(one, tests.values())))
        for name, test in tests.items():
            if "part" in test and _words(test) != _words(before[name]):
                done[name]["moved"] = True
        self._tidy()
        return done

    def _tidy(self) -> None:
        for old in sorted(self.kept.glob("*.json"), key=lambda f: f.stat().st_mtime)[:-KEPT]:
            old.unlink(missing_ok=True)
            old.with_suffix(".bin").unlink(missing_ok=True)

    def surface(self, key: str) -> bytes:
        """What the part of a stress test looks like under its load; see mesh.Surface."""
        return read(self.kept / f"{key}.bin")

    def draw(self, found: dict, picture: dict, report: dict) -> dict:
        """A picture of a result: the loaded part in colours, or the design with the joint where it is worst."""
        if found["kind"] in ("teeth", "bearing"):
            return self.project.build(picture | {"only": picture["only"] or about(found)})["picture"]
        if found["kind"] == "stress":
            return self.project.draw_load(self.kept / f"{found['key']}.bin", {"id": found["part"], "strength": found["strength"], "at": found["stress"]["at"]}, picture)
        far = found["hits"][0]["worst"] if found["hits"] else found["close"]["value"] if found["close"] else found["range"][1]
        return self.project.build(picture | {"pose": found["held"] | {found["joint"]: far}})["picture"]

    def _motion(self, test: dict, report: dict) -> tuple[dict, dict, list]:
        known = {j["id"] for j in report["joints"]}
        if lost := next((id for id in (test["joint"], *test["at"]) if id not in known), None):
            raise ProjectError(f"no joint called {lost}" + (f"; there are {', '.join(sorted(known))}" if known else ""))
        job = {"do": "sweep", "from": str(self.project.good), "report": report, "joint": test["joint"], "held": test["at"], "range": test["range"]}
        return job, {"held": test["at"]}, [report["fingerprint"]]

    def _teeth(self, test: dict, report: dict) -> dict:
        """How two gears hold a torque."""
        pairs, parts = {j["id"]: j for j in report["joints"] if j["kind"] == "gears"}, {p["id"]: p for p in report["parts"]}
        if not (j := pairs.get(test["gears"])):
            raise ProjectError(f"no pair of gears called {test['gears']}" + (f"; there are {', '.join(pairs)}" if pairs else ""))
        both = [j["a"], j["b"]]
        if len(test["torque"]) != 1 or not set(test["torque"]) <= set(both):
            raise ProjectError(f"say the torque on one of the two gears in N m, such as --torque {both[0]}=2.5")
        first, torque = next(iter(test["torque"].items()))
        both.sort(key=lambda id: id != first)
        process, gears = self.project.settings["process"], []
        for id in both:
            if not kind_of(name := parts[id]["material"]):
                raise ProjectError(f"{id} is made of {name!r}, which isn't in the list of materials; use one of {', '.join(NAMES)}")
            m = material(name, process)
            gears.append(parts[id]["gear"] | {"id": id, "material": name, "taken": m.taken, "remark": m.remark, "stiffness": m.stiffness, "squeeze": m.squeeze, "strength": m.strength})
        if (face := gearload.faces(*gears)) < .1:
            raise ProjectError(f"the teeth of {both[0]} and {both[1]} don't lie side by side, so they carry nothing")
        found = gearload.load(gears, torque, face, GAPS[process]["snug"])
        turns = [torque, torque * gears[1]["teeth"] / gears[0]["teeth"]]
        said = [{k: g[k] for k in ("id", "teeth", "material", "taken", "remark", "strength")} | {"torque": t, "stress": s, "ring": g["kind"] == "ring", "rim": g["rim"], "enough": gearload.backed(g), "thin": thin}
                for g, t, s, thin in zip(gears, turns, found["feet"], found["thin"])]
        return {"kind": "teeth", "joint": j["id"], "gears": said, "face": face, "force": found["force"], "press": found["press"], "holds": gearload.YIELDS * min(g["strength"] for g in gears),
                "aside": found["force"] * math.tan(math.radians(gears[0]["pressure"])), "wanted": test["factor"]}

    def _bearing(self, test: dict, report: dict) -> dict:
        """Whether a ball bearing takes a load."""
        every = {p["id"]: p for p in report["parts"] if p.get("bearing")}
        if not (one := every.get(test["bearing"])):
            raise ProjectError(f"no bearing called {test['bearing']}" + (f"; there are {', '.join(every)}" if every else '; bearing("id", ...) in model.py makes one'))
        load = {k: test[k] for k in ("radial", "axial", "tilt")}
        if not any(load.values()):
            raise ProjectError(f"say what {one['id']} carries, such as --radial 300 --axial 50")
        if not (static := one["bearing"]["static"]):
            raise ProjectError(f"nobody has told xeode3d what {one['id']} ({one['buy']}) takes. Look up its static rating at its maker: with R newtons across its axis and A along it, "
                               f"the larger of R and 0.6 R + 0.5 A should be at most that rating divided by {number(test['factor'])}")
        if load["tilt"] and "tilt" not in static:
            raise ProjectError(f"{one['id']} can't hold what tilts it. Take two bearings some way apart: each gets the tilting load divided by the distance between them, on top of its share of the rest, as --radial. Or take one that is made for it, such as KB025XP0")
        holds, limit = bearingload.factor(static, **load)
        return {"kind": "bearing", "id": one["id"], "what": one["buy"], "qty": one["qty"], "static": static, "holds": holds, "limit": limit, "wanted": test["factor"]} | load

    def _stress(self, test: dict, report: dict) -> tuple[dict, dict, list]:
        part = next((p for p in report["parts"] if p["id"] == test["part"]), None)
        if not part:
            raise ProjectError(f"no part called {test['part']}")
        id, settings = part["id"], self.project.settings
        if part["pieces"] > 1:
            raise ProjectError(f"{id} is {part['pieces']} separate pieces, and a stress test takes one")
        mesh = self._mesh(id)
        if not test["fix"] or not test["push"]:
            raise ProjectError(f"say what holds {id} and what pushes on it, such as --fix {_example(mesh)} --push top=0,0,-50. Its faces are {'; '.join(names(mesh)) or 'only known by a point on them'}")
        held = [pick(mesh, id, w) for w in test["fix"]]
        pushed = [(pick(mesh, id, w), push, w) for w, push in test["push"].items()]
        for found, push, word in pushed:
            if {f for p in held for f in p.faces} & set(found.faces):
                raise ProjectError(f"{word} is held as well as pushed")
            if not found.flat and isinstance(push, (int, float)):
                raise ProjectError(f"{word} isn't flat, so say which way the force goes, such as {word}=0,0,{number(-abs(push))}")
        if not program():
            raise ProjectError("stress tests need gmsh, which is missing from this install. Install xeode again, as its README says")
        name = test["material"] or part["material"]
        if not kind_of(name):
            raise ProjectError(f"unknown material {name!r}; use one of {', '.join(NAMES)}")
        m = material(name, settings["process"])
        in_layers = layered(name, settings)
        up, way = self._printed(part, mesh, test["up"]) if in_layers else ("z", [0, 0, 1])
        job = {"do": "stress", "from": str(self.project.good), "part": part, "held": sorted({f for p in held for f in p.faces}),
               "pushed": [[p.faces, push] for p, push, _ in pushed], "stiffness": m.stiffness, "squeeze": m.squeeze, "up": [up, way]}
        about = {"kind": "stress", "part": id, "material": name, "taken": m.taken, "remark": m.remark, "strength": m.strength, "across": m.across,
                 "layered": in_layers, "up": up, "wanted": test["factor"], "length": max(part["size"]),
                 "held": [p.about for p in held], "pushed": [[p.about, push] for p, push, _ in pushed]}
        return job | {"part": {"id": id, "kind": part["kind"]}}, about, [tool(), part["hash"]]

    def otherwise(self, planned: dict, report: dict) -> list[str]:
        """Which parts lie on the plate in another way than they were tested for, a line each."""
        placed = {one["id"]: one["matrix"][2][:3] for plate in planned["plates"] for one in plate["parts"]}  # what points up there, as a direction in the design
        parts, said = {p["id"]: p for p in report["parts"]}, {}
        for name, test in self.saved().items():
            id = test.get("part")
            if id not in placed or id not in parts or not layered(test["material"] or parts[id]["material"], self.project.settings):
                continue
            up, way = self._printed(parts[id], self._mesh(id), test["up"])
            if abs(sum(a * b for a, b in zip(way, placed[id]))) < .999:
                now = next((axis for axis, v in zip("xyz", placed[id]) if abs(v) > .999), SLANT)
                said[id] = f"NOT AS TESTED: {id} is laid out {standing(now)}, and its test {name} was for one {standing(up)}. " + (f"Test it with --up {now}" if now != SLANT else "Fix the way it lies with lay() and test it again")
        return list(said.values())

    @staticmethod
    def _printed(part: dict, mesh: Mesh, up: str) -> tuple[str, list[float]]:
        """The axis that points up while a part is printed, and that direction. Without a word about it, it is printed the way export lays it."""
        from .upright import SIDES, lying
        way = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}
        if not up:
            down = SIDES[part["lies"]] if part.get("lies") else lying(mesh.points, mesh.triangles)
            up = next((name for name, axis in way.items() if abs(sum(a * d for a, d in zip(axis, down))) > .9999), SLANT)
        return up, list(way.get(up) or [round(-float(v), 6) for v in down])


def about(found: dict) -> list[str]:
    """The parts that a sum was about."""
    return [found["id"]] if found["kind"] == "bearing" else [g["id"] for g in found["gears"]]


def _words(test: dict) -> list[str]:
    """The single names of faces in a test."""
    return [*dict.fromkeys(word.strip() for words in (*test["fix"], *test["push"]) for word in words.split("+"))]


def _example(mesh: Mesh) -> str:
    from .faces import bores
    return "holes" if any(t[0].inward and sum(one.sweep for one in t) > 300 for _, t in bores(mesh)) else "bottom"


FORMS = {  # what a test is about, and what it can hold
    "part": {"part": "", "fix": [], "push": {}, "material": "", "up": "", "factor": FACTOR, "was": {}},
    "joint": {"joint": "", "at": {}, "range": None},
    "gears": {"gears": "", "torque": {}, "factor": FACTOR},
    "bearing": {"bearing": "", "radial": 0, "axial": 0, "tilt": 0, "factor": DENTS},
}


def _checked(test) -> dict:
    """A test with everything it can hold, or an error that says what is wrong with it."""
    about = [word for word in FORMS if word in test] if isinstance(test, dict) else []
    if len(about) != 1:
        raise ProjectError('a test is about a "part", a "joint", a pair of "gears" or a "bearing"')
    real = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    form = FORMS[about[0]]
    if lost := set(test) - set(form):
        raise ProjectError(f"a test has no {sorted(lost)[0]!r}; it has {', '.join(form)}")
    test = form | test
    good = {
        **dict.fromkeys((*FORMS, "material"), lambda v: isinstance(v, str)),
        "torque": lambda v: isinstance(v, dict) and all(real(t) and t > 0 for t in v.values()),
        "fix": lambda v: isinstance(v, list) and all(isinstance(w, str) for w in v),
        "push": lambda v: isinstance(v, dict) and all(real(p) and p or isinstance(p, list) and len(p) == 3 and all(map(real, p)) and any(p) for p in v.values()),
        **dict.fromkeys(("radial", "axial", "tilt"), lambda v: real(v) and v >= 0),
        "up": lambda v: v in ("", "x", "y", "z"), "factor": lambda v: real(v) and v > 0,
        "at": lambda v: isinstance(v, dict) and all(map(real, v.values())),
        "was": lambda v: isinstance(v, dict) and all(isinstance(face, dict) and real(face.get("size")) and {k: len(n) for k, n in face.items() if isinstance(n, list) and all(map(real, n))}
                                                     in ({"box": 6, "way": 3}, {"box": 6, "axis": 3, "middle": max(3, len(face.get("middle", [])) // 3 * 3)}) and ("way" in face or isinstance(face.get("hollow"), bool)) for face in v.values()),
        "range": lambda v: v is None or isinstance(v, list) and len(v) == 2 and all(map(real, v)) and v[0] < v[1]}
    shape = {"fix": "a list of faces", "push": "faces with newtons, or with a force such as [0, 0, -50]", "up": "x, y or z", "factor": "a number above 0",
             "at": "joints with a number each", "was": "left as it was saved, or left out", "torque": "a gear with a torque in N m above 0", "range": "two numbers, the smaller one first", **dict.fromkeys(("radial", "axial", "tilt"), "a number, 0 or more")}
    if bad := next((k for k, v in test.items() if not good[k](v)), None):
        raise ProjectError(f"{bad} should be {shape.get(bad, 'text')}")
    return test | {about[0]: plain(test[about[0]])} | {k: {plain(id): v for id, v in test[k].items()} for k in ("at", "torque") if k in test}


def rows(done: dict[str, dict]) -> list[str]:
    """What all saved tests found: a line for each that went wrong, and one for the rest."""
    out, fine = [], []
    for name, t in done.items():
        if "problem" in t:
            out.append(f"TEST {name} can't run: {t['problem']}")
        elif "late" in t:
            out.append(f"test {name} hasn't run yet; run it with xeode3d test {name}")
        elif (said := brief(t)).startswith("ok"):
            fine.append(name)
        else:
            out.append(f"TEST {name}: {said}")
    moved = [name for name, t in done.items() if t.get("moved")]
    return (out + ([f"saved tests that pass: {', '.join(fine)}"] if fine else [])
            + ([f"looked up their faces again after the change of size: {', '.join(moved) if len(moved) < 4 else f'{len(moved)} tests'}"] if moved else []))
