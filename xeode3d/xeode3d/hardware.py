"""Things you buy or that make parts fit together. Each cuts its own holes and adds itself to the shopping list."""
from __future__ import annotations

import math

import build123d as bd

from . import design, threads
from .design import Part, fasten, join, kind_of, known, note, part
from .errors import DesignError
from .fits import GAPS
from .holes import open_between, through as passing
from .materials import material
from .shapes import OTHER, SIDES, UP, At, Shape, box, called, cylinder, points, positive, prism, rim, side_of, spot, together, tube
from .stock import find
from .threads import down, thread

HOLDS = ("insert", "thread", "nut", "locknut")
THREADED = {"ALUMINUM": (1.5, 1.0), "BRASS": (1.5, 1.0), "BRONZE": (1.5, 1.0), "STEEL": (1.0, .8), "STAINLESS": (1.2, .8), "TITANIUM": (1.2, .8)}  # how far a screw should reach into such a thread, and the least, in screw diameters
SHEETS = ("ACRYLIC", "PLYWOOD", "MDF", "WOOD", "CARBON", "HDPE", "RUBBER", "URETHANE")  # these hold no thread and no insert well
FILLED = .68  # of a solid ring: what a ball bearing weighs, with its grooves and the room between its balls
STRAIN = {"PLA": 2, "PETG": 3, "ABS": 3, "ASA": 3, "PA": 4, "PC": 3, "TPU": 20, "RESIN": 1.5}  # percent a clip may bend; rough


def fit(kind: str = "sliding") -> float:
    """The gap to leave on each side: press, snug, sliding or loose. Follows "process" in design.json."""
    process = design.current.settings.get("process", "fdm")
    if process not in GAPS:
        raise DesignError(f"unknown process {process!r} in design.json", f"use one of {', '.join(GAPS)}")
    if kind not in GAPS[process]:
        raise DesignError(f"unknown fit {kind!r}", "use press, snug, sliding or loose")
    return GAPS[process][kind]


def _inward(side: str) -> tuple:
    axis, sign = side_of(side)
    return tuple(-sign if i == axis else 0 for i in range(3))


def _aim(shape: Shape, side: str, place, depth: float = 0) -> Shape:
    """Point a shape's -Z into a side, with its Z=0 this deep below `place`."""
    inward = _inward(side)
    return shape._moved(bd.Location((0, 0, 0), UP[side])).move(*(p + depth * n for p, n in zip(place, inward)))


def bite(inner: float, outer: float, long: float) -> Shape:
    """Where a thread or a knurl cuts into the wall of its hole: from the one diameter to the other, and a little beyond. Hangs below Z=0."""
    return tube(od=outer + .1, id=inner - .05, h=long + .2).move(z=-long - .1)


class _Way:
    """The line of one screw: where it goes through the first parts, and where the last one begins and ends. In mm from the side.

    A part may have a hole there already. Then the material around it counts, and the screw takes that hole."""

    def __init__(self, stack: list[Part], into: Part, side: str, at, across: bool, posts: bool, where: str, t):
        self.place, self.where, inward = spot(stack[0], side, at), where, _inward(side)
        spans, had = zip(*(passing(p, self.place, inward) for p in stack))
        for p, found in zip(stack, spans):
            if not found:
                raise DesignError(f"{p.id} has no material {where}", "move the screw, or check which side it goes in from")
        self.top = spans[0][0][0]
        inside, self.hole = passing(into, self.place, inward)
        below = [s for s in inside if s[1] > max(found[0][1] for found in spans) + .01]
        if not below:
            raise DesignError(f"{into.id} isn't behind {stack[-1].id} {where}")
        self.start, self.end = below[0][0], below[-1 if across else 0][1]
        self.closed = len(below) > 1 and not across
        layers = sorted((s, e, p) for p, found in enumerate(spans) for s, e in found if s < self.start + .01)
        reached, last = layers[0][1], layers[0][2]
        for s, e, p in layers[1:]:
            if s - reached > .5 and p != last:
                raise DesignError(f"there are {s - reached:.1f} mm of air between {stack[last].id} and {stack[p].id} {where}", "put a spacer there and name it in `through`, or move them together")
            reached, last = max(reached, e), p if e >= reached else last
        self.under = reached  # where what it goes through ends
        self.air = self.start - self.under
        if self.air > .5 and not posts:
            raise DesignError(f"{into.id} is {self.air:.1f} mm below {stack[-1].id} {where}, so the screw would hang in the air", "add posts=True, or move the screws over solid material")
        if self.air > .5:
            self.start = self.under
        self.thick, self.room = self.under - self.top, self.end - self.start
        ready = lambda p, d, low, high: d > t.d + .02 and open_between(p, self.place, inward, low, high)
        self.ready = [ready(p, d, self.top, self.under) for p, d in zip(stack, had)]  # no need to drill these
        self.hole = self.hole if self.hole and open_between(into, self.place, inward, self.start, min(self.end, self.start + t.d)) else 0.0
        self.drilled = ready(into, self.hole, self.start, self.end)
        self.mouth = had[0]


