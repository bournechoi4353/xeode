"""Tests of a design: moving its joints, loading its parts, and letting it stand, fall or run. Each says in a few lines what it found."""
from __future__ import annotations

import math

UNIT = {"hinge": "deg", "slider": "mm"}


def number(value: float, digits: int = 1) -> str:
    said = f"{round(value, digits) + 0.0:.{digits}f}"
    return said.rstrip("0").rstrip(".") if "." in said else said


def point(values) -> str:
    return f"({', '.join(map(number, values))})"


def size(values) -> str:
    return " x ".join(map(number, values))


def moved(test: dict) -> str:
    """How far a joint was moved: "lid_hinge 0 to 110 deg"."""
    return f"{test['joint']} {number(test['range'][0])} to {number(test['range'][1])} {UNIT[test['kind']]}"


def motion_faults(test: dict) -> list[str]:
    """What went wrong while a joint moved, one line each."""
    if "problem" in test:
        return [f"FAULT {test['problem']}"]
    unit, rows = UNIT[test["kind"]], []
    if test["stuck"]:
        low, high = map(number, test["stuck"])
        rows.append(f"FAULT {test['joint']}: " + (f"its loop of joints only lets it go from {low} to {high} {unit}" if low != high else "it can't move at all, since its loop of joints has no play"))
    if test["hits"]:
        first, *rest = test["hits"]
        where = lambda hit: f"{hit['a']} runs into {hit['b']} at {number(hit['from'])} {unit}, near {point(hit['at'])}"
        said = f"HIT {test['joint']}: {where(first)}, and then overlaps it by up to {size(first['size'])} mm"
        said += "".join(f"; {where(hit)}" for hit in rest)
        if by := first.get("along"):
            said += f". {first['a']} only moves because it touches {by}; if it should stay, or turn by itself, say so with fasten() or its own pivot()"
        rows.append(said)
    return rows


def unseen(a: str, b: str, broken: str) -> str:
    """Why nobody knows if two parts run into each other."""
    return f"not tested for {a} hitting {b}, " + (f"since the surface of {broken} is broken" if broken else "which overlap already")


def motion_rows(report: dict) -> list[str]:
    """What a build found by moving every joint by itself."""
    tests = report.get("motion", [])
    rows = [row for t in tests for row in motion_faults(t)]
    clear = [t for t in tests if not motion_faults(t)]
    if free := [t for t in clear if not t["skipped"]]:
        said = "joints move freely: " + ", ".join(moved(t) for t in free)
        if out := sorted({id for t in free for id in t["out"]}):
            said += f" (with {', '.join(out)} taken out)"
        rows.append(said)
    rows += [f"{moved(t)}: {'; '.join(unseen(*s) for s in t['skipped'])}" for t in clear if t["skipped"]]
    rows += [f"{t['joint']} could go from {number(t['cut'][0])} to {number(t['cut'][1])} {UNIT[t['kind']]}, but {t['cut'][2]} moves along and is at the end of its own range there" for t in clear if t.get("cut")]
    rows += [f"{t['joint']}: {t['close']['a']} passes {t['close']['b']} by only {number(t['close']['gap'], 2)} mm at {number(t['close']['value'])} {UNIT[t['kind']]}" for t in clear if t["close"]]
    rows += [f"{d['part']} touches {d['with']} and {d['or']}; the test let it stay with {d['with']}. If it moves with {d['or']}: fasten({d['or']}, {d['part']})" for d in report.get("doubts", [])]
    return rows


# -- stress ----------------------------------------------------------------------

WAYS = {"down": (0, 0, -1), "up": (0, 0, 1), "to the right": (1, 0, 0), "to the left": (-1, 0, 0), "to the back": (0, 1, 0), "to the front": (0, -1, 0)}
SLANT = "slant"  # in place of the axis that points up, for a part that is printed at a slant
FACTOR = 2  # how many times the load a part should hold, when nobody says
DENTS = 1.5  # and a ball bearing, for shocks and the highest load it ever gets
ROUGH = .1  # a result that a finer mesh still changed by more than this is worth a remark
FAR = .1  # of a part's length; an estimate for small bends is no good beyond it
LIMITS = {  # what the estimates are for and leave out, by the kind of test
    "stress": ("parts", "solid, even material and small bends; no contact, wear, heat or shocks"),
    "teeth": ("gears", "one pair of teeth carries it all at its tip, on straight shafts; no shocks, no heat, no wear from long use"),
    "bearing": ("bearings", "its maker's static rating, with round, stiff seats; no wear from long use, no heat"),
}


def force(push) -> str:
    """A load in words: "50 N down"."""
    if isinstance(push, (int, float)):
        return f"{number(abs(push))} N {'pushing in' if push > 0 else 'pulling out'}"
    size = math.hypot(*push)
    word = next((word for word, way in WAYS.items() if math.dist(way, [v / size for v in push]) < 1e-6), "")
    return f"{number(size)} N {word or f'along {point(push)}'}"


