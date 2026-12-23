"""Outlines at full size on paper: a PDF to print, glue on, and cut or drill along.

The pages are as large as A4 and Letter have in common, so either paper will do. What is larger goes over several
pages that overlap. The first page has a square to measure, since printers like to shrink a page a little."""
from __future__ import annotations

import math
import zlib
from pathlib import Path

WIDE, HIGH = 210.0, 279.4  # mm: A4 is as wide as this, and Letter as high
EDGE, HEAD = 9.0, 9.0  # mm that printers leave empty, and for a line of text above
OVERLAP = 12.0  # mm that two pages of one outline share
SQUARE = 50.0
AIR = 7.0  # mm between two parts on a page
ROOM = WIDE - 2 * EDGE, HIGH - 2 * EDGE - HEAD
POINT = 72 / 25.4


class Page:
    """What is drawn on a sheet of paper, in mm from its lower left corner."""

    def __init__(self):
        self.ops: list[str] = []

    def lines(self, points, *, wide: float = .2, color=(0, 0, 0), dashes: str = "") -> None:
        path = " ".join(f"{x:.3f} {y:.3f} {'l' if i else 'm'}" for i, (x, y) in enumerate(points))
        self.ops.append(f"q {wide} w {color[0]} {color[1]} {color[2]} RG [{dashes}] 0 d 1 j {path} S Q")

    def words(self, x: float, y: float, text: str, size: float = 3.2, color=(0, 0, 0)) -> None:
        """size: of the letters in mm."""
        safe = text.encode("cp1252", "replace").decode("cp1252").replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        self.ops.append(f"BT /F {size} Tf {color[0]} {color[1]} {color[2]} rg {x:.3f} {y:.3f} Td ({safe}) Tj ET")

    def within(self, x: float, y: float, wide: float, high: float) -> None:
        """Hide what is drawn outside of this from now on, until `whole`."""
        self.ops.append(f"q {x:.3f} {y:.3f} {wide:.3f} {high:.3f} re W n")

    def whole(self) -> None:
        self.ops.append("Q")