def _held(into: Part, t, ways: list[_Way], hold, across: bool) -> str:
    """What suits the material that the screws go into, when nobody says."""
    kind = kind_of(into.material)
    wide = max((w.hole for w in ways), default=0)  # of a hole that is there already
    if wide and hold in ("thread", "insert") and wide > (t.tap if hold == "thread" else t.insert[0] if t.insert else 0) + .15:
        raise DesignError(f"{into.id} already has a {wide:g} mm hole there, too wide for {'a ' + t.name + ' thread' if hold == 'thread' else 'this insert'}", "leave hold out for a lock nut behind it" + (", or add across=True to go through both walls" if ways[0].closed else ""))
    if across:
        if hold not in (None, "locknut"):
            raise DesignError(f"hold={hold!r} with across=True", "a screw through both walls takes a nut outside; leave hold out")
        return "locknut"
    if hold is not None:
        if hold not in HOLDS:
            raise DesignError(f"hold={hold!r}", f'use {", ".join(HOLDS)}, or leave it out')
        if hold == "insert" and not t.insert:
            raise DesignError(f"no heat-set insert is known here for {t.name}", 'use hold="nut" or "locknut", or an M size')
        return hold
    if wide > t.tap + .15 and not (t.insert and abs(wide - t.insert[0]) < .15 and kind not in THREADED):
        return "locknut"
    if kind in THREADED:
        return "thread" if min(w.room for w in ways) >= .97 * THREADED[kind][1] * t.d else "locknut"
    if kind == "POM":  # it is turned and milled, and takes a thread well
        return "thread" if min(w.room for w in ways) >= 1.5 * t.d else "locknut"
    return "locknut" if kind in SHEETS or not t.insert else "insert"


def _reach(t, hold: str, into: Part, room: float, washers: bool) -> tuple[float, float, float]:
    """How far the tip should come into the last part, the least that will do, and the most that is good."""
    metal = THREADED.get(kind_of(into.material))
    if hold == "insert":
        want = t.insert[2] * .8
    elif hold == "nut":
        want = room - .3
    elif hold == "locknut":
        want = room + t.locknut[1] + (t.washer[2] if washers else 0) + .3
    elif metal:
        least = metal[1] * t.d
        want = metal[0] * t.d
        return (min(want, room), min(least, room) - .05, room if room < want + .5 * t.d + .8 else math.inf)
    else:
        want = t.d * 2
    return want, want - .5, math.inf


def _length(t, head: str, needs: list[tuple], length) -> float:
    """The screw to buy. needs: for each place, how much of it is outside the last part, and _reach."""
    sold = [n for n in t.lengths if head != "button" or n <= t.most]
    grip, (want, least, most) = max(needs, key=lambda n: n[0] + n[1][0])
    if length is None:
        fits = [n for n in sold if n - grip >= want - .05]
        close = [n for n in sold if least <= n - grip <= most]  # through a thin threaded part, rather a little short than sticking out
        if most < math.inf and close:
            return close[-1]
        if not fits:
            raise DesignError(f"no {t.name} {head} head screw is long enough for {grip + want:.0f} mm", 'use a larger size' + (', or head="socket"' if head == "button" else ""))
        return fits[0]
    if length - grip < least - .01:
        raise DesignError(f"a {t.long(length)}{'' if t.inch else ' mm'} screw reaches only {length - grip:.1f} mm in", f"use length={math.ceil(grip + want)} or leave it out")
    return length


