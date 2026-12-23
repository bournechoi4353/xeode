"""Motors at the sizes of their data sheets, with the holes, the pilot and the screws that hold them."""
from __future__ import annotations

import math

import build123d as bd

from . import hardware, threads
from .design import Part, fasten, join, known, note, part
from .errors import DesignError
from .shafts import opening, shaft, widest
from .shapes import OTHER, UP, At, Shape, box, called, cylinder, points, revolved, rim, slot, spot, together
from .stock import find
from .threads import thread

DARK = "#3b4048"
HEAVY = 3.2  # g/cm3; small motors are about this dense, for those whose sheet gives no weight
SPARE = .25  # mm that a screw stays short of the bottom of its hole
INSIDE = 5  # mm of the shaft that are drawn inside the motor
KEYS = ("name", "like", "d", "w", "h", "length", "shaft", "reach", "pilot", "holes", "thread", "depth", "flange", "mass")


def _known(kind) -> tuple[str, dict]:
    """The data of a motor in the list, or of one that is described: {"name": ..., "d": 36, ...}, perhaps {"like": "CIM", "depth": 8}."""
    if not isinstance(kind, dict):
        return find("motors", kind)
    if odd := set(kind) - set(KEYS):
        raise DesignError(f"a motor has no {', '.join(sorted(map(str, odd)))}", f"it takes {', '.join(KEYS)}")
    name, row = find("motors", kind["like"]) if "like" in kind else (kind.get("name", "motor"), {"buy": kind.get("name", "motor")})
    own = {k: v for k, v in kind.items() if k not in ("like", "d", "w", "h")}
    row = row | own | {"missing": [m for m in row.get("missing", ()) if m not in own]}
    if body := {k: kind[k] for k in ("d", "w", "h") if k in kind}:
        row["body"] = body
    if "name" in kind:
        name = row["buy"] = kind["name"]
    if lost := [k for k in ("body", "length") if k not in row]:
        raise DesignError(f"{name} needs {' and '.join('d or w' if k == 'body' else k for k in lost)}", "in mm, from its data sheet or measured")
    return name, row


def _places(holes) -> list[tuple[float, float]]:
    """Where a motor's holes are, seen along its shaft with the shaft at (0, 0)."""
    if not isinstance(holes, dict):
        return [tuple(p) for p in holes or ()]
    turned = holes.get("turned", 0)
    if "square" in holes:
        s = holes["square"] / 2
        return [(s, s), (-s, s), (-s, -s), (s, -s)]
    if "across" in holes:
        r, angles = holes["across"] / 2, (0, 180)
    elif "circle" in holes:
        r, angles = holes["circle"] / 2, holes.get("angles") or [360 * i / holes.get("count", 4) for i in range(holes.get("count", 4))]
    else:
        raise DesignError(f"holes={holes!r}", 'use {"circle": 28, "count": 4}, {"square": 31}, {"across": 17.5} or a list of (x, y)')
    return [(r * math.cos(math.radians(a + turned)), r * math.sin(math.radians(a + turned))) for a in angles]


