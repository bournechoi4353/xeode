"""In which order a design goes together. It is found by taking it apart: what can leave first is put on last.

Every part leaves along a straight line. A part that can't, because something is in its way on every side, shows a fault
of the design, or a step where it has to be tilted or bent in."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from .materials import kind_of, printed
from .reach import FAR, Reach

WAYS = {(0, 0, 1): "above", (0, 0, -1): "below", (1, 0, 0): "the right", (-1, 0, 0): "the left", (0, 1, 0): "the back", (0, -1, 0): "the front"}
TOUCH = .25  # mm; closer than this counts as touching
CLOSE = 1  # mm; what has less play than this around something sits on it
ROOM = 10  # mm; how far a part has to come away before it counts as taken off
SMALL = 800  # mm3; bought parts below this are small hardware, such as washers
SOFT = {"RUBBER", "URETHANE", "TPU"}  # these can be stretched over anything
SPRINGY = {"POM", "HDPE"}  # these, printed plastics and clips give way over a narrow edge
TOGETHER = 4  # kinds of parts that go into one step


@dataclass
class Move:
    """Some parts leave together."""
    units: set
    way: tuple
    first: list = field(default_factory=list)  # the hardware that has to come off before: (unit, way)
    base: int = -1  # of several, the one that the others are put on
    inner: list = field(default_factory=list)  # and how those come off it
    over: str = ""  # it has to be pressed over an edge that gives way, or gets past a "hard" one
    against: set = field(default_factory=set)  # what is in the way, when there is no way


class Plan:
    """The order for one design. A unit is a piece of a part, such as one screw of four, with what is fixed to it."""

    def __init__(self, report: dict, reach: Reach):
        parts = self.parts = {p["id"]: p for p in report["parts"]}
        ride = {a: b for j in report["joints"] for a, b in ((j["a"], j["b"]), (j["b"], j["a"])) if a and b and not parts[a]["qty"]}  # the shaft of a motor
        units: dict[tuple, list[int]] = {}
        for i, body in enumerate(reach.bodies):
            units.setdefault((ride.get(body.id, body.id), body.piece), []).append(i)
        self.names, self.reach = list(units), reach
        self.id = [id for id, _ in self.names]
        rows, self.starts = np.concatenate(list(units.values())), np.cumsum([0] + [len(u) for u in units.values()][:-1])
        self.of = list(units.values())
        least = lambda table: np.minimum.reduceat(np.minimum.reduceat(table[..., rows, :][..., rows], self.starts, axis=-2), self.starts, axis=-1)
        self.gap, self.inside = least(reach.gap), ~least(~reach.inside)
        self.low = np.array([min((reach.bodies[i].low for i in u), key=lambda v: 0) if len(u) == 1 else np.min([reach.bodies[i].low for i in u], axis=0) for u in self.of])
        self.high = np.array([np.max([reach.bodies[i].high for i in u], axis=0) for u in self.of])
        near = np.minimum(self.gap, self.gap.transpose(0, 2, 1))
        self.touch = (near.min(axis=0) < TOUCH) | self.inside
        each = lambda id, what: parts[id][what] / max(parts[id]["pieces"], 1)
        self.holds = [(set(g["parts"]), set(g["by"])) for g in report["fastened"] if g["by"]]
        by = {h for _, some in self.holds for h in some}
        self.screw = np.array([id in by for id in self.id])
        self.hard = np.array([bool(parts[id]["buy"]) and (id in by or each(id, "volume") < SMALL) for id in self.id])
        self.mass = np.array([each(id, "mass") for id in self.id])
        self.soft = np.array([kind_of(parts[id]["material"]) in SOFT for id in self.id])
        self.springy = np.array([kind_of(parts[id]["material"]) in SOFT | SPRINGY or printed(parts[id]["material"]) or bool(re.search(r"clip|snap|retaining|e-ring", parts[id]["buy"], re.I)) for id in self.id])
        self.own = {}
        for u in np.flatnonzero(self.hard):
            if axis := self._tilted(u):
                for way, row in zip((axis, tuple(-v for v in axis)), reach.along(self.of[u][0], axis)):
                    self.own.setdefault(int(u), {})[way] = np.minimum.reduceat(row[rows], self.starts)
        self.rims: dict[tuple, bool] = {}
        self._sit(near)

    def _tilted(self, u: int) -> tuple | None:
        """The axis of something round that isn't along x, y or z."""
        points = self.reach.bodies[self.of[u][0]].points
        size, axes = np.linalg.eigh(np.cov(points.T))
        odd = 2 if size[2] - size[1] > size[1] - size[0] else 0
        a, b = np.delete(size, odd)
        return tuple(axes[:, odd].round(6).tolist()) if abs(a - b) < .05 * b and np.abs(axes[:, odd]).max() < .9994 else None

    def _sit(self, near: np.ndarray) -> None:
        """What each unit sits on: a ring on its shaft, a bearing in its housing, a pin in its hole."""
        around = (near < CLOSE).sum(axis=0) >= 2  # on both sides along two axes, or nearly
        close = (self.gap < CLOSE).sum(axis=0) + (self.gap < CLOSE).sum(axis=0).T
        size = np.linalg.norm(self.high - self.low, axis=1)
        self.on = []
        for v in range(len(self.id)):
            under = [u for u in np.flatnonzero(around[v] & (close[v] >= 4) & (size > size[v])) if not self.hard[u] or self.screw[u] and self.hard[v]]
            screws = [u for u in under if self.hard[u]]  # washers and nuts sit on their screw
            self.on.append(int(max(screws or under, key=lambda u: (close[v, u], self.mass[u]))) if screws or under and not self.screw[v] else -1)

    # -- what can move ----------------------------------------------------------

    def _row(self, u: int, way: tuple) -> np.ndarray:
        if way in self.own.get(u, ()):
            return self.own[u][way]
        k = int(np.abs(way).argmax())
        return self.gap[k, u] if way[k] > 0 else self.gap[k, :, u]

    def _long(self, units, way) -> float:
        some = list(units)
        return float(np.abs(way) @ (self.high[some].max(axis=0) - self.low[some].min(axis=0)))

    def _hits(self, units: set, rest: set, way: tuple, need: float = 0) -> set:
        """What is in the way when these leave together."""
        row = np.min([self._row(u, way) for u in units], axis=0)
        return {v for v in np.flatnonzero(row < (need or self._long(units, way) + ROOM)).tolist() if v in rest and v not in units}

    def _clear(self, units: set, rest: set, way: tuple) -> bool:
        """Whether nothing at all is that way, however far."""
        return not self._hits(units, rest, way, FAR / 2)

    def _exit(self, v: int, rest: set, last) -> tuple | None:
        """The best way out for one piece of hardware."""
        free = [(way != last, not self._clear({v}, rest, way), i, way) for i, way in enumerate((*self.own.get(v, ()), *WAYS)) if not self._hits({v}, rest, way)]
        return min(free)[-1] if free else None

    def _off(self, those: set, there: set, last=None) -> list | None:
        """The order in which this hardware comes off, or None when some of it can't."""
        left, there, order = set(those), set(there), []
        while left:
            found = None
            under = {self.on[v] for v in left}  # a nut and its washer come off before their screw
            for v in sorted(left, key=lambda v: (v in under, self.names[v])):
                if (way := self._exit(v, there, last)) and (not found or way == last != found[1]):
                    found = v, way
                    if way == last:
                        break
            if not found:
                return None
            order.append(found)
            last = found[1]
            left.discard(found[0])
            there.discard(found[0])
        return order

    def _holding(self, units: set, there: set) -> set:
        """The screws between these and the rest."""
        mine, others = {self.id[u] for u in units}, {self.id[v] for v in there - units}
        names = {h for parts, by in self.holds if parts & mine and (parts - mine) & others for h in by}
        return {v for v in there - units if self.id[v] in names}

    def _riders(self, u: int, there: set) -> set:
        """All that sits on a unit, and on that."""
        found, todo = {u}, [u]
        while todo:
            at = todo.pop()
            more = {v for v in there - found if self.on[v] == at and not self._holding({v}, there)}
            found |= more
            todo += more
        return found

    def _pieces(self, there: set) -> int:
        from .mesh import together
        some = sorted(there)
        pairs = np.argwhere(self.touch[np.ix_(some, some)])
        return len(np.unique(together(len(some), pairs))) if len(some) else 0

    def open_at(self, u: int, v: int, way: tuple) -> bool:
        """Whether a unit has nothing on the axis of another one, as a ring has nothing in its middle."""
        return not any(self.reach.crosses(i, (self.low[v] + self.high[v]) / 2, way) for i in self.of[u])

    def walls(self, v: int, u: int) -> bool:
        """Whether a unit stands around another one, as a box does around what is in it."""
        sides = (self.gap[:, u, v] < FAR) & (self.gap[:, v, u] < FAR) & (self.low[v] < self.low[u]) & (self.high[v] > self.high[u])
        return not self.hard[v] and sides.sum() >= 2

    # -- taking it apart ----------------------------------------------------------

    def run(self, there: set, base: int, deep: int = 0) -> list[Move]:
        there, moves, last, like = set(there), [], None, None
        while len(there) > 1:
            move = self._idle(there, base, last) or self._part(there, base, last, like) or self._group(there, base) or self._press(there, base) or self._force(there, base)
            moves.append(move)
            there -= move.units | {v for v, _ in move.first}
            last, like = move.way, self._look(next(iter(move.units)))
            if len(move.units) > 1:
                move.base, move.inner = self.order(move.units, move.base, deep + 1)
        return moves

    def order(self, units: set, first: int = -1, deep: int = 0) -> tuple[int, list[Move]]:
        """The best order that starts with one of the likeliest parts."""
        best, some = None, self.best(units)[:3 if deep < 2 else 1]
        if first >= 0:
            some.insert(0 if self.parts[self.id[first]]["buy"] else len(some), first)  # a motor comes before what is put on its shaft
        for nth, base in enumerate(dict.fromkeys(some)):
            moves = self.run(units, base, deep)
            score = _faults(moves), 4 * nth + 2 * sum(len(m.units) > 1 for m in moves) + sum(a.way != b.way for a, b in zip(moves, moves[1:]))
            if best is None or score < best[0]:
                best = score, base, moves
        return best[1:]

    def _look(self, u: int) -> tuple:
        p = self.parts[self.id[u]]
        return round(p["volume"] / max(p["pieces"], 1)), p["buy"]

    def _idle(self, there: set, base: int, last) -> Move | None:
        """Small hardware that holds nothing any more."""
        under = {self.on[v] for v in there}
        for v in sorted(there, key=lambda v: (v in under, self.names[v])):
            if v != base and self.hard[v] and (self.on[v] in (-1, base) or self.on[v] not in there or self.hard[self.on[v]]) and sum(1 for o in np.flatnonzero(self.touch[v]).tolist() if o in there and not self.hard[o]) <= 1:
                if way := self._exit(v, there, last):
                    return Move({v}, way)
        return None

    def _part(self, there: set, base: int, last, like) -> Move | None:
        """The part that comes off best, with what sits on it."""
        best, before = None, self._pieces(there)
        for u in sorted(there):
            if u == base or self.hard[u]:
                continue
            all_of_it = self._riders(u, there)
            for units in [all_of_it] + [{u}] * (len(all_of_it) > 1):
                if base in units:
                    continue
                held = self._holding(units, there)
                for i, way in enumerate(WAYS):
                    going = set(units)
                    hits = self._hits(going, there, way)
                    while base not in hits and (more := hits & all_of_it):  # it pushes along what sits on it
                        going |= more
                        hits = self._hits(going, there, way)
                    if base in hits or any(not self.hard[v] for v in hits):
                        continue
                    first = self._off((hits | held) - going, there, last)
                    if first is None:
                        continue
                    rest = there - going - {v for v, _ in first}
                    left = len(all_of_it - going - {v for v, _ in first})  # these would hang in the air
                    k = int(np.abs(way).argmax())
                    edge = (lambda v: self.high[v][k]) if way[k] > 0 else (lambda v: -self.low[v][k])
                    deep = max(map(edge, rest - {self.on[u]} | going)) - max(map(edge, going))  # not that a shaft sticks out of its gear
                    score = (left, self._pieces(rest) > before, self._look(u) != like, way != last, not self._clear(going, rest, way), round(deep, 1), i, self.names[u])
                    if best is None or score < best[0]:
                        best = score, Move(going, way, first, u)
                if best and units is all_of_it and best[1].base == u and not best[0][0]:
                    break
        return best and best[1]

    def _group(self, there: set, base: int) -> Move | None:
        """The smallest group that can leave the rest in one piece, when no single part can."""
        from scipy.sparse import csr_matrix
        from scipy.sparse.csgraph import connected_components
        loose, now = [], set(there)
        while some := [v for v in now if self.hard[v] and v != base and self._exit(v, now, None)]:
            loose += some
            now -= set(some)
        order = sorted(now)
        at, best = {u: i for i, u in enumerate(order)}, None
        tied = np.zeros((len(order),) * 2, bool)
        for parts, by in self.holds:
            for a in (u for u in order if self.id[u] in by):
                for b in (u for u in order if self.id[u] in parts | by and u != a):
                    tied[at[a], at[b]] = tied[at[b], at[a]] = True
        for i, way in enumerate(WAYS):
            k = int(np.abs(way).argmax())
            table = self.gap[k] if way[k] > 0 else self.gap[k].T
            graph = (table[np.ix_(order, order)] < FAR) | tied
            count, label = connected_components(csr_matrix(graph), directed=True, connection="strong")
            for c in range(count if count > 1 else 0):
                units, todo = set(), np.flatnonzero(label == c).tolist()
                while todo:
                    if (j := todo.pop()) not in units:
                        units.add(j)
                        todo += np.flatnonzero(graph[j]).tolist()
                units = {order[j] for j in units}
                if base in units or all(self.hard[u] for u in units):
                    continue
                between = self._holding(units, there)
                units |= {v for v in loose if v not in between and any(self.touch[v][u] for u in units) and not any(self.touch[v][o] and not self.hard[o] for o in now - units)}
                hits = self._hits(units, there, way)
                if any(not self.hard[v] or v == base for v in hits) or (first := self._off(hits | between, there)) is None:
                    continue
                score = self._pieces(there - units - hits - between) > 1, len(units), i
                if best is None or score < best[0]:
                    best = score, Move(units, way, first, self.best(units)[0])
        return best and best[1]

    def _press(self, there: set, base: int) -> Move | None:
        """Something that only a narrow edge keeps in place, or that can be stretched."""
        best = None
        for u in sorted(there - {base}):
            for i, way in enumerate(WAYS):
                need, hits = self._long({u}, way) + ROOM, self._hits({u}, there, way)
                if best and len(hits) >= best[0][0] or not hits:
                    continue
                if all(self.soft[u] or self.soft[v] or self._rim(u, v, way, need) for v in hits) and (first := self._off(self._holding({u}, there) - hits, there)) is not None:
                    gives = all(self.springy[u] or self.springy[v] for v in hits)
                    if gives or not best:
                        best = (len(hits) if gives else 99, i), Move({u}, way, first, over="springy" if gives else "hard", against=hits)
        return best and best[1]

    def _rim(self, u: int, v: int, way: tuple, need: float) -> bool:
        if (u, v, way) not in self.rims:
            self.rims[u, v, way] = all(self.reach.rim(a, b, way, need) for a in self.of[u] for b in self.of[v])
        return self.rims[u, v, way]

    def _force(self, there: set, base: int) -> Move:
        """Nothing can move. Take out what lets most of the rest go, and say what was in its way."""
        best = None
        for u in sorted(there - {base}, key=lambda u: (bool(self.hard[u]), u)):
            left, count = there - {u}, 0
            while len(left) > 1 and (move := self._idle(left, base, None) or self._part(left, base, None, None)):
                left -= move.units | {v for v, _ in move.first}
            way = min(WAYS, key=lambda way: len(self._hits({u}, there, way)))
            hits = self._hits({u}, there, way)
            score = len(left), len(hits), bool(self.hard[u])
            if best is None or score < best[0]:
                best = score, Move({u}, way, against=hits)
        return best[1]

    def best(self, units: set) -> list[int]:
        """What to start with: large, and with much on it."""
        some = [u for u in units if not self.parts[self.id[u]]["buy"]] or [u for u in units if not self.hard[u]] or list(units)
        count = [v for v in units if self.on[v] < 0 or not self.hard[self.on[v]]]  # the washers of a screw say nothing
        return sorted(some, key=lambda u: -(self.touch[u][count].sum() * self.mass[u] ** .5))