def holds(t: dict) -> tuple[float, str]:
    """How many times the load a tested part holds, and what gives first: the "material", or the bond between its "layers"."""
    whole = t["strength"] / max(t["stress"]["most"], 1e-9)
    split = t["across"] / max(t["pull"][t["up"]]["most"], 1e-9) if t["layered"] else math.inf
    return (split, "layers") if split < whole else (whole, "material")


LAID = {"x": "left", "y": "front", "z": "bottom"}  # the side on the plate when that axis points up


def standing(up: str) -> str:
    """How a part is printed: "printed with z up"."""
    return "printed at a slant, as export lays it" if up == SLANT else f"printed with {up} up"


def times(value: float, wanted: float = 0) -> str:
    """How many times its load something holds. If that is just under what is wanted, it isn't rounded up to it."""
    said = number(value, 1 if value < 10 else 0) if value < 100 else "over 100"
    return said if value >= wanted or float(said) < wanted else number(math.floor(value * 100) / 100, 2)


def rough(value: float) -> str:
    """Two digits that count, such as 0.034, 3.4 or 340."""
    return number(value, max(0, 1 - math.floor(math.log10(abs(value))))) if value and abs(value) < 100 else number(round(value, 1 - math.floor(math.log10(abs(value)))) if value else 0, 0)


def verdict(t: dict) -> str:
    """OK or TOO WEAK, and why, in one line."""
    factor, first = holds(t)
    weak = t["pull"][t["up"]] if first == "layers" else t["stress"]
    said = f"{'OK' if factor >= t['wanted'] else 'TOO WEAK'}: safety factor {times(factor, t['wanted'])}, wanted {number(t['wanted'])}. "
    if first == "layers":
        said += f"Its printed layers would split first, at {point(weak['at'])}: {number(weak['most'])} of the {number(t['across'])} N/mm2 they hold, {standing(t['up'])}"
    else:
        said += f"Most stressed at {point(weak['at'])}: {number(weak['most'])} of {number(t['strength'])} N/mm2"
    return said


def advice(t: dict) -> list[str]:
    """What would make a part stronger, where that is plain to see."""
    factor, first = holds(t)
    if factor >= 2 * t["wanted"]:
        return []
    rows, weak = [], t["pull"][t["up"]] if first == "layers" else t["stress"]
    if weak["corner"]:
        rows.append("that is a sharp inner corner: a fillet there helps")
    if first == "layers":
        best, up = max((holds(t | {"up": up})[0], up) for up in t["pull"])
        if best > 1.3 * factor:
            rows.append(f"{standing(up)}, its safety factor would be {times(best)}: lay(\"{t['part']}\", \"{LAID[up]}\")" if up in LAID else f"{standing(up)}, its safety factor would be {times(best)}")
    return rows


def bent(t: dict) -> str:
    far = t["bend"]["most"]
    return f"up to {number(far, 2)} mm, at {point(t['bend']['at'])}" if far >= .01 else "less than 0.01 mm"


def stress_rows(t: dict) -> list[str]:
    """What a stress test was, and what it found."""
    return [f"{t['part']} in {t['material']}, held at {', '.join(t['held'])}; {', '.join(f'{force(push)} on {about}' for about, push in t['pushed'])}",
            "; ".join([verdict(t), *advice(t)]), f"it bends {bent(t)}", *remarks(t)]


def remarks(t: dict) -> list[str]:
    """Why the numbers of a stress test may be off."""
    rows = []
    if t["bend"]["most"] > FAR * t["length"]:
        rows.append("that is too far for this kind of estimate: the real part bends in another way")
    if t["change"] > ROUGH:
        rows.append(f"these numbers are rough: a finer mesh still changed them by {number(t['change'] * 100, 0)} %")
    return rows


def basis(tests: list[dict]) -> str:
    """What the estimates stand on, for the end of an answer."""
    kinds = [k for k in LIMITS if any(t["kind"] == k for t in tests)]
    taken = dict.fromkeys(f"{m['material']} as {m['taken']}{f' ({remark})' if (remark := m['remark']) else ''}" for t in tests for m in t.get("gears", [t]) if "taken" in m)
    said = [LIMITS[k][1] if len(kinds) == 1 else f"for {LIMITS[k][0]}, {LIMITS[k][1]}" for k in kinds]
    return ". ".join([f"an estimate, not proof that it is safe: {said[0]}", *(s[0].upper() + s[1:] for s in said[1:]), *(["; ".join(taken)] if taken else [])])


