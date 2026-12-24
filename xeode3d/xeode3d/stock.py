"""Real parts at the sizes of their data sheets, from stock.json, which says for each where its numbers are from."""
from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from .errors import DesignError


@cache
def load() -> dict:
    return json.loads((Path(__file__).parent / "stock.json").read_text(encoding="utf-8"))


def _plain(name) -> str:
    return re.sub(r"[^a-z0-9/.]+", " ", str(name).lower()).strip()


def find(kind: str, name) -> tuple[str, dict]:
    """A motor, a bearing or a beam by one of its names: "NEO 1.0", "608ZZ", "6805-2RS", "2x1"."""
    rows, word = load()[kind], _plain(name)
    if kind == "bearings":
        word = re.sub(r"\s*(2rs1?|rs|zz|2z|z|ddu|vv|open|bearing)\b.*$", "", word).strip()
        word = re.sub(r"(?<=\d)(zz|2rs1?|rs)$", "", word)
    for known, row in rows.items():
        if word in (_plain(known), *map(_plain, row.get("names", ()))) or word.replace(" ", "") == _plain(known).replace(" ", ""):
            return known, row
    raise DesignError(f"no {kind[:-1]} {name!r} in xeode3d's list of real parts", f"it has {', '.join(rows)}. " + (
        "Any other goes by its size: (bore, outside, width)" if kind == "bearings" else "Draw any other with box(...) and hole(...), as its maker drills it" if kind == "beams" else 'Any other goes by its data sheet: {"name": "...", "d": 36, "length": 50, "shaft": "6 D", "reach": 20, "pilot": (12, 2), "holes": {"circle": 28, "count": 4}, "thread": "M3", "depth": 4, "mass": 210}'))


def looked_up(words: list[str]) -> list[str]:
    """The lines of the list for these words, for `xeode3d parts`. What is called so comes first; what only mentions them is named at the end."""
    plain = [w for word in words for w in _plain(word).split()]
    together = []  # "bore 12" is one thing to look for, and isn't 12.7
    for w in plain:
        if together and re.fullmatch(r"[\d./]+", w) and together[-1].isalpha():
            together[-1] += " " + w
        else:
            together.append(w)
    return _with(together) or _with(plain)


def _with(wanted: list[str]) -> list[str]:
    def has(text: str) -> bool:
        return all(re.search(rf"(?<![a-z0-9]){re.escape(w.removesuffix('s') if len(w) > 3 else w)}" + r"(?![\d.]*\d)" * (" " in w), text) for w in wanted)
    called, mentioned = [], []
    for kind, entries in load().items():
        for name, row in entries.items():
            line = f"{name}: {_told(kind, row)}"
            title = f"{kind} {name} {' '.join(row.get('names', ()))}"
            if has(_plain(title)):
                called.append(f"{line} [{row['source']}]")
            elif has(_plain(f"{title} {line}")):
                mentioned.append((name, f"{line} [{row['source']}]"))
    if not called:
        return [line for _, line in mentioned]
    return called + ([f"{' '.join(wanted)} also comes up for: {', '.join(name for name, _ in mentioned)}"] if mentioned else [])


def _told(kind: str, row: dict) -> str:
    g = lambda v: f"{v:g}" if isinstance(v, float) else str(v)
    if kind == "bearings":
        said = f"bearing, bore {g(row['size'][0])}, outside {g(row['size'][1])}, width {g(row['size'][2])}"
        said += f", flange {g(row['flange'][0])} x {g(row['flange'][1])}" if row.get("flange") else ""
        said += f", open kind {g(row['open'])} wide" if row.get("open") else ""
        if static := row.get("static"):
            said += f"; static rating {static['radial']} N" + (f" across its axis, {static['axial']} N along it, {g(static['tilt'])} N m of tilting" if "tilt" in static else f", dynamic {row['dynamic']} N")
        return said + "".join(f"; {row[k]}" for k in ("what", "note") if row.get(k))
    if kind == "beams":
        (w, h), channel = row["size"], row["form"] == "channel"
        said = [row["buy"], f"{g(w)} x {g(h)} outside, wall {' or '.join(f'{x:.2f}' for x in row['walls'])}", f"d{g(row['hole'])} holes every {g(row['pitch'])}, the first {g(row['first'])} from the end"]
        said.append(f"d{row['bore']} holes every {row['every']}, sold in steps of {row['step']}" if channel else " and ".join(f"{len(r)} row{'s' * (len(r) > 1)} on the {g(s)} sides" for r, s in zip(row["rows"], (w, h) if w != h else (w,))))
        return "; ".join([*said, f"for {row['screw']} screws, up to {g(row['longest'])} long"]) + (f". Not confirmed: {row['unsure']}" if row.get("unsure") else "")
    if kind == "motors":
        body = row["body"]
        said = [row["buy"], f"body {'d' + g(body['d']) if 'd' in body else g(body['w']) + ' x ' + g(body.get('h', body['w']))} x {g(row['length'])}"]
        said.append(f"shaft {row['shaft']}, {g(row['reach'])} from the face" if row.get("shaft") and row.get("reach") else f"bore through it {row['hollow']}" if row.get("hollow") else "")
        said.append(f"pilot d{g(row['pilot'][0])} x {g(row['pilot'][1])}" if row.get("pilot") else "")
        said.append("holes " + ", ".join(f"{k} {g(v) if not isinstance(v, list) else ' '.join(map(g, v))}" for k, v in row["holes"].items()) if row.get("holes") else "")
        said.append(f"{row['thread']}, {g(row['depth'])} deep" if row.get("depth") else f"{row['thread']} through its flange" if row.get("flange") else row["thread"])
        said.append(f"{g(row['mass'])} g" if row.get("mass") else "")
        said.append(f"{g(row['rpm'])} rpm free" if row.get("rpm") else "")
        said.append(row.get("torque", ""))
        said.append(f"NOT KNOWN: {', '.join(row['missing'])}" if row.get("missing") else "")
        return "; ".join(filter(None, said)) + (f". {row['unsure']}" if row.get("unsure") else "")
    return row["what"]
