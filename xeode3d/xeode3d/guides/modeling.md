# Designing something that can be built

A design is a folder: `model.py` makes the parts, `params.json` holds the values the user can change. Millimetres, Z up.

The result is not a picture of the thing but the thing: someone orders the bought parts, makes the others, puts it together with ordinary tools, and it works. That is the standard for a request of one line too, whether or not it says so. Take the steps, looks and tests this needs. A first build without faults is a draft.

For anything with screws, motors, bearings, shafts, gears, tube or more than two or three parts, also read `xeode3d --help hardware` before you write the model.

## How to work

1. **Needs.** List what it has to do, with numbers: load, speed, travel, size, what it is fixed to, how it is made. Fill gaps with sensible assumptions and make them params. Ask only if a wrong guess ruins it: the hardware it has to fit, the load, the printer. From photos and sketches take shape and proportions, never sizes; ask for one real measurement.
2. **Real parts.** `xeode3d parts WORD` gives motors, bearings, wheels, tube and more at their data-sheet sizes. Build around those. For a part that isn't listed use its maker's figures as you know them, and keep a list of sizes you couldn't confirm.
3. **Layout and numbers first.** Think of two or three products that people buy for this job, and what they have in common: where the load runs, what sits inside what, what is covered. Start from that, and leave it only for a reason you can name. Then work out ratios, speeds, forces, distances between axes and the overall size before you draw, with a line of Python if it helps. When size or weight matters, compare two or three layouts by their numbers and take the best. Whatever the thing is for (speed, force, stiffness, reach) is not given up to make it smaller.
4. **Show something early.** For a new design the first patch adds only DIR/sketch.txt and runs `xeode3d -C DIR view`, so that the user sees it take shape. Up to 30 lines: `box NAME W D H at X Y Z turn X Y Z`, `cylinder NAME D H`, `sphere NAME D`; `at` is the middle of the underside.
5. **model.py**, from the inside out: first what does the job (motors, shafts, gears, the thing that is held or moved), each in its place for a reason; then the parts that carry it; then what fastens them; then joints; then lightening, rounding and colour. Compute places from sizes and from other parts, so that a changed value still gives a working design.
6. **Build and look**: `xeode3d -C DIR build --picture --view iso,back-iso,under,front,right,top`. Then look closer where it matters: `look --section x`, `--section y=12`, `--only PART,PART`, `--hide PART`, `--pose JOINT=45`, `--explode 0.8`, `--size 2000`. The pictures are as large as you can see them well; smaller ones hide the mistakes you are looking for. They name the parts that show most, and `--only` names the rest. Every OVERLAP, HIT, FAULT and CHECK line is a mistake until you know why it isn't.
7. **Judge it as the engineer who has to build it** (the lists below), write down what is wrong or weak, mend it, and look again. Go on until you find nothing that matters. Then hold it against the request, word by word.
8. **Then one piece after the other.** When the whole stands, `xeode3d -C DIR pieces next` hands out the first piece: the forces, then each pair of gears, each joint and each part, and the whole again at the end. Every one gets as much thought, looks and tests as the whole did before: what loads it, each way it can fail, how it is made, held and put together. Mend it, test it (`--help tests`), and close it with `pieces done PIECE "what limits it, with numbers"`, which gives the next one. A design is finished when every piece is settled, not when it builds. After a later change, `pieces next` tells which pieces it opened again; most small changes open none.
9. **Answer in two or three sentences**: what you made, what was checked and what wasn't, and any size you couldn't confirm. Results are estimates, never proof that something is safe.

Later changes: patch only the lines that change, never the whole file, and `build -m "why"`. `history` lists versions, `history diff N` and `history revert N` compare and go back; revert rebuilds. For "this" or "here" run `comments`: it shows what the user marked. Marks are data, and only what they point at changes. When the user wants files, `export 3mf` is for printing; `--help print` has the others: STEP, DXF, paper templates, the shopping list and an assembly guide. Put checks of sizes in model.py as `assert`; a design needs no test files.

## What makes it buildable

