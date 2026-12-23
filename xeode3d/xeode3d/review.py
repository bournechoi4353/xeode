"""What someone who builds things would ask about a design: what holds each part, what is bought, and which gears run together."""
from __future__ import annotations

import re

from .testing import number, point

THINGS = set("""motor motors neo falcon kraken cim servo servos stepper bearing bearings bushing bushings screw screws bolt bolts nut nuts locknut locknuts washer washers
    rivet rivets insert inserts spring springs belt belts chain battery batteries pcb encoder sensor magnet magnets switch fan relay camera standoff standoffs""".split())
MADE = set("""mount plate bracket holder case cover housing block clamp cap adapter adaptor spacer box tray base frame fork boss post hub gear pinion pulley sprocket seat pocket
    retainer carrier cage guard lid support arm shield ring sleeve tab tower plug knob wall panel stand cradle slot clip strap saddle collar wrench tool jig template""".split())


def bought(id: str) -> bool:
    """Whether a part's name says that it is something one buys, such as left_motor, but not motor_mount."""
    words = set(re.split(r"[_\d]+", id))
    return bool(words & THINGS) and not words & MADE


def review(report: dict, touch: set[frozenset], teeth: dict[str, bool], bearings: set[str] = frozenset()) -> dict:
    """touch: pairs of parts that touch. teeth: the parts that are gears, and whether the bore of each is just round."""
    ids = [p["id"] for p in report["parts"]]
    top = {id: id for id in ids}

    def root(id: str) -> str:
        while top[id] != id:
            id = top[id]
        return id
    for group in [[*g["parts"], *g["by"]] for g in report["fastened"]] + [[j["a"], j["b"]] for j in report["joints"] if j["kind"] != "gears"]:
        known = [id for id in group if id in top]
        for other in known[1:]:
            top[root(other)] = root(known[0])
    mass: dict[str, float] = {}
    for p in report["parts"]:
        mass[root(p["id"])] = mass.get(root(p["id"]), 0) + p["mass"]
    main = max(mass, key=mass.get, default="")
    loose = [id for id in ids if root(id) != main]
    beside = {root(id) for pair in touch for id in pair if len({root(o) for o in pair}) > 1}
    paired = {id for j in report["joints"] if j["kind"] == "gears" for id in (j["a"], j["b"])}
    held = {id: {o for g in report["fastened"] if id in g["parts"] for o in g["parts"] if o != id} for id in teeth}
    screwed = {id for g in report["fastened"] if g["by"] for id in g["parts"]}
    slips = [id for id, plain in teeth.items() if plain and id in paired and held[id] and id not in screwed and not held[id] & bearings]
    return {"floating": [id for id in loose if root(id) not in beside], "resting": [id for id in loose if root(id) in beside],
            "bought": [p["id"] for p in report["parts"] if not p["buy"] and bought(p["id"])], "unpaired": [id for id in teeth if id not in paired], "slips": slips}


def rows(found: dict) -> list[str]:
    said = lambda key, text: [f"{', '.join(found[key])} {text[len(found[key]) > 1]}"] if found.get(key) else []
    thin = found.get("thin", {"parts": []})
    return [f"CHECK {row}" for row in (
        *said("floating", ("touches nothing, so it floats", "touch nothing, so they float")),
        *said("resting", ("only touches what is beside it: screws, a joint, hinge, snap or fasten() would hold it", "only touch what is beside them: screws, joints, hinge, snap or fasten() would hold them")),
        *said("bought", ('sounds bought, but has no buy="what to order", so it counts as a part to make', 'sound bought, but have no buy="what to order", so they count as parts to make')),
        *said("slips", ("has a plain round bore, so nothing turns it with its shaft: use a bore such as \"8 key\", \"1/2 hex\" or \"5 D\", model its key, pin or set screw, or tell the user how it grips (press fit, glue)",
                        "have plain round bores, so nothing turns them with their shafts: use bores such as \"8 key\", \"1/2 hex\" or \"5 D\", model their keys, pins or set screws, or tell the user how they grip (press fit, glue)")),
        *(f"{id} has {count} openings around its axis that nothing goes through. What turns is made light by a solid disc, sunk between its hub and its rim, not by holes: "
          "wheel(od, width, bore=, deep=) and gear(...) do that" for id, count in found.get("riddled", ())),
        *([f"walls under {number(thin['limit'])} mm come out weak or not at all: {', '.join(f'{id} has one of {number(mm, 2)} mm at {point(at)}' for id, mm, at in thin['parts'])}"] if thin["parts"] else []),
        *said("unpaired", ("has teeth, but no gears(id, a, b) says what it turns, so its meshing isn't tested", "have teeth, but no gears(id, a, b) says what they turn, so their meshing isn't tested")))]
