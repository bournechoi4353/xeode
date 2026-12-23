"""tabs/try.json: the scene of the Try it tab, where the design does its job. Everything in it can be left out.

    say       a line that tells the user what to try
    hold      parts that are fixed in place, such as what is screwed to a wall. The rest stands on the ground
    start     where joints stand at first: {"lid_hinge": 90}
    drive     joints that are moved whatever force it takes: a place to go to in 2 seconds, or [[second, place], ...]
    add       loose things, in the format of sketch.txt, with a mass in grams:
              ["box phone 75 9 150 at 0 4 13 turn -20 0 0 mass 200"]
    push      forces: [{"part": "stand", "at": [x, y, z], "force": [0, -5, 0], "from": 1, "to": 2}], in newtons and seconds
    mass      grams, for parts whose weight is known: {"motor": 280}
    infill    percent; how full the parts are printed. Without it, they are solid
    friction  0.4 when left out
    ground    its height in mm, or false for none. The lowest point of the design when left out
    seconds   how long `simulate` looks; 5 when left out"""
from __future__ import annotations

import json
import math

from .errors import ProjectError
from .files import read_text
from .names import plain
from .sketch import parse

FORM = {"say": "", "hold": [], "start": {}, "drive": {}, "add": [], "push": [], "mass": {}, "infill": 100, "friction": None, "ground": None, "seconds": 5}
LONGEST = 60  # seconds


def _real(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _three(v) -> bool:
    return isinstance(v, list) and len(v) == 3 and all(map(_real, v))


GOOD = {
    "say": (lambda v: isinstance(v, str), "text"),
    "hold": (lambda v: isinstance(v, list) and all(isinstance(p, str) for p in v), "a list of parts"),
    "start": (lambda v: isinstance(v, dict) and all(map(_real, v.values())), "joints with a number each"),
    "drive": (lambda v: isinstance(v, dict) and all(_real(w) or _steps(w) for w in v.values()), "joints with a place each, or with [[second, place], ...] in the order of time"),
    "add": (lambda v: isinstance(v, list) and all(isinstance(line, str) for line in v), 'a list of lines such as "sphere ball 16 at 0 0 80 mass 5"'),
    "push": (lambda v: isinstance(v, list) and all(isinstance(p, dict) and isinstance(p.get("part"), str) and _three(p.get("at")) and _three(p.get("force"))
                                                   and _real(p.get("from", 0)) and _real(p.get("to", 0)) for p in v), 'a list such as {"part": "stand", "at": [0, 0, 80], "force": [0, -5, 0], "from": 1, "to": 2}'),
    "mass": (lambda v: isinstance(v, dict) and all(_real(g) and g > 0 for g in v.values()), "parts with grams each"),
    "infill": (lambda v: _real(v) and 0 <= v <= 100, "a percentage"),
    "friction": (lambda v: v is None or _real(v) and 0 <= v <= 5, "a number from 0 to 5"),
    "ground": (lambda v: v is None or v is False or _real(v), "a height in mm, or false"),
    "seconds": (lambda v: _real(v) and 0 < v <= LONGEST, f"at most {LONGEST}"),
}


def _steps(way) -> bool:
    return isinstance(way, list) and len(way) > 0 and all(isinstance(s, list) and len(s) == 2 and all(map(_real, s)) for s in way) and [s[0] for s in way] == sorted(s[0] for s in way)


def read(project) -> dict:
    """The scene as it was written, checked."""
    file = project.root / "tabs" / "try.json"
    try:
        found = json.loads(read_text(file))
    except FileNotFoundError:
        found = {}
    except (OSError, ValueError) as e:
        raise ProjectError(f"tabs/try.json isn't valid JSON: {e}") from None
    if not isinstance(found, dict):
        raise ProjectError("tabs/try.json should be an object, like {}")
    if lost := sorted(set(found) - set(FORM)):
        raise ProjectError(f"tabs/try.json: there is no {lost[0]!r}; it can have {', '.join(FORM)}")
    scene = FORM | found
    for name, value in scene.items():
        fine, shape = GOOD[name]
        if not fine(value):
            raise ProjectError(f"tabs/try.json: {name} should be {shape}")
    return scene | {"hold": [plain(p) for p in scene["hold"]], "push": [p | {"part": plain(p["part"])} for p in scene["push"]],
                    **{what: {plain(id): v for id, v in scene[what].items()} for what in ("start", "drive", "mass")}}


def ready(scene: dict, report: dict) -> dict:
    """The scene with its things read, against the design as it is now."""
    shapes, problems = parse("\n".join(line.replace("\n", " ") for line in scene["add"]))
    if problems:
        raise ProjectError(f"tabs/try.json, add: {problems[0]}")
    parts, joints = [p["id"] for p in report["parts"]], [j["id"] for j in report["joints"]]
    added = [s["name"] for s in shapes]
    if twice := next((n for i, n in enumerate(added) if n in parts or n in added[:i]), None):
        raise ProjectError(f"tabs/try.json, add: there is already something called {twice}")
    for what, names, known, kind in (("hold", scene["hold"], parts, "part"), ("mass", scene["mass"], parts, "part"), ("start", scene["start"], joints, "joint"),
                                     ("drive", scene["drive"], joints, "joint"), ("push", [p["part"] for p in scene["push"]], parts + added, "part")):
        if lost := next((n for n in names if n not in known), None):
            raise ProjectError(f"tabs/try.json, {what}: no {kind} called {lost}" + (f"; there is {', '.join(known)}" if known else ""))
    ranges = {j["id"]: j["range"] for j in report["joints"]}
    for what, places in (("start", [*scene["start"].items()]), ("drive", [(id, v) for id, way in scene["drive"].items() for v in ([p for _, p in way] if isinstance(way, list) else [way])])):
        for id, value in places:
            low, high = ranges[id]
            if not low - .01 <= value <= high + .01 and high - low < 360:
                raise ProjectError(f"tabs/try.json, {what}: {id} can't be at {value:g}, since it goes from {low:g} to {high:g}")
    ground = scene["ground"]
    if ground is None:
        ground = min(p["low"][2] for p in report["parts"])
    push = [{"from": 0, "to": scene["seconds"]} | p for p in scene["push"]]
    return scene | {"add": shapes, "ground": None if ground is False else ground, "push": push}
