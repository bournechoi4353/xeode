"""One piece of a design at a time.

Looked at only as a whole, a design has weak spots that nobody noticed. So once it stands, each pair of gears, each joint and
each part gets a round of its own: the forces on it, a test for each way it can fail, and a closer look. The last round is
about the whole again. pieces.json keeps what was settled, so this can stop and go on at any time."""
from __future__ import annotations

import math
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .cli import faults, outline, whole
from .errors import ProjectError
from .files import read_json, write_json
from .gearload import faces
from .mesh import Mesh
from .picks import names
from .review import rows as reviewed
from .tetra import program
from .testing import UNIT, brief, moved, motion_faults, number, ok, point
from .trials import PATIENCE, Trials
from .trials import rows as tested

BRIEFS = Path(__file__).parent / "briefs"
ALIKE = .015  # parts whose sizes and volumes differ by a smaller share than this are settled together
SMALL, LIGHT = .2, .015  # as shares of the design's length, and of the weight of all that is made: such parts are settled together too
PLAIN = 1.5  # a gear at most so many times as long as its teeth is settled with them; a longer one is a shaft or a hub as well
LEAST = 30  # letters in a note
TIMES = 3  # that a piece comes up again by itself
NEAR = 8  # neighbours to tell the distance to


@dataclass
class Piece:
    id: str
    kind: str  # loads, gears, joint, part, small or whole; or only, the single part of a design
    about: str = ""
    parts: list[str] = field(default_factory=list)
    joint: str = ""
    covers: list[str] = field(default_factory=list)  # the parts that are settled with it


def pieces(report: dict) -> list[Piece]:
    """All pieces of a design in the order they come up: what drives and turns is settled before the parts that carry it."""
    parts = {p["id"]: p for p in report["parts"]}
    made = [p for p in report["parts"] if not p["buy"]]
    joints = [j for j in report["joints"] if all(parts[j[side]]["qty"] for side in "ab")]  # a motor's own shaft has none
    if len(made) < 2 and not joints:
        return [Piece("whole", "only", "the whole design", [p["id"] for p in made], covers=[p["id"] for p in made])]
    out, seen = [Piece("loads", "loads", "the forces on everything")], []
    called = lambda id: id if id not in parts else f"{id}_joint"
    pairs = [j for j in joints if j["kind"] == "gears"]
    for j in pairs:
        both = [j["a"], j["b"]]
        out.append(Piece(called(j["id"]), "gears", f"the gears {j['a']} and {j['b']}", both, j["id"], [id for id in both if _plain(parts[id])]))
    for j in joints:
        if j["kind"] != "gears" and not any(_same_axis(j, other) for other in seen):
            seen.append(j)
            out.append(Piece(called(j["id"]), "joint", f"where {j['b']} {'turns' if j['kind'] == 'hinge' else 'slides'} on {j['a']}", [j["a"], j["b"]], j["id"]))
    groups: list[list[str]] = []
    settled = {id for piece in out for id in piece.covers}
    for p in made:
        if p["id"] in settled:
            continue
        if same := next((g for g in groups if _alike(parts[g[0]], p)), None):
            same.append(p["id"])
        else:
            groups.append([p["id"]])
    length, weight = max(max(p["high"][i] for p in parts.values()) - min(p["low"][i] for p in parts.values()) for i in range(3)), sum(p["mass"] for p in made)
    small = [g for g in groups if max(parts[g[0]]["size"]) < SMALL * length and sum(parts[id]["mass"] for id in g) < LIGHT * weight]
    for g in groups:
        if g not in small:
            out.append(Piece(g[0], "part", f"alike: {', '.join(g)}" if len(g) > 1 else "", g, covers=g))
    if small:
        ids = [id for g in small for id in g]
        out.append(Piece("small_parts", "small", ", ".join(ids), ids, covers=ids))
    return [*out, Piece("whole", "whole", "everything together", [p["id"] for p in made])]


def _alike(p: dict, q: dict) -> bool:
    near = lambda a, b: abs(a - b) <= max(ALIKE * max(a, b), .05)
    return p["material"] == q["material"] and near(p["volume"], q["volume"]) and all(map(near, sorted(p["size"]), sorted(q["size"])))


