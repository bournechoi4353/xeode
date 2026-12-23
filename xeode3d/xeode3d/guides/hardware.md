# Bought parts, joints and fits

These functions cut their own holes, add the real part to the model and put it on the shopping list. They take parts, or the id of one as text ("drive_shaft"), not loose shapes: name both parts first, each in its place. Never drill for a screw, motor or bearing yourself.

`xeode3d parts WORD` lists real sizes with their sources: `parts motor`, `parts bearing bore 12`, `parts wheel`, `parts tube`. NOT KNOWN there means that no data sheet gives it; tell the user.

## Screws

screws("lid_screws", lid, base, "M3", at=corners(lid, 7)) goes through lid into base, drills both and picks the length.

- Sizes: M2 M2.5 M3 M4 M5 M6 M8, and 4-40 6-32 8-32 10-32 1/4-20. Through several parts: screws("s", [cover, spacer, plate], frame, ...), in the order the screw passes them.
- side: where the heads are, seen from the first part. at: points from the middle of that side; a part whose axis they lie on; ring(6, 38); or holes that are there already.
- hold: "insert" (heat-set, for plastic, M sizes only), "thread" (cut into metal, or into thick plastic for light loads), "nut" (a pocket on the far side), "locknut" (outside on the far side). Left out, it follows the material and thickness.
- head: "socket", "button" (low), "flat" (countersunk). sink=True hides the heads. washers=True puts washers under heads and nuts.
- posts=True grows posts inside a hollow base. across=True goes through both walls of a tube.
- standoffs("posts", lower, upper, "M4", at=points, d=8): posts between two parallel plates with a screw through each.
- insert("feet", base, "M3", at, side) for something screwed on later. nut_trap(base, "M4", at, side="bottom").

## Tube and channel

