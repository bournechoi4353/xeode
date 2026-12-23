"""The room between parts that go together, and the thinnest walls, for each way of making them."""

GAPS = {  # mm on each side; starting points, since every machine differs
    "fdm": {"press": .05, "snug": .1, "sliding": .2, "loose": .4}, "resin": {"press": .02, "snug": .05, "sliding": .1, "loose": .2},
    "sls": {"press": .05, "snug": .1, "sliding": .25, "loose": .4}, "cnc": {"press": 0, "snug": .02, "sliding": .05, "loose": .15},
    "laser": {"press": 0, "snug": .05, "sliding": .1, "loose": .2},
}
THIN = {"fdm": .8, "resin": .5, "sls": .7, "cnc": .8, "laser": .5}  # mm; walls under this are flagged
