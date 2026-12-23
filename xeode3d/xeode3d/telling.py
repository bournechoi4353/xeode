"""Puts what is in an imported file into a few lines for the model."""
from __future__ import annotations

import itertools
import math
import re
from pathlib import Path

import numpy as np

from .errors import ProjectError

WIDTH = 4000  # characters for the names of pieces; --all lists every one
NAMELESS = re.compile(r"solid_\d+")  # what convert.py calls a solid without a name
SMALL = 60  # solids; the holes of a larger assembly are only listed for one piece
ODD = (1, 3_000)  # mm; something smaller or larger than this was probably saved in another unit


def number(value: float, digits: int = 2) -> str:
    text = f"{round(float(value), digits):.{digits}f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text).replace("-0", "0") if float(text) == 0 else text.rstrip("0").rstrip(".") if "." in text else text


def size(values) -> str:
    return " x ".join(number(v, 1 if v >= 10 else 2) for v in values)


def volume(mm3: float) -> str:
    return f"{number(mm3 / 1000, 2 if mm3 < 100_000 else 0)} cm3"


def file(name: str, path: Path, folder: Path, about: dict, piece: str = "", every: bool = False) -> str:
    """The report about a file, or about one piece of it."""
    if piece:
        return _piece(name, folder, about, piece)
    head = {"step": _step, "mesh": _mesh, "flat": _flat}[about["kind"]]
    rows = [f'imports/{path.name} is imported("{name}"): {head(about)}', _unit(path, about)]
    if about["kind"] != "flat" and about["solids"] <= SMALL:
        rows += _round(folder, about, None)
    rows += _pieces(name, about, every)
    if about["kind"] == "flat":
        use = f'in model.py: imported("{name}").extrude(3), or .revolve() around its left side; .holes gives its round holes as (x, y, d)'
    else:
        use = f'in model.py: part("{name}", imported("{name}")), with buy="what it is" if it is only there to build around'
        if len(about["pieces"]) > 1:
            first = about["pieces"][0]["name"]
            use += f'. One piece, centred: imported("{name}", piece="{first}")' + (f". For its holes: xeode3d import {name} {first}" if about["solids"] > SMALL else "")
    return "\n".join([r for r in rows if r] + [use])


def _step(about: dict) -> str:
    size_ = size(np.subtract(about["high"], about["low"]))
    copies = f", {about['different']} different" if about["different"] < about["solids"] else ""
    rows = f"{size_} mm, {about['solids']} solid{'s' * (about['solids'] > 1)}{copies}, {volume(about['volume'])}, exact"
    if about["surfaces"]:
        rows += f". {about['surfaces']} loose surface{'s were' if about['surfaces'] > 1 else ' was'} left out"
    if about["links"]:
        rows += f". It points to {about['links']} other file{'s' * (about['links'] > 1)}, never opened; if parts are missing, export it as one file"
    if about["faulty"]:
        rows += f". {about['faulty']} solid{'s have' if about['faulty'] > 1 else ' has'} a broken surface in the file itself, so cutting or joining {'those' if about['faulty'] > 1 else 'it'} may fail"
    return rows


def _mesh(about: dict) -> str:
    bodies = about["bodies"]
    rows = f"{size(np.subtract(about['high'], about['low']))} mm, a mesh of {about['triangles']:,} triangle{'s' * (about['triangles'] != 1)}"
    rows += f" in {len(bodies)} bodies" if len(bodies) > 1 else ""
    if broken := [b for b in bodies if b["open"]]:
        rows += f". NOT CLOSED{'' if len(bodies) == 1 else ': ' + ', '.join(b['name'] for b in broken)}, so it can only be shown and measured, not cut, joined or printed"
    else:
        rows += f", {volume(about['volume'])}. It can be moved, cut and joined, but has no faces or edges to edit"
    if lids := sum(b["lids"] for b in bodies):
        rows += f". {lids} hole{'s' * (lids > 1)} in its surface {'were' if lids > 1 else 'was'} closed with flat lids"
    return rows


def _flat(about: dict) -> str:
    rows = f"a flat outline, {size(np.subtract(about['high'], about['low'])[:2])} mm, {about['outlines']} separate shape{'s' * (about['outlines'] > 1)}"
    if about["inside"]:
        round_ones = ", ".join(f"{n} x d{number(d)}" for d, n in about["round"])
        rows += f" with {about['inside']} hole{'s' * (about['inside'] > 1)}" + (f" ({round_ones})" if round_ones else "")
    left = left_out(about["open"], about["ignored"])
    rows += f". Left out: {left}" if left else ""
    rows += ". The file ends too early, so something may be missing" if about["cut"] else ""
    rows += ". Outlines cross, so they were merged and their curves became short straight lines" if about["rough"] else ""
    return rows