beam("2x1", 400) lies along X with the holes it is sold with: "2x1" flat and "1x2" on edge, "1x1" (aluminium, a #10 hole every 1/2 in), "2x2 perforated" and other sizes in steel (7/16 in holes every inch), "U-channel" (48 mm, M4 pattern). wall="1/8". part("rail", beam("2x1", 400)) knows its material and what to buy.

Bolt to the holes that are there: screws("rail_bolts", bracket, rail, "10-32", at=rail.holes("top", "10-32", under=bracket, count=4), across=True). Leave free holes in reach for what comes later. Place the bracket so that its bolts fall on the pattern.

## Motors

m = motor("drive", plate, "NEO", at=(40, 0), side="top", turn=45): the motor stands on that side, its shaft goes through the plate, and screws of the right length come from the other side. sink=True hides their heads, head="button" makes them low, screws=2 uses fewer. The plate must be large enough for its face, and a gear beside the plate needs room for the screw heads.

The shaft is a part of its own, drive_shaft, and turns already. Put things on it: part("pinion", gear(14, 1, 10, bore="5 D").on_shaft(m, up=8)), where up is the distance from the motor's face. Another motor: give a dict, as `xeode3d parts motor` shows, for example {"name": "...", "d": 36, "length": 50, "shaft": "6 D", "reach": 20, "pilot": (12, 2), "holes": {"circle": 28, "count": 4}, "thread": "M3", "depth": 4, "mass": 210}, or {"like": "CIM", "depth": 8} to change one value.

A keyed or flat shaft needs something that keeps the pinion from sliding off: a clip, a set screw, a screw in the shaft's end. Two motors side by side need 1 mm or more between them, and air if they work hard.

## Bearings and shafts

- b = bearing("b1", plate, "608", at=(0, 0), side="top"). It leaves a lip, so that the bearing can't fall through. lip=False goes right through a thin plate; then a flange, a ring or another plate has to keep it in. A flanged one ("FR8", "FR6") rests on its flange: put the flange on the side the load pushes towards. Sizes: 623 to 6204, 6800 to 6812, 6900 to 6908, R4, R6 and R8 with their flanged kinds FR4, FR6 and FR8, "1/2 rounded hex", thin rings such as "KA030XP0" (3 in bore, takes tilting loads alone), or (bore, outside, width).
- shaft("1/2 hex", 60): 8, "8 key", "1/2 hex", "1/2 rounded hex" (its corners run in a round 13.75 mm bearing), "5 D", "10 square". Placed with .on_shaft(b, up=-20), it lies on the bearing's axis; negative is the other way.
- x.on_shaft(o, up=, flip=, loose=) puts a gear, wheel, spacer or bearing on the axis of a motor, shaft, gear or bearing, and it turns with it. loose=True for what only runs on it, such as a wheel with its own bearings on an axle that stands still.
- bore="1/2 hex" in gear(...), or part.bore("8 key", side, at) in anything else, is what the shaft turns. A plain round bore turns nothing, and is reported.
- Keep every gear, wheel and bearing in its place along the shaft with spacers: tube(od=, id=, h=) with buy="spacer". Close the ends with a clip, a collar, or a screw and washer into the shaft: screws("end", washer, axle, "M5", at=axle).
- Between the bearings is stiffer than beyond them. If a gear or wheel has to hang over, keep it close to the bearing. An axle that stands still, with the bearings in the wheel, is often the shortest and stiffest way.

## Gears

- gear(teeth, module, h, bore=): pitch diameter is teeth × module. Inch gears: module=inch / 20 for 20 DP. Both of a pair have the same module. From 17 teeth nothing is undercut; 12 to 14 will do on a steel pinion. Teeth as wide as 8 to 12 modules.
- Above a certain size the middle is a thinner solid disc: web= is how thick, dish="both", "top" or "none" on which sides. Use dish="none" where something flat is bolted against it.
- ring_gear(teeth, module, h, od=) has its teeth inside; the gear in it needs at least 10 fewer.
- For shafts that cross: a = bevel(15, 45, 1.5, bore="1/2 hex") and b = bevel(45, 15, 1.5). The large one has a flat back with a thin disc inside its teeth: bolt that back onto the wheel or hub it turns, with screws(...) through one into the other. Its back is at Z=0, the teeth point up; rotate(...) before placing if it should face another way.
- Place the second against the first: part("g2", gear(33, 1, 6).mesh_with(g1, angle=30)). That sets the distance and the teeth. angle is where the new one goes, seen from the first: 0 is +X, 90 is +Y for upright axes; from Y towards Z around an axis along X; from X towards Z around one along Y. For bevels it is the direction of the new gear's shaft.
- A gear that has to sit on an axis that is fixed already: work out the angle from it, or choose teeth so that the distance fits. A train that comes back to its first axis needs the same distance twice.
- gears("drive", g1, g2) lets them turn together, so that their meshing is tested. Every pair needs one, and every gear a joint to turn on. It works out by itself how gears turn whose axes are carried around by another joint, as on a steered wheel or a planet carrier.
- Speed goes down and force up by the ratio of teeth; stages multiply. About 97% gets through each pair of spur gears, 95% through bevels.

## Wheels

wheel(od, width, bore=, hub=, deep=, disc=, rim=) is a solid disc between hub and rim, thinner than both. deep is how far the disc lies below the top edge; left out, both sides are alike. hub is the diameter of the middle, for bearings to go into. The gear goes into the deep side, bolted to the disc from the other side:

```python
from xeode3d import *

core = part("core", wheel(80, 24, hub=26, deep=11), "aluminum")
tread = part("tread", tube(od=90, id=80, h=24), "urethane")
fasten(core, tread)
for side in ("top", "bottom"):
    bearing(f"{side}_bearing", core, "6800", side=side)  # they run on an axle that stands still
crown = part("crown", bevel(36, 18, 1.5, bore=29).move(z=core.top - 11), "steel")
screws("crown_screws", core, crown, "M3", at=ring(6, 42), side="bottom")  # into the thick part under the teeth
```

The rim covers the teeth, and the tread reaches over them. Check that the pinion fits inside the rim and that its shaft passes over the edge.

Belts and chains have no function yet. Model a pulley as wheel(...) or revolved(...) with its real outside diameter and flanges, the belt as a polygon ring, and look up sizes with `xeode3d parts belt`.

## Joints

- pivot("arm", fixed, moving, at=(x, y, z), axis="y", range_deg=(0, 90)); at can be a shaft, bearing or gear, whose axis it is then. slider("drawer", fixed, moving, axis="x", range_mm=(0, 40)).
- A joint moves everything that is fastened to its parts: screws, bearings, inserts and on_shaft fasten by themselves; fasten(a, b) says that two parts are glued, pressed or welded together, or run as one. `look --pose arm=45` shows whether the right things move. Parts that only touch come apart in `simulate`.
- What turns without end gets range_deg=(0, 360).
- build moves every joint through its whole range, with all that gears and loops tie to it, and tells what it hits. Joints that don't move each other are tried one at a time. Where one carries another, test it at several places of the other: `test arm --at wheel=90`.
- hinge("lid_hinge", base, lid, edge="back", range_deg=(0, 110), clearance=0.2, pin=3): lid sits on base with that side flush.
- snap("clips", lid, base, side="front", at=[-15, 15], width=8): clips that catch in a hollow base.

## Fits

fit("sliding") is the gap for each side: press, snug, sliding, loose. It follows "process" in design.json: fdm, resin, sls, cnc, laser. The functions above leave the right gaps by themselves. `--help fits` has the numbers, and a test strip for a tight one.

## What the checks can't see

Look for these yourself, in sections and close-ups: a shaft or wheel that could slide out along its axis; a bearing that only its press fit holds against the load; a screw whose head or key has no room; a gear that touches with half of its width; a screw into the side of a thin plate; a motor whose wires come out against a wall; a heavy thing on one screw; parts that could only be put together before something else is there.
