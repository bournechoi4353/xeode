"""What happens to a design when gravity, contact and its joints are left to work. MuJoCo calculates it.

Parts are rigid here. Parts that are screwed, pinned, snapped or fastened together move as one, and joints join what they
join. Everything else is loose, and lies or leans where it was modelled. The engine works in metres, kilograms and radians."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import mujoco
import numpy as np
from manifold3d import Manifold

from .bodies import meshed
from .errors import DesignError
from .linkage import Linkage, Locked
from .materials import kind_of
from .pieces import convex, weight

MM = .001
STEP = .001  # seconds
GRIP = {"TPU": 1.0, "RUBBER": 1.0, "URETHANE": 1.0}  # friction of what isn't plain hard plastic, wood or metal
USUAL = .4
HOVER = .05  # mm that the ground is lower under a design that is held, so that a gear level with its base doesn't rub on it
STIFF = [.01, 1.0]  # how quickly and calmly a driven joint is pulled to where it has to be
HARD = [.004, 1.0], [.95, .99, .001, .5, 2]  # the same for surfaces that touch, and stops; or else things sink in by half a millimetre
TIED = [.003, 1.0], [.9999, .9999, .001, .5, 2]  # the same for gears and closed loops: any softer, and a light pinion slips under the load of a heavy arm
WEIGH = 50  # steps, after which what a driven joint has to move is weighed again
SPIN, ROLL = .0005, .0001  # friction against turning on the spot, and against rolling, as a lever in metres
ROUND = .03, .35  # mm and radians; how closely flat pieces follow what is round
DEEP = .3  # mm; what is farther inside something than this, where it was modelled, sits in a hole that was filled, or was put there by mistake
SKIN = 1.2  # mm; how much of a part is solid under its surface when it is printed hollow
STILL = 2.0, 3.0  # mm/s and deg/s; slower than this is at rest
TIPPED = 45  # degrees
HAND = 70.0  # 1/s; how firmly the mouse holds what it pulls. What hangs from it hangs 2 mm lower than it is
BEHIND, SWEEP = .08, .5  # seconds: how far a joint is behind the hand that moves it, and the least it takes through its whole range


@dataclass
class Thing:
    """What moves as one: parts that hold together, or something that the scene adds."""
    names: list[str]
    forms: list[tuple]  # (kind, size, middle, turned) in mm, or ("mesh", corners)
    mass: float  # g
    middle: np.ndarray  # mm; its centre of mass
    turning: np.ndarray  # g mm2, about that
    grip: float = USUAL
    held: bool = False
    added: bool = False
    body: int = 0  # its number in the engine

    @property
    def round(self) -> bool:
        """Whether it can roll, so that nobody could say which way up it is."""
        return len(self.forms) == 1 and self.forms[0][0] in ("ball", "cylinder")

    @property
    def box(self) -> np.ndarray:
        """Its lowest and highest corner."""
        ends = np.array([_ends(f) for f in self.forms])
        return np.array([ends[:, 0].min(axis=0), ends[:, 1].max(axis=0)])


@dataclass
class Tie:
    """A hinge or a slider between two things; None is the ground."""
    id: str
    kind: str
    a: int | None
    b: int | None
    origin: np.ndarray
    axis: np.ndarray
    range: tuple[float, float]
    unit: float = field(init=False)  # from the engine's units to degrees or mm

    def __post_init__(self):
        self.unit = 1 / MM if self.kind == "slider" else math.degrees(1)


def groups(report: dict, more=()) -> list[list[str]]:
    """The parts that hold together by something that is in the design, not just by touching. more: other pairs that do."""
    out = (report.get("linkage") or {}).get("out", [])  # screws that hold a lid shut which has a hinge too
    name = {p["id"]: p["id"] for p in report["parts"] if p["id"] not in out}
    jointed = {frozenset((j["a"], j["b"])) for j in report["joints"]}
    opened = lambda g: bool(g.get("by")) and any(pair <= set(g["parts"]) for pair in jointed)
    pairs = [pair for g in report["fastened"] if not opened(g) for ids in [[*g["parts"], *g.get("by", ())]] for pair in zip(ids, ids[1:])]
    pairs += [(x["a"], x["b"]) for x in [*report["gives"], *report["overlaps"]] if frozenset((x["a"], x["b"])) not in jointed]
    for a, b in [*pairs, *more]:
        if a in name and b in name:
            old, new = name[b], name[a]
            name = {k: new if v == old else v for k, v in name.items()}
    return [[id for id in name if name[id] == n] for n in dict.fromkeys(name.values())]


def _ends(form: tuple) -> tuple[np.ndarray, np.ndarray]:
    """The lowest and highest corner of a convex piece."""
    if form[0] == "mesh":
        return form[1].min(axis=0), form[1].max(axis=0)
    kind, size, middle, turned = form
    if kind == "ball":
        return middle - size[0], middle + size[0]
    turn = np.zeros(9)
    mujoco.mju_quat2Mat(turn, turned)
    turn = np.abs(turn.reshape(3, 3))
    half = turn @ size if kind == "box" else size[0] * np.sqrt(np.maximum(1 - turn[:, 2] ** 2, 0)) + size[1] * turn[:, 2]
    return middle - half, middle + half


def form(corners: np.ndarray) -> tuple:
    """A convex piece as a ball, a box or a cylinder if it is one, which the engine handles better than corners."""
    low, high = corners.min(axis=0), corners.max(axis=0)
    size, middle, still = high - low, (low + high) / 2, np.array([1.0, 0, 0, 0])
    away = np.abs(corners - middle)
    close = lambda values, to: np.abs(values - to).max() < .004 * max(to, 1e-9) + .002
    if len(corners) == 8 and (away > size / 2 - .001).all():
        return "box", size / 2, middle, still
    if len(corners) >= 60 and np.ptp(size) < .01 * size[0] and close(np.linalg.norm(away, axis=1), size[0] / 2):
        return "ball", np.array([size[0] / 2, 0, 0]), middle, still
    for i in range(3):
        j = (i + 1) % 3
        if len(corners) >= 32 and close(np.hypot(away[:, j], away[:, (i + 2) % 3]), size[j] / 2) and (away[:, i] > size[i] / 2 - .001).all():
            turned = np.zeros(4)
            mujoco.mju_quatZ2Vec(turned, np.eye(3)[i])
            return "cylinder", np.array([size[j] / 2, size[i] / 2, 0]), middle, turned
    return "mesh", corners


KINDS = {"ball": mujoco.mjtGeom.mjGEOM_SPHERE, "box": mujoco.mjtGeom.mjGEOM_BOX, "cylinder": mujoco.mjtGeom.mjGEOM_CYLINDER}


def loose(shape: dict) -> tuple[Thing, Manifold]:
    """A thing that the scene adds, from a line such as `box phone 75 9 150 at 0 4 13 turn -20 0 0 mass 200`, and what it looks like."""
    kind, size = shape["kind"], np.array(shape["size"])
    wide, high = size[0] / 2, size[0] if kind == "sphere" else size[-1]
    body = {"box": lambda: Manifold.cube(size, center=True), "sphere": lambda: Manifold.sphere(wide, 96), "cylinder": lambda: Manifold.cylinder(high, wide, wide, 96, center=True),
            "cone": lambda: Manifold.cylinder(high, wide, size[1] / 2, 96, center=True)}[kind]()
    turned = np.array([1.0, 0, 0, 0])
    for axis, angle in zip(np.eye(3), shape["turn"]):  # in the same order as rotate() in model.py, and as a sketch in the viewer
        more = np.zeros(4)
        mujoco.mju_axisAngle2Quat(more, axis, math.radians(angle))
        mujoco.mju_mulQuat(turned, turned.copy(), more)
    turn = np.zeros(9)
    mujoco.mju_quat2Mat(turn, turned)
    turn = turn.reshape(3, 3)
    up = np.array((0, 0, high / 2))
    middle = np.array(shape["at"]) + (up if kind == "sphere" else turn @ up)  # it turns around the middle of its underside, but a ball is just a ball
    volume, center, turning = weight(body)
    mass = shape["mass"] or volume / 1000  # as heavy as water, if nobody says
    one = {"box": ("box", size / 2, middle, turned), "sphere": ("ball", np.array([wide, 0, 0]), middle, turned), "cylinder": ("cylinder", np.array([wide, high / 2, 0]), middle, turned),
           "cone": ("mesh", np.asarray(body.to_mesh64().vert_properties)[:, :3] @ turn.T + middle)}[kind]
    return Thing([shape["name"]], [one], mass, middle + turn @ center, turn @ (turning * mass / volume) @ turn.T, added=True), body.transform(np.column_stack([turn, middle]))


def _filled(data) -> list[float]:
    """What the engine wants to know of an equality, with zeros for the rest."""
    return [*map(float, data), *[0.0] * (mujoco.mjNEQDATA - len(data))]


class Scene:
    """The design as things that can move, and what is done to them. what: see scene.py."""

    def __init__(self, report: dict, shapes: dict, what: dict):
        self.what, self.report, self.parts = what, report, {p["id"]: p for p in report["parts"]}
        if report["joints"] and not report.get("linkage"):
            raise DesignError(f"its joints can't be simulated: {next((t['problem'] for t in report['motion'] if 'problem' in t), 'they contradict each other')}")
        self.plan = report.get("linkage") or {"links": [], "relations": [], "names": {}, "bodies": [], "out": [], "drivers": []}
        self.wrapped = []  # parts that can't be cut into pieces, so that they are as large here as a cloth stretched around them
        self.solids = {id: self._solid(id, shapes[id]) for id in self.parts if id not in self.plan["out"]}
        self.forms = {id: [form(c) for c in convex(s)] for id, s in self.solids.items()}
        extra = [loose(shape) for shape in what["add"]]
        self.extra = {t.names[0]: body for t, body in extra}
        self.snug, finer = [], set()  # pairs that are taken to hold together, since one sits in a hole of the other that is too fine to simulate
        while True:
            self.things = [self._thing(ids) for ids in groups(report, self.snug)] + [t for t, _ in extra]
            self.place = {name: i for i, t in enumerate(self.things) for name in t.names}
            self.ties = [self._tie(l) for l in self.plan["links"]]
            self._stop_short()
            self.model, self.servo = self._model()
            self.data = mujoco.MjData(self.model)
            mujoco.mj_forward(self.model, self.data)
            tight = sorted(((deep, pair) for pair, deep in self.meets().items() if deep > DEEP and -1 not in pair), reverse=True)
            if fresh := next((pair for _, pair in tight if pair not in finer), None):
                finer |= {(i, j) for _, (i, j) in tight}
                self._refine([pair for _, pair in tight])
            elif inside := next((pair for _, pair in tight if not any(self.things[i].added for i in pair)), None):
                self.snug.append(tuple(self.things[i].names[0] for i in inside))
                finer = set()  # the things have other numbers now
            else:
                break
        self.drive = {id: _path(way, what["start"].get(id, 0.0)) for id, way in what["drive"].items()}
        self.mine: dict[str, tuple[float, float] | None] = {}  # joints somebody has taken: where each is and should go, or None once let go of
        self.scales, self.own = mujoco.MjData(self.model), self.model.dof_invweight0.copy()
        self.hand = None  # what the mouse pulls: (thing, point on it, where to, how heavy it is there)
        self.pulling = 0.0  # newtons
        self.began, self.shifted = self._begin()
        self.reset()

    # -- what there is ----------------------------------------------------------------

    def _thing(self, ids: list[str]) -> Thing:
        mass, moment, turning = 0.0, np.zeros(3), []
        for id in ids:
            p, (volume, middle, spread) = self.parts[id], weight(self.solids[id])
            heavy = self.what["mass"].get(id) or max(p["mass"], 1e-3) * (1 if p["buy"] else self._full(id, volume))
            mass += heavy
            moment += heavy * middle
            turning.append((heavy, middle, spread * heavy / volume))
        center = moment / mass
        whole = sum(i + m * ((r := c - center) @ r * np.eye(3) - np.outer(r, r)) for m, c, i in turning)
        grip = max(GRIP.get(kind_of(self.parts[id]["material"]), USUAL) for id in ids)
        return Thing(sorted(ids, key=lambda id: -self.parts[id]["mass"]), [f for id in ids for f in self.forms[id]], mass, center, whole, grip, bool(set(ids) & set(self.what["hold"])))

    def _solid(self, id: str, shape) -> Manifold:
        try:
            if (body := meshed(shape, *ROUND)).closed:
                return body.raw
        except DesignError:  # it is too large to cut
            pass
        self.wrapped.append(id)
        return Manifold.hull_points(shape.drawn().points.astype(float))

    def _full(self, id: str, volume: float) -> float:
        """How much of a part is plastic, when it is printed with less inside."""
        skin = min(volume, SKIN * self.solids[id].surface_area())
        return (skin + (volume - skin) * self.what["infill"] / 100) / volume

    def _refine(self, pairs: list[tuple[int, int]]) -> None:
        """Cut parts again, with the small hollows that something else is in."""
        for i, j in pairs:
            for one, other in ((i, j), (j, i)):
                box = self.things[other].box
                for id in self.things[one].names if not self.things[one].added else ():
                    self.forms[id] = [form(c) for c in convex(self.solids[id], near=box)]

    def _tie(self, link: dict) -> Tie:
        joints = {j["id"]: j for j in self.report["joints"]}
        name, _, side = link["id"].partition(":")
        a, b = (self._still(joints[name][side]), joints[name][side]) if side else (joints[name]["a"], joints[name]["b"])
        return Tie(link["id"], link["kind"], self.place.get(a), self.place.get(b), np.array(link["origin"], float), np.array(link["axis"], float), tuple(link["range"]))

    def _stop_short(self) -> None:
        """Let a joint stop where its own two sides meet, which don't collide here. The build found out where that is."""
        for test in self.report.get("motion", []):
            for hit in test.get("hits", []):
                sides = {self.place.get(hit["a"]), self.place.get(hit["b"])}
                for i, tie in enumerate(self.ties):
                    if {tie.a, tie.b} == sides:
                        value, (low, high) = float(Linkage.planned(self.plan).settled({test["joint"]: hit["from"]})[i]), tie.range
                        tie.range = (max(low, value) if value <= 0 else low, min(high, value) if value >= 0 else high)

    def _still(self, gear: str) -> str | None:
        """What a gear without a hinge turns on: the heaviest of the parts that no joint moves."""
        still = [id for id in (self.plan["bodies"] or [[]])[0] if id in self.place and self.place[id] != self.place.get(gear)]
        return max(still, key=lambda id: self.parts[id]["mass"], default=None)

    def _order(self) -> tuple[list[tuple[int, int | None, int | None]], list[int]]:
        """Every thing with what it hangs on and by which joint, and the joints that are left, which close loops."""
        ties, moved = self.ties, {t.b for t in self.ties}
        first, geared = {self.plan["names"][id] for id in [*self.what["drive"], *self.plan["drivers"]]}, {i for relation in self.plan["relations"] for i, _ in relation}
        found, used, order = {None} | {i for i, t in enumerate(self.things) if t.held}, set(), []
        order += [(i, None, None) for i in found if i is not None]
        roots = sorted((i for i in range(len(self.things)) if i not in found), key=lambda i: (i in moved, -self.things[i].mass))
        while True:
            # Sliders first, since only a hinge can close a loop. Then those that someone may want to move, and those that gears move.
            ready = [i for i, t in enumerate(ties) if i not in used and (t.a in found) != (t.b in found)]
            if ready:
                i = min(ready, key=lambda i: (ties[i].kind != "slider", i not in first, i not in geared))
                child, parent = (ties[i].b, ties[i].a) if ties[i].a in found else (ties[i].a, ties[i].b)
                order.append((child, parent, i))
                found.add(child)
                used.add(i)
            elif left := [r for r in roots if r not in found]:
                order.append((left[0], None, None))
                found.add(left[0])
            else:
                return order, [i for i in range(len(ties)) if i not in used]

    def _model(self):
        spec = mujoco.MjSpec()
        spec.compiler.degree, spec.compiler.balanceinertia = False, True
        o = spec.option
        o.timestep, o.integrator, o.cone = STEP, mujoco.mjtIntegrator.mjINT_IMPLICITFAST, mujoco.mjtCone.mjCONE_ELLIPTIC
        o.impratio, o.noslip_iterations = 10, 4  # or else what rests on a slope creeps down it
        o.enableflags |= mujoco.mjtEnableBit.mjENBL_PRIMALNOSLIP | mujoco.mjtEnableBit.mjENBL_SPECULATIVE
        order, loops = self._order()
        bodies = {None: spec.worldbody}
        middle = lambda i: np.zeros(3) if i is None else self.things[i].middle
        for i, parent, tie in order:
            t, over = self.things[i], bodies[parent]
            m = t.turning * 1e-9 + 1e-13 * np.eye(3)
            bodies[i] = body = over.add_body(name=f"t{i}", pos=(t.middle - middle(parent)) * MM, mass=t.mass * 1e-3, ipos=[0, 0, 0], explicitinertial=True,
                                             fullinertia=[m[0, 0], m[1, 1], m[2, 2], m[0, 1], m[0, 2], m[1, 2]])
            if tie is not None:
                self._joint(body, self.ties[tie], tie, 1 if self.ties[tie].b == i else -1, t.middle)
            elif not t.held:
                body.add_freejoint()
            for k, one in enumerate(t.forms):
                self._geom(spec, body, one, f"m{i}_{k}", t)
        for i in loops:
            tie = self.ties[i]
            if tie.kind == "slider":
                raise DesignError(f"{tie.id} closes a loop of sliders, which can't be simulated")
            name = lambda n: "world" if n is None else f"t{n}"
            for along in (-10, 10):  # two points on its axis that stay together leave only the turning
                spec.add_equality(type=mujoco.mjtEq.mjEQ_CONNECT, objtype=mujoco.mjtObj.mjOBJ_BODY, name1=name(tie.a), name2=name(tie.b), solref=TIED[0], solimp=TIED[1],
                                  data=_filled((tie.origin + along * tie.axis - middle(tie.a)) * MM))
        joint = {"type": mujoco.mjtEq.mjEQ_JOINT, "objtype": mujoco.mjtObj.mjOBJ_JOINT, "solref": TIED[0], "solimp": TIED[1]}
        inside = {tie for *_, tie in order if tie is not None}
        for n, relation in enumerate(self.plan["relations"]):  # joints that gears tie together: each times its number, they add up to 0
            if not {i for i, _ in relation} <= inside:
                continue
            if len(relation) == 2:
                (i, a), (j, b) = relation
                spec.add_equality(name1=f"j{j}", name2=f"j{i}", data=_filled([0, -a / b]), **joint)
            else:
                tied = spec.add_tendon(name=f"g{n}")
                for i, times in relation:
                    tied.wrap_joint(f"j{i}", times)
                spec.add_equality(name1=f"g{n}", data=_filled([]), **joint | {"type": mujoco.mjtEq.mjEQ_TENDON, "objtype": mujoco.mjtObj.mjOBJ_TENDON})
        for a, b in self._apart():
            spec.add_exclude(bodyname1=f"t{a}", bodyname2=f"t{b}")
        servo = [id for id, i in self.plan["names"].items() if i in inside]
        for id in servo:
            spec.add_equality(name=f"s:{id}", name1=f"j{self.plan['names'][id]}", active=False, data=_filled([]), **joint | {"solref": STIFF, "solimp": HARD[1]})
        if (ground := self.what["ground"]) is not None:
            ground -= HOVER * any(t.held for t in self.things)
            spec.worldbody.add_geom(name="ground", type=mujoco.mjtGeom.mjGEOM_PLANE, size=[0, 0, 1], pos=[0, 0, ground * MM], friction=[self._friction(USUAL), SPIN, ROLL], solref=HARD[0], solimp=HARD[1])
        try:
            model = spec.compile()
        except ValueError as e:
            raise DesignError(f"this scene can't be simulated: {str(e).splitlines()[0][:200]}") from None
        for i, t in enumerate(self.things):
            t.body = model.body(f"t{i}").id
        for i in inside:  # a little resistance, so that what swings comes to rest within some seconds
            dof = model.joint(f"j{i}").dofadr[0]
            model.dof_damping[dof] = 1.5 * model.dof_M0[dof]
        return model, {id: model.equality(f"s:{id}").id for id in servo}

    def _joint(self, body, tie: Tie, i: int, way: int, middle: np.ndarray) -> None:
        low, high = tie.range
        body.add_joint(name=f"j{i}", type=mujoco.mjtJoint.mjJNT_SLIDE if tie.kind == "slider" else mujoco.mjtJoint.mjJNT_HINGE, pos=(tie.origin - middle) * MM, axis=way * tie.axis,
                       limited=tie.kind == "slider" or high - low < 360, range=[low / tie.unit, max(high, low + .01) / tie.unit], solref_limit=HARD[0], solimp_limit=HARD[1])

    def _friction(self, usual: float) -> float:
        given = self.what["friction"]
        return usual if given is None else given

    def _geom(self, spec, body, one: tuple, name: str, t: Thing) -> None:
        # Round things get friction against rolling, or they would roll for ever.
        more = {"friction": [self._friction(t.grip), SPIN, ROLL], "condim": 6 if one[0] in ("ball", "cylinder") else 3, "solref": HARD[0], "solimp": HARD[1]}
        if one[0] == "mesh":
            spec.add_mesh(name=name, uservert=((one[1] - t.middle) * MM).ravel().tolist())
            body.add_geom(type=mujoco.mjtGeom.mjGEOM_MESH, meshname=name, **more)
        else:
            kind, size, middle, turned = one
            body.add_geom(type=KINDS[kind], size=size * MM, pos=(middle - t.middle) * MM, quat=turned, **more)

    def _apart(self) -> set[tuple[int, int]]:
        """Pairs of things that don't collide: those with a joint or gears between them, and those that are inside each other by design."""
        pairs = [(t.a, t.b) for t in self.ties] + [(self.place.get(j["a"]), self.place.get(j["b"])) for j in self.report["joints"]]
        pairs += [(self.place.get(p["id"]), self.place.get(other)) for p in self.report["parts"] for other in p["touching"]]
        pairs += [(self.place.get(o["a"]), self.place.get(o["b"])) for o in self.report["overlaps"]]
        return {(min(p), max(p)) for p in pairs if None not in p and p[0] != p[1]}

    # -- running ----------------------------------------------------------------------

    def _begin(self) -> tuple[np.ndarray, dict[str, float]]:
        """Where everything starts. Things that are inside each other there are moved apart gently first, since the engine would shoot
        them away. Also returns how far each of those had to move, in mm."""
        m, d = self.model, self.data
        at = {id: way(0.0) for id, way in self.drive.items()} | self.what["start"]
        if at:
            try:
                state = Linkage.planned(self.plan).settled(at)
            except Locked:
                raise DesignError("its joints can't all start there, since they form a loop") from None
            for i, value in enumerate(state):
                if (joint := mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, f"j{i}")) >= 0:
                    d.qpos[m.jnt_qposadr[joint]] = value / self.ties[i].unit
        for id, value in at.items():
            self.aim(id, value)
        mujoco.mj_forward(m, d)
        if not any(deep > .02 for deep in self.meets().values()):
            return d.qpos.copy(), {}
        before, m.opt.gravity[2] = self.poses(), 0
        for _ in range(150):
            mujoco.mj_step(m, d)
            d.qvel[:] = 0
        m.opt.gravity[2] = -9.81
        mujoco.mj_forward(m, d)
        far = np.linalg.norm(self.poses()[:, :3] - before[:, :3], axis=1)
        return d.qpos.copy(), {t.names[0]: float(v) for t, v in zip(self.things, far) if v > 1}

    def reset(self) -> None:
        """Everything back to where it starts."""
        mujoco.mj_resetData(self.model, self.data)
        self.data.qpos[:] = self.began
        self.hand, self.pulling, self.mine = None, 0.0, {}
        for id, way in self.drive.items():
            self.aim(id, way(0.0))
        mujoco.mj_forward(self.model, self.data)

    def aim(self, joint: str, value: float | None, speed: float = 0) -> None:
        """Take a joint to a place, whatever force that needs, or let go of it. It never goes beyond its stops. speed: how fast it should go there."""
        i, tie = self.servo[joint], self.ties[self.plan["names"][joint]]
        self.data.eq_active[i] = value is not None
        if value is not None:
            self.model.eq_data[i, 0] = min(max(value + 2 * STIFF[0] * speed, tie.range[0]), tie.range[1]) / tie.unit

    def _weigh(self) -> None:
        """Make each driven joint as firm as if all that gears and loops tie to it sat on it. The engine goes by what the joint carries
        itself, so a light pinion or crank would give way. Any firmer, and it would push through a wall. A loop that is stretched out can't move
        at all, so nothing counts as heavier than everything together."""
        m, d, off = self.model, self.scales, mujoco.mjtDisableBit
        kept, d.qpos[:], d.eq_active[:] = m.opt.disableflags, self.data.qpos, m.eq_active0
        m.opt.disableflags |= off.mjDSBL_CONTACT | off.mjDSBL_LIMIT | off.mjDSBL_GRAVITY
        for id in {*self.drive, *self.mine}:
            joint, gave = m.joint(f"j{self.plan['names'][id]}"), []
            n, dof, free = joint.id, joint.dofadr[0], m.body_weldid > 0
            for d.qfrc_applied[dof] in (1, 0):
                mujoco.mj_forward(m, d)
                gave.append(d.qacc[dof])
            lever = np.cross(d.xaxis[n], d.xipos - d.xanchor[n])[free]
            most = m.body_mass[free].sum() if m.jnt_type[n] == mujoco.mjtJoint.mjJNT_SLIDE else m.body_mass[free] @ (lever ** 2).sum(axis=1) + m.body_inertia[free].sum()
            m.dof_invweight0[dof] = min(self.own[dof], max(gave[0] - gave[1], 1 / most))
        m.opt.disableflags = kept

    def take(self, joint: str, to: float | None) -> None:
        """Somebody moves a joint by hand, or lets go of it. What the scene wanted it to do no longer counts."""
        if to is None:
            self.mine[joint] = None
            return self.aim(joint, None)
        low, high = self.ties[self.plan["names"][joint]].range
        self.mine[joint] = ((self.mine.get(joint) or (self.value(joint), 0))[0], min(max(to, low), high))

    def _follow(self, joint: str) -> None:
        """Bring a joint nearer to where the hand on it is."""
        now, to = self.mine[joint]
        low, high = self.ties[self.plan["names"][joint]].range
        most = min(high - low, 360) / SWEEP
        speed = min(max((to - now) / BEHIND, -most), most)
        self.mine[joint] = (now + speed * STEP, to)
        self.aim(joint, now + speed * STEP, speed)

    def value(self, joint: str) -> float:
        """Where a joint stands, in degrees or mm."""
        i = self.plan["names"][joint]
        return float(self.data.qpos[self.model.joint(f"j{i}").qposadr[0]] * self.ties[i].unit)

    def _where(self, thing: Thing, point) -> np.ndarray:
        """Where a point of the model is now, in metres."""
        return self.data.xpos[thing.body] + self.data.xmat[thing.body].reshape(3, 3) @ ((np.asarray(point, float) - thing.middle) * MM)

    def push(self, name: str, point, force) -> None:
        """Add a force in newtons for the next step. point: where on the part, in the model's coordinates."""
        t = self.things[self.place[name]]
        mujoco.mj_applyFT(self.model, self.data, np.asarray(force, float), np.zeros(3), self._where(t, point), t.body, self.data.qfrc_applied)

    def grab(self, name: str, point, to) -> None:
        """Pull a point of a part towards a place, in mm, as a hand would with a rubber band."""
        t, across, idle = self.things[self.place[name]], np.zeros((3, self.model.nv)), np.zeros((3, self.model.nv))
        if self.hand and self.hand[0] is t and np.array_equal(self.hand[1], point):
            self.hand = (*self.hand[:2], np.asarray(to, float), self.hand[3])
            return
        mujoco.mj_jac(self.model, self.data, across, None, self._where(t, point), t.body)
        mujoco.mj_solveM(self.model, self.data, idle, across)
        light = np.trace(across @ idle.T) / 3
        self.hand = (t, np.asarray(point, float), np.asarray(to, float), 1 / light if light > 1e-9 else 0.0)

    def _pull(self) -> None:
        t, point, to, heavy = self.hand
        here, across = self._where(t, point), np.zeros((3, self.model.nv))
        mujoco.mj_jac(self.model, self.data, across, None, here, t.body)
        force = heavy * HAND * (HAND * (to * MM - here) - 2 * across @ self.data.qvel)
        self.pulling = float(np.linalg.norm(force))
        self.push(t.names[0], point, force)

    def step(self) -> None:
        now, d = self.data.time, self.data
        d.qfrc_applied[:] = 0
        if round(now / STEP) % WEIGH == 0:
            self._weigh()
        for id, way in self.drive.items():
            if id not in self.mine:
                self.aim(id, way(now), (way(now + STEP) - way(now)) / STEP)
        for id, held in self.mine.items():
            if held:
                self._follow(id)
        for p in self.what["push"]:
            if p["from"] <= now < p["to"]:
                self.push(p["part"], p["at"], p["force"])
        if self.hand:
            self._pull()
        mujoco.mj_step(self.model, d)
        if any(d.warning[k].number for k in (mujoco.mjtWarning.mjWARN_BADQPOS, mujoco.mjtWarning.mjWARN_BADQVEL, mujoco.mjtWarning.mjWARN_BADQACC)):
            raise DesignError("the simulation got out of hand", "look for parts that start inside each other, and for joints that contradict each other")

    # -- looking at it ------------------------------------------------------------------

    def poses(self) -> np.ndarray:
        """For each thing, where the model's origin went and how it turned: x, y, z in mm and a quaternion (w, x, y, z)."""
        body = [t.body for t in self.things]
        turn, middle = self.data.xmat[body].reshape(-1, 3, 3), np.array([t.middle for t in self.things])
        return np.hstack([self.data.xpos[body] / MM - np.einsum("nij,nj->ni", turn, middle), self.data.xquat[body]])

    def matrices(self) -> dict[str, np.ndarray]:
        """Where each part is, as a 3 x 4 matrix."""
        return {name: np.column_stack([self.data.xmat[t.body].reshape(3, 3), pose[:3]]) for t, pose in zip(self.things, self.poses()) for name in t.names}

    def meets(self) -> dict[tuple[int, int], float]:
        """The pairs of things that touch now, with how deep they are inside each other in mm. The ground is -1."""
        number = {t.body: i for i, t in enumerate(self.things)} | {0: -1}
        out: dict[tuple[int, int], float] = {}
        for c in self.data.contact[:self.data.ncon]:
            pair = tuple(sorted(number[int(self.model.geom_bodyid[g])] for g in c.geom))
            if c.dist < .0002:
                out[pair] = max(out.get(pair, 0), -c.dist / MM)
        return out