def save(pages: list[Page], file: Path) -> None:
    """The pages as a PDF."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    things = [b"<</Type/Catalog/Pages 2 0 R/ViewerPreferences<</PrintScaling/None>>>>", f"<</Type/Pages/Count {len(pages)}/Kids[{kids}]>>".encode(),
              b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"]
    for i, page in enumerate(pages):
        drawn = zlib.compress("\n".join([f"{POINT:.8f} 0 0 {POINT:.8f} 0 0 cm", *page.ops]).encode("cp1252"), 9)
        things.append(f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {WIDE * POINT:.4f} {HIGH * POINT:.4f}]/Resources<</Font<</F 3 0 R>>>>/Contents {5 + 2 * i} 0 R>>".encode())
        things.append(f"<</Length {len(drawn)}/Filter/FlateDecode>>stream\n".encode() + drawn + b"\nendstream\n")
    data, places = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n", []
    for n, thing in enumerate(things, 1):
        places.append(len(data))
        data += f"{n} 0 obj".encode() + thing + b"endobj\n"
    table = "".join(f"{at:010d} 00000 n \n" for at in places)
    file.write_bytes(data + f"xref\n0 {len(things) + 1}\n0000000000 65535 f \n{table}trailer<</Size {len(things) + 1}/Root 1 0 R>>\nstartxref\n{len(data)}\n%%EOF".encode())


def _pages(size: tuple) -> tuple[int, int]:
    return tuple(max(1, math.ceil((v - OVERLAP) / (room - OVERLAP))) for v, room in zip(size, ROOM))


class Drawn:
    """An outline on its way to the paper, turned so that it takes the fewest pages."""

    def __init__(self, id: str, about: str, sheet):
        self.id, self.about = id, about
        wide, high = sheet.size
        self.turned = math.prod(_pages((high, wide))) < math.prod(_pages((wide, high)))
        self.size = (high, wide) if self.turned else (wide, high)
        turn = (lambda x, y: (high - y, x)) if self.turned else (lambda x, y: (x, y))
        self.lines = [[turn(x, y) for x, y in line] for line in sheet.lines()]
        self.holes = [(*turn(x, y), d) for x, y, d in sheet.holes]
        self.marks = [(*turn(x, y), d, up) for x, y, d, up in sheet.marks]

    def draw(self, page: Page, x: float, y: float) -> None:
        there = lambda points: [(x + a, y + b) for a, b in points]
        for line in self.lines:
            page.lines(there(line), wide=.25)
        for a, b, d, up in self.marks:
            page.lines(there([(a + d / 2 * math.cos(t * math.pi / 18), b + d / 2 * math.sin(t * math.pi / 18)) for t in range(37)]), wide=.12, dashes="1 .8" if up else ".3 .9")
            if not up:
                page.words(x + a + d / 2 + .8, y + b - 2.2, "back", 1.9, (.35, .35, .35))
        for a, b, d in self.holes:
            arm = max(d / 2 + 1.2, 1.8) if d < 16 else 3
            page.lines(there([(a - arm, b), (a + arm, b)]), wide=.1)
            page.lines(there([(a, b - arm), (a, b + arm)]), wide=.1)
            page.words(x + a + d / 2 + .8, y + b + .8, f"{d:g}", 1.9, (.35, .35, .35))


def templates(title: str, sheets: list[tuple], file: Path) -> list[str]:
    """Write the PDF. sheets: the name of each part, a line about it, and its outline. Returns what is on which page."""
    pages, said, small = [Page()], [], []
    top = HIGH - EDGE - 4
    for thing in (Drawn(*one) for one in sheets):
        across, up = _pages(thing.size)
        if (across, up) == (1, 1):
            small.append(thing)
            continue
        said.append(f"{thing.id}: pages {len(pages) + 1} to {len(pages) + across * up}, {across} across and {up} up")
        for row in range(up):
            for column in range(across):
                page, dx, dy = Page(), column * (ROOM[0] - OVERLAP), row * (ROOM[1] - OVERLAP)
                page.words(EDGE, top, f"{thing.id}, {thing.about}: column {column + 1} of {across}, row {row + 1} of {up}")
                page.within(EDGE, EDGE, *ROOM)
                thing.draw(page, EDGE - dx, EDGE - dy)
                page.whole()
                _joints(page, column, row, across, up)
                pages.append(page)
    x = y = tall = 0.0
    page = None
    for thing in sorted(small, key=lambda t: -t.size[1]):
        wide, high = thing.size
        if x and x + wide > ROOM[0]:
            x, y, tall = 0.0, y + tall + AIR + 5, 0.0
        if page is None or y + high + 5 > ROOM[1]:
            page, x, y, tall = Page(), 0.0, 0.0, 0.0
            page.words(EDGE, top, f"{title}, full size")
            pages.append(page)
        page.words(EDGE + x, EDGE + y + high + 1.5, f"{thing.id}, {thing.about}", 2.6)
        thing.draw(page, EDGE + x, EDGE + y)
        said.append(f"{thing.id}: page {len(pages)}")
        x, tall = x + max(wide, 2.6 * .5 * len(f"{thing.id}, {thing.about}")) + AIR, max(tall, high)
    _front(pages[0], title, said)
    save(pages, file)
    return said


def _joints(page: Page, column: int, row: int, across: int, up: int) -> None:
    """Where the next page goes on: a line through the middle of what they share, and two crosses that must lie on each other."""
    wide, high = ROOM
    edges = [(column > 0, True, OVERLAP / 2), (column < across - 1, True, wide - OVERLAP / 2), (row > 0, False, OVERLAP / 2), (row < up - 1, False, high - OVERLAP / 2)]
    for there, upright, at in edges:
        if not there:
            continue
        spot = lambda along, aside=0.0: (EDGE + at + aside, EDGE + along) if upright else (EDGE + along, EDGE + at + aside)
        length = high if upright else wide
        page.lines([spot(0), spot(length)], wide=.1, color=(.45, .45, .45), dashes="2 2")
        for share in (.25, .75):
            page.lines([spot(share * length, -4), spot(share * length, 4)], wide=.25, color=(.1, .35, .8))
            page.lines([spot(share * length - 4), spot(share * length + 4)], wide=.25, color=(.1, .35, .8))


def _front(page: Page, title: str, said: list[str]) -> None:
    y = HIGH - 30
    page.words(20, y, title, 8)
    for text in ("Outlines at full size. Print on A4 or Letter at 100 %, without \"fit to page\".",
                 "Then measure this square: every side has to be 50 mm. If it isn't, change the scale and print again.",
                 "Where a part takes several pages, lay the blue crosses on each other.",
                 "Dashed circles are countersinks and holes that end inside; those that say back are on the other side.",
                 "The numbers beside holes are diameters in mm."):
        y -= 9 if y > HIGH - 31 else 6
        page.words(20, y, text, 3.6)
    y -= 12 + SQUARE
    page.lines([(20, y), (20 + SQUARE, y), (20 + SQUARE, y + SQUARE), (20, y + SQUARE), (20, y)], wide=.2)
    page.words(20 + SQUARE / 2 - 5, y + SQUARE / 2 - 1.5, "50 mm", 3.6)
    for row in said[:int((y - 24) / 5.5)]:
        y -= 5.5 if row is not said[0] else 11
        page.words(20, y, row, 3.6)