def left_out(lines: int, others: dict[str, int]) -> str:
    """What a drawing has besides closed outlines: open lines, texts, dimensions and so on."""
    one = lambda kind: re.sub("(ies|(?<=[sc]h)es|s)$", lambda end: "y" * (end[0] == "ies"), kind)
    return ", ".join([f"{lines} open line{'s' * (lines > 1)}"] * bool(lines) + [f"{n} {kind if n > 1 else one(kind)}" for kind, n in others.items()])


def _unit(path: Path, about: dict) -> str:
    largest = float(max(np.subtract(about["high"], about["low"])))
    kind = path.suffix.lower()
    if about["unit"]:
        text = f"The file's unit is {about['unit']}"
        if ODD[0] <= largest <= ODD[1]:
            return "" if about["unit"] == "mm" else text + ", turned into mm."
        return f"{text}, which makes it {size([largest])} mm across. If that can't be right, ask the user for one real measurement and pass scale= or width=."
    if kind == ".svg":
        return "The file gives no real size, so it was read at 96 dots per inch. Ask the user for one measurement and pass width=."
    guess = " It is very small for mm, so it may be in inches or metres." if largest < ODD[0] * 10 else " It is very large for mm." if largest > ODD[1] else ""
    return f"The file doesn't say its unit; this takes it as mm.{guess} Confirm one measurement with the user, or pass scale=inch or another factor."


def _pieces(name: str, about: dict, every: bool) -> list[str]:
    pieces = about["pieces"]
    if not pieces or about["kind"] == "mesh" and len(pieces) < 2:
        return []
    same = lambda p: (p.get("count", 1), p.get("volume"), *p["size"])
    named = {same(p) for p in pieces if not NAMELESS.fullmatch(p["name"])}
    pieces = [p for p in pieces if not (NAMELESS.fullmatch(p["name"]) and same(p) in named)]  # the only solid of a named piece
    words = [f"{p['name']}{' x' + str(p['count']) if p.get('count', 1) > 1 else ''} {size(p['size'])}" for p in pieces]
    shown = len(words) if every else max(3, sum(end <= WIDTH for end in itertools.accumulate(map(len, words))))
    more = f", and {len(words) - shown} more with --all" if len(words) > shown else ""
    return [f"pieces: {', '.join(words[:shown])}{more}"]


# -- one piece ------------------------------------------------------------------------

def _chosen(folder: Path, about: dict, piece: str | None) -> tuple[list[tuple[int, np.ndarray]], np.ndarray, np.ndarray]:
    """The solids of a piece, or all: which entry of about["rounds"] each has, and where it is. Then the box around them."""
    word, _, which = (piece or "").partition("/")
    which = int(which) if which.isdigit() else 1
    if about["kind"] == "mesh":
        still = np.hstack([np.eye(3), np.zeros((3, 1))])
        mine = [i for i, b in enumerate(about["bodies"]) if piece is None or (b["name"], b["number"]) == (word, which)]
        ends = np.array([[about["bodies"][i]["low"], about["bodies"][i]["high"]] for i in mine]).reshape(-1, 2, 3)
        return [(i, still) for i in mine], ends[:, 0].min(axis=0, initial=np.inf), ends[:, 1].max(axis=0, initial=-np.inf)
    with np.load(folder / "solids.npz") as kept:
        tags, rows = kept["tags"], np.arange(len(kept["shape"]))
        if piece is not None:
            rows = tags[(tags[:, 1] == (about["names"].index(word) if word in about["names"] else -1)) & (tags[:, 2] == which), 0]
        return [(int(kept["shape"][r]), kept["matrix"][r]) for r in rows], kept["low"][rows].min(axis=0, initial=np.inf), kept["high"][rows].max(axis=0, initial=-np.inf)


