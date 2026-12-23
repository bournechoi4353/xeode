# Does it hold, does it move freely?
`build` already moves each joint by itself and reports HIT. What carries a load needs a test of its own, for the worst load it really gets, such as a stalled motor or someone leaning on it.

## A part
xeode3d test PART --fix FACE --push FACE=N [--as NAME] [--picture] [--material PETG] [--up z] [--factor 2]

- FACE: top bottom left right front back, holes, hole:5 (diameter), x,y,z (a point on it), selected or comment:3 (what the user marked). Repeat --fix and --push for more faces.
- --push top=50 presses 50 N into a flat face; top=0,0,-50 gives the direction too. 1 kg weighs 10 N.
- --fix is what really holds it. Screwed to a wall: --fix holes --fix back. Stress right beside a fixed face isn't counted. Where the load goes across a fixed or a pushed hole, the screw or pin in it presses on one side only.
- --up is the side that points up in the printer: pulled apart or pushed along each other, printed layers split before the plastic breaks. Without it, the part is tested the way export lays it on the plate, and a part whose saved test has an --up is exported that way.
- --factor is how many times the load it should hold. 2 is usual; more if a failure could hurt someone.
- --as NAME keeps it in tests/NAME.json, and build runs it again when the part changes. After a change of size it finds its faces again. `test` runs all of them, `test NAME --push top=80` tries a change, `test NAME --forget` removes it.

TOO WEAK names the place: round a sharp inner corner, make it thicker there, add a rib, or print another side up. Then test again. Of parts that hold each other, load each by itself.

## Two gears, and a bearing
xeode3d test GEARS --torque GEAR=NM [--factor 2] [--as NAME]: whether the teeth of a pair break at their feet, or dent each other where they touch. It also gives the force that pushes the two shafts apart, which their bearings and plates get.

xeode3d test BEARING --radial N [--axial N] [--as NAME]: across its axis and along it, against its maker's static rating. --tilt NM is for a bearing that is made to be tilted (KA..., KB...); of two others each gets the tilting load divided by the distance between them.

## A joint
xeode3d test JOINT [--range 0,90] [--at OTHER=30] moves it while another one stands elsewhere. After a HIT move the pivot, cut clearance, or give the joint a smaller range if that still does the job.

## Piece by piece
`xeode3d pieces next` hands out one piece of the design after the other, with what is known about it, and says what is still missing. `pieces` lists them. `pieces done PIECE "..."` closes one, with --because "why" if something it complains about is right as it is; `pieces leave` goes on without closing it.

Estimates, for solid parts and small bends. Low infill, wear, shocks, heat and loads that stay for months make a part weaker. Say so, and never call it safe.