def screws(id: str, through, into: Part, size: str = "M3", at=(0, 0), side: str = "top", hold: str | None = None, head: str = "socket", sink: bool = False,
           posts: bool = False, length: float | None = None, washers: bool = False, across: bool = False) -> Part:
    """Fasten parts together. Cuts every hole and picks the screw length.

    through: a part, or several in the order the screw passes them. into: the part that holds it. size: "M3", "10-32" or "1/4-20".
    at: points from the middle of `side` of the first part, for example corners(lid, 6), or a part whose axis they lie on, or
    holes that are there already, which the screws then use: rail.holes("top", "10-32", under=lid, count=4).
    hold: "insert" (heat-set), "thread" (cut into the part), "nut" (pocket on its far side) or "locknut" (outside, on its
    far side). Left out, it follows the material: an insert in printed parts, a thread in metal that is thick enough, else a lock nut.
    sink: hide the heads. washers: under the heads, and under lock nuts. posts: grow posts inside a hollow `into`.
    across: through both walls of a hollow `into`, such as a tube."""
    stack = [known(p) for p in (through if isinstance(through, (list, tuple)) else [through])]
    first, into, t = stack[0], known(into), thread(size)
    if head not in threads.HEADS or head not in t.heads:
        raise DesignError(f"no {head} head for {t.name}", "use socket, button or flat" if head not in threads.HEADS else 'use head="socket"')
    wide, high, _ = t.heads[head]
    ways = [_Way(stack, into, side, at_, across, posts, called(at_), t) for at_ in points(at)]
    hold = _held(into, t, ways, hold, across)
    for w in ways:
        if w.mouth > (t.washer[1] if washers else wide) - .6:
            raise DesignError(f"{first.id} has a {w.mouth:g} mm hole {w.where}, too wide for the head of a {t.name} screw", "use a larger size" + ("" if washers else ", or washers=True"))
    recess, raised = high if sink and head != "flat" else 0, t.washer[2] if washers and head != "flat" and not sink else 0
    for w in ways:
        if w.thick - (high if sink or head == "flat" else 0) < .8 and (sink or head == "flat"):
            raise DesignError(f"{first.id} is {w.thick:.1f} mm thick {w.where}, too thin to sink a {t.name} {head} head ({high:g} mm)",
                              f"make it at least {high + 1.2:.1f} mm" + (", or sink=False" if sink and head != "flat" else ', or head="button"' if head == "flat" else ""))
    needs = [(w.thick - recess + raised, _reach(t, hold, into, w.room, washers)) for w in ways]
    chosen = _length(t, head, needs, length)
    one = threads.screw(t, head, chosen)
    cuts, sunk, cuts_into, grown, bodies, held, rings, bites = [], [], [], [], [], [], [], []
    for w, (grip, (want, least, most)) in zip(ways, needs):
        aim = lambda shape, depth: _aim(shape, side, w.place, depth)
        tip, metal = chosen - grip, kind_of(into.material) in THREADED
        if tip < least - .01:
            raise DesignError(f"a {t.long(chosen)}{'' if t.inch else ' mm'} screw reaches only {tip:.1f} mm into {into.id} {w.where}", f"use length={math.ceil(grip + want)}, or make what it goes through equally thick everywhere")
        if w.air > .5:
            post = (t.insert[0] if hold == "insert" else t.d) + (4 if t.d <= 3 else 5)
            grown.append(aim(down(cylinder(d=post, h=w.air + .2)), w.under))
        if hold in ("insert", "thread"):
            bore, blind = (t.insert[0] if hold == "insert" else t.tap), max(tip + (.5 * t.d if metal else 1), t.insert[2] + .5 if hold == "insert" else 0)
            if metal and w.room < blind + .8:
                blind = w.room + .01  # a thread right through
            elif w.room < blind + .6:
                raise DesignError(f"{into.id} is {w.room:.1f} mm deep {w.where}, but {t.name} needs {blind + .6:.1f} mm", 'use hold="nut", a smaller size, or thicker material')
            cuts_into.append(aim(down(cylinder(d=bore, h=blind + .01)), w.start - .01))
            bites.append(aim(bite(*t.insert) if hold == "insert" else bite(t.tap, t.d, tip), w.start))
        elif not w.drilled:
            cuts_into.append(aim(down(cylinder(d=t.hole, h=w.room + .02)), w.start - .01))
        if hold == "insert":
            held.append(aim(threads.heat_set(t), w.start + .05))
        elif hold == "nut":
            pocket = t.nut[1] + .3
            if w.room < pocket + 1.2:
                raise DesignError(f"{into.id} is {w.room:.1f} mm thick {w.where}, too thin for a {t.name} nut pocket", f'make it at least {pocket + 1.2:.1f} mm, or use hold="locknut" for a nut outside')
            cuts_into.append(aim(down(prism(6, t.nut[0] + 2 * fit("snug"), pocket + .01)), w.end - pocket))
            held.append(aim(threads.nut(t), w.end - pocket + .01))
        elif hold == "locknut":
            if washers:
                rings.append(aim(threads.washer(t), w.end))
            held.append(aim(threads.nut(t, lock=True), w.end + (t.washer[2] if washers else 0)))
        cuts.append(aim(down(cylinder(d=t.hole, h=w.thick + .02)), w.top - .01))
        if recess:
            sunk.append(aim(down(cylinder(d=max(wide * 1.08 + .3, wide + 2 * fit("sliding")), h=recess + .01)), w.top - .01))
        if head == "flat":
            gap, slope = 2 * fit("snug"), math.tan(math.radians(t.angle / 2))
            sunk.append(aim(threads._turned([(0, -(wide + gap) / 2 / slope), ((wide + gap) / 2, 0), (0, 0)]), w.top))
        if raised:
            rings.append(aim(threads.washer(t), w.top - raised))
        bodies.append(aim(one, w.top + recess - raised))
    if hold == "locknut" and any(w.closed for w in ways):
        note(f"the nuts of {id} sit inside {into.id}, where a wrench may not reach them; across=True goes through both of its walls")
    if grown:
        into.add(*grown)
    into.cut(*cuts_into)
    for i, p in enumerate(stack):
        p.cut(*(c for c, w in zip(cuts, ways) if not w.ready[i]), *(sunk if p is first else []))
    n = len(bodies)
    made = part(id, together(bodies), "steel", buy=t.named(head, chosen), qty=n)
    made.touching |= {into.id}
    more = []
    if hold == "thread":
        made.bites = bites
    if held:
        what = f"{t.name} heat-set insert, {t.insert[2]:g} mm long, for a {t.insert[0]:g} mm hole" if hold == "insert" else t.named(hold)
        more.append(part(f"{id}_{'inserts' if hold == 'insert' else 'nuts'}", together(held), "brass" if hold == "insert" else "steel", buy=what, qty=n))
    if rings:
        more.append(part(f"{id}_washers", together(rings), "steel", buy=t.named("washer"), qty=len(rings)))
    fasten(*stack, into, by=[made.id, *(m.id for m in more if hold == "locknut")])
    for extra in more:
        extra.touching |= {into.id, made.id}
        extra.bites = bites if hold == "insert" and extra is more[0] else []
        if hold != "locknut":
            fasten(into, extra)
    return made


