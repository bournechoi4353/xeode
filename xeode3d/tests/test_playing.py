"""The scene of the Try it tab while somebody plays with it: in this process, and through the viewer's server."""
import json
import queue
import threading
import time
from contextlib import suppress

import numpy as np
import psutil
import pytest
from viewing import Viewer
from websockets.exceptions import ConnectionClosed, InvalidStatus

from xeode3d import box, design, hinge, part
from xeode3d.physics import Scene
from xeode3d.playing import Player, serve
from xeode3d.scene import FORM, ready
from xeode3d.worker import measure

BOX = """from xeode3d import *
base = part("base", box(80, 60, 30, round=3).hollow(2))
lid = part("lid", box(80, 60, 3, round=3).on_top_of(base))
hinge("lid_hinge", base, lid)
"""


class Page:
    """Takes the place of a page: does things, and keeps what it is told."""

    def __init__(self, player):
        self.lines, self.said = queue.Queue(), queue.Queue()
        self.thread = threading.Thread(target=serve, args=(player, iter(self.lines.get, None), self.said.put), daemon=True)
        self.thread.start()
        self.head = self.said.get(timeout=20)

    def do(self, what, **more):
        self.lines.put(json.dumps({"do": what} | more))

    def frames(self, quiet=.3):
        """All that comes, until nothing has come for a moment."""
        out = []
        while True:
            try:
                out.append(np.frombuffer(self.said.get(timeout=quiet), "<f4"))
            except queue.Empty:
                return out

    def leave(self):
        self.lines.put(None)
        self.thread.join(5)
        return not self.thread.is_alive()


@pytest.fixture
def page(tmp_path):
    """An open box with a ball over it."""
    base = part("base", box(80, 60, 30, round=3).hollow(2))
    lid = part("lid", box(80, 60, 3, round=3).on_top_of(base))
    hinge("lid_hinge", base, lid)
    report = measure(design.current, tmp_path)
    scene = FORM | {"start": {"lid_hinge": 100}, "drive": {"lid_hinge": [[0, 100], [.3, 100]]}, "add": ["sphere ball 16 at 0 0 60 mass 5"], "say": "Shut the lid"}
    made = Page(Player(Scene(report, {p.id: p.shape for p in design.current.parts.values()}, ready(scene, report))))
    yield made
    assert made.leave()


def test_it_runs_as_fast_as_life_until_nothing_moves(page):
    head = page.head
    assert [t["names"] for t in head["things"]] == [["base", "lid_hinge_pin"], ["lid"], ["ball"]] and head["say"] == "Shut the lid" and head["added"][0]["name"] == "ball"
    assert head["joints"] == [{"id": "lid_hinge", "kind": "hinge", "range": [0, 110], "driven": True}] and head["rows"] == []
    began = time.perf_counter()
    frames = page.frames()
    took = time.perf_counter() - began - .3
    assert len(frames[0]) == 3 + 7 * 3 + 1
    assert frames[-1][0] == pytest.approx(took, abs=.12) and len(frames) > 12  # it falls for 0.15 s
    assert frames[0][-1] == pytest.approx(100, abs=1) and frames[-1][3 + 14 + 2] == pytest.approx(-58, abs=.1)  # the ball lies on the bottom of the box
    time.sleep(1.2)
    assert not page.frames()  # it sleeps
    page.do("joint", joint="lid_hinge", value=0)
    assert page.frames()[-1][-1] == pytest.approx(0, abs=.2)


