"""Which parts move together, and where they all are when a joint moves.

Every joint stands at 0 in the design as it was modelled. Body 0 is what stands still."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .errors import DesignError

COAXIAL = .05  # mm; a gear turns on a hinge whose axis is this close to its own


class Locked(Exception):
    """The joints of a loop can't all hold here, so the mechanism is stuck."""


@dataclass
class Link:
    """A hinge or a slider between two bodies, in the place it has in the model."""
    id: str
    kind: str
    a: int
    b: int
    origin: np.ndarray
    axis: np.ndarray
    range: tuple[float, float]

    @property
    def endless(self) -> bool:
        """Whether it turns on and on, so that its range is no limit to anything."""
        return self.kind == "hinge" and self.range[1] - self.range[0] >= 360

    def motion(self, value: float) -> np.ndarray:
        """How body b moves, seen from body a, in degrees or mm. A 4 x 4 matrix."""
        m = np.eye(4)
        if self.kind == "slider":
            m[:3, 3] = self.axis * value
            return m
        (x, y, z), angle = self.axis, np.radians(value)
        across = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
        m[:3, :3] += np.sin(angle) * across + (1 - np.cos(angle)) * across @ across
        m[:3, 3] = self.origin - m[:3, :3] @ self.origin
        return m


def back(m: np.ndarray) -> np.ndarray:
    """The motion that undoes this one."""
    out = np.eye(4)
    out[:3, :3], out[:3, 3] = m[:3, :3].T, -m[:3, :3].T @ m[:3, 3]
    return out