def standoffs(id: str, a: Part, b: Part, size: str = "M3", at=(0, 0), side: str = "top", d: float | None = None, head: str = "socket", sink: bool = False) -> Part:
    """Posts between two plates, with a thread in both ends and a screw through each plate. They stand on `side` of a and
    reach to b. at: as for screws. d: how thick they are; twice the screw, unless you say otherwise."""
    a, b, t = known(a), known(b), thread(size)
    d = d or (12.7 if t.name == "1/4-20" else 9.525 if t.inch and t.d > 4 else 6.35 if t.inch else 2 * t.d)
    if d < t.d + 2:
        raise DesignError(f"a {d:g} mm post is too thin for {t.name}", f"use at least {t.d + 2:g}")
    away, places, far = _inward(OTHER[side]), [], []
    for at_ in points(at):
        place = spot(a, side, at_)
        found = [s for s in passing(b, place, away)[0] if s[0] > -.01]
        if not found:
            raise DesignError(f"{b.id} isn't above {a.id} {called(at_)}", f"check that it is on the {side} of {a.id}, with material there")
        places.append(place)
        far.append(found[0][0])
    long = far[0]
    if max(far) - min(far) > .01:
        raise DesignError(f"the posts would be {min(far):.1f} to {max(far):.1f} mm long", "standoffs need two parallel plates; make a group for each length")
    if long < 2 * t.d + 1:
        raise DesignError(f"only {long:.1f} mm between {a.id} and {b.id}, too short for a thread at both ends", "use screws(...) with a spacer instead")
    posts = together([_aim(cylinder(d=d, h=long), side, p) for p in places])
    made = part(id, posts, "aluminum", buy=f"{t.name} standoff with a thread in both ends, {d:g} mm round aluminium, {long:g} mm long (or cut from bar)", qty=len(places))
    for end, plate_, way in (("a", a, OTHER[side]), ("b", b, side)):
        screws(f"{id}_{end}", plate_, made, t, [At(p) for p in places], way, "thread", head, sink)
    return made