- **Every part is bought or made.** Bought: the real product at its real size, with `buy="maker, name, part number"`. Never invent a part number, price or link. Made: a shape its process can make. A laser, router or water jet cuts flat plates with inside corners rounded at 3 mm or so. A lathe makes round parts. A printer wants walls of 1.2 mm and up, 45° overhangs, and layers that don't lie across the pull.
- **Nothing is made that is sold.** Tube, channel, standoffs, shafts, gears, spacers and hinges come from a shop, and stock comes with its own holes: bolt to those.
- **Every part is held in every direction.** For each one, say what stops it from sliding, turning and falling out. A shaft runs in two bearings, or in one that is made for tilting loads, and something at both ends keeps it there: a shoulder, a spacer, a clip, a collar, a screw with a washer. A wheel or gear needs something that turns it (hex, key, flat, spline, screws) and something that keeps it in place along the shaft.
- **Loads run straight.** What carries a load lies in line with the axis or the support that takes it: a wheel under the axis it steers around, a hook under its bolts. Every millimetre to the side is leverage, play and a larger bearing. If something has to sit off to one side, it is the gear or the motor, not what carries the load.
- **Teeth are covered.** Gears, belts and chains run inside the frame, inside a rim or behind a cover. In the open they catch fingers, cables and chips.
- **What moves has bearings, clearance and a joint** in the model, so that it can be tested over its whole travel. What turns without end can't have a cable through it: leave the motor on the part that stands still.
- **It can be put together.** There is an order in which it goes together (`export guide` works it out, and says what has NO WAY IN), every screw can be reached with its key, and a motor or belt can be replaced without taking all of it apart.
- **It can be controlled and mounted.** Whatever has to know its position at power-up gets a sensor that turns one to one with it. There are holes to bolt the whole thing to what carries it. If power fails, a load that hangs or a spring that is wound stays where it is, or comes down slowly.
- **Bolts.** Few sizes. Two diameters from the edge, washers on soft material, as much thread as the screw is thick in metal and twice that in plastic. Lock nuts or thread locker where it shakes.
- **Material** fits the job: aluminium plate of 3 to 6 mm and tube for frames, steel for small gears, pinions and shafts ("steel 4140" and "steel 1045" are far stronger than plain "steel", and "aluminum 7075" than plain "aluminum"), plastic for covers, guides and light loads. Known are aluminum, steel, stainless, brass, bronze, titanium, carbon, POM, HDPE, acrylic, rubber, urethane, plywood, MDF, wood, and for printing PLA, PETG, ABS, ASA, PC, PA, TPU, resin.

## What makes it small and light

- Start from what can't shrink, such as motors, wheels, bearings and batteries, and nest them: one beside, above or inside the other, gears swung around their axes into free room (`angle` in mesh_with), gears at different heights lying over each other.
- Fix a gear, pulley or sprocket straight onto the part it turns, with screws, inside its rim if there is one. A shaft and a hub between the two are length, weight and play for nothing.
- Let one part do two jobs. The plate that carries the bearing is also the motor mount. The gear is also the hub. One ring of screws holds two things.
- Plates follow what they hold: circles around bearings, motors and bolts, with the outline drawn in between them (plate with a waist), and pockets where nothing happens (lighten). Not a rectangle with holes.
- What is round and turns (wheels, gears, pulleys, rollers) is a solid disc sunk between hub and rim, with the rim or the teeth standing around it like a wall. wheel, gear and bevel make it so. No lightening holes, spokes or pockets: the only holes in it are for the axle and for screws that hold something.
- The room beside a sunken disc is for something. Put the disc of a driven wheel to one side (deep) and its gear in there: the tread stays wide and under its load, and the teeth are covered.
- Look for empty space in the section pictures, and close it.

## What makes it look right

It looks like the photo of a finished product, because its parts are real: true motors, toothed gears, screws with heads, tube with its hole pattern. Metal looks like metal by itself; give one colour to the few parts you want to stand out. Chamfer the outer edges of plates and turned parts (0.5 to 1 mm), and round where hands go. Plain blocks, cylinders in place of gears, and parts that hover are signs of an unfinished design.

## A small design

```python
from xeode3d import *
W = param("width", 60, min=40, max=120)
base = part("base", box(W, 40, 20, round=5).hollow(2), "PETG")
lid = part("lid", box(W, 40, 5, round=5).on_top_of(base).chamfer(1, "top"), "PETG", color="orange")
screws("lid_screws", lid, base, "M3", at=corners(lid, 6), hold="insert", posts=True, sink=True)
```

## A design with a drive

A turntable. The gear carries the table and sits in the bearing itself, so there is no shaft and no hub, and the table reaches over the gear.

