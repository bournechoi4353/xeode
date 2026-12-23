# Fits
fit("sliding") is the gap on each side in mm, so a hole that an 8 mm rod slides in is 8 + 2 * fit("sliding") wide. It follows "process" in design.json:

| | press | snug | sliding | loose |
|---|---|---|---|---|
| fdm | 0.05 | 0.1 | 0.2 | 0.4 |
| resin | 0.02 | 0.05 | 0.1 | 0.2 |
| sls | 0.05 | 0.1 | 0.25 | 0.4 |
| cnc | 0 | 0.02 | 0.05 | 0.15 |
| laser | 0 | 0.05 | 0.1 | 0.2 |

press goes in with force and stays, snug goes in by hand without play, sliding moves, loose drops in.

screws, bearing, motor, hinge, snap, insert, shaft and bore leave their gaps by themselves. Use fit() for what you cut yourself: a lid's lip, a drawer, a pocket for something imported.

These are starting points, since every machine and filament differs. For a tight fit, have the user print a strip first and say which hole is right:

```python
from xeode3d import *

ROD = 8
strip = box(70, 16, 8)
for gap, x in ((0.05, -28), (0.1, -14), (0.15, 0), (0.2, 14), (0.3, 28)):
    strip = strip.hole(ROD + 2 * gap, at=(x, 0))
part("strip", strip.cutout(4, 2, side="left"), "PLA")  # the notch marks the tightest hole
```

- Printed holes come out a little small, and the first layers a little wide. Chamfer the lower edge of what has to go into something.
- Plastic gives way over months. Nothing in it is held by a press fit alone: add a lip, a screw or glue.
- For a shop, write the tolerance on the drawing: H7/g6 slides, H7/h6 is snug, H7/p6 is pressed. For a bearing its maker gives the tolerances of shaft and seat.
- What has to line up exactly gets a shoulder, a pilot or two dowels. Screws in loose holes don't line anything up.