def margin(t: dict) -> float:
    """How many times its load something holds."""
    return t["holds"] if t["kind"] == "bearing" else (snaps if t["kind"] == "teeth" else holds)(t)[0]


def ok(t: dict) -> bool:
    if t["kind"] in LIMITS:
        return margin(t) >= t["wanted"] and (t["kind"] != "teeth" or wears(t) >= 1)
    return not motion_faults(t) and not t["skipped"]


def brief(t: dict) -> str:
    """The result of a saved test in a few words."""
    if t["kind"] == "teeth" and margin(t) >= t["wanted"] and not ok(t):
        return f"TOO WEAK, the teeth would dent each other: {number(t['press'], 0)} of {number(t['holds'], 0)} N/mm2"
    if t["kind"] in LIMITS:
        return f"{'ok' if ok(t) else 'TOO WEAK'}, safety factor {times(margin(t), t['wanted'])} of {number(t['wanted'])}"
    return "ok" if ok(t) else "; ".join(motion_faults(t) or [unseen(*s) for s in t["skipped"]])


def told(t: dict) -> list[str]:
    """What a test was, what it found, and what that stands on."""
    if t["kind"] not in LIMITS:
        return motion_rows({"motion": [t]})
    return [*{"stress": stress_rows, "teeth": teeth_rows, "bearing": bearing_rows}[t["kind"]](t), basis([t])]


# -- bearings and teeth ----------------------------------------------------------------

def bearing_rows(t: dict) -> list[str]:
    """What a bearing had to carry, and how it does."""
    static = t["static"]
    load = [f"{number(t[k], 0) if k != 'tilt' else number(t[k])} {unit}" for k, unit in (("radial", "N across its axis"), ("axial", "N along it"), ("tilt", "N m that tilts it")) if t[k]]
    limit = {"across": f"It takes {number(static['radial'], 0)} N across its axis before its balls dent the rings", "along": f"Along its axis it takes only {number(static['axial'], 0)} N",
             "all": f"It takes {number(static['radial'], 0)} N across its axis, or {number(static['axial'], 0)} N along it, or {number(static.get('tilt', 0))} N m of tilting, and this is {number(100 / t['holds'], 0)} % of what it takes in all"}[t["limit"]]
    alone = ["its maker says that a bearing of this kind shouldn't carry a load across its axis alone: press something along the axis on it, or take another one"] if "tilt" in static and not t["axial"] and not t["tilt"] else []
    return [f"{t['id']}, {t['what']}{f', each of the {number(t["qty"])}' if t['qty'] > 1 else ''}: {' and '.join(load)}",
            f"{'OK' if ok(t) else 'TOO WEAK'}: safety factor {times(t['holds'], t['wanted'])}, wanted {number(t['wanted'])}. {limit}", *alone]


def snaps(t: dict) -> tuple[float, dict]:
    """How many times the load the teeth of a pair of gears hold at their feet, and the gear whose teeth break first."""
    return min(((g["strength"] / max(g["stress"], 1e-9), g) for g in t["gears"]), key=lambda found: found[0])


def wears(t: dict) -> float:
    """How many times the load the faces of the teeth take before they dent. The pressure grows with the root of the force."""
    return (t["holds"] / max(t["press"], 1e-9)) ** 2


def teeth_rows(t: dict) -> list[str]:
    """What a pair of gears had to hold, and how it does."""
    a, b = t["gears"]
    (factor, weak), dents = snaps(t), wears(t)
    strong, enough = b if weak is a else a, factor >= t["wanted"]
    feet = f"safety factor {times(factor, t['wanted'])}, wanted {number(t['wanted'])}. The teeth of {weak['id']} would break first: {number(weak['stress'])} of {number(weak['strength'])} N/mm2 at their feet; those of {strong['id']} hold {times(strong['strength'] / max(strong['stress'], 1e-9))} times this load"
    touch = f"where the teeth touch, they press with {number(t['press'], 0)} N/mm2, and {'dent from' if dents < 1 else 'take'} {number(t['holds'], 0)}"
    return [f"{t['joint']}: {number(a['torque'], 2)} N m on {a['id']} ({a['teeth']} teeth, {a['material']}), so {number(b['torque'], 2)} N m on {b['id']} ({b['teeth']} teeth, {b['material']}); {number(t['face'], 2)} mm of face",
            *([f"{'OK' if enough else 'TOO WEAK'}: {feet}", touch] if dents >= 1 or not enough else [f"TOO WEAK: {touch}", f"their feet are strong enough: {feet}"]),
            f"a face of {number(t['face'] * max(t['wanted'] / factor, 1 / dents))} mm would just do",
            *([f"{' and '.join(f'plain {name} counts as {taken}' for name, taken in plain.items())}; write the grade if the gear is sold in a better one, such as \"steel 1045\", \"steel 4140\" or \"aluminum 7075\""]
              if not ok(t) and (plain := {g["material"]: g["taken"] for g in t["gears"] if g["material"].lower() in ("steel", "aluminum", "aluminium")}) else []),
            *(f"{g['id']} has only {number(g['rim'])} mm of metal {'behind' if g['ring'] else 'under'} its teeth, which bends along and makes them {number(g['thin'])} times weaker; "
              f"from {number(g['enough'])} mm on it doesn't{', nor in a housing that it sits tight in' if g['ring'] else ''}" for g in t["gears"] if g["thin"] > 1.05),
            f"force between them {number(t['force'], 0)} N, which also pushes their shafts apart with {number(t['aside'], 0)} N"]


