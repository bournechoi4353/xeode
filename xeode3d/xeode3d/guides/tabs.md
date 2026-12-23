# Tabs of the viewer
"tabs" in design.json lists what the viewer offers beside the model: "try", "build". Take out one that would show nothing useful, such as "try" for a plain spacer.

## Try it
"try" is the design doing its job: the phone on its stand, the ball in the funnel, the lid that opens, the gears that turn. The scene is tabs/try.json; its format is in `--help simulation`. Show the one thing the user cares about, tell in "say" what to do there, and run `simulate --picture` once, so that the first thing they see works.

## Build it
"build" is how it goes together: every step in 3D, what to buy and to make, and the parts on the plates of the printer. The order is worked out from the shapes, so there is nothing to write for it. `xeode3d -C DIR export guide` prints the same steps. Read them as the person who has to do them: NO WAY IN, or a step that no hand or tool can do, is a fault of the design.

What the shapes don't tell goes into tabs/build.json. Write only what you need of:
{"tools": ["hex keys 2.5 and 3 mm", "a vice", "a soldering iron for the inserts"],
 "first": "Melt the inserts into `base`.",
 "notes": {"main": "Press it in by its outer ring.", "pinion": "Thread locker on the set screw."},
 "last": "Turn `table` by hand: it has to run freely."}
notes are for the step in which that part goes in. Parts in `backticks` can be clicked.