def _surfaces(into: Part, side: str, at, d: float) -> list[tuple[tuple, float]]:
    """Each place on a side, and how far behind that side the surface is there."""
    return [(place, into.shape._under(side, place, rim(d))) for place in (spot(into, side, p) for p in points(at))]


def insert(id: str, into: Part, size: str = "M3", at=(0, 0), side: str = "top") -> Part:
    """Heat-set inserts on their own, for something screwed on later."""
    into, t = known(into), thread(size)
    if not t.insert:
        raise DesignError(f"no heat-set insert is known here for {t.name}", "use an M size")
    bore, _, deep = t.insert
    places = _surfaces(into, side, at, bore)
    into.shape = into.shape.hole(bore, side, at, depth=deep + 1)
    made = part(id, together([_aim(threads.heat_set(t), side, *p) for p in places]), "brass", buy=f"{t.name} heat-set insert, {deep:g} mm long, for a {bore:g} mm hole", qty=len(places))
    made.touching.add(into.id)
    made.bites = [_aim(bite(*t.insert), side, *p) for p in places]
    fasten(into, made)
    return made


def nut_trap(into: Part, size: str = "M3", at=(0, 0), side: str = "bottom") -> None:
    """A hex pocket for a nut, with a clearance hole all the way through."""
    into, t = known(into), thread(size)
    places = _surfaces(into, side, at, t.hole)
    into.shape = into.shape.hole(t.hole, side, at).cut(*(_aim(down(prism(6, t.nut[0] + 2 * fit("snug"), t.nut[1] + .31)), side, p, under - .01) for p, under in places))


def bearing(id: str, into: Part, size: str = "608", at=(0, 0), side: str = "top", lip: bool = True) -> Part:
    """Press a ball bearing into a side. size: "608", "6805", "R8", "FR8", "KA030XP0" or (bore, outside, width).

    A smaller hole behind it leaves a lip, so that it can't fall through. lip=False goes right through, for a thin plate; then
    something else has to keep it in place. A flanged one, such as FR8, goes through and rests on its flange."""
    into = known(into)
    if isinstance(size, (tuple, list)):
        (bore, outside, width), flange, what, row = size, None, "ball bearing", {}
        positive(bore=bore, outside=outside - bore, width=width)
        named = f"{bore:g} x {outside:g} x {width:g} mm {what}"
    else:
        name, row = find("bearings", size)
        (bore, outside, width), flange, what = row["size"], row.get("flange"), row.get("what", "flanged ball bearing" if row.get("flange") else "ball bearing")
        named = f"{name} {what}, {bore:g} x {outside:g} x {width:g} mm"
        if row.get("open") and lip and not flange:
            named += f" (shielded; the open kind is only {row['open']:g} mm wide)"
    axis, _ = side_of(side)
    lip, ledge = lip and not flange, min(1.5, .3 * (outside - bore))
    if lip and into.size[axis] < width + 1:
        raise DesignError(f"{into.id} is {into.size[axis]:.1f} mm thick, too thin to hold a {width:g} mm wide bearing behind a lip",
                          f"make it at least {width + 1.5:g} mm, or use lip=False, or a flanged one")
    places = _surfaces(into, side, at, outside - 2 * ledge if lip else outside)
    seat = outside + 2 * fit("press")
    into.shape = into.shape.hole(outside - 2 * ledge, side, at, counterbore=(seat, width)) if lip else into.shape.hole(seat, side, at)
    ring = min(1.0, .12 * width)
    groove = tube(od=outside - .3 * (outside - bore), id=bore + .3 * (outside - bore), h=ring)
    body = tube(od=outside, id=bore, h=width).cut(groove.move(z=-.01), groove.move(z=width - ring + .01))
    if flange:
        body = body.add(tube(od=flange[0], id=outside - .4 * (outside - bore), h=flange[1]).move(z=width - flange[1]))
        places = [(place, under - flange[1]) for place, under in places]
    bodies = [_aim(down(body), side, *p) for p in places]
    whole = together(bodies)
    whole.meta = {"kind": "bearing", "bearing": {"static": row.get("static")}}
    if len(bodies) == 1:
        whole = whole.with_anchor("axis", bodies[0].center).with_anchor("axis_end", tuple(c - n * width / 2 for c, n in zip(bodies[0].center, _inward(side))))
    ring_of = lambda out, inside, long: math.pi / 4 * (out ** 2 - inside ** 2) * long
    solid = FILLED * ring_of(outside, bore, width) + (ring_of(flange[0], outside, flange[1]) if flange else 0)
    made = part(id, whole, "steel", buy=named, qty=len(bodies), mass=round(len(bodies) * solid * material("steel").density / 1000, 2))
    made.touching.add(into.id)
    fasten(into, made)
    return made