def _plain(p: dict) -> bool:
    """Whether a part is a gear and not much else, and is made."""
    gear = p.get("gear")
    if p["buy"] or not gear:
        return False
    way = _way(gear["from"], gear["to"])
    return _along(p, way) <= PLAIN * gear["width"] and max(p["size"]) <= 1.2 * gear["module"] * (gear["teeth"] + 2) and gear["kind"] != "ring"


def _way(start, end) -> list[float]:
    far = math.dist(start, end) or 1
    return [(b - a) / far for a, b in zip(start, end)]


def _along(p: dict, way) -> float:
    """How long a part is in some direction, at most."""
    return sum(abs(w) * s for w, s in zip(way, p["size"]))


def _same_axis(j: dict, other: dict) -> bool:
    if j["kind"] != other["kind"] or {j["a"], j["b"]} != {other["a"], other["b"]} or abs(sum(a * b for a, b in zip(j["axis"], other["axis"]))) < .9999:
        return False
    between = [b - a for a, b in zip(j["origin"], other["origin"])]
    along = sum(a * b for a, b in zip(between, j["axis"]))
    return j["kind"] == "slider" or math.sqrt(max(sum(v * v for v in between) - along * along, 0)) < .1


def _key(row: str) -> str:
    """What stays the same about a fault while its numbers change."""
    return " ".join(re.findall(r"[A-Za-z_]\w*", row))


