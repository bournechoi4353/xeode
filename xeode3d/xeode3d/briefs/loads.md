Which forces does the whole thing see? Every later piece takes its loads from what you write down here, so be complete, and use numbers.

1. The cases: what it does all day; its worst moment in use, such as a stalled motor, a sudden stop, or full load at full reach; mishaps, such as a fall, a crash or someone leaning on it; its own weight.
2. For each case: where the force comes in, how large it is in newtons or newton metres, and which way it goes. Take the torque of a motor from its maker, and what holds it back in reality: a wheel slips at its load times its grip, a fuse or a current limit stops a motor. A shock is two to three times the load at rest unless you know better.
3. Follow each force from part to part until it leaves the design: teeth, gear, shaft, bearing, plate, screw, frame. Write down what every shaft, bearing and plate gets: along the axis, across it, and tilting it (force times lever). For each shaft also its torque and speed.
4. If one of them breaks, can someone get hurt? Then ask more of it: a factor of 3 or 4 in place of 2.

Work it out with a few lines of Python. Where the request leaves a number out, assume a sensible one, say so, and make it a param if the user may want to change it. If this shows that the layout is wrong, change it now, before the pieces are worked on.

The note that closes this piece is what all later ones go by: a line for each case, and a line for each shaft, bearing and part with the force it gets.