def _faults(moves: list[Move]) -> int:
    """How much of it doesn't go together."""
    return sum(10 * (bool(m.against) and not m.over) + 3 * (m.over == "hard") + (m.over == "springy") + _faults(m.inner) for m in moves)


# -- telling it ---------------------------------------------------------------------

def short(buy: str) -> str:
    """The name of something bought, without its sizes and standards."""
    return re.split(r", | \(", buy)[0]


class Steps:
    """The moves the other way round, as a person makes them. What goes in from the same side is one step."""

    def __init__(self, plan: Plan, base: int, moves: list[Move], notes: dict[str, str]):
        self.plan, self.notes, self.out = plan, notes, []
        self._stage(base, moves, False)

    def _stage(self, base: int, moves: list[Move], bench: bool) -> None:
        plan, there = self.plan, {base}
        for move in reversed(moves):
            if move.inner:
                self._stage(move.base, move.inner, True)
            u, step = move.base if move.inner else next(iter(move.units)), self.out[-1] if self.out else None
            small = plan.hard[u] and not move.inner
            if not (step and step["base"] == base and not move.inner and not move.over and not move.against and not step["last"]
                    and (plan.id[u] in step["ids"] or len(step["ids"]) < TOGETHER and (small and any(plan.touch[u][v] for v in step["units"]) or not step["screws"] and move.way == step["way"]))):
                step = {"base": base, "bench": bench, "there": set(there), "puts": [], "ids": set(), "units": set(), "way": move.way, "screws": False, "last": bool(move.inner or move.over or move.against)}
                self.out.append(step)
            self._put(step, move.units, move.way, move)
            for v, way in reversed(move.first):
                self._put(step, {v}, way, None)
                step["screws"] = True
            there |= step["units"]

    def _put(self, step: dict, units: set, way: tuple, move: Move | None) -> None:
        """Add some units to a step: to what goes in with it from the same side when they are alike, so that four screws are one line."""
        id = self.plan.id[move.base if move and move.inner else next(iter(units))]
        step["ids"].add(id)
        step["units"] |= units
        for put in step["puts"]:
            if put["id"] == id and put["way"] == way and not put["move"].inner:
                put["units"] |= units
                return
        step["puts"].append({"id": id, "units": set(units), "way": way, "move": move or Move(units, way)})

    # -- words ------------------------------------------------------------------

    def _called(self, put: dict) -> str:
        p, count = self.plan.parts[put["id"]], len(put["units"])
        name = f"`{put['id']}`" + (f" ({short(p['buy'])})" if p["buy"] else "")
        return f"`{put['id']}` with all that is on it" if put["move"].inner else f"{count} x {name}" if count > 1 or p["pieces"] > 1 else name

    def _verb(self, put: dict, there: set) -> tuple[str, str]:
        """What to do with it, and where."""
        plan, move, u = self.plan, put["move"], next(iter(put["units"]))
        others = " and ".join(f"`{id}`" for id in sorted({plan.id[v] for v in move.against}))
        if move.over == "springy":
            return "Press", f"over the edge of {others}"
        if move.over or move.against or move.inner:
            return "Put", ""
        if plan.screw[u] and plan.hard[u]:
            return "Fasten", ""
        if (on := plan.on[u]) >= 0 and on in there:
            if not plan.open_at(on, u, put["way"]):
                return ("Slide", f"onto `{plan.id[on]}`") if plan.open_at(u, u, put["way"]) else ("Put", "")
            flat = [i for i in range(3) if not round(put["way"][i])]
            if (plan.low[u][flat] > plan.low[on][flat] - 1).all() and (plan.high[u][flat] < plan.high[on][flat] + 1).all():
                return "Put", f"into `{plan.id[on]}`"
        elif around := [v for v in there if v != u and plan.walls(v, u)]:
            return "Put", f"into `{plan.id[min(around, key=lambda v: (plan.high[v] - plan.low[v]).prod())]}`"
        return "Put", ""

    def say(self, step: dict) -> list[str]:
        plan, rows, there = self.plan, [], set(step["there"])
        if len(step["there"]) == 1:
            p = plan.parts[plan.id[step["base"]]]
            rows.append(f"Start with `{p['id']}`" + (f" ({short(p['buy'])})" if p["buy"] else "") + ".")
        lines: list[tuple] = []
        for put in step["puts"]:
            how = *self._verb(put, there), put["way"]
            if not lines or lines[-1][0] != how:  # only what follows on each other is one line, or the order would be lost
                lines.append((how, []))
            lines[-1][1].append(put)
            there |= put["units"]
        for (verb, where, way), puts in lines:
            side = f"from {WAYS[way]}" if way in WAYS else "along its own axis"
            rows.append(f"{verb} {where or ('on' if verb == 'Put' else '')} {side}: {', then '.join(map(self._called, puts))}.".replace("  ", " "))
            for put in puts:
                others = ", ".join(f"`{id}`" for id in sorted({plan.id[v] for v in put["move"].against}))
                if put["move"].over == "hard":
                    rows.append(f"A narrow edge is in the way between it and {others}. If that is a key or a clip, fit it afterwards.")
                elif others and not put["move"].over:
                    rows.append(f"NO WAY IN was found for `{put['id']}`: {others} would have to be out of the way, on every side.")
        return rows + [self.notes[id] for id in sorted(step["ids"] | ({plan.id[step["base"]]} if len(step["there"]) == 1 else set())) if id in self.notes]

    # -- places -----------------------------------------------------------------------

    def apart(self, step: dict) -> dict[int, tuple]:
        """How far to draw each unit that is new away from its place, so that everything can be seen."""
        plan = self.plan
        some = sorted(step["there"] | step["units"])
        air = .06 * float(np.linalg.norm(plan.high[some].max(axis=0) - plan.low[some].min(axis=0))) + 2
        boxes, out = [(plan.low[u], plan.high[u]) for u in step["there"]], {}
        for put in step["puts"]:
            units, way = sorted(put["units"]), np.array(put["way"], float)
            far = 0.0
            for u in units:
                side = np.abs(way) < .5
                for low, high in boxes:
                    if (low[side] < plan.high[u][side]).all() and (high[side] > plan.low[u][side]).all():
                        far = max(far, float(max(low @ way, high @ way) - min(plan.low[u] @ way, plan.high[u] @ way)))
            shift = way * (far + air)
            for u in units:
                boxes.append((plan.low[u] + shift, plan.high[u] + shift))
                out[u] = tuple(shift.round(2).tolist())
        return out

    def told(self) -> list[dict]:
        """All steps as plain data: what is there, what is new and where it comes from, and what to do."""
        names = lambda u: [[self.plan.reach.bodies[i].id, self.plan.reach.bodies[i].piece] for i in self.plan.of[u]]
        out = []
        for n, step in enumerate(self.out, 1):
            apart = self.apart(step)
            out.append({"n": n, "base": self.plan.id[step["base"]], "bench": step["bench"], "say": self.say(step), "ids": [put["id"] for put in step["puts"]], "way": list(step["way"]),
                        "there": [one for u in sorted(step["there"]) for one in names(u)], "new": [[*one, *apart[u]] for u in sorted(step["units"]) for one in names(u)],
                        "wrong": [put["id"] for put in step["puts"] if put["move"].against and put["move"].over != "springy"]})
        return out


def steps(report: dict, reach: Reach, notes: dict[str, str]) -> list[dict]:
    """How to put a design together, step by step."""
    plan = Plan(report, reach)
    if len(plan.id) < 2:
        return []
    return Steps(plan, *plan.order(set(range(len(plan.id)))), notes).told()
