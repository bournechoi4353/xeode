"""Keeps the scene of the Try it tab going while somebody plays with it.

The page gets a head once, and then where everything is, up to 60 times a second. While nothing moves it gets nothing, and
after a moment of that nothing is calculated either."""
from __future__ import annotations

import json
import math
import queue
import threading
import time

import numpy as np

from .physics import MM, STEP, USUAL, Scene, run
from .testing import scene_rows

FRAME = 1 / 60  # seconds
BUSY = .014  # seconds of work for a frame at most; a scene that needs more runs slower than life
SEEN = .005, 5e-5, .02  # mm or degrees, parts of a quaternion, and share of a force; a smaller change isn't worth a new frame
CALM = 1.0, 20  # a scene that changes by less than 20 times that in a second is at rest, and sleeps


class Player:
    """A scene, and what the page may do to it."""

    def __init__(self, scene: Scene):
        self.scene, self.on, self.speed, self.owed, self.rate = scene, True, 1.0, 0.0, 1.0
        self.joints = [id for id in scene.plan["drivers"] if id in scene.servo]
        drives = [way[-1][0] if isinstance(way, list) else 2 for way in scene.what["drive"].values()]
        self.ends = max([0, *drives, *(p["to"] for p in scene.what["push"])])  # after that, only gravity and the user do something

    def head(self) -> dict:
        """What the page needs to know once."""
        scene, ties = self.scene, self.scene.ties
        joint = lambda id: ties[scene.plan["names"][id]]
        return {"things": [{"names": t.names, "held": t.held} for t in scene.things], "added": scene.what["add"], "out": scene.plan["out"], "say": scene.what["say"], "ground": scene.what["ground"],
                "joints": [{"id": id, "kind": joint(id).kind, "range": list(joint(id).range), "driven": id in scene.drive} for id in self.joints],
                "friction": scene._friction(USUAL), "infill": scene.what["infill"], "rows": scene_rows(run(scene, 0))}

    def do(self, said: dict) -> None:
        """One thing that the user does."""
        scene, what = self.scene, said["do"]
        if what == "pull" and said["part"] in scene.place:
            scene.grab(said["part"], said["at"], said["to"])
        elif what == "let go":
            scene.hand, scene.pulling = None, 0.0
        elif what == "joint" and said["joint"] in scene.servo:
            scene.take(said["joint"], said["value"])
        elif what == "reset":
            scene.reset()
        elif what == "run":
            self.on, self.speed = said["on"], said["speed"]

    def go(self, passed: float) -> None:
        """Let the scene go on by as much as has passed in real life, or as much of that as there is time to work out."""
        self.owed += passed * self.speed
        steps, began = int(self.owed / STEP), time.perf_counter()
        self.owed -= steps * STEP
        for n in range(steps):
            self.scene.step()
            if time.perf_counter() - began > BUSY:
                break
        if steps:
            self.rate += .05 * ((n + 1) / steps - self.rate)

    def now(self) -> np.ndarray:
        """Seconds, how fast it runs compared to life, newtons of the mouse, then 7 numbers for each thing (see Scene.poses), and where each joint is."""
        scene = self.scene
        return np.concatenate([[scene.data.time, self.rate, scene.pulling], scene.poses().ravel(), [scene.value(id) for id in self.joints]])

    def look(self) -> np.ndarray:
        """All that one sees, such that a difference of 1 is the least that anyone could notice."""
        scene, body = self.scene, [t.body for t in self.scene.things]
        joints = np.array([scene.value(id) for id in self.joints])
        return np.concatenate([scene.data.xpos[body].ravel() / MM / SEEN[0], scene.data.xquat[body].ravel() / SEEN[1], joints / SEEN[0], [math.log(scene.pulling + .001) / SEEN[2]]])


def serve(player: Player, lines, tell) -> None:
    """lines: what the user does, a line of JSON each. tell: sends a dict or bytes to the page. Ends when the lines do."""
    said: queue.SimpleQueue = queue.SimpleQueue()

    def listen() -> None:
        for line in lines:
            said.put(json.loads(line))
        said.put(None)
    threading.Thread(target=listen, daemon=True).start()
    tell(player.head())
    seen = rest = None  # what the page shows, and how everything was when it last moved
    calm, before = 0.0, time.perf_counter()
    due = before
    while True:
        asleep = seen is not None and (not player.on or calm > CALM[0])
        try:
            while True:
                if (one := said.get(timeout=None if asleep else max(due - time.perf_counter(), 0))) is None:
                    return
                if asleep:
                    asleep, before, due = False, time.perf_counter(), 0
                player.do(one)
                calm = 0.0
        except queue.Empty:
            pass
        now = time.perf_counter()
        passed, before, due = min(now - before, .1), now, max(due + FRAME, now)
        if player.on:
            player.go(passed)
        found = player.look()
        if seen is None or np.abs(found - seen).max() > 1:
            tell(player.now().astype("<f4").tobytes())
            seen = found
        if rest is None or np.abs(found - rest).max() > CALM[1] or player.scene.data.time < player.ends:
            rest, calm = found, 0.0
        else:
            calm += passed
