"""The assembly guide: what to buy and to make, then every step with a picture. One page that opens in any browser and can be printed."""
from __future__ import annotations

import base64
import io
import re
from html import escape
from pathlib import Path

import numpy as np

from .listing import making, shopping
from .mesh import Mesh
from .reach import Body
from .testing import rough

SIZE = 900  # px
CORNERS = [(1, -1.35), (-1, -1.35), (-1, 1.35), (1, 1.35)]  # where the camera can stand, seen from above
PALE, LINE = np.array([.93, .94, .955]), (.62, .65, .7)

STYLE = """
:root { color-scheme: light; --ink: #1d2028; --soft: #5d6472; --line: #d9dde5; --mark: #1f5fd0; }
* { box-sizing: border-box; }
body { margin: 0 auto; padding: 40px 28px 80px; max-width: 1080px; font: 16px/1.5 -apple-system, "Segoe UI", Roboto, sans-serif; color: var(--ink); background: #fff; }
h1 { font-size: 32px; line-height: 1.15; margin: 0 0 6px; }
h2 { font-size: 21px; margin: 44px 0 12px; }
p.about { color: var(--soft); margin: 0; }
table { width: 100%; border-collapse: collapse; font-size: 14.5px; }
td, th { text-align: left; vertical-align: top; padding: 7px 12px 7px 0; border-bottom: 1px solid var(--line); }
th { color: var(--soft); font-weight: 500; }
td.n { white-space: nowrap; font-variant-numeric: tabular-nums; }
td.ids { color: var(--soft); }
ol.steps { list-style: none; margin: 18px 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(420px, 1fr)); gap: 26px; }
ol.steps li { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; break-inside: avoid; }
ol.steps img { display: block; width: 100%; background: #f7f7fa; }
ol.steps div { padding: 14px 18px 16px; }
ol.steps h3 { font-size: 16px; margin: 0 0 6px; }
ol.steps h3 span { color: var(--soft); font-weight: 400; }
ol.steps p { margin: 0 0 6px; font-size: 15px; }
p.wrong { color: #b3261e; }
b { font-weight: 600; }
@media (max-width: 520px) { ol.steps { grid-template-columns: 1fr; } }
@media print { body { padding: 0; max-width: none; } ol.steps { display: block; } ol.steps li { margin-bottom: 14px; display: grid; grid-template-columns: 46% 1fr; } }
"""


def _words(text: str) -> str:
    """Text for the page, with the names of parts in bold."""
    return re.sub(r"`([^`]+)`", r"<b>\1</b>", escape(text))


def _pieces(some: list, count: dict) -> list[tuple]:
    """Put pieces of a part back together when all of them are there and go the same way: (part, piece or None, move)."""
    those: dict[tuple, list] = {}
    for id, piece, *move in some:
        those.setdefault((id, tuple(move)), []).append(piece)
    return [(id, None, move) if len(own) == count[id] else (id, one, move) for (id, move), own in those.items() for one in (own if len(own) != count[id] else own[:1])]


def draw_step(step: dict, bodies: list[Body], meshes: dict[str, Mesh], parts: dict, file: Path, size: int = SIZE) -> None:
    """What is there in pale, and what is new in its own colours, beside its place."""
    from .picture import draw
    count: dict[str, int] = {}
    for body in bodies:
        count[body.id] = count.get(body.id, 0) + 1
    of, shown, paths = {(b.id, b.piece): b for b in bodies}, [], []

    def add(id, piece, move, new):
        mesh = meshes[id] if piece is None else of[id, piece].drawn(meshes[id])
        if any(move):
            mesh = mesh.moved(np.hstack([np.eye(3), np.reshape(move, (3, 1))]))
        color = np.array([int(parts[id]["color"][i:i + 2], 16) / 255 for i in (1, 3, 5)])
        color = color if new else .25 * color + .75 * PALE
        look = {"id": id, "color": "#" + "".join(f"{round(v * 255):02x}" for v in color), "low": mesh.points[mesh.triangles].min(axis=(0, 1)), "high": mesh.points[mesh.triangles].max(axis=(0, 1)), "mesh": mesh}
        shown.append(look | ({"shine": parts[id]["shine"]} if new else {"ink": LINE}))
    for id, piece, _ in _pieces(step["there"], count):
        add(id, piece, (), False)
    for id, piece, move in _pieces(step["new"], count):
        add(id, piece, move, True)
    main = set(step["ids"])
    for id, piece, *move in step["new"]:
        if id in main:
            middle = (of[id, piece].low + of[id, piece].high) / 2
            paths.append(np.hstack([middle + move, middle]))
    way = np.array(step["way"])
    views = [((x, y, -.95 if way[2] < -.5 else .95), (0, 0, 1)) for x, y in CORNERS if abs(way[2]) > .5 or np.dot(way[:2], (x, y)) > 0]  # on the side that the new parts come from
    draw(shown, file, views=views, size=size, paths=np.array(paths).reshape(-1, 6), named=main, letters=23)