def _path(way, start: float):
    """Where a driven joint should be at each moment. way: a place to go to in two seconds, or pairs of a second and a place."""
    times, places = map(np.array, zip(*(way if isinstance(way, list) else [(0, start), (2, way)])))

    def at(now: float) -> float:
        i = int(np.searchsorted(times, now, side="right")) - 1
        if i < 0 or i == len(times) - 1:
            return float(places[max(i, 0)])
        part = (now - times[i]) / (times[i + 1] - times[i])
        return float(places[i] + (places[i + 1] - places[i]) * part * part * (3 - 2 * part))  # it starts and stops gently
    return at


def run(scene: Scene, seconds: float) -> dict:
    """Let it go for some seconds, and tell what happened to each thing and joint."""
    m, d, things = scene.model, scene.data, scene.things
    title = lambda i: things[i].names[0] if i >= 0 else "the ground"
    inside = [[*map(title, pair), round(deep, 1)] for pair, deep in scene.meets().items() if deep > 1]
    first, since, tipped = scene.matrices(), np.zeros(len(things)), {}
    spot = lambda: np.array([d.xipos[t.body] for t in things]) / MM
    level = lambda: np.array([d.xmat[t.body].reshape(3, 3) @ first_up for t, first_up in zip(things, ups)])[:, 2]
    ups = [first[t.names[0]][2, :3] for t in things]  # what pointed up at the start, as the thing itself sees it
    start, joints = spot(), {id: [scene.value(id)] for id in scene.servo}
    needs, now_needs = {id: 0.0 for id in scene.drive}, {id: 0.0 for id in scene.drive}
    for n in range(round(seconds / STEP)):
        scene.step()
        for id in scene.drive:
            rows = (d.efc_type == mujoco.mjtConstraint.mjCNSTR_EQUALITY) & (d.efc_id == scene.servo[id])
            now_needs[id] += .05 * (float(np.abs(d.efc_force[rows]).max(initial=0)) - now_needs[id])  # without the shortest jolts
            needs[id] = max(needs[id], now_needs[id])
        if n % 5:
            continue
        speed = np.array([np.linalg.norm(d.cvel[t.body][3:]) for t in things]) / MM
        turning = np.degrees([np.linalg.norm(d.cvel[t.body][:3]) for t in things])
        since[(speed > STILL[0]) | (turning > STILL[1])] = d.time
        for i in np.flatnonzero(level() < math.cos(math.radians(TIPPED))):
            tipped.setdefault(int(i), round(d.time, 2))
        for id, seen in joints.items():
            seen.append(scene.value(id))
    end, last, meets = spot(), scene.matrices(), scene.meets()
    hung = {i for tie in scene.ties for i in (tie.a, tie.b) if i is not None and m.body_parentid[things[i].body]}  # moved by a joint, on something that may move itself

    def told(i: int, t: Thing) -> dict:
        a, b = first[t.names[0]][:, :3], last[t.names[0]][:, :3]
        return {"names": t.names, "held": t.held, "added": t.added, "hung": i in hung or bool(m.body_jntnum[t.body]) and m.jnt_type[m.body_jntadr[t.body]] != mujoco.mjtJoint.mjJNT_FREE,
                "moved": [round(float(v), 1) + 0.0 for v in end[i] - start[i]], "turned": round(math.degrees(math.acos(np.clip((np.trace(a.T @ b) - 1) / 2, -1, 1))), 1),
                "tipped": None if t.round else tipped.get(i), "on": sorted({title(o) for pair in meets if i in pair for o in pair if o != i}),
                "rest": None if since[i] > d.time - .1 else round(float(since[i]), 2)}
    return {"kind": "scene", "seconds": seconds, "things": [told(i, t) for i, t in enumerate(things)], "inside": inside, "shifted": {k: round(v, 1) for k, v in scene.shifted.items()},
            "snug": scene.snug, "wrapped": scene.wrapped, "friction": scene._friction(USUAL), "infill": scene.what["infill"], "out": scene.plan["out"],
            "joints": [{"id": id, "kind": tie.kind, "from": round(seen[0], 1), "to": round(seen[-1], 1), "low": round(min(seen), 1), "high": round(max(seen), 1), "range": list(tie.range),
                        "aim": round(scene.drive[id](d.time), 1) if id in scene.drive else None, "needs": needs.get(id)}
                       for id, seen in joints.items() if id in scene.drive or id in scene.plan["drivers"] for tie in [scene.ties[scene.plan["names"][id]]]]}
