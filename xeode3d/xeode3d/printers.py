"""The printers that are known by name, and what fits on them."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from .errors import DesignError


@dataclass
class Printer:
    name: str
    bed: tuple[float, float]  # mm, the whole plate
    area: tuple[float, float, float, float]  # the part of it that can be used: from x, y to x, y
    height: float
    apart: list = field(default_factory=list)  # corners that must stay free: [x, y, x, y]
    remark: str = ""

    @property
    def middle(self) -> tuple[float, float]:
        return self.bed[0] / 2, self.bed[1] / 2

    @property
    def room(self) -> tuple[float, float, float]:
        """How wide, deep and tall a print can be."""
        x0, y0, x1, y1 = self.area
        return x1 - x0, y1 - y0, self.height

    @property
    def about(self) -> str:
        return f"{self.name}, {' x '.join(f'{v:g}' for v in self.room)} mm"

    def takes(self, size) -> bool:
        """Whether a box of this size fits, on any of its sides and turned as needed."""
        wide, deep, tall = self.room
        for a, b, up in ((size[0], size[1], size[2]), (size[0], size[2], size[1]), (size[1], size[2], size[0])):
            if up <= tall and any(a * cos + b * sin <= wide and a * sin + b * cos <= deep for cos, sin in _TURNS):
                return True
        return False


_TURNS = [(math.cos(math.radians(a)), math.sin(math.radians(a))) for a in range(0, 91, 3)]


@cache
def known() -> dict:
    return json.loads((Path(__file__).parent / "printers.json").read_text(encoding="utf-8"))


def printer(name="") -> Printer:
    """A printer by its name, or by its sizes: {"name": "...", "bed": [250, 210], "height": 220}."""
    if isinstance(name, dict):
        try:
            bed, height = tuple(map(float, name["bed"])), float(name["height"])
            if len(bed) != 2 or not all(0 < v < 10_000 for v in (*bed, height)):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise DesignError("the printer in design.json needs its sizes in mm", f'"printer": {OWN}') from None
        return Printer(str(name.get("name", "printer"))[:60], bed, (0, 0, *bed), height)
    plain = lambda text: "".join(c for c in str(text).lower() if c.isalnum())
    rows, word = known(), plain(name)
    for title, row in rows.items():
        if word in map(plain, (title, *row.get("names", ()))) or not word and row.get("default"):
            return Printer(title, tuple(row["bed"]), tuple(row["area"]), row["height"], row.get("apart", []), row.get("remark", ""))
    raise DesignError(f"no printer called {name!r}", f'there is {", ".join(rows)}. For any other, put its sizes into design.json: "printer": {OWN}')


OWN = '{"name": "...", "bed": [250, 210], "height": 220}'