def _trimmed(file: Path):
    """The picture without most of what is empty above and below."""
    from PIL import Image
    image = Image.open(file).convert("RGB")
    used = np.flatnonzero((np.abs(np.asarray(image).astype(int) - image.getpixel((0, 0))).max(axis=2) > 8).any(axis=1))
    if not len(used):
        return image
    middle, high = (used[0] + used[-1]) / 2, max(used[-1] - used[0] + 60, .72 * image.height)
    top = int(np.clip(middle - high / 2, 0, max(image.height - high, 0)))
    return image.crop((0, top, image.width, min(int(top + high), image.height)))


def _table(rows: list[tuple], heads: tuple) -> str:
    return "<table><tr>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr>" + "".join("<tr>" + "".join(f'<td class="{c}">{escape(str(v))}</td>' if c else f"<td>{escape(str(v))}</td>" for c, v in row) + "</tr>" for row in rows) + "</table>"


def page(title: str, report: dict, steps: list[dict], pictures: list[Path], said: dict) -> str:
    """The whole guide as one HTML page."""
    parts = report["parts"]
    far = [max(p["high"][i] for p in parts) - min(p["low"][i] for p in parts) for i in range(3)]
    buy, make = shopping(report), making(report)
    out = [f"<h1>{escape(title)}</h1><p class=\"about\">{' x '.join(f'{v:.0f}' for v in far)} mm, {rough(sum(p['mass'] for p in parts) / 1000)} kg, {sum(m['count'] for m in make)} parts to make and {sum(b['count'] for b in buy)} to buy</p>"]
    if buy:
        out.append("<h2>To buy</h2>" + _table([(("n", f"{b['count']} x"), ("", b["what"]), ("ids", ", ".join(b["parts"]))) for b in buy], ("", "What", "In the design")))
    if make:
        out.append("<h2>To make</h2>" + _table([(("n", f"{m['count']} x"), ("", m["id"]), ("", m["material"]), ("n", " x ".join(f"{v:g}" for v in m["size"]) + " mm"), ("n", f"{m['mass']:g} g")) for m in make], ("", "Part", "Material", "Size", "Weight")))
    if said["tools"]:
        out.append("<h2>Tools</h2><p>" + escape(", ".join(said["tools"])) + "</p>")
    if steps:
        out.append("<h2>Steps</h2><p class=\"about\">This order was worked out from the shapes of the parts. Nobody has built it yet.</p>" + (f"<p>{_words(said['first'])}</p>" if said["first"] else "") + '<ol class="steps">')
        for step, file in zip(steps, pictures):
            data = io.BytesIO()
            _trimmed(file).save(data, "JPEG", quality=86, optimize=True)
            words = "".join(f'<p{" class=wrong" if step["wrong"] and ("NO WAY" in w or "narrow edge" in w) else ""}>{_words(w)}</p>' for w in step["say"])
            out.append(f'<li><img alt="Step {step["n"]}" src="data:image/jpeg;base64,{base64.b64encode(data.getvalue()).decode()}"><div><h3>{step["n"]}{" <span>on the bench</span>" if step["bench"] else ""}</h3>{words}</div></li>')
        out.append("</ol>" + (f"<p>{_words(said['last'])}</p>" if said["last"] else ""))
    return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{escape(title)}</title><style>{STYLE}</style></head><body>{"".join(out)}</body></html>'
