"""From the parts of a design to files that a slicer opens: which parts share a plate, how each of them lies on it, and what doesn't fit."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import numpy as np

from .design import COLORS
from .errors import DesignError
from .materials import printed
from .packing import halves, lay_out, ready
from .printers import Printer
from .threemf import read, write


TRIAL = "any plastic, to try the fit"  # for parts that are really made of metal, wood or the like


def color_name(color: str) -> str:
    """The name that comes closest to a colour."""
    rgb = lambda c: np.array([int(c[i:i + 2], 16) for i in (1, 3, 5)], float)
    return min(COLORS, key=lambda name: float(np.linalg.norm(rgb(COLORS[name]) - rgb(color))))


def plan(parts: list[dict], bodies: dict, printer: Printer) -> dict:
    """Where every part goes. bodies: the points and triangles of each part. A part's "lies" is the side or axis that has to point to the plate."""
    items = []
    for p in parts:
        points, triangles = bodies[p["id"]]
        group = f"{p['material']} {color_name(p['color'])}" if p.get("painted") else p["material"]  # a colour that nobody asked for needs no filament of its own
        items += [ready(p["id"], points, triangles, group if printed(p["material"]) else TRIAL, p.get("lies") or None)] * p["qty"]
    plates, left = lay_out(items, printer)
    said = lambda placed: {"id": placed.item.id, "matrix": placed.matrix.round(6).tolist(), "size": [round(float(v), 2) for v in placed.size], "lies": placed.item.way.side}
    lost = {item.id: item for item in left}
    fixed = {p["id"]: p.get("lies") for p in parts}
    return {"printer": asdict(printer), "plates": [{"group": p.group, "parts": [said(one) for one in p.placed]} for p in plates],
            "left": [{"id": id, "lies": fixed[id], "size": [round(float(v), 1) for v in np.ptp(item.points, axis=0)], "cut": halves(item.points, printer)} for id, item in lost.items()]}


def save(planned: dict, parts: list[dict], bodies: dict, folder: Path, name: str) -> list[str]:
    """One file for each plate, opened again to see that a slicer gets every part, at its size, on the plate."""
    known, files, plain = {p["id"]: p for p in parts}, [], {}
    x0, y0, x1, y1 = planned["printer"]["area"]
    for p in parts:
        plain.setdefault(p["material"], p["color"])  # or a slicer would ask for a filament for each part
    for n, plate in enumerate(planned["plates"], 1):
        file, made, seen = f"{name}_plate{n}.3mf" if len(planned["plates"]) > 1 else f"{name}.3mf", [], {}
        for one in plate["parts"]:
            points, triangles = bodies[one["id"]]
            matrix = np.array(one["matrix"])
            there = points @ matrix[:, :3].T + matrix[:, 3]
            place = np.append((there.min(axis=0) + there.max(axis=0))[:2] / 2, there[:, 2].min())
            seen[one["id"]] = nth = seen.get(one["id"], 0) + 1
            made.append({"id": one["id"] + (f"_{nth}" if known[one["id"]]["qty"] > 1 else ""), "points": there - place, "triangles": triangles,
                         "color": known[one["id"]]["color"] if known[one["id"]].get("painted") else plain[known[one["id"]]["material"]], "material": known[one["id"]]["material"], "place": (*place[:2], 0), "size": np.ptp(there, axis=0)})
        write(folder / file, name, made)
        found = {thing["id"]: thing for thing in read(folder / file)}
        if set(found) != {one["id"] for one in made}:
            raise DesignError(f"{file} lost some of its parts")
        for one in made:
            low, high = found[one["id"]]["low"], found[one["id"]]["high"]
            if np.abs(high - low - one["size"]).max() > .05:
                raise DesignError(f"{one['id']} came back another size from {file}")
            if low[0] < x0 - 1 or low[1] < y0 - 1 or high[0] > x1 + 1 or high[1] > y1 + 1 or abs(low[2]) > .01:
                raise DesignError(f"{one['id']} doesn't stand on the plate in {file}")
        files.append(file)
    return files


def rows(planned: dict, parts: list[dict]) -> list[str]:
    """What is on which plate, for the report."""
    known, printer, plates = {p["id"]: p for p in parts}, planned["printer"], planned["plates"]
    said = []
    for n, plate in enumerate(plates, 1):
        counts: dict[str, list] = {}
        for one in plate["parts"]:
            counts.setdefault(one["id"], []).append(one)
        names = [(f"{len(those)} x " if len(those) > 1 else "") + id + (f" on its {those[0]['lies']}" if those[0]["lies"] not in ("bottom", "") else "" if those[0]["lies"] else " at a slant") for id, those in counts.items()]
        tall = max(one["size"][2] for one in plate["parts"])
        said.append(f"plate {n} of {len(plates)}, {plate['group']}: {', '.join(names)}; {tall:.0f} mm tall")
    said = [f"laid out for the {Printer(**printer).about}" + (f" ({printer['remark']})" if printer["remark"] else "")] + said
    for lost in planned["left"]:
        axis, places = lost["cut"]
        cuts = [f'split("{lost["id"] + "_b" * n}", "{axis}", at={at:g})' for n, at in enumerate(places)]
        said.append(f"DOESN'T FIT: {lost['id']}, {' x '.join(f'{v:g}' for v in lost['size'])} mm, {'the way it has to lie' if lost['lies'] else 'in any direction'}. Put {' and '.join(cuts)} at the end of model.py: that cuts it into {len(cuts) + 1} pieces that find their place again. Or name a larger printer with --printer")
    if solid := [id for id, p in known.items() if not printed(p["material"])]:
        said.append(f"not plastic: {', '.join(solid)}. A print of {'it is' if len(solid) == 1 else 'these is'} only good for trying the fit")
    return said