# -- joints that make their own geometry ------------------------------------

TURN = {"back": 0, "left": 90, "front": 180, "right": -90}


def _edge(side: str, along: float, face: float, z: float):
    """Move from an edge's own frame (X along it, Y outward, Z up) into place."""
    if side not in TURN:
        raise DesignError(f"edge {side!r}", "use back, front, left or right")
    axis, sign = SIDES[side]
    place = (along, face, z) if axis == 1 else (face, along, z)
    return bd.Location(place, (0, 0, TURN[side]))


def _shared(a: Part, b: Part, side: str) -> tuple[float, float, float]:
    """Middle and length of the edge two stacked parts share, and how far out its face is."""
    axis, sign = side_of(side)
    if axis == 2:
        raise DesignError(f"edge {side!r}", "use back, front, left or right")
    if abs(b.bottom - a.top) > .5:
        raise DesignError(f"{b.id} must sit on {a.id}, but there is {b.bottom - a.top:.1f} mm between them", f"place it with .on_top_of({a.id})")
    i = 1 - axis
    low, high = max(a.bounds[0][i], b.bounds[0][i]), min(a.bounds[1][i], b.bounds[1][i])
    faces = a.bounds[sign > 0][axis], b.bounds[sign > 0][axis]
    if high - low < 8:
        raise DesignError(f"{a.id} and {b.id} share only {max(high - low, 0):.1f} mm along the {side} edge")
    if abs(faces[0] - faces[1]) > .3:
        raise DesignError(f"the {side} faces of {a.id} and {b.id} are {abs(faces[0] - faces[1]):.1f} mm apart", f'line them up with .flush({a.id}, "{side}")')
    return (low + high) / 2, high - low, max(faces, key=lambda f: f * sign)


def _slab(outline, width: float) -> Shape:
    """Extrude a (Y, Z) outline along X, centred."""
    face = bd.make_face(bd.Polyline(*[(0, y, z) for y, z in outline], close=True))
    solid = bd.extrude(face, width, dir=(1, 0, 0))
    return Shape(solid.moved(bd.Location((-width / 2, 0, 0))))