# -- scenes ------------------------------------------------------------------------

def _went(thing: dict, alone: bool) -> str:
    """What a loose thing did: "phone slides 12 mm, and rests on stand after 0.8 s"."""
    (x, y, z), name = thing["moved"], "+".join(thing["names"])
    along = math.hypot(x, y)
    if thing["tipped"] is not None:
        said = f"{name} TIPS OVER after {number(thing['tipped'])} s"
    elif z < -2 and -z > along / 3:
        said = f"{name} falls {number(-z, 0)} mm" + (f" and goes {number(along, 0)} mm sideways" if along > 5 else "")
    elif max(along, abs(z)) >= 1:
        said = f"{name} moves {number(math.hypot(along, z), 0)} mm"
    else:
        said = f"{name} tilts {number(thing['turned'])} deg"
    if not alone:
        said += " (nothing fastens it)"
    on = f"on {', '.join(thing['on'])}" if thing["on"] else "in the air"
    return said + (", and still moves at the end" if thing["rest"] is None else f", and rests {on} after {number(thing['rest'])} s")


def _turned(joint: dict) -> str:
    """What a joint did, by itself or driven."""
    unit, said = UNIT[joint["kind"]], f"{joint['id']}: "
    if joint["aim"] is None:
        if abs(joint["to"] - joint["from"]) < .5:
            return said + f"stays at {number(joint['to'])} {unit}"
        stop = any(abs(joint["to"] - end) < .5 for end in joint["range"])
        return said + f"goes from {number(joint['from'])} to {number(joint['to'])} {unit} by itself" + (", where it stops" if stop else "")
    takes = f"{rough(joint['needs'] * 1000)} N mm" if joint["kind"] == "hinge" else f"{rough(joint['needs'])} N"
    if abs(joint["to"] - joint["aim"]) > max(1, .03 * abs(joint["aim"] - joint["from"])):
        return said + f"DOESN'T GET THERE: only to {number(joint['to'])} of {number(joint['aim'])} {unit}, even with {takes}"
    return said + f"driven to {number(joint['to'])} {unit}, which takes up to {takes}"


def scene_rows(t: dict) -> list[str]:
    """What happened in a scene."""
    rows = [f"FAULT {a} starts {number(deep)} mm inside {b}, so this isn't real" for a, b, deep in t["inside"]]
    if t["shifted"]:
        rows.append("started inside something, and was moved out first: " + ", ".join(f"{name} by {number(by)} mm" for name, by in t["shifted"].items()))
    if t["snug"]:
        rows.append("taken to hold together, since the hole between them is too fine to simulate: " + ", ".join(" and ".join(pair) for pair in t["snug"]))
    if t["wrapped"]:
        rows.append(f"simulated without its hollows, since it can't be cut into pieces: {', '.join(t['wrapped'])}")
    if t["seconds"] >= .2:
        free = [x for x in t["things"] if not x["held"] and not x["hung"]]
        main = next((x for x in free if not x["added"]), None) if not any(x["held"] for x in t["things"]) else None
        still = lambda x: max(map(abs, x["moved"])) < 1 and x["turned"] < 1 and x["tipped"] is None
        rows += [_went(x, x["added"] or x is main) for x in free if not still(x)]
        rows += [_turned(j) for j in t["joints"]]
        if calm := [x["names"][0] for x in t["things"] if not x["hung"] and still(x)]:
            rows.append(f"stays in place: {', '.join(calm)}")
    return rows


def scene_basis(t: dict) -> str:
    """What was worked out and what was only moved, for the end of an answer."""
    driven = [j["id"] for j in t["joints"] if j["aim"] is not None]
    said = f"simulated for {number(t['seconds'])} s: gravity, contact, friction {number(t['friction'], 2)}, and joints without play or friction"
    said += f"; only moved, not simulated: {', '.join(driven)}" if driven else ""
    said += f"; without {', '.join(t['out'])}" if t["out"] else ""
    return said + f". Parts are rigid and {'solid' if t['infill'] == 100 else 'printed with ' + number(t['infill']) + ' % infill'}. An estimate, not proof"