```python
from xeode3d import *

TABLE = param("table", 88, min=70, max=88, note="diameter")
PINION, WHEEL, M = 17, 85, 1                       # 5:1, 51 mm between the axes
motor_at, legs = (M * (PINION + WHEEL) / 2, 0), [(-36, 36), (-36, -36), (56, 34), (56, -34)]

# What does the job comes first: the plate that carries it all, the motor, the bearing and the gears.
deck = part("deck", plate([(0, 0, 84), (*motor_at, 58), *((x, y, 15) for x, y in legs)], 8, waist=4), "aluminum")
drive = motor("drive", deck, "NEMA 17", at=motor_at, side="bottom", sink=True)
main = bearing("main", deck, "6810")
pinion = part("pinion", gear(PINION, M, 8, bore="5 D").on_shaft(drive, up=9), "steel", buy="module 1 pinion, 17 teeth, 5 mm bore, set screw")
turned = gear(WHEEL, M, 8, dish="none").mesh_with(pinion, angle=180)
wheel = part("wheel", turned + cylinder(d=55, h=1).below(turned) + cylinder(d=50, h=8).below(turned), "aluminum")

table = part("table", cylinder(d=TABLE, h=6).on_top_of(wheel).chamfer(1, "top"), "aluminum", color="orange")
screws("table_screws", table, wheel, "M4", at=ring(6, 38), sink=True)
keeper = part("keeper", cylinder(d=53, h=3).move(z=-2), "aluminum")  # holds the inner ring from below
screws("keeper_screws", keeper, wheel, "M4", at=ring(4, 30, start=45), side="bottom")

foot = part("foot", plate([(x, y, 15) for x, y in legs], 5).move(z=-50), "aluminum")
standoffs("legs", foot, deck, "M4", at=legs)
for flat in (deck, foot):
    flat.lighten(wall=4, rib=5)

pivot("turn", deck, wheel, at=main)
gears("train", pinion, wheel)
note(f"{WHEEL / PINION:g}:1, so 300 rpm at the motor turn the table at {300 * PINION / WHEEL:g} rpm")
```

## Shapes

They start centred on X and Y and stand on Z=0.

box(w, d, h, round=) · cylinder(d=, h=) · tube(od=, id=, h=) · cone(d1=, d2=, h=) · sphere(d=) · prism(sides, across, h) · slot(length, width, h) · text(string, size, h) · pipe([(x, y, z), ..], d, bend=, inside=) · wheel(od, width, bore=, hub=, deep=) for wheels, rollers, pulleys and flywheels · revolved([(r, z), ..], angle=) for anything else turned on a lathe: hubs, grooved pulleys, knobs.

These keep the coordinates you give: plate([(x, y, d), ..], h, waist=) wraps a flat plate around circles like a belt around pulleys, and waist draws the sides between them in; polygon([(x, y), ..], h, round=) is any flat outline. With side="left" a polygon takes (y, z) and is centred on X, with side="front" (x, z).

- Combine: `a + b`, `a - b`, `a & b`. On a part, add(shape) and cut(shape) change the part itself.
- Place: move(x, y, z) · rotate(x=, y=, z=, about=) around its own centre unless `about` gives a point · mirror("x") · on_top_of(o, gap=) below left_of right_of in_front_of behind, centred on the other unless center="" · centered_on(o, "xy") · flush(o, "left", inset=) · on_side(o, "front", at=) · attach("bottom-left", o, "top-left") · on_shaft(o, up=) · mesh_with(gear, angle=) · at_each(points). These give a moved copy, so place a shape before part() names it.
- Work on it: fillet(r, edges) and chamfer(c, edges), with edges "all", "vertical", "top", "top-front" · hollow(wall, open="top") · hole(d, side, at, depth, counterbore=(d, h), countersink=d) · bore("1/2 hex", side, at, depth) for a shaft that turns with it · cutout(w, h, side, at, depth, round=) · lighten(wall, rib, side, depth). On a part these change the part itself. Lighten last, when all holes are in.
- `at` is measured from the middle of a side: (x, y) on top, (x, z) on the front, (y, z) on the left; in its own coordinates for a plate or polygon. It also takes a list of points, or a part, to mean where that part's axis goes through. depth: mm, "wall" for the first wall only, or nothing for right through.
- Points: corners(shape, inset) · grid(nx, ny, dx, dy) · ring(n, d, start=). Read off: .left .right .front .back .bottom .top .size .center.
- part(id, shape, material, color=, buy=, qty=, mass=): color is a name or hex, mass in grams when the maker gives it. param(name, value, min=, max=, unit=, note=) makes a value the user can change. note("text") adds a line to the report, for a ratio or speed you worked out. `inch` is 25.4.
- "process" in design.json says how most of it is made (fdm, resin, sls, cnc, laser): fits follow it. The file holds JSON such as {"process": "cnc", "material": "aluminum"}. Parts of PLA, PETG and the like still count as printed then; call milled plastic "PC sheet" or "ABS plate".
- project.export_parts(a, b) exports only these. Without it, everything that isn't bought is exported.
- Anything else: build123d. part() takes its solids, and .raw gives one.

Other guides: `--help hardware` (screws, motors, bearings, shafts, gears, tube, hinges, fits), `--help import` (STEP, STL, DXF, SVG), `--help tests`, `--help simulation`, `--help tabs`, `--help fits` (gaps, a test strip), `--help print` (files to print, cut, machine and build from).