def test_what_a_page_can_do(page):
    page.frames()
    page.do("pull", part="ball", at=[0, 0, 68], to=[0, 0, 100])  # modelled with its middle at 68, it lies at 10 now
    last = page.frames()[-1]
    assert last[3 + 14 + 2] == pytest.approx(30, abs=.1) and last[2] == pytest.approx(.005 * 9.81, rel=.05)  # it hangs, and what it weighs is what it takes
    page.do("let go")
    last = page.frames()[-1]
    assert last[3 + 14 + 2] == pytest.approx(-58, abs=.1) and last[2] == 0
    page.do("run", on=False, speed=1)
    page.do("reset")
    (last,) = page.frames()
    assert last[0] == 0 and last[3 + 14 + 2] == pytest.approx(0, abs=.01)  # it is where it started, and stays there
    page.do("run", on=True, speed=.25)
    began, frames = time.perf_counter(), page.frames(.2)
    assert frames[-1][0] == pytest.approx((time.perf_counter() - began - .2) / 4, rel=.25)
    page.do("pull", part="nothing", at=[0, 0, 0], to=[0, 0, 0])  # from a page that is behind
    page.do("joint", joint="nothing", value=3)


# -- through the server ----------------------------------------------------------------------

@pytest.fixture
def viewer(project):
    project.write(BOX)
    (project.root / "tabs").mkdir()
    (project.root / "tabs" / "try.json").write_text('{"start": {"lid_hinge": 60}}')
    project.build()
    made = Viewer(project.root)
    yield made
    made.close()


def workers(viewer):
    found = set()
    for p in psutil.Process(viewer.process.pid).children(recursive=True):
        with suppress(psutil.Error):  # it has just ended
            if "xeode3d.worker" in p.cmdline():
                found.add(p.pid)
    return found


def test_a_page_plays_and_leaves(viewer):
    with viewer.live("/play") as page:
        head = json.loads(page.recv(timeout=20))
        assert head["joints"][0]["id"] == "lid_hinge" and head["ground"] == 0
        first = np.frombuffer(page.recv(timeout=5), "<f4")
        assert first[-1] == pytest.approx(60, abs=1)
        page.send(json.dumps({"do": "joint", "joint": "lid_hinge", "value": 110}))
        end = time.monotonic() + 10
        while np.frombuffer(page.recv(timeout=5), "<f4")[-1] < 109:
            assert time.monotonic() < end
        mine = workers(viewer)
        assert len(mine) in (1, 2)  # the scene, and perhaps a warm one
    end = time.monotonic() + 10
    while len(mine & workers(viewer)) > 1:
        assert time.monotonic() < end, "the scene goes on without a page"
        time.sleep(.1)
    assert viewer.close() == 0


def test_a_stranger_cannot_play(viewer):
    for wrong in ({"key": "wrong"}, {"origin": "http://evil.example"}):
        with pytest.raises(InvalidStatus), viewer.live("/play", **wrong):
            pass


@pytest.mark.parametrize("said", ["nonsense", '{"do": "exec"}', '{"do": "joint", "joint": "lid_hinge", "value": 1e999}', '{"do": "run", "on": true, "speed": 50}'])
def test_nonsense_ends_the_play(viewer, said):
    with viewer.live("/play") as page:
        page.recv(timeout=20)
        page.send(said)
        with pytest.raises(ConnectionClosed):
            while True:
                page.recv(timeout=5)


def test_a_scene_that_cannot_run_says_why(viewer):
    (viewer.root / "tabs" / "try.json").write_text('{"hold": ["wall"]}')
    with viewer.live("/play") as page:
        assert json.loads(page.recv(timeout=20)) == {"problem": "tabs/try.json, hold: no part called wall; there is base, lid, lid_hinge_pin"}


def test_only_so_many_windows(viewer):
    with viewer.live("/play") as a, viewer.live("/play") as b, viewer.live("/play") as c:
        for page in (a, b, c):
            assert "things" in json.loads(page.recv(timeout=30))
        with viewer.live("/play") as d:
            assert "too many" in json.loads(d.recv(timeout=20))["problem"]


def test_the_page_hears_when_the_scene_file_changes(viewer):
    old = viewer.until(lambda s: s["scene"])["scene"]
    (viewer.root / "tabs" / "try.json").write_text("{}")
    viewer.until(lambda s: s["scene"] not in ("", old))
    (viewer.root / "tabs" / "try.json").unlink()
    assert viewer.until(lambda s: not s["scene"])["tabs"] == ["try", "build"]