def _piece(name: str, folder: Path, about: dict, piece: str) -> str:
    one = next((p for p in about["pieces"] if p["name"] == piece.partition("/")[0]), None)
    if not one or not (about["kind"] == "flat" or _chosen(folder, about, piece)[0]):
        known = [p["name"] for p in about["pieces"]]
        raise ProjectError(f"{name} has no piece called {piece}" + (f"; there is {', '.join(known)}" if known else ""))
    rows = [f"{piece}: {size(one['size'])} mm" + (f", {one['solids']} solids" if one.get("solids", 1) > 1 else "") + (f", {volume(one['volume'])}" if "volume" in one else "") + (f". There are {one['count']} of it" if one.get("count", 1) > 1 else "")]
    if about["kind"] != "flat":
        rows += _round(folder, about, piece)
    return "\n".join([*rows, f'in model.py: imported("{name}", piece="{piece}")' + (".extrude(3)" if about["kind"] == "flat" else "")])


def _round(folder: Path, about: dict, piece: str | None) -> list[str]:
    """The holes as hole() takes them, and the round pins, seen from the middle of the piece as model.py gets it."""
    chosen, low, high = _chosen(folder, about, piece)
    holes, pins = [], []
    for entry, matrix in chosen:
        for into, some in zip((holes, pins), about["rounds"][entry] or ((), ())):
            for one in some:
                into.append(one | {"center": matrix[:, :3] @ one["center"] + matrix[:, 3], "axis": matrix[:, :3] @ one["axis"]})
    return [text for text in (_grouped("holes, as hole() takes them", holes, low, high, True), _grouped("round pins", pins, low, high, False)) if text]


def _grouped(title: str, ones: list[dict], low, high, drilled: bool) -> str:
    groups: dict[str, list] = {}
    middle = (low + high) / 2
    for main, others in _on_one_axis(ones):
        axis = int(np.abs(main["axis"]).argmax())
        if abs(main["axis"][axis]) < .9999:
            groups.setdefault(f"d{number(main['d'])} x {number(main['length'])}, at an angle", []).append(tuple(main["center"] - [middle[0], middle[1], low[2]]))
            continue
        way = np.sign(main["axis"][axis])
        ends = {int(way * o) for o in main.get("open", ())} if drilled else set()
        through = len(ends) == 2
        up = bool(ends == {1} or (axis == 2 and through) or not drilled and main["center"][axis] >= middle[axis])
        side = (("left", "right"), ("front", "back"), ("bottom", "top"))[axis][up]
        start = (high[axis] - (main["center"][axis] + main["length"] / 2)) if up else (main["center"][axis] - main["length"] / 2 - low[axis])
        text = f"d{number(main['d'])} " + ("through" if through else f"{number(main['length'])} {'deep' if drilled else 'long'}")
        for other in others:
            text += f", d{number(other['d'])} x {number(other['length'])} wider part" if drilled else f", d{number(other['d'])} x {number(other['length'])}"
        if drilled and not through and start > .05:
            text += f", starting {number(start)} in"
        groups.setdefault(f"{text}, {side}", []).append(tuple(np.delete(main["center"] - middle, axis)))
    rows = []
    for text, places in sorted(groups.items(), key=lambda g: -len(g[1])):
        places = {tuple(float(number(v)) for v in p) for p in places}
        spots = _spots(places)
        rows.append(f"{len(places)} x {text} at {' '.join(spots)}")
    return f"{title}: {'; '.join(rows)}" if rows else ""


def _spots(places: set[tuple]) -> list[str]:
    """Points in few words: (±5, ±8) for four corners."""
    out, left = [], sorted(places)
    while left:
        size = tuple(abs(v) for v in left[0])
        alike = {signs for signs in itertools.product(*((v, -v) if v else (0.0,) for v in size))}
        whole = len(alike) > 1 and alike <= set(left)
        mine = alike if whole else {left[0]}
        out.append(f"({', '.join(('±' if whole and v else '') + number(v) for v in (size if whole else left[0]))})")
        left = [p for p in left if p not in mine]
    return out


def _on_one_axis(ones: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Round faces on the same axis belong together, as a hole and its counterbore do: the narrowest, and the wider ones."""
    left, out = sorted(ones, key=lambda o: o["d"]), []
    while left:
        main, rest, mine = left[0], [], []
        for other in left[1:]:
            apart = other["center"] - main["center"]
            across = np.linalg.norm(apart - main["axis"] * (apart @ main["axis"]))
            touching = abs(apart @ main["axis"]) <= (main["length"] + other["length"]) / 2 + .02
            (mine if abs(main["axis"] @ other["axis"]) > .9999 and across < .02 and touching and not math.isclose(main["d"], other["d"], abs_tol=.005) else rest).append(other)
        out.append((main, mine))
        left = rest
    return out
