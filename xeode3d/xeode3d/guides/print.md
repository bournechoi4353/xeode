# From the model to real parts
`xeode3d -C DIR export 3mf guide` and the like write to DIR/exports, and open every model and outline again to check its size. `--part NAME` takes only that part.

## Printed
`export 3mf` lays the parts out on plates and writes a file for each: one material to a plate, and one colour where model.py gives colours, every part by itself and with its name, lying the way that leaves the least hanging over. It opens in Bambu Studio and other slicers, where the user chooses filament, supports and infill.
- The printer is "printer" in design.json, or --printer for once: H2D (if nothing is said), H2C, H2S, X1C, P1S, P2S, A1, A1 mini. Any other needs its sizes there: "printer": {"name": "...", "bed": [250, 210], "height": 220}.
- lay(part, "left") in model.py says which side goes on the plate. Printed layers split before the plastic breaks, so lay a part with its pull along the layers, and test it that way (`--help tests`).
- DOESN'T FIT comes with the lines that cut the part, such as split("bar", "x", at=40): two halves to glue, with dowel pins or a tongue that line them up.
- What is metal or wood in the design goes on a plate of its own, to try the fit in plastic.

## Cut from a sheet
`export dxf` or `svg` gives the outline of every flat part at full size, for a laser, a router or a shop: layer CUT is what gets cut, layer MARK shows countersinks and holes that end inside, and MARK_BACK those on the other side. The width of the cut itself is not taken off; the shop or its program does that.
`export pdf` is the same on paper, with a square to measure first, to glue on and cut or drill along by hand. What is larger than a page goes over several.

## Machined, or on into another program
`export step` is exact: NAME.step has the parts to make, and NAME_assembly.step all of it in place, with what is bought. `export stl` is for programs that take nothing better.

## Put together
`export bom guide` writes what to buy and to make as a table (CSV), and a page with a picture of every step. `--help tabs` says how to add what the shapes don't tell.

Say which files there are and what nobody has checked: whether it slices well, and the fits on the user's own machine.
