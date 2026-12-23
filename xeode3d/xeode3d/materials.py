"""What parts are made of.

The strengths of printed materials are the maker's, measured on test bars printed solid, along the layers and across them.
Where a maker gives two values for the same thing, such as the stiffness in bending and in pulling, or two sheets differ,
this is the lower one. Metals count as failed where they start to bend for good."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Material:
    density: float  # g/cm3
    stiffness: float  # N/mm2 for a stretch of 100 % (Young's modulus)
    strength: float  # N/mm2 that it holds
    across: float  # N/mm2 that holds printed layers together
    taken: str  # what these numbers are for
    squeeze: float = .35  # how much it thins when it is stretched (Poisson's ratio); typical values, which matter little
    remark: str = ""


GRAIN = "real for a load along the grain only; across it, wood holds far less"
MATERIALS = {
    "PLA": Material(1.24, 2680, 39, 35, "Bambu PLA Basic (sheet V2.0)"),
    "PLA CF": Material(1.22, 2790, 38, 26, "Bambu PLA-CF (sheet V2.0)"),
    "PLA SILK": Material(1.32, 1830, 27, 18, "Bambu PLA Silk (sheet V3.0)"),
    "PLA WOOD": Material(1.21, 2360, 26, 15, "Bambu PLA Wood (sheet V1.0)"),
    "PLA AERO": Material(1.21, 1350, 24, 18, "Bambu PLA Aero (sheet V4.0)"),
    "PETG": Material(1.25, 1460, 34, 23, "Bambu PETG HF and PETG Basic (sheets V1.0, V2.0)"),
    "PETG CF": Material(1.25, 2460, 59, 38, "Bambu PETG-CF (sheet V2.0)"),
    "ABS": Material(1.05, 1880, 41, 32, "Bambu ABS (sheet V2.0)"),
    "ABS GF": Material(1.08, 2860, 36, 29, "Bambu ABS-GF (sheet V1.0)"),
    "ASA": Material(1.05, 1920, 37, 31, "Bambu ASA (sheets V2.0, V3.0)"),
    "ASA CF": Material(1.02, 3740, 34, 30, "Bambu ASA-CF (sheet V1.0)"),
    "PC": Material(1.20, 2110, 62, 55, "Bambu PC (sheet V2.0)"),
    "PA": Material(1.12, 636, 34, 13.7, "Polymaker CoPA nylon, damp as in a room (sheet V5.5)"),
    "PA CF": Material(1.06, 3860, 92, 47, "Bambu PAHT-CF, dry (sheet V3.0)", remark="damp nylon is weaker and bends more"),
    "PA SLS": Material(1.01, 1700, 42, 42, "sintered nylon 12 (Sculpteo)"),
    "TPU": Material(1.20, 9.2, 29.6, 23.2, "Bambu TPU 95A (sheet V3.0)", .45, "TPU stretches so far that this estimate only holds for small bends"),
    "RESIN": Material(1.09, 1700, 40, 40, "Formlabs Tough 2000 V2, cured"),
    "ALUMINUM": Material(2.70, 68300, 240, 240, "6061-T6", .33),
    "ALUMINUM 7075": Material(2.80, 71000, 460, 460, "7075-T6 up to 50 mm thick", .33),
    "ALUMINUM 2024": Material(2.78, 73000, 280, 280, "2024-T3 and T351", .33),
    "ALUMINUM 6082": Material(2.70, 70000, 240, 240, "6082-T6", .33),
    "ALUMINUM 6105": Material(2.70, 68900, 240, 240, "6105-T5 and 6005-T5, as slotted profiles are sold", .33),
    "ALUMINUM 6063 T6": Material(2.70, 68900, 170, 170, "6063-T6", .33),
    "ALUMINUM 6063": Material(2.70, 68900, 110, 110, "6063-T5, as most profiles and tubes are sold", .33),
    "ALUMINUM 5052": Material(2.68, 69300, 160, 160, "5052-H32 sheet", .33),
    "ALUMINUM 5083": Material(2.66, 71000, 115, 115, "5083-H111 up to 80 mm thick", .33),
    "ALUMINUM 3003": Material(2.73, 68900, 117, 117, "3003-H14 sheet", .33),
    "ALUMINUM 1050": Material(2.71, 71000, 85, 85, "1050A-H14 sheet", .33),
    "ALUMINUM MIC": Material(2.80, 71000, 105, 105, "MIC-6 cast plate", .33),
    "STEEL": Material(7.85, 210000, 235, 235, "S235 mild steel", .3),
    "STEEL 1018": Material(7.87, 205000, 370, 370, "1018, cold drawn", .29),
    "STEEL 1045": Material(7.86, 200000, 500, 500, "1045, cold drawn", .29),
    "STEEL 4130": Material(7.85, 205000, 480, 480, "4130, normalised sheet or drawn tube", .29),
    "STEEL 4140": Material(7.85, 205000, 655, 655, "4140, sold hardened to 28-32 HRC", .29),
    "STAINLESS": Material(8.00, 193000, 190, 190, "304 (1.4301)", .3),
    "STAINLESS 316": Material(8.00, 193000, 200, 200, "316 and 316L (1.4401, 1.4404)", .3),
    "BRASS": Material(8.47, 97000, 160, 160, "CuZn39Pb3 (CW614N)"),
    "BRASS 360": Material(8.49, 97000, 140, 140, "360 (C36000), half hard, up to 50 mm thick"),
    "BRONZE": Material(8.93, 100000, 125, 125, "bearing bronze C93200 (SAE 660)", .34),
    "TITANIUM": Material(4.45, 114000, 830, 830, "Ti-6Al-4V (grade 5)", .34),
    "TITANIUM GRADE 2": Material(4.51, 103000, 275, 275, "grade 2, commercially pure (CP)", .34),
    "TITANIUM GRADE 1": Material(4.51, 103000, 138, 138, "grade 1, the softest", .34),
    "CARBON": Material(1.52, 45900, 430, 430, "a solid plate with fibres in all directions (Rock West)", .3, "real for a load in the plane of the plate only; across it, only glue holds the layers together"),
    "POM": Material(1.41, 2800, 67, 67, "acetal copolymer (TECAFORM AH)"),
    "HDPE": Material(.96, 1100, 23, 23, "TECAFINE PE 300"),
    "RUBBER": Material(1.24, 2.9, 15.8, 15.8, "nitrile rubber of 68 Shore A (70 NBR NB702719)", .45, "rubber stretches so far that this estimate only holds for small bends"),
    "URETHANE": Material(1.10, 7.6, 31, 31, "cast polyurethane of 90 Shore A (Die-Thane DT-25)", .45, "urethane stretches so far that this estimate only holds for small bends"),
    "ACRYLIC": Material(1.18, 3300, 72, 72, "PLEXIGLAS XT", .37, "under a load that stays, acrylic cracks above 5 to 10 MPa"),
    "PLYWOOD": Material(.60, 6960, 33, 33, "the weakest in the Wood Handbook", .3, GRAIN),
    "MDF": Material(.75, 3590, 35, 35, "the Wood Handbook", .3),
    "WOOD": Material(.60, 10070, 66, 66, "clear pine in the Wood Handbook", .3, GRAIN),
}
NAMES = [name for name in MATERIALS if " " not in name]
PRINTED = ("#f08c3a", "#4d5966", "#5b8def", "#d9dce1", "#3fa796", "#e3b94f", "#8792a2", "#c65b4e")
LOOKS = {  # the colours that parts of a material get in turn, so that neighbours differ a little, and how much it shines
    "ALUMINUM": (("#c3c8cf", "#aab2bc", "#d6d9dd", "#99a3af"), .8), "STEEL": (("#8b929b", "#737b85", "#a0a6ae"), .8), "STAINLESS": (("#b2b7bd", "#9ea5ad"), .8),
    "BRASS": (("#cda94c", "#b8953f"), .8), "BRONZE": (("#b08a57", "#9c784a"), .8), "TITANIUM": (("#a39f99", "#918d88"), .8), "CARBON": (("#2f3338", "#3c4147"), .3),
    "POM": (("#e6e7e4", "#d3d5d2"), .1), "HDPE": (("#dfe3e6", "#ccd1d6"), .1), "RUBBER": (("#2b2e32", "#3a3e44"), 0), "URETHANE": (("#3a3d42", "#4a4e55"), 0), "TPU": (("#33373d", "#474c54"), 0), "ACRYLIC": (("#a9d6e5", "#8fc3d6"), .2),
    "PLYWOOD": (("#d2ab78", "#c0945d"), 0), "MDF": (("#b8936a", "#a58058"), 0), "WOOD": (("#c99e68", "#b4854e"), 0),
}
OTHER_NAMES = {"ALUMINIUM": "ALUMINUM", "NYLON": "PA", "PAHT": "PA", "PPA": "PA", "PET": "PETG", "PCTG": "PETG", "POLYCARBONATE": "PC", "PLEXIGLASS": "ACRYLIC", "PLEXIGLAS": "ACRYLIC",
               "PMMA": "ACRYLIC", "INOX": "STAINLESS", "PLY": "PLYWOOD", "CFRP": "CARBON", "ACETAL": "POM", "DELRIN": "POM", "POLYOXYMETHYLENE": "POM", "PE": "HDPE", "POLYETHYLENE": "HDPE",
               "UHMW": "HDPE", "NBR": "RUBBER", "NITRILE": "RUBBER", "NEOPRENE": "RUBBER", "POLYURETHANE": "URETHANE", "PU": "URETHANE", "LEXAN": "PC", "CHROMOLY": "STEEL",
               "BIRCH": "WOOD", "OAK": "WOOD", "PINE": "WOOD", "MAPLE": "WOOD", "ALU": "ALUMINUM", "TI": "TITANIUM",
               **dict.fromkeys(("6061", "7075", "2024", "6082", "6105", "6005", "6063", "5052", "5083", "3003", "1050"), "ALUMINUM"),
               **dict.fromkeys(("1018", "1045", "4130", "4140", "4340"), "STEEL"), **dict.fromkeys(("304", "316", "4301", "4401", "4404"), "STAINLESS")}
WORDS = re.compile(r"[A-Z]+|\d{3,}")
METALS = "ALUMINUM", "STEEL", "STAINLESS", "BRASS", "BRONZE", "TITANIUM"
GRADE = re.compile(r"\bGR(?:ADE)?\W*(\d+)|(?<![A-Z])(T\d|H\d\d)\d*|(\d{3})00\b|(\d{3,})|\b(CP)\b|(?<=\d-)(O)\b")  # T651 is a T6, and C36000 is 360
HOME = ("PLA", "PETG", "ABS", "ASA", "PC", "PA", "TPU", "RESIN")  # what a 3D printer at home makes things of
STOCK = ("ABS", "PC", "PA")  # of those, what sheets and bars are made of as well
SOLID = {"SHEET", "PLATE", "BAR", "ROD", "BLOCK", "MILLED", "MACHINED", "MOLDED", "MOULDED", "CAST"}  # words for what isn't printed


def kind_of(name: str) -> str:
    """The material in NAMES that this is, or nothing. Of several, as in "PLA wood", the first counts, but "carbon steel" is steel and "steel 304" stainless."""
    known = [word if word in NAMES else OTHER_NAMES[word] for word in WORDS.findall(name.upper()) if word in NAMES or word in OTHER_NAMES]
    return "STAINLESS" if "STAINLESS" in known else next((k for k in known if k != "CARBON"), known[0] if known else "")


def printed(name: str) -> bool:
    """Whether a 3D printer at home makes things of this."""
    return kind_of(name) in HOME


def layered(name: str, settings: dict) -> bool:
    """Whether a part of this is printed in layers that hold less than the rest. "process" in design.json says how most of a
    design is made. If that is a mill or a laser, a part of what printers at home use is still printed, unless it is a plastic
    that is sold in sheets and that most of the design is made of."""
    process, kind = settings.get("process", "fdm"), kind_of(name)
    m = material(name, process)
    if m.across >= m.strength or SOLID & set(WORDS.findall(name.upper())):
        return False
    return process == "fdm" or printed(name) and not (kind in STOCK and kind == kind_of(settings.get("material", "")))


def look(name: str, nth: int = 0) -> tuple[str, float]:
    """The colour of the nth part that is made of this, and how much it shines, from 0 to 1."""
    colors, shine = LOOKS.get(kind_of(name), (PRINTED, 0))
    return colors[nth % len(colors)], shine


def grades(text: str) -> set[str]:
    """The alloys and tempers that a text names, such as 6063 and T5."""
    return {grade for found in GRADE.findall(text.upper()) for grade in found if grade}


def material(name: str, process: str = "") -> Material:
    """The numbers for a material whose kind is known. The words after its name can make it another one, such as CF or silk, and so can the way it is made.
    A metal goes by its grade. Where several rows fit, or none, it counts as the softest of them, since nobody would find out from a test that is passed."""
    kind = kind_of(name)
    for word in [*WORDS.findall(name.upper()), process.upper()]:
        if word.isalpha() and (found := MATERIALS.get(f"{kind} {word}")):
            return found
    if kind not in METALS or not (asked := grades(name)):
        return MATERIALS[kind]
    rows = sorted((m for known, m in MATERIALS.items() if known.split()[0] == kind), key=lambda m: m.strength)
    return next((m for m in rows if asked <= grades(m.taken)), replace(rows[0], remark="its grade isn't known here, so it counts as the softest kind"))