class Linkage:
    """The bodies of a design and the joints between them.

    parts and joints: as in a build report. touch: pairs of parts that touch. fastened: groups of parts that hold
    together, each {"parts": ids, "by": the screws that do it}. first: a joint that must be free to set, even in a loop."""

    def __init__(self, parts: list[dict], joints: list[dict], touch: set[frozenset], fastened: list[dict] = (), first: str = ""):
        gears, links = [j for j in joints if j["kind"] == "gears"], [j for j in joints if j["kind"] != "gears"]
        self.touch, self.out = touch, set()  # out: screws to take out before anything can move
        self.held = {id for group in fastened for id in group["parts"]}
        while True:
            self.body = self._bodies(parts, links, touch - {frozenset((j["a"], j["b"])) for j in joints}, fastened)
            self.count = max(self.body.values(), default=0) + 1
            self.links = [Link(l["id"], l["kind"], self.body.get(l["a"], 0), self.body[l["b"]], np.array(l["origin"], float), np.array(l["axis"], float), tuple(l["range"])) for l in links]
            for link, joint in zip(self.links, links):
                if link.a == link.b:
                    raise DesignError(f"{joint['id']} can't move, since {joint['b']} is fastened to {joint['a'] or 'what stands still'}")
            loose = next(((g, side) for g in gears for side in "ab" if not self._turner(g, side)), None)
            if not loose:
                break
            g, side = loose  # it has no hinge to turn on, so it turns on its own axis
            links.append({"id": f"{g['id']}:{side}", "kind": "hinge", "a": "", "b": g[side], "origin": g["origin" if side == "a" else "origin_b"], "axis": self._shaft(g, side), "range": g["range"]})
        self.meshes = {g["id"]: self._meshed(g) for g in gears}
        # Each says that some joints, each times its number, add up to 0.
        self.relations = [{i: -g["ratio"] * way for i, way in self.meshes[g["id"]][0].items()} | dict(self.meshes[g["id"]][1]) for g in gears]
        self.names = {l.id: i for i, l in enumerate(self.links) if ":" not in l.id} | {g["id"]: self._turner(g, "a")[0] for g in gears}
        self.arrange(first)
        jointed = {id for j in joints for id in (j["a"], j["b"])}
        # Parts that touch two bodies and were given to one of them: (the part, a part of its body, a part of the other)
        self.unclear = []
        for id in sorted(self.body.keys() - jointed - self.held - self.out):
            beside = sorted((self.body[o] != self.body[id], o not in jointed, o) for pair in touch if id in pair for o in pair - {id} if o not in self.out)
            if beside and not beside[0][0] and beside[-1][0]:
                self.unclear.append((id, beside[0][2], next(o for other, _, o in beside if other)))

    def _bodies(self, parts, links, touch, fastened) -> dict[str, int]:
        """The number of the body each part belongs to.

        A part goes with the jointed part it touches, directly or through others; of several, with the one nearest to
        what stands still. A pin that touches both sides of its hinge stays with the fixed side, for example."""
        name, mass = {p["id"]: p["id"] for p in parts}, {p["id"]: p["mass"] for p in parts}
        apart = [(l["a"], l["b"]) for l in links if l["a"]]
        for group in fastened:
            ids = [i for i in group["parts"] if i in name]
            if group.get("by") and any(a in ids and b in ids for a, b in apart):
                self.out |= set(group["by"])  # a lid that is screwed shut as well as hinged
                continue
            for id in ids[1:]:
                old, new = name[id], name[ids[0]]
                if old != new:
                    mass[new] += mass[old]
                    name = {k: new if v == old else v for k, v in name.items()}
        beside: dict[str, set] = {n: set() for n in name.values()}
        for pair in touch:
            a, b = (name[i] for i in pair)
            if a != b and not {a, b} & self.out:
                beside[a].add(b)
                beside[b].add(a)
        movers, partners = {name[l["b"]] for l in links}, {}
        for a, b in apart:
            partners.setdefault(name[a], set()).add(name[b])
        held = {name[l["a"]] for l in links if l["a"]} - movers
        # What moves something and touches a mover of another joint probably rides on that one.
        roots = sorted(held, key=lambda n: (bool(beside[n] & movers - partners.get(n, set())), -mass[n]))
        if not roots:
            free = sorted(set(name.values()) - movers - self.out, key=lambda n: -mass[n])
            roots = free[:1]
            if not free and links and links[0]["a"]:
                roots = [name[links[0]["a"]]]
                movers -= set(roots)
        found: dict[str, int] = {}
        self.name, self.via = name, {}  # via: what a group of parts touches, for groups that move along for no other reason

        def spread(start: str, number: int) -> None:
            found[start], queue = number, [start]
            while queue:
                here = queue.pop()
                for other in beside[here] - movers - found.keys():
                    found[other], self.via[other] = number, here
                    queue.append(other)
        if roots:
            spread(roots[0], 0)
        count = 0
        while True:
            ready = next((l for l in links if name[l["b"]] not in found and (not l["a"] or name[l["a"]] in found)), None)
            still = next((r for r in roots if r not in found), None)
            if ready:
                count += 1
                spread(name[ready["b"]], count)
            elif still:
                spread(still, 0)
            else:
                break
        return {id: found.get(n, 0) for id, n in name.items()}

    def along(self, id: str) -> str:
        """The part that this one moves with only because they touch, or nothing if a joint or a screw says so."""
        by = self.via.get(self.name.get(id))
        beside = sorted(o for pair in self.touch if id in pair for o in pair - {id} if self.name.get(o) == by)
        return beside[0] if by and beside else ""

    @staticmethod
    def _shaft(gear: dict, side: str) -> list:
        """The direction a gear turns around. Both of a pair turn around the first one's, unless their shafts cross."""
        return side == "b" and gear.get("axis_b") or gear["axis"]

    def _turner(self, gear: dict, side: str) -> tuple[int, int] | None:
        """The hinge a gear turns on, and 1, or -1 if the gear is on the side that the hinge calls fixed."""
        body, at = self.body[gear[side]], np.array(gear["origin" if side == "a" else "origin_b"], float)
        for i, link in enumerate(self.links):
            if body in (link.a, link.b) and (same := self._along(link, at, np.array(self._shaft(gear, side), float))):
                return i, same if body == link.b else -same
        return None

    @staticmethod
    def _along(link: Link, at: np.ndarray, way: np.ndarray) -> int:
        """1 for a hinge on this axis, -1 if it turns the other way round, 0 for any other joint."""
        along, away = link.axis @ way, at - link.origin
        on = link.kind == "hinge" and abs(along) > .9999 and np.linalg.norm(away - link.axis * (away @ link.axis)) < COAXIAL
        return (1 if along > 0 else -1) if on else 0

    def _around(self, gear: dict, side: str) -> dict[int, dict[int, int]]:
        """The bodies from which this gear is seen to do nothing but turn on its axis, and the hinges that add up to its
        turning then, each with its sign."""
        start, at, way = self.body[gear[side]], np.array(gear["origin" if side == "a" else "origin_b"], float), np.array(self._shaft(gear, side), float)
        found, queue = {start: {}}, [start]
        while queue:
            here = queue.pop(0)
            for i, link in enumerate(self.links):
                other = link.a if here == link.b else link.b
                if here in (link.a, link.b) and other not in found and (same := self._along(link, at, way)):
                    found[other] = found[here] | {i: same if here == link.b else -same}
                    queue.append(other)
        return found

    def _meshed(self, gear: dict) -> tuple[dict[int, int], dict[int, int]]:
        """The hinges that make the turning of each gear of a pair, as the teeth see it.

        That is against the body which keeps both axes in their places. It may turn itself, such as the arm that carries a
        planet gear, or a fork with a shaft down its middle. Then the gear on that middle axis turns by two hinges."""
        one, two = self._around(gear, "a"), self._around(gear, "b")
        both = [n for n in one if n in two]
        if both:
            seen = min(both, key=lambda n: len(one[n]) + len(two[n]))
            return one[seen], two[seen]
        (i, a), (j, b) = self._turner(gear, "a"), self._turner(gear, "b")  # another joint moves them apart, and they only mesh as modelled
        return {i: a}, {j: b}

    def arrange(self, first: str = "") -> None:
        """Choose the joints that say where each body is, `first` among them. The rest close loops, and have to be made to fit."""
        group = list(range(self.count))

        def top(n: int) -> int:
            while group[n] != n:
                n = group[n]
            return n
        inside, self.loops = [], []
        for i in sorted(range(len(self.links)), key=lambda i: i != self.names.get(first)):
            a, b = top(self.links[i].a), top(self.links[i].b)
            (self.loops if a == b else inside).append(i)
            group[a] = b
        self.tree, reached = [], {0}  # (joint, the body it starts from, the body it moves, its direction)
        while inside:
            i = next(i for i in inside if (self.links[i].a in reached) != (self.links[i].b in reached))
            a, b = self.links[i].a, self.links[i].b
            self.tree.append((i, a, b, 1) if a in reached else (i, b, a, -1))
            reached |= {a, b}
            inside.remove(i)

    # -- where things are --------------------------------------------------------

    def poses(self, values: np.ndarray) -> np.ndarray:
        """Where each body is: a 4 x 4 matrix from its place in the model."""
        out = np.tile(np.eye(4), (self.count, 1, 1))
        for i, start, moved, way in self.tree:
            out[moved] = out[start] @ self.links[i].motion(way * values[i])
        return out

    def _open(self, values: np.ndarray) -> np.ndarray:
        """How far the loops are from being closed, in mm."""
        poses, off, geared = self.poses(values), [], {i for relation in self.relations for i in relation}
        for i in self.loops:
            link = self.links[i]
            m = back(poses[link.a]) @ poses[link.b]
            if i in geared:  # gears need to know where it stands itself
                m = back(link.motion(values[i])) @ m
                off += [m[:3, :3] @ link.origin + m[:3, 3] - link.origin, 5 * (m[:3, :3] - m[:3, :3].T)[[2, 0, 1], [1, 2, 0]]]
            elif link.kind == "hinge":
                off += [m[:3, :3] @ link.origin + m[:3, 3] - link.origin, 10 * (m[:3, :3] @ link.axis - link.axis)]
            else:
                off += [5 * (m[:3, :3] - m[:3, :3].T)[[2, 0, 1], [1, 2, 0]], m[:3, 3] - link.axis * (link.axis @ m[:3, 3])]
        return np.concatenate(off) if off else np.zeros(0)

    def _led(self, known: frozenset) -> tuple[list[int], np.ndarray]:
        """The joints that lead the others, the known ones first, and a matrix that makes the values of all joints from theirs.

        Gears tie joints together. Where the known ones leave a choice, those on what stands still lead, as motors do: when
        a fork turns around a shaft that a motor holds, the wheel in it rolls."""
        ways = self.__dict__.setdefault("_ways", {})
        if known not in ways:
            count = len(self.links)
            ties = np.zeros((len(self.relations), count))
            for row, relation in zip(ties, self.relations):
                row[list(relation)] = list(relation.values())
            _, sizes, across = np.linalg.svd(ties) if len(ties) and count else (0, np.zeros(0), np.eye(count))
            free = across[(sizes > 1e-9).sum():].T  # all that the gears allow
            leads, left = [], free.copy()
            for i in [*sorted(known), *sorted(set(range(count)) - known, key=lambda i: (0 not in (self.links[i].a, self.links[i].b), i))]:
                if (size := np.linalg.norm(left[i])) > 1e-7:
                    leads.append(i)
                    left -= np.outer(left @ left[i], left[i]) / size ** 2
            ways[known] = leads, free @ np.linalg.inv(free[leads]) if leads else np.zeros((count, 0))
        return ways[known]

    def settle(self, known: dict[int, float], guess: np.ndarray) -> np.ndarray:
        """Where every joint stands when some are known. Gears turn their partners, and loops stay closed."""
        leads, made = self._led(frozenset(known))
        start = np.array([known.get(i, guess[i]) for i in leads])
        values = made @ start
        for i, value in known.items():
            if abs(values[i] - value) > 1e-3 * max(1, abs(value)):
                raise DesignError(f"{', '.join(self.links[k].id.partition(':')[0] for k in sorted(known))} turn each other, so they can't stand like this", "give the place of only one of them")
        if not self.loops:
            return values
        free = [k for k, i in enumerate(leads) if i not in known]
        for _ in range(40):
            miss = self._open(made @ start)
            if np.abs(miss).max(initial=0) < 1e-6:
                return made @ start
            if not free:
                break
            slope = np.column_stack([(self._open(made @ (start + step)) - miss) / 1e-5 for step in np.eye(len(start))[free] * 1e-5])
            start[free] -= np.clip(np.linalg.lstsq(slope, miss, rcond=1e-7)[0], -10, 10)
        if np.abs(self._open(made @ start)).max(initial=0) < 1e-2:
            return made @ start
        raise Locked

    def span(self, i: int) -> tuple[float, float, str]:
        """How far a joint can go until it, or another that gears tie to it, is at the end of its range. Then the name of that
        other one, if it leaves this one less than its own range. Where nothing has an end, it goes on until the slowest has turned once."""
        made, own = self._led(frozenset({i}))[1], self.links[i]
        tied = [j for j in range(len(self.links)) if abs(made[j, 0]) > 1e-9 and np.abs(made[j, 1:]).max(initial=0) < 1e-9]
        ends = {j: sorted(end / made[j, 0] for end in self.links[j].range) for j in tied if not self.links[j].endless}
        if not ends:
            return own.range[0], max(own.range[1], own.range[0] + 360 / min(abs(made[j, 0]) for j in tied)), ""
        one, two = max(ends, key=lambda j: ends[j][0]), min(ends, key=lambda j: ends[j][1])
        low, high = ends[one][0], ends[two][1]
        if low >= high - 1e-6 and one != two:
            one, two = (two, one) if two == i else (one, two)
            a, b, rate = self.links[one], self.links[two], made[two, 0] / made[one, 0]
            way = sorted(end * rate for end in a.range)
            raise DesignError(f"{a.id} and {b.id} keep each other from moving: when gears take {a.id} from {a.range[0]:g} to {a.range[1]:g} deg, {b.id} goes from {way[0]:g} to {way[1]:g}, "
                              f"and its range is {b.range[0]:g} to {b.range[1]:g}")
        short = [j for j, less in ((one, low > own.range[0] + .01), (two, high < own.range[1] - .01)) if less and j != i and not own.endless]
        return low, high, self.links[short[0]].id if short else ""

    def groups(self) -> list[list[int]]:
        """The joints that can only move together, since gears or a loop tie them: a list for each thing that can be moved by itself."""
        start = {moved: (i, a) for i, a, moved, _ in self.tree}

        def path(body: int) -> set[int]:
            """The joints between a body and what stands still."""
            out = set()
            while body:
                i, body = start[body]
                out.add(i)
            return out
        loops = [{i} | (path(self.links[i].a) ^ path(self.links[i].b)) for i in self.loops]
        out, taken = [], set()
        for i in range(len(self.links)):
            if i not in taken:
                before, more = taken, taken | {i}
                while more != taken:
                    taken = more
                    leads, made = self._led(frozenset(taken))
                    free = [k for k, lead in enumerate(leads) if lead not in taken]
                    more = taken.union(np.flatnonzero(np.abs(made[:, free]).max(axis=1, initial=0) < 1e-9).tolist(), *(loop for loop in loops if loop & taken))
                out.append([i, *sorted(taken - before - {i})])
        return out

    def drivers(self) -> list[str]:
        """The joints to move one by one: the first of each group."""
        return [self.named(group[0]) for group in self.groups()]

    def named(self, i: int) -> str:
        """What a joint is called. A gear that turns on its own axis goes by the name of its pair."""
        return self.links[i].id.partition(":")[0]

    def plan(self) -> dict:
        """All of it as JSON, for the viewer and for drawing the design with a joint moved."""
        links = [{"id": l.id, "kind": l.kind, "a": l.a, "b": l.b, "origin": l.origin.tolist(), "axis": l.axis.tolist(), "range": list(l.range)} for l in self.links]
        return {"bodies": [self.parts(n) for n in range(self.count)], "links": links, "tree": [list(t) for t in self.tree], "relations": [[list(t) for t in relation.items()] for relation in self.relations],
                "loops": self.loops, "names": self.names, "drivers": self.drivers(), "out": sorted(self.out)}

    @classmethod
    def planned(cls, plan: dict) -> "Linkage":
        made = cls.__new__(cls)
        made.body, made.count, made.out = {id: n for n, ids in enumerate(plan["bodies"]) for id in ids}, len(plan["bodies"]), set(plan["out"])
        made.links = [Link(**l | {"origin": np.array(l["origin"], float), "axis": np.array(l["axis"], float), "range": tuple(l["range"])}) for l in plan["links"]]
        made.relations, made.names, made.unclear = [dict(map(tuple, relation)) for relation in plan["relations"]], plan["names"], []
        made.arrange()
        return made

    def index(self, id: str) -> int:
        """A joint's number, by its name or by the name of the gear pair it is part of."""
        if id not in self.names:
            raise DesignError(f"no joint called {id}", f"there is {', '.join(self.names)}" if self.names else "add a hinge, pivot, slider or gears")
        return self.names[id]

    def parts(self, body: int) -> list[str]:
        return [id for id, n in self.body.items() if n == body]

    def settled(self, wanted: dict[str, float]) -> np.ndarray:
        """Where every joint stands when some are at these places. Loops are followed there in small steps."""
        if len(wanted) == 1:
            self.arrange(next(iter(wanted)))
        ends, state = {self.index(id): float(v) for id, v in wanted.items()}, np.zeros(len(self.links))
        for part in np.linspace(0, 1, 60)[1:] if self.loops else (1,):
            state = self.settle({i: v * part for i, v in ends.items()}, state)
        poses = self.poses(state)
        for i in set(self.loops) - {i for relation in self.relations for i in relation}:  # what closes a loop stands where its two sides are
            link, m = self.links[i], back(poses[self.links[i].a]) @ poses[self.links[i].b]
            turn = np.array([m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1]]) @ link.axis
            state[i] = link.axis @ m[:3, 3] if link.kind == "slider" else np.degrees(np.arctan2(turn, np.trace(m[:3, :3]) - 1))
        return state

    def moved(self, wanted: dict[str, float]) -> dict[str, np.ndarray]:
        """Where each part is then, as a 4 x 4 matrix."""
        poses = self.poses(self.settled(wanted))
        return {id: poses[n] for id, n in self.body.items()}