class Rounds:
    def __init__(self, project, folder: str = ""):
        """folder: where the design is, as it stands in the commands that the text names."""
        self.project, self.file = project, project.root / "pieces.json"
        self.run = "xeode3d" + (f" -C {shlex.quote(folder)}" if folder else "")

    def state(self) -> dict:
        found = read_json(self.file, {})
        found = found if isinstance(found, dict) and isinstance(found.get("done", {}), dict) else {}
        return {"now": "", "done": {}, "known": [], "shapes": {}} | found

    def _save(self, state: dict) -> None:
        write_json(self.file, state)

    # -- what is left to do -------------------------------------------------------

    def _look(self) -> tuple[dict, dict]:
        """The design as it is now, and what its saved tests find."""
        report = self.project.current()
        return report, Trials(self.project).all(report, PATIENCE)

    def due(self, report: dict, tests: dict) -> list[Piece]:
        """The pieces that nobody has settled yet, or whose tests fail since then."""
        state, saved, every = self.state(), Trials(self.project).saved(), pieces(report)
        done, known = state["done"], set(state["known"])
        failing = {_subject(saved[name]) for name, t in tests.items() if name in saved and not _passes(t) and not {_key(row) for row in tested({name: t})} <= known}
        covered = {id for one in done.values() for id in one["covers"]}

        def open_still(piece: Piece) -> bool:
            if done.get(piece.id, {}).get("times", 0) >= TIMES:
                return False
            if failing & {piece.joint, *piece.covers}:
                return True
            return not set(piece.covers) <= covered if piece.kind in ("part", "small") else piece.id not in done
        *first, last = every
        left = [p for p in first if open_still(p)]
        if left or last.id not in done or list(done)[-1] != last.id or (last.kind == "only" and open_still(last)) or self._another(report, state):
            left.append(last)
        return left

    @staticmethod
    def _another(report: dict, state: dict) -> bool:
        """Whether so much changed since the whole was settled that it is another design."""
        made = {p["id"]: p["hash"] for p in report["parts"] if not p["buy"]}
        return sum(state["shapes"].get(id) != mark for id, mark in made.items()) > len(made) / 3

    def next(self) -> str:
        """Hand out the next piece, or the same one again while it is open."""
        report, tests = self._look()
        return self._hand_out(report, tests)

    def _hand_out(self, report: dict, tests: dict) -> str:
        state, due = self.state(), self.due(report, tests)
        if not due:
            self._save(state | {"now": ""})
            return self._end(state)
        piece = next((p for p in due if p.id == state["now"]), due[0])
        still, count = piece.id == state["now"], len(pieces(report))
        self._save(state | {"now": piece.id})
        said = [f"piece {count - len(due) + 1} of {count}{' is still open' if still else ''}: {piece.id}{f', {piece.about}' if piece.about else ''}"]
        if still:
            said += [f"- {row}" for row in self.lacking(piece, report, tests)] + [f"Go on with it, and close it: {self._closing(piece)}"]
        return "\n".join([*said, "", *self._text(piece, report, tests, state)])

    @staticmethod
    def _end(state: dict) -> str:
        """What is left to say when nothing is left to do."""
        rows = ["every piece is settled"]
        if left := [id for id, one in state["done"].items() if one.get("left")]:
            rows.append(f"left open: {', '.join(left)}")
        rows += [f"{id} is settled although {one['because']}" for id, one in state["done"].items() if one.get("because")]
        return "\n".join([*rows, "Now answer the user in two or three sentences: what it is and its main numbers, what was tested and what wasn't, and what is still open."])

    # -- closing a piece ------------------------------------------------------------

    def lacking(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        """What keeps a piece from being settled."""
        known, saved = set(self.state()["known"]), Trials(self.project).saved()
        wrong = [*faults(report), *(row for t in report.get("motion", []) for row in motion_faults(t)), *(row for name, t in tests.items() if not _passes(t) for row in tested({name: t}))]
        if piece.kind in ("whole", "only"):
            wrong += self._checks(report)
        rows = [row for row in wrong if _key(row) not in known]
        mine = [name for name, test in saved.items() if _subject(test) in (piece.parts if piece.kind != "gears" else [piece.joint]) and _passes(tests.get(name, {"late": True}))]
        if piece.kind == "gears" and not mine:
            rows.append(f"nothing has tested these teeth yet: {self.run} test {piece.joint} --torque {piece.parts[0]}=NM --as NAME")
        elif piece.kind == "joint" and (rated := [p["id"] for p, *_ in self._on(piece, report) if (p.get("bearing") or {}).get("static")]):
            if not any(_subject(test) in rated and _passes(tests.get(name, {"late": True})) for name, test in saved.items()):
                rows.append(f"nothing has tested its bearing{'s' * (len(rated) > 1)} yet: {self.run} test {rated[0]} --radial N --axial N --as NAME" + (f", and the same for {', '.join(rated[1:])} if they carry more" if len(rated) > 1 else ""))
        elif piece.kind in ("part", "small", "only") and piece.parts and not mine and program():
            which = piece.parts[0] if len(piece.parts) == 1 else f"one of {', '.join(piece.parts)}"
            rows.append(f"no saved test has loaded {which} yet: {self.run} test {piece.parts[0]} --fix FACE --push FACE=X,Y,Z --as NAME")
        return rows

    def _checks(self, report: dict) -> list[str]:
        return reviewed(report.get("review", {})) + self.project._large(report)

    def done(self, id: str, said: str, because: str = "") -> tuple[str, bool]:
        """Settle a piece, if nothing is lacking or someone says why that is right. Returns what to tell, and whether it is settled."""
        report, tests = self._look()
        piece = self._find(id, report)
        said, because = " ".join(said.split()), " ".join(because.split())
        if len(said) < LEAST:
            raise ProjectError("the note is all that later pieces and the user will know of this one: say what limits it, with numbers, and what you changed")
        lacking = self.lacking(piece, report, tests)
        if lacking and not because:
            return "\n".join([f"NOT SETTLED: {piece.id}", *(f"- {row}" for row in lacking),
                              'Put that right and close it again. If it is right as it is, add --because "why"; the user will read that.']), False
        self._settle(piece, report, lacking, said=said, because=because if lacking else "")
        return f"{piece.id} is settled{', although ' + because if lacking else ''}\n\n" + self._hand_out(report, tests), True

    def leave(self, id: str = "") -> str:
        """Go on without settling a piece. It stays on the list of what is open."""
        report, tests = self._look()
        if not (id := id or self.state()["now"]):
            raise ProjectError("no piece is being worked on")
        piece = self._find(id, report)
        self._settle(piece, report, self.lacking(piece, report, tests), said="", because="", left=True)
        return f"{piece.id} stays open\n\n" + self._hand_out(report, tests)

    @staticmethod
    def _find(id: str, report: dict) -> Piece:
        every = pieces(report)
        piece = next((p for p in every if p.id == id), None) or next((p for p in every if id in (p.joint, *p.covers)), None)
        if not piece:
            raise ProjectError(f"no piece called {id}; there are {', '.join(p.id for p in every)}")
        return piece

    def _settle(self, piece: Piece, report: dict, lacking: list[str], **about) -> None:
        state = self.state()
        before = state["done"].pop(piece.id, {})  # so that the newest is the last one
        state["done"][piece.id] = {"covers": piece.covers, "times": before.get("times", 0) + 1} | {k: v for k, v in about.items() if v}
        state["known"] = sorted({*state["known"], *map(_key, lacking)})
        if piece.kind in ("whole", "only"):
            state["shapes"] = {p["id"]: p["hash"] for p in report["parts"] if not p["buy"]}
        self._save(state | {"now": ""})

    def listed(self) -> str:
        """Every piece, and what was settled about it."""
        report, tests = self._look()
        state, due = self.state(), {p.id for p in self.due(report, tests)}
        rows = []
        for p in pieces(report):
            one = state["done"].get(p.id, {})
            word = "now" if p.id == state["now"] else "left open" if one.get("left") else "to do" if p.id in due else "settled"
            rows.append(f"{p.id}: {word}" + (f". {one['said']}" if one.get("said") else "") + (f" (although {one['because']})" if one.get("because") else ""))
        return "\n".join(rows)

    # -- what someone who works on a piece is told ------------------------------------

    def _closing(self, piece: Piece) -> str:
        what = {"loads": "the loads, one after the other", "whole": "what you changed, and what is still open"}.get(piece.kind, "what limits it, with numbers, and what you changed")
        return f'{self.run} pieces done {piece.id} "{what}"'

    def _text(self, piece: Piece, report: dict, tests: dict, state: dict) -> list[str]:
        rows = []
        if notes := [f"- {id}: {one.get('said') or 'left open'}{' (although ' + one['because'] + ')' if one.get('because') else ''}" for id, one in state["done"].items() if id != piece.id]:
            rows += ["Settled before this one:", *notes, ""]
        rows.append("Work on this piece alone, as long and as carefully as if it were the whole job. Change the rest only where this piece needs it."
                    if piece.kind not in ("whole", "only") else "Take as long and as much care over this as over any other piece." if piece.kind == "whole" else "Take as long over it as it needs.")
        text = (BRIEFS / ("only.md" if piece.kind == "only" else f"{piece.kind}.md")).read_text(encoding="utf-8")
        if piece.kind == "only":
            text += (BRIEFS / "part.md").read_text(encoding="utf-8")
        for word, value in {"run": self.run, "id": piece.joint or piece.id, "part": piece.parts[0] if piece.parts else "PART"}.items():
            text = text.replace(f"{{{word}}}", value)
        rows += [text.strip(), "", "What is known about it:", *getattr(self, f"_{piece.kind}")(piece, report, tests)]
        rows += [f"picture: {file}" for file in self._pictures(piece, report)]
        return [*rows, "", f"When it is settled, close it: {self._closing(piece)}", "That gives the next one." if piece.kind not in ("whole", "only") else ""]

    @staticmethod
    def _on(piece: Piece, report: dict) -> list[tuple[dict, float, float]]:
        """What is on the axis of a joint."""
        return _strung(report, next(j for j in report["joints"] if j["id"] == piece.joint))

    def _loads(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        after = [f"{p.id}{f' ({p.about})' if p.about else ''}" for p in pieces(report)[1:-1]]
        drives = [f"{p['id']}, {p['buy']}: {p['motor']}" for p in report["parts"] if p.get("motor")]
        return [f"{len(report['parts'])} parts{whole(report)}", *drives, *report["notes"], *self._saved(tests), f"the pieces after this one: {', '.join(after)}"]

    def _part(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        parts = {p["id"]: p for p in report["parts"]}
        _, found = self.project.inspect(piece.parts)
        weight = sum(p["mass"] for p in report["parts"] if not p["buy"])
        rows = []
        for id in piece.parts:
            p, thin = parts[id], found["thin"].get(id)
            rows.append(f"{outline(report, [id])[0]}, {number(100 * p['mass'] / max(weight, 1e-9))} % of the weight of what is made; model.py line {p['line']}; from {point(p['low'])} to {point(p['high'])}"
                        + (f"; thinnest wall {number(thin['mm'], 2)} mm at {point(thin['at'])}" if thin else ""))
            rows += [f"  {row}" for row in self._around(id, report, found)]
            if id == piece.parts[0] or piece.kind == "small":
                rows.append(f"  its faces: {'; '.join(names(self._mesh(id))) or 'only known by a point on them'}")
        return rows + self._saved(tests, piece.parts) + [row for row in self._checks(report) if set(piece.parts) & set(re.findall(r"\w+", row))]

    _small = _part

    def _only(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        return [*self._part(piece, report, tests), *report["notes"]]

    def _around(self, id: str, report: dict, found: dict) -> list[str]:
        """What holds a part, what it touches and what is near."""
        what = {p["id"]: p["buy"] for p in report["parts"]}
        tied = [(set(g["parts"]) - {id}, g["by"]) for g in report["fastened"] if id in g["parts"]]
        rows = [f"held to {', '.join(sorted(others))}{' by ' + ', '.join(f'{by} ({what[by]})' if what.get(by) else by for by in screws) if screws else ''}" for others, screws in tied]
        close = [(next(o for o in (g["a"], g["b"]) if o != id), g["gap"]) for g in found["gaps"] if id in (g["a"], g["b"])]
        told = {o for others, screws in tied for o in (*others, *screws)}
        if touching := sorted(o for o, gap in close if gap < .001 and o not in told):
            rows.append(f"touches {', '.join(touching)}")
        if near := sorted((gap, o) for o, gap in close if gap >= .001)[:NEAR]:
            rows.append("nearest: " + ", ".join(f"{o} {number(gap, 2)} mm" for gap, o in near))
        rows += [f"{j['id']}: {j['b']} {'meshes with' if j['kind'] == 'gears' else 'turns on' if j['kind'] == 'hinge' else 'slides on'} {j['a']}" for j in report["joints"] if id in (j["a"], j["b"])]
        return rows

    def _gears(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        parts, j = {p["id"]: p for p in report["parts"]}, next(j for j in report["joints"] if j["id"] == piece.joint)
        rows = []
        for id in piece.parts:
            p, g = parts[id], parts[id]["gear"]
            tied = [f"{', '.join(o for o in f['parts'] if o != id)}{' by ' + ', '.join(f['by']) if f['by'] else ''}" for f in report["fastened"] if id in f["parts"]]
            rows.append(f"{outline(report, [id])[0]}{'' if not p['buy'] else ', ' + p['material']}: {g['teeth']} teeth, module {number(g['module'], 3)}, {number(g['width'], 2)} mm wide, from {point(g['from'])} to {point(g['to'])}; "
                        f"model.py line {p['line']}" + (f"; held to {'; '.join(tied)}" if tied else "; nothing holds it to a shaft"))
        a, b = (parts[id]["gear"] for id in piece.parts)
        shared = math.gcd(a["teeth"], b["teeth"])
        said = f"{piece.parts[0]} turns {piece.parts[1]} at {number(b['teeth'] / a['teeth'], 3)}:1"
        if a["kind"] != "bevel":
            said += f", {number(_apart(j), 3)} mm between their axes, and {number(faces(a, b), 2)} mm of their faces meet"
        rows.append(said + (f"; {a['teeth']} and {b['teeth']} share the factor {shared}, so the same teeth meet again and again" if shared > 1 else ""))
        return rows + self._saved(tests, [piece.joint])

    def _joint(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        j = next(j for j in report["joints"] if j["id"] == piece.joint)
        rows = [f"its axis goes through {point(j['origin'])} along {point(j['axis'])}; range {number(j['range'][0])} to {number(j['range'][1])} {UNIT[j['kind']]}"]
        for t in report.get("motion", []):
            if t.get("joint") == j["id"]:
                rows += motion_faults(t) or [f"it moves freely: {moved(t)}" + (f"; {t['close']['a']} passes {t['close']['b']} by {number(t['close']['gap'], 2)} mm" if t.get("close") else "")]
                if t.get("moves"):
                    rows.append("what moves: " + "; ".join(", ".join(group) for group in t["moves"]))
            elif j["id"] in t.get("with", {}):
                rows += motion_faults(t) or [f"it moves along freely from {number(t['with'][j['id']][0])} to {number(t['with'][j['id']][1])} {UNIT[j['kind']]} while {moved(t)}"]
        if j["kind"] == "hinge":
            what = lambda p: f" ({p['buy']}{'; static rating ' + number(static['radial']) + ' N' if (static := p['bearing']['static']) else ''})" if p.get("bearing") else ""
            rows.append("along its axis, in mm from there: " + ", ".join(f"{p['id']} {number(a)} to {number(b)}{what(p)}" for p, a, b in self._on(piece, report)))
        return rows + self._saved(tests, [piece.joint, *(p["id"] for p, *_ in self._on(piece, report))])

    def _whole(self, piece: Piece, report: dict, tests: dict) -> list[str]:
        state = self.state()["done"]
        still = [id for id, one in state.items() if one.get("left")]
        wrong = [*faults(report), *(row for t in report.get("motion", []) for row in motion_faults(t)), *self._checks(report)]
        return [f"{len(report['parts'])} parts{whole(report)}", *outline(report), *report["notes"], *wrong, *self._saved(tests), *([f"left open: {', '.join(still)}"] if still else [])]

    def _saved(self, tests: dict, about: list[str] | None = None) -> list[str]:
        """The saved tests of some parts and joints, and what they find."""
        saved = Trials(self.project).saved()
        mine = [f"{name} on {_subject(saved[name])}: {t.get('problem') or ('it has not run yet' if 'late' in t else brief(t))}" for name, t in tests.items() if name in saved and (about is None or _subject(saved[name]) in about)]
        return [f"saved tests: {'; '.join(mine)}"] if mine else []

    def _mesh(self, id: str) -> Mesh:
        return Mesh.load((self.project.good / "mesh" / f"{id}.bin").read_bytes())

    # -- pictures -----------------------------------------------------------------------

    def _pictures(self, piece: Piece, report: dict) -> list[Path]:
        folder, plain = self.project.cache / "pieces", {"explode": 0, "section": "", "hide": [], "only": [], "plain": False, "pose": {}}
        around = {"views": ["iso", "back-iso", "under", "front", "right", "top"], "size": 640}
        shots = getattr(self, f"_shots_{piece.kind}", lambda *_: [around])(piece, report)
        files = []
        for i, shot in enumerate(shots, 1):
            files.append(folder / f"{piece.id}_{i}.png")
            self.project.draw(plain | around | shot | {"path": files[-1]})
        return files

    @staticmethod
    def _shots_part(piece: Piece, report: dict) -> list[dict]:
        """The part from all sides, and cut open among its neighbours."""
        p = next(p for p in report["parts"] if p["id"] == piece.parts[0])
        beside = {o for pair in report.get("touch", []) if p["id"] in pair for o in pair} | {o for g in report["fastened"] if p["id"] in g["parts"] for o in (*g["parts"], *g["by"])}
        if not beside - {p["id"]}:
            return [{"only": [p["id"]]}]
        across = "xyz"[sorted(range(3), key=lambda i: (p["size"][i], i == 2))[1]]  # so that the cut runs along it
        i, axes = "xyz".index(across), [j["origin"] for j in report["joints"] if j["kind"] == "hinge" and any(s is p for s, *_ in _strung(report, j)) and abs(j["axis"]["xyz".index(across)]) < .01]
        at = axes[0][i] if axes else (p["low"][i] + p["high"][i]) / 2
        return [{"only": [p["id"]]}, {"only": sorted(beside | {p["id"]}), "section": f"{across}={at:.3f}", "views": [FACING[across], "iso"], "size": 1024}]

    @staticmethod
    def _shots_small(piece: Piece, report: dict) -> list[dict]:
        return [{"only": [id], "views": ["iso", "under"], "size": 512} for id in piece.parts[:6]]

    @staticmethod
    def _shots_gears(piece: Piece, report: dict) -> list[dict]:
        """The teeth where they meet, and what is on both axes, cut open."""
        gears, j = {p["id"]: p["gear"] for p in report["parts"] if p["id"] in piece.parts}, next(j for j in report["joints"] if j["id"] == piece.joint)
        a, b = (gears[id] for id in piece.parts)
        along = max(range(3), key=lambda i: abs(j["axis"][i]))
        strung = sorted({p["id"] for one in (j, {"origin": j["origin_b"], "axis": j.get("axis_b") or j["axis"]}) for p, *_ in _strung(report, one)} | set(piece.parts))
        if a["kind"] == "bevel":
            other = max(range(3), key=lambda i: abs((j.get("axis_b") or j["axis"])[i]))
            across = "xyz"[({0, 1, 2} - {along, other} or {1}).pop()]
            cut = {"only": strung, "section": f"{across}={j['origin']['xyz'.index(across)]:.3f}", "views": [FACING[across], "iso"], "size": 1024}
            return [{"only": piece.parts, "views": ["iso", FACING[across]], "size": 1024}, cut]
        low, high = max(min(g["from"][along], g["to"][along]) for g in (a, b)), min(max(g["from"][along], g["to"][along]) for g in (a, b))
        between = [abs(q - p) for p, q in zip(j["origin"], j["origin_b"])]
        across = min((i for i in range(3) if i != along), key=lambda i: between[i])
        return [{"only": piece.parts, "section": f"{'xyz'[along]}={(low + high) / 2:.3f}", "views": [FACING["xyz"[along]]], "size": 1280},
                {"only": strung, "section": f"{'xyz'[across]}={j['origin'][across]:.3f}", "views": [FACING["xyz"[across]], "iso"], "size": 1024}]

    @staticmethod
    def _shots_joint(piece: Piece, report: dict) -> list[dict]:
        """What is on the axis of a joint, cut open along it."""
        j = next(j for j in report["joints"] if j["id"] == piece.joint)
        only = sorted({p["id"] for p, *_ in _strung(report, j)} | set(piece.parts))
        along = max(range(3), key=lambda i: abs(j["axis"][i]))
        across = "y" if along != 1 else "x"
        return [{"only": only, "section": f"{across}={j['origin']['xyz'.index(across)]:.3f}", "views": [FACING[across]], "size": 1400}, {"only": only, "views": ["iso", "under"], "size": 900}]

    @staticmethod
    def _shots_whole(piece: Piece, report: dict) -> list[dict]:
        return [{"size": 900}, {"section": "x", "views": ["right"], "size": 1400}, {"section": "y", "views": ["front"], "size": 1400}]


FACING = {"x": "right", "y": "front", "z": "top"}  # from where a cut across this axis is seen


def _strung(report: dict, j: dict) -> list[tuple[dict, float, float]]:
    """The parts that the axis of a joint goes through, and from where to where along it each of them is, in this order."""
    found = []
    for p in report["parts"]:
        near, far = -math.inf, math.inf
        for o, w, low, high in zip(j["origin"], j["axis"], p["low"], p["high"]):
            if abs(w) < 1e-9:
                if not low - .1 <= o <= high + .1:
                    near, far = 1, 0
                continue
            one, two = sorted(((low - o) / w, (high - o) / w))
            near, far = max(near, one), min(far, two)
        if near < far:
            found.append((p, near, far))
    return sorted(found, key=lambda f: (f[1], f[2]))


def _apart(j: dict) -> float:
    """The distance between two parallel axes."""
    between = [b - a for a, b in zip(j["origin"], j["origin_b"])]
    along = sum(a * b for a, b in zip(between, j["axis"]))
    return math.sqrt(max(sum(v * v for v in between) - along * along, 0))


def _subject(test: dict) -> str:
    """The part or joint that a saved test is about."""
    return test.get("part") or test.get("joint") or test.get("gears") or test.get("bearing") or ""


def _passes(t: dict) -> bool:
    return "problem" not in t and "late" not in t and ok(t)
