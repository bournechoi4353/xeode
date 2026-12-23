# Does it stand, slide, fall or run?
`xeode3d simulate [--picture]` lets the design go with gravity, contact and joints, and tells what tips, falls, slides or turns. The viewer's Try it tab plays the same scene, and the user can pull things there.

The scene is tabs/try.json. Without it, the design just stands on the ground. Write only what you need of:
{"say": "Pull the lid open",
 "hold": ["plate"],
 "add": ["box phone 75 9 150 at 0 4 13 turn -20 0 0 mass 200", "sphere ball 20 at 0 0 80 mass 5"],
 "start": {"lid_hinge": 90},
 "drive": {"crank": [[0, 0], [4, 360]]},
 "push": [{"part": "stand", "at": [0, 0, 80], "force": [0, -5, 0], "from": 1, "to": 2}],
 "mass": {"motor": 280}, "infill": 20, "friction": 0.4, "ground": 0, "seconds": 5}
- say: what the user can do there, in one line. hold: parts that stay put, such as what is screwed to a wall.
- add: loose things, written as in sketch.txt, with grams. `at` is where the middle of the underside is, also when it leans. They should touch what carries them, not be inside it; look with `simulate --seconds 0 --picture`.
- start: where joints stand at first. drive: [second, place] pairs, or one place to reach in 2 seconds, with whatever force it takes; the answer tells how much.
- push: newtons at a point. mass: grams of a bought part. infill: percent; solid if left out.
- Parts that only touch are loose. Screws and clips hold them; for glue or a press fit write fasten(a, b) in model.py.
- Joints have no friction and parts don't bend. The click of a clip isn't simulated. A light box moves with the lid that is pulled: hold it.

TIPS OVER or falls: a wider or longer base, a lower centre, a stop that holds it. Then simulate again; don't hand over what fails.
It's an estimate. Tell the user what was simulated and what was only moved; the last line of the answer says that.
