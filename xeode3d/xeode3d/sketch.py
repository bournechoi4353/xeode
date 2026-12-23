"""sketch.txt: rough shapes the viewer can show at once, while the real model is still being written.

One shape a line, placed like the shapes in model.py (centred on X and Y, standing on Z=0):

    box NAME W D H            cylinder NAME D H         cone NAME D1 D2 H         sphere NAME D

then, if needed, `at X Y Z` for the middle of its underside, `turn X Y Z` for degrees around that same point, and `mass G`
for grams, which only means something in a scene; see scene.py."""
from __future__ import annotations

import math
import re

from .names import plain

SIZES = {"box": 3, "cylinder": 2, "cone": 3, "sphere": 1}
MOST = 60  # lines; the guide asks for under 30
FAR = 10_000  # mm


def _numbers(words: list[str], count: int) -> list[float]:
    values = [float(w) for w in words]
    if len(values) != count or not all(math.isfinite(v) and abs(v) <= FAR for v in values):
        raise ValueError
    return values


def parse(text: str) -> tuple[list[dict], list[str]]:
    """The shapes, and a line about everything that couldn't be read. A bad line never hides the good ones."""
    shapes, problems = [], []
    rows = [(n, row.split("#")[0].split()) for n, row in enumerate(text.splitlines(), 1)]
    rows = [(n, words) for n, words in rows if words]
    for n, words in rows[:MOST]:
        kind, name, rest = words[0].lower(), words[1] if len(words) > 1 else "", words[2:]
        if kind not in SIZES:
            problems.append(f"line {n}: no shape called {kind[:20]}; there are {', '.join(SIZES)}")
            continue
        try:
            name = plain(name)
            if not re.fullmatch(r"[a-z]\w{0,39}", name):
                raise ValueError
            parts = {"size": rest, "at": [], "turn": [], "mass": []}
            for word in ("mass", "turn", "at"):  # whatever order they come in
                for key, found in list(parts.items()):
                    if word in found:
                        i = found.index(word)
                        parts[key], parts[word] = found[:i], found[i + 1:]
            size = _numbers(parts["size"], SIZES[kind])
            if min(size) < 0 or sum(v > 0 for v in size) < (2 if kind == "cone" else SIZES[kind]):
                raise ValueError
            shapes.append({"kind": kind, "name": name, "size": size, "at": _numbers(parts["at"] or ["0"] * 3, 3), "turn": _numbers(parts["turn"] or ["0"] * 3, 3),
                           "mass": abs(_numbers(parts["mass"] or ["0"], 1)[0])})
        except ValueError:
            wants = {"box": "W D H", "cylinder": "D H", "cone": "D1 D2 H", "sphere": "D"}[kind]
            problems.append(f"line {n}: write it as `{kind} NAME {wants} at X Y Z turn X Y Z`")
    if len(rows) > MOST:
        problems.append(f"only the first {MOST} shapes are shown")
    return shapes, problems