def _some(places: list[tuple], count: int | None) -> list[tuple]:
    """The holes to use: as many as asked, spread evenly around the shaft if the motor allows it."""
    count = min(4, len(places)) if count is None else count
    if count > len(places):
        raise DesignError(f"this motor has only {len(places)} holes")
    if count in (0, len(places)):
        return places[:count]
    angle = [math.degrees(math.atan2(y, x)) % 360 for x, y in places]
    for start in angle:
        found = [min(range(len(places)), key=lambda i: abs((angle[i] - start - 360 * k / count + 180) % 360 - 180)) for k in range(count)]
        if len(set(found)) == count and all(abs((angle[i] - start - 360 * k / count + 180) % 360 - 180) < 1 for k, i in enumerate(found)):
            return [places[i] for i in found]
    return places[::max(1, len(places) // count)][:count]


def _body(row: dict, places: list[tuple], used: list[tuple]) -> Shape:
    """What a motor looks like without its shaft: its face on Z=0, with the shaft to come out of it downwards."""
    size, long, aside = row["body"], row["length"], row.get("aside", 0)
    t = row.get("thread") in threads.THREADS and thread(row["thread"])
    flange = row.get("flange")
    if "d" in size:
        r, edge = size["d"] / 2, min(1.0, size["d"] * .02)
        cap = max(3.0, .16 * long)
        line = [(0, 0), (r - edge, 0), (r, edge), (r, cap), (r - .6, cap), (r - .6, cap + 1), (r, cap + 1), (r, long - cap - 1), (r - .6, long - cap - 1), (r - .6, long - cap), (r, long - cap), (r, long - 2 * edge), (r - 2 * edge, long), (0, long)]
        body = revolved(line if long > 3 * cap else [(0, 0), (r, 0), (r, long), (0, long)])
        if aside:
            body = body.move(y=-aside).add(box(.52 * size["d"], .61 * size["d"], .85 * long).move(y=-aside - .305 * size["d"]))
        if ears := row.get("ears"):
            body = body.add(slot(ears[0], ears[1], flange[1]).move(y=-aside))
    else:
        w, h = size["w"], size.get("h", size["w"])
        soft = .1 * min(w, h)
        front = flange[1] if flange else min(.2 * long, 10)
        block = lambda grow, tall: box(w + grow, h + grow, tall).chamfer(soft, "vertical")
        body = block(0, front).add(block(-.8, long - front - .2 * long + .02).move(z=front - .01), block(0, .2 * long).move(z=.8 * long))
        if flange:
            body = body.cut(*(cylinder(d=2.4 * flange[0], h=long).move(x, y, front) for x, y in places))
    if hollow := row.get("hollow"):
        body = body.cut(opening(hollow, long + 2, 0).move(z=-1))
    if pilot := row.get("pilot"):
        body = body.add(cylinder(d=pilot[0], h=pilot[1] + .01).move(z=-pilot[1]))
    if row.get("shaft") and row.get("reach"):
        body = body.cut(cylinder(d=widest(row["shaft"]) + .8, h=INSIDE + 60).move(z=-60 + .5))
    ends = [(x, y - aside if row.get("ears") else y) for x, y in places]
    if flange:
        spare = [p for p in ends if p not in used]
        body = body.cut(*(cylinder(d=flange[0], h=flange[1] + 2).move(x, y, -1) for x, y in spare)) if spare else body
    elif t and row.get("depth"):
        body = body.cut(*(cylinder(d=t.tap, h=row["depth"] + .01).move(x, y, -.01) for x, y in ends))
    return Shape(body.raw, {"axis": (0, 0, 0), "axis_end": (0, 0, -(row.get("reach") or 1)), "key": (1, 0, 0)})


def motor(id: str, into: Part, kind="NEMA 17", at=(0, 0), side: str = "top", turn: float = 0, screws: int | None = None, head: str = "socket", sink: bool = False,
          washers: bool | None = None) -> Part:
    """A real motor on a side of a plate, its shaft through it. Cuts the hole for its pilot and shaft, and the screw holes, and adds
    screws from the other side that are long enough to hold and short enough not to touch the bottom of the motor's holes.
    Its shaft is a part of its own, called ID_shaft, which turns: gear(...).on_shaft(motor) puts a pinion on it.

    kind: "NEO", "NEO 550", "Kraken X60", "CIM", "NEMA 14", "NEMA 17", "NEMA 23", "28BYJ-48", "N20", "775"; `xeode3d parts motor`
    lists their sizes. Any other: {"name": "...", "d": 36, "length": 50, "shaft": "6 D", "reach": 20, "pilot": (12, 2),
    "holes": {"circle": 28, "count": 4}, "thread": "M3", "depth": 4, "mass": 210}.
    turn: degrees around its shaft. screws: how many; 0 for none. sink: hide the heads in the plate."""
    into = known(into)
    name, row = _known(kind)
    missing = [m for m in row.get("missing", ()) if m in ("holes", "depth") and screws != 0 or m == "shaft"]
    if missing:
        words = {"holes": "where its screw holes are", "depth": "how deep its screw holes are", "shaft": "how thick its shaft is"}
        raise DesignError(f"no data sheet I have tells {' or '.join(words[m] for m in missing)}, for the {name}",
                          f'look it up or measure it, then use kind={{"like": "{name}", ' + ", ".join(f'"{m}": ...' for m in missing) + "}" + ("; or screws=0 to hold it in another way" if missing != ["shaft"] else ""))
    spots = points(at)
    if len(spots) != 1:
        raise DesignError("a motor goes to one place", "call motor() for each")
    aside = row.get("aside", 0) if row.get("ears") else 0
    places = _places(row.get("holes"))
    used = [(x, y - aside) for x, y in _some(places, screws)]
    if used and row.get("thread") not in threads.THREADS:
        raise DesignError(f"{row.get('thread')} screws, which the {name} takes, aren't in xeode3d's list", "use screws=0, and hold it with a clamp or bracket made for it")
    inward, place = hardware._inward(side), spot(into, side, spots[0])
    turned = bd.Location((0, 0, 0), UP[side]) * bd.Location((0, 0, 0), (0, 0, turn))
    world = lambda x, y, down=0: tuple(p + v + down * n for p, v, n in zip(place, tuple((turned * bd.Location((x, y, 0))).position), inward))
    pilot = row.get("pilot")
    wide = max(pilot[0] if pilot else 0, widest(row.get("shaft") or row.get("hollow") or .01))
    levels = {}
    for x, y in used or [(wide * .8, 0), (-wide * .8, 0), (0, wide * .8), (0, -wide * .8)]:
        if found := into.spans(world(x, y), inward):
            levels[(x, y)] = found[0]
        elif used:
            raise DesignError(f"{into.id} has no material behind a screw hole of {id}, at ({', '.join(f'{v:.1f}' for v in world(x, y))})", "make the plate larger there, or turn= the motor")
    face = min((s for s, _ in levels.values()), default=0)
    if used and max(s for s, _ in levels.values()) > face + .05:
        raise DesignError(f"the face of {id} doesn't lie flat on the {side} of {into.id}", "give it a flat place, as large as the motor")
    # the hole for the pilot and the shaft
    gap = 2 * hardware.fit("sliding")
    bore = wide + (gap if pilot and pilot[0] >= wide else 2)
    if bore > gap:
        around = [s[0] for offset in [(0, 0), *rim(bore)] if (s := into.spans(world(*offset), inward)) and s[0][0] < face + (pilot[1] if pilot else 1)]
        if around:
            into.cut(hardware._aim(threads.down(cylinder(d=bore, h=max(e for _, e in around) - face + .02)), side, place, face - .01))
    shape = _body(row, places, used)._moved(bd.Location(world(0, 0, face)) * turned)
    mass = row.get("mass")
    if mass is None:
        mass = round(shape.volume * HEAVY / 1000)
        note(f"the weight of the {name} isn't on its data sheet; {id} counts as {mass} g")
    if row.get("unsure"):
        note(row["unsure"])
    shape.meta = shape.meta | {"motor": "; ".join(filter(None, [f"{row['rpm']:g} rpm without load" if row.get("rpm") else "", row.get("torque", "")])) or "nothing is known here of its speed and torque"}
    made = part(id, shape, "steel", DARK, buy=row["buy"], mass=mass)
    made.touching.add(into.id)
    if row.get("shaft") and row.get("reach"):
        turning = Shape(shaft(row["shaft"], row["reach"] + INSIDE).raw.moved(bd.Location((0, 0, INSIDE), (180, 0, 0))), {"axis": (0, 0, 0), "axis_end": (0, 0, -row["reach"]), "key": (1, 0, 0)})
        made.rotor = part(f"{id}_shaft", turning._moved(bd.Location(world(0, 0, face)) * turned), "steel", buy=f"shaft of {id}", qty=0, mass=.02 * mass)
        join(f"{id}_spin", "hinge", made, made.rotor, world(0, 0, face), inward, (0, 360))
    if not used:
        fasten(into, made)
        return made
    t = thread(row["thread"])
    ends = [At(world(x, y)) for x, y in used]
    if row.get("flange"):
        hardware.screws(f"{id}_screws", made, into, t, ends, side, None, head, washers=bool(washers))
        return made
    if head not in t.heads:
        raise DesignError(f"no {head} head for {t.name}", 'use head="socket"')
    wide, high, _ = t.heads[head]
    thick = {round(levels[p][1] - face, 2) for p in used}
    if max(thick) - min(thick) > .05:
        raise DesignError(f"{into.id} is {min(thick):g} to {max(thick):g} mm thick behind the screw holes of {id}", "make it equally thick there")
    thick, depth = max(thick), row["depth"]
    recess = high if sink and head != "flat" else 0
    if (sink or head == "flat") and thick - high < .8:
        raise DesignError(f"{into.id} is {thick:g} mm thick, too thin to sink a {t.name} {head} head ({high:g} mm)", 'leave sink out, or use head="button"')
    rings = (0, 1, 2) if washers is None and not recess and head != "flat" else (1, 2) if washers else (0,)
    least, most = min(.75 * t.d, .7 * depth), depth - SPARE
    fits = [(n - thick + recess - k * t.washer[2], -k, n) for k in rings for n in t.lengths if n <= (t.most if head == "button" else math.inf)]
    good = sorted((thick + reach - most, thick + reach - least) for reach, _, _ in fits)  # how thick the plate may be for each of them
    fits = [f for f in fits if least <= f[0] <= most]
    if not fits:
        floor = high + .8 if recess or head == "flat" else 1.5
        near = sorted((r for r in good if r[1] > floor + .1), key=lambda r: min(abs(thick - r[0]), abs(thick - r[1])))[:2]
        ways = " or ".join(f"{math.ceil(10 * max(a, floor)) / 10:g} to {math.floor(10 * b) / 10:g}" for a, b in sorted(near))
        raise DesignError(f"through the {thick:g} mm of {into.id}, no {t.name} screw that is sold goes 0.75 to 1 times its thickness into the {name}, whose holes are {depth:g} mm deep",
                          f"make {into.id} {ways} mm thick there" + (", or leave sink out, so that washers can make up for it" if recess else ""))
    enough = [f for f in fits if f[0] >= t.d]
    reach, k, long = max(enough, key=lambda f: (f[1], f[0])) if enough else max(fits)
    k, other = -k, OTHER[side]
    far = lambda p, up=0: tuple(v + (thick - recess + up) * n for v, n in zip(p, inward))
    bases = [world(x, y, face) for x, y in used]
    into.cut(*(hardware._aim(threads.down(cylinder(d=t.hole, h=thick + .02)), side, b, -.01) for b in bases))
    if recess:
        into.cut(*(hardware._aim(threads.down(cylinder(d=wide * 1.08 + .3, h=recess + .02)), other, far(b, recess), -.01) for b in bases))
    if head == "flat":
        gap = 2 * hardware.fit("snug")
        into.cut(*(hardware._aim(threads._turned([(0, -(wide + gap) / 2 / math.tan(math.radians(t.angle / 2))), ((wide + gap) / 2, 0), (0, 0)]), other, far(b)) for b in bases))
    one = threads.screw(t, head, long)
    lift = k * t.washer[2]
    bolts = part(f"{id}_screws", together([hardware._aim(one, other, far(b, lift)) for b in bases]), "steel", buy=t.named(head, long), qty=len(bases))
    bolts.touching |= {made.id, into.id}
    bolts.bites = [hardware._aim(hardware.bite(t.tap, t.d, reach), other, b) for b in bases]
    by = [bolts.id]
    if k:
        flat = [hardware._aim(threads.washer(t), other, far(b, (i + 1) * t.washer[2])) for b in bases for i in range(k)]
        ring = part(f"{id}_washers", together(flat), "steel", buy=t.named("washer"), qty=len(flat))
        ring.touching |= {into.id, bolts.id}
        by.append(ring.id)
    fasten(into, made, by=by)
    return made