def hinge(id: str, base: Part, lid: Part, edge: str = "back", range_deg=(0, 110), clearance: float | None = None,
          pin: float | None = None, width: float | None = None) -> Part:
    """Knuckles along the edge where `lid` sits on `base`, and a steel pin. Positive angles open the lid."""
    base, lid = known(base), known(lid)
    middle, shared, face = _shared(base, lid, edge)
    gap = fit("sliding") if clearance is None else clearance
    positive(clearance=gap)
    pin = pin or (2 if min(base.height, lid.height) < 4 else 3)
    r = pin / 2 + gap / 2 + 1.4
    out, width = r + gap, min(width or shared * .8, shared)
    count = min(11, max(3, 2 * round(width / 40) + 1))
    each = (width - gap * (count - 1)) / count
    if each < 3:
        raise DesignError(f"a {width:.0f} mm hinge is too short", "use a longer edge")
    if r > base.height:
        raise DesignError(f"{base.id} is {base.height:.1f} mm high, too thin for this hinge", f"make it at least {r:.1f} mm, or use a smaller pin")
    if range_deg[1] > 180 or range_deg[0] < 0:
        raise DesignError(f"this hinge opens from 0 to 180 degrees, not {tuple(range_deg)}")
    low, up = -min(base.height, r + out + .2), min(r, lid.height)
    slope = out - max(0, (r + out + .2) - base.height)  # how far out the sloped underside starts if it is cut off
    under = [(-.2, 0), (out, 0), (out, -r), (-.2, low)] if low > -base.height else [(-.2, 0), (out, 0), (out, -r), (max(-.2, out - (base.height - r)), low), (-.2, low)]
    place = _edge(edge, middle, face, base.top)
    axle = lambda d, length: Shape(cylinder(d=d, h=length).raw.moved(bd.Location((-length / 2, out, 0), (0, 90, 0))))
    new = {base: [], lid: []}
    for i in range(count):
        x = -width / 2 + each / 2 + i * (each + gap)
        web = _slab(under, each) if i % 2 == 0 else _slab([(-.2, 0), (out, 0), (out, up), (-.2, up)], each)
        new[base if i % 2 == 0 else lid].append(axle(2 * r, each).add(web).move(x=x)._moved(place))
    bore = axle(pin + gap, width + 2)._moved(place)
    for p, knuckles in new.items():
        p.add(*knuckles).cut(bore)
    made = part(f"{id}_pin", axle(pin, width)._moved(place), "steel", buy=f"{pin:g} mm steel rod, {width:.0f} mm long")
    made.touching |= {base.id, lid.id}
    fasten(base, made)
    origin = tuple((place * bd.Location((0, out, 0))).position)
    turn = math.radians(TURN[edge])
    join(id, "hinge", base, lid, origin, (-math.cos(turn), -math.sin(turn), 0), range_deg)
    return made


def snap(id: str, lid: Part, base: Part, side: str = "front", at=0, width: float = 8, length: float | None = None, grip: float = .8) -> None:
    """Clips under `lid` that catch in windows cut through a wall of a hollow `base`. Press them in to release.

    at: distance along the side from its middle, or several."""
    base, lid = known(base), known(lid)
    middle, shared, face = _shared(base, lid, side)
    gap, thick, head = fit("sliding"), 1.6, 2.6
    axis, sign = side_of(side)
    inward = _inward(side)
    clips, windows = [], []
    for along in [at] if isinstance(at, (int, float)) else list(at):
        if abs(along) + width / 2 > shared / 2:
            raise DesignError(f"a clip at {along:g} runs past the end of the {side} side")
        place = _edge(side, middle + along, face, base.top)
        world = lambda y, z: tuple((place * bd.Location((0, y, z))).position)
        walls = base.spans(world(1, -4), inward)
        if not walls or walls[0][1] - walls[0][0] > base.size[axis] / 2:
            raise DesignError(f"{base.id} has no thin wall on the {side} at {along:g}", "snap clips need a hollow base, for example box(...).hollow(2)")
        wall = walls[0][1] - 1
        inner = -(wall + gap)
        floor = base.spans(world(inner - thick / 2, 1), (0, 0, -1))
        room = (floor[0][0] - 1) if floor else base.height
        reach = length or min(14, room - .5)
        if reach < 6 or reach > room - .3:
            raise DesignError(f"clips of {reach:.1f} mm don't fit; {base.id} is {room:.1f} mm deep inside", "make the base deeper, or use a hinge or screws")
        top, catch = -(reach - head), inner + gap + grip
        clips.append(_slab([(inner - thick, .2), (inner, .2), (inner, top), (catch, top), (catch, top - .6), (inner, -reach), (inner - thick, -reach)], width)._moved(place))
        windows.append(Shape(box(width + 4 * gap, wall + 2, head + .4).raw).move(y=-wall / 2, z=-reach - .2)._moved(place))
        low, high = Shape(box(width + 4 * gap, wall + 2, reach + 1).raw).move(y=-wall / 2, z=-reach - .5)._moved(place).extent
        design.current.gives.append({"a": lid.id, "b": base.id, "low": low, "high": high})  # here the clip bends on its way out
        bend = 150 * thick * (gap + grip) / reach ** 2
        limit = STRAIN.get(kind_of(lid.material), 0)
        if bend > limit:
            note(f"clip {id} bends about {bend:.1f}%, a lot for {lid.material} (about {limit}% is safer); make the base deeper or grip smaller")
    lid.add(*clips)
    base.cut(*windows)
