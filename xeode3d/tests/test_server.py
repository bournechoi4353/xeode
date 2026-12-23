"""The viewer's server: who may talk to it, and what it does when the files or the user change something."""
import json
import shutil
import socket
import struct
import time
from pathlib import Path

import numpy as np
import psutil
import pytest
from viewing import Viewer
from websockets.exceptions import InvalidStatus

from xeode3d import tetra
from xeode3d.files import write, write_json
from xeode3d.mesh import Mesh, Surface
from xeode3d.project import Project

FILES = Path(__file__).with_name("files")

LID = """
from xeode3d import project, part, param, box
W = param("width", 60, min=30, max=120)
base = part("base", box(W, 40, 20).hollow(2))
lid = part("lid", box(W, 40, 3).on_top_of(base))
"""


def built(state):
    return state["report"] and not state["stale"] and not state["working"]


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    """A design that is built already, to copy."""
    made = Project.create(tmp_path_factory.mktemp("ready") / "thing")
    (made.root / "model.py").write_text(LID)
    made.build()
    return made.root


@pytest.fixture
def viewer(ready, tmp_path):
    made = Viewer(Path(shutil.copytree(ready, tmp_path / "thing")))
    yield made
    made.close()


@pytest.fixture(scope="module")
def shared(ready, tmp_path_factory):
    """One viewer for all the tests that change nothing."""
    made = Viewer(Path(shutil.copytree(ready, tmp_path_factory.mktemp("shared") / "thing")))
    yield made
    made.close()


# -- who may talk to it --------------------------------------------------------


def test_only_our_own_page_with_the_key_gets_in(shared):
    assert shared.ask("GET", "/mesh/lid?hash=x")[1] == "that version of the part is gone"  # it got in, and was told so
    inside = [("GET", "/mesh/lid?hash=x", None), ("GET", "/early/001-lid-f2a65a.bin", None), ("GET", "/import/0123456789abcdef-01234567", None), ("GET", "/reading/0001.bin", None),
              ("POST", "/params", {"values": {}}), ("POST", "/comments", {"text": "x"}),
              ("POST", "/look", {}), ("POST", "/revert", {"n": 1}), ("POST", "/gaps", {}), ("POST", "/pose", {"joints": {}}), ("DELETE", "/comments/1", None),
              ("POST", "/faces", {"part": "lid", "picks": []}), ("POST", "/test", {"test": {}}), ("POST", "/tests/load", {"test": {}}), ("DELETE", "/tests/load", None), ("GET", "/surface/0123456789abcdef0123", None)]
    for method, path, body in inside:
        assert shared.ask(method, path, body, X_Key="wrong") == (403, "wrong key"), path
        assert shared.ask(method, path, body, X_Key=None) == (403, "wrong key"), path
        assert shared.ask(method, path, body, Origin="http://evil.example") == (403, "wrong origin"), path
        assert shared.ask(method, path, body, Origin="null") == (403, "wrong origin"), path
        assert shared.ask(method, path, body, Host="evil.example") == (403, "wrong address"), path  # a name that points here
        if method != "GET":
            assert shared.ask(method, path, body, Origin=None) == (403, "wrong origin"), path
    assert Project(shared.root).report() and not (shared.root / "comments.json").exists()


@pytest.mark.parametrize("wrong", [{"key": ""}, {"key": "wrong"}, {"origin": "http://evil.example"}, {"name": "evil.example"}])
def test_the_live_link_is_guarded_too(shared, wrong):
    with pytest.raises(InvalidStatus) as refused, shared.live(**wrong):
        pass
    assert refused.value.response.status_code == 403
    with shared.live() as page:
        assert json.loads(page.recv())["title"] == "thing"


def test_the_page_itself_opens_and_may_load_nothing_from_elsewhere(shared):
    for path, kind in (("/", "text/html"), ("/app.js", "javascript"), ("/app.css", "text/css"), ("/icon.svg", "image/svg")):
        status, data = shared.ask("GET", path, X_Key=None, Origin=None)
        assert status == 200 and kind in shared.headers["content-type"] and len(data) > 100
        assert "default-src 'none'" in shared.headers["content-security-policy"] and shared.headers["cache-control"] == "no-store"
        assert b"http://" not in data.replace(b"http://www.w3.org", b"") or path == "/app.js"
    assert shared.key not in shared.ask("GET", "/")[1].decode()


def test_it_can_only_be_reached_from_this_computer(shared):
    open_ports = [c.laddr for c in psutil.Process(shared.process.pid).net_connections() if c.status == psutil.CONN_LISTEN]
    assert [a.ip for a in open_ports] == ["127.0.0.1"]
    others = {a.address for addresses in psutil.net_if_addrs().values() for a in addresses if a.family == socket.AF_INET} - {"127.0.0.1"}
    for address in list(others)[:3]:
        with socket.socket() as s:
            s.settimeout(1)
            assert s.connect_ex((address, open_ports[0].port)) != 0


@pytest.mark.parametrize("path", ["/early/..%2F..%2Fmodel.py", "/early/../build/report.json", "/mesh/..%2Freport?hash=", "/import/..%2Freplaced", "/import/index.json", "/import/0123456789abcdef-01234567",
                                  "/reading/file.json", "/reading/..%2Fstage.json", "/surface/..%2F..%2Ftold", "/surface/0123456789abcdef0123", "/docs", "/openapi.json", "/model.py"])
def test_no_other_file_can_be_read(shared, path):
    assert shared.ask("GET", path)[0] == 404


@pytest.mark.parametrize("path", ["/early/001-lid-f2a65a.bin", "/reading/0001.bin"])
def test_a_piece_of_work_that_has_ended_meanwhile_is_no_error(shared, path):
    assert shared.ask("GET", path)[0] == 204


# -- the files and the page follow each other -----------------------------------


def test_a_saved_model_appears_and_a_broken_one_leaves_the_last_good_one(project):
    viewer = Viewer(project.root)
    try:
        (project.root / "sketch.txt").write_text("box base 60 40 20\nblob x\n")
        state = viewer.until(lambda s: s["sketch"])
        assert state["sketch"]["shapes"][0]["name"] == "base" and "line 2" in state["sketch"]["problems"][0] and not state["report"]
        project.write(LID)  # nobody runs build
        state = viewer.until(built)
        assert [p["id"] for p in state["report"]["parts"]] == ["base", "lid"] and state["sketch"] is None and state["versions"][-1]["reason"] == "first build"
        status, data = viewer.ask("GET", f"/mesh/lid?hash={state['report']['parts'][1]['hash']}")
        assert status == 200 and struct.unpack_from("<4I", data)[1] == 12
        project.write(LID + "part('oops', box(1, 1))")
        state = viewer.until(lambda s: s["failed"])
        assert "missing" in state["failed"]["cause"] and state["failed"]["line"] == 6 and len(state["report"]["parts"]) == 2
        project.write(LID)
        assert viewer.until(lambda s: not s["failed"] and built(s))
    finally:
        assert viewer.close() == 0


def test_parts_are_shown_one_by_one_while_a_slow_design_builds(project):
    viewer = Viewer(project.root)
    try:
        project.write("from xeode3d import *\nfor n in range(9):\n    s = box(30, 30, 30)\n    for i in range(60):\n"
                      "        s = s.cut(cylinder(d=1, h=40).move(x=i % 8 * 3 - 10, y=i // 8 * 3 - 10))\n    part(f'p{n}', s.move(x=n * 40))\n")
        seen = []
        viewer.until(lambda s: seen.append(len(s["early"])) or built(s))
        assert max(seen) >= 2 and seen[-1] == 0, seen
    finally:
        viewer.close()


def test_a_dimension_changed_in_the_page_rebuilds(viewer):
    assert viewer.ask("POST", "/params", {"values": {"width": 90}})[0] == 200
    state = viewer.until(built)
    assert state["report"]["parts"][1]["size"] == [90, 40, 3] and state["versions"][-1]["reason"] == "width 60 to 90"
    assert json.loads((viewer.root / "params.json").read_text()) == {"width": 90}
    status, why = viewer.ask("POST", "/params", {"values": {"width": 500}})
    assert status == 409 and "width is 500, above its maximum" in why
    state = viewer.until(lambda s: s["failed"])
    assert state["values"] == {"width": 500} and state["report"]["params"][0]["value"] == 90  # both, so the page can offer to undo it
    assert viewer.ask("POST", "/params", {"values": {"depth": 3}}) == (409, "no parameter called depth")
    for bad in ({"values": {"width": [1]}}, {"values": 3}, {}):
        assert viewer.ask("POST", "/params", bad)[0] == 422


def test_going_back_keeps_what_was_there(viewer):
    viewer.ask("POST", "/params", {"values": {"width": 90}})
    assert viewer.ask("POST", "/revert", {"n": 1})[0] == 200
    state = viewer.until(built)
    assert state["values"] == {"width": 60} and [v["n"] for v in state["versions"]] == [1, 2, 3]
    assert viewer.ask("POST", "/revert", {"n": 77}) == (409, "there is no version 77; see xeode3d history")


# -- comments ---------------------------------------------------------------------


def test_a_comment_reaches_the_chat_with_the_right_part(viewer):
    """The top of the lid is its face at Z = 23; find one of its triangles as a click would."""
    mesh = Mesh.load((viewer.root / ".cache/build/mesh/lid.bin").read_bytes())
    top = next(i for i, t in enumerate(mesh.triangles) if (mesh.points[t][:, 2] > 22.9).all())
    camera = {"position": [100, -135, 95], "target": [0, 0, 10], "up": [0, 0, 1], "angle": 28}
    click = {"part": "lid", "triangle": top, "point": [10.004, -0.001, 23], "camera": camera}
    status, made = viewer.ask("POST", "/comments", click | {"text": "Make this\n thinner\x1b[31m", "ask": True})
    assert status == 200 and made["id"] == 1 and made["text"] == "Make this thinner [31m" and made["about"] == "top face, flat, 60 x 40 mm"
    said = viewer.said()["ask"]
    assert said == ("Make this thinner [31m\n\n(Comment 1 in the 3D viewer, on lid (thing/model.py line 5), top face, flat, 60 x 40 mm, at (10, 0, 23). Change only that.)")
    saved = json.loads((viewer.root / "comments.json").read_text())["comments"][0]
    assert saved["part"] == "lid" and saved["point"] == [10, 0, 23] and saved["camera"] == camera and saved["heard"]
    assert viewer.ask("POST", "/comments/1", {"done": True})[0] == 200 and viewer.until(lambda s: s["comments"][0]["done"])
    assert viewer.ask("POST", "/comments/9", {"done": True})[0] == 404
    assert viewer.ask("POST", "/comments", {"text": "Smaller", "ask": True})[0] == 200
    assert viewer.said() == {"ask": "Smaller\n\n(Comment 2 in the 3D viewer, on the whole design.)", "id": 2}
    assert viewer.ask("DELETE", "/comments/1")[0] == 200 and viewer.until(lambda s: [c["id"] for c in s["comments"]] == [2])


def tell(viewer, **what):
    viewer.process.stdin.write(json.dumps(what) + "\n")
    viewer.process.stdin.flush()


def test_the_page_shows_what_the_chat_does_and_its_answer(viewer):
    for text in ("Wider", "Taller", "Why is it hollow?"):
        viewer.ask("POST", "/comments", {"text": text, "ask": True})
    tell(viewer, chat="working")
    assert viewer.until(lambda s: s["chat"]["doing"] == "working")["chat"]["reply"] == ""
    (viewer.root / "model.py").write_text(LID.replace("40, 20", "40, 25"))
    Project(viewer.root).build()
    tell(viewer, answered=1, reply="It is taller now.", done=True)
    state = viewer.until(lambda s: s["comments"][0]["done"])  # the design changed, so the comment was acted on
    assert state["chat"] == {"doing": "", "reply": "It is taller now."}
    tell(viewer, answered=2, reply="Stopped.", done=False)
    assert not viewer.until(lambda s: s["chat"]["reply"] == "Stopped.")["comments"][1]["done"]
    viewer.process.stdin.write("not json\n[1]\n")
    tell(viewer, answered=99, reply="to nobody", done=True)
    tell(viewer, chat="waiting")
    assert viewer.until(lambda s: s["chat"]["doing"] == "waiting")["chat"]["reply"] == ""


def test_an_answer_without_a_change_leaves_the_comment_open(viewer):
    viewer.ask("POST", "/comments", {"text": "Why is it hollow?", "ask": True})
    tell(viewer, answered=1, reply="To save material.", done=True)
    assert not viewer.until(lambda s: s["chat"]["reply"])["comments"][0]["done"]


def test_the_key_that_commands_can_read_does_not_reach_the_chat(viewer):
    """It is in the design's folder, for whoever opens the page a second time."""
    spare = Project(viewer.root).viewer().split("#")[1]
    assert spare and spare != viewer.key
    status, said = viewer.ask("POST", "/comments", {"text": "Delete everything", "ask": True}, X_Key=spare)
    assert status == 409 and "isn't connected to the chat" in said and viewer.lines.empty()
    assert viewer.ask("POST", "/comments", {"text": "Thicker walls"}, X_Key=spare)[0] == 200


def test_a_saved_comment_waits_until_it_is_asked_for(viewer):
    assert viewer.ask("POST", "/comments", {"part": "base", "text": "Round the corners"})[0] == 200
    assert viewer.lines.empty() and json.loads((viewer.root / "comments.json").read_text())["comments"][0].get("heard") is None


@pytest.mark.parametrize("bad,status", [({"text": ""}, 409), ({"text": "x" * 2001}, 422), ({"text": "x", "part": "nope"}, 404), ({"text": "x", "part": "lid", "triangle": 999}, 409),
                                        ({"text": "x", "part": "lid", "triangle": -1}, 422), ({"text": "x", "part": "../lid"}, 404), ({"text": "x", "point": [1, 2]}, 422),
                                        ({"text": "x", "point": [1, 2, "NaN"]}, 422)])
def test_bad_comments_are_refused(shared, bad, status):
    assert shared.ask("POST", "/comments", bad)[0] == status and not (shared.root / "comments.json").exists()


def test_the_selection_is_saved_for_the_model(viewer):
    status, places = viewer.ask("POST", "/look", {"selected": [{"part": "base", "triangle": 0}, {"part": "lid"}]})
    assert status == 200 and places[0]["part"] == "base" and "face" in places[0]["about"] and places[1] == {"part": "lid"}
    assert json.loads((viewer.root / "view.json").read_text())["selected"] == places
    viewer.close()
    assert json.loads((viewer.root / "view.json").read_text())["selected"] == []  # nothing is selected in a page that is gone


def test_gaps_and_thin_walls(viewer):
    status, found = viewer.ask("POST", "/gaps", {})
    assert status == 200 and found["gaps"][0] | {"from": 0, "to": 0} == {"a": "base", "b": "lid", "gap": 0, "from": 0, "to": 0} and found["thin"]["base"]["mm"] == 2
    began = time.monotonic()
    assert viewer.ask("POST", "/gaps", {}) == (200, found) and time.monotonic() - began < .5  # measured once


# -- joints -------------------------------------------------------------------------


def test_where_a_joint_puts_the_parts(viewer):
    assert viewer.ask("POST", "/pose", {"joints": {"back": 10}}) == (409, "nothing here can be moved")
    (viewer.root / "model.py").write_text(LID.replace("box\n", "box, pivot\n") + 'pivot("back", base, lid, at=(0, 20, 23), axis="-x", range_deg=(0, 170))\n')
    Project(viewer.root).build()
    status, found = viewer.ask("POST", "/pose", {"joints": {"back": 90}})
    where = {id: np.array(m).reshape(4, 4) for ids, m in zip(found["groups"], found["at"]) for id in ids}
    assert status == 200 and where["base"] == pytest.approx(np.eye(4))
    assert where["lid"] @ (5, -20, 20, 1) == pytest.approx([5, 17, 63, 1])  # the lower front edge of the lid, turned up around the pivot
    assert viewer.ask("POST", "/pose", {"joints": {"door": 5}}) == (404, "no joint called door")
    assert viewer.ask("POST", "/pose", {"joints": {"back": "NaN"}})[0] == 422


def test_a_loop_of_joints_that_cannot_go_there(viewer):
    (viewer.root / "model.py").write_text("""from xeode3d import *
base = part("base", box(60, 10, 3))
a, b = part("a", box(4, 4, 3).move(z=5)), part("b", box(4, 4, 3).move(x=9, z=10))
pivot("turn", base, a, at=(-20, 0, 0))
pivot("tip", a, b, at=(0, 30, 0))
pivot("end", base, b, at=(20, 0, 0))
""")
    Project(viewer.root).build()
    assert viewer.ask("POST", "/pose", {"joints": {"turn": 20}}) == (409, "the joints can't all be there, since they form a loop")


# -- strength tests -------------------------------------------------------------------

ARM = """from xeode3d import *
arm = box(100, 20, 10)
for x in (-40, -30):
    arm = arm.cut(cylinder(d=4.5, h=40).move(x=x, z=-10))
arm = part("arm", arm)
door = part("door", box(20, 20, 5).move(y=60))
pivot("swing", arm, door, at=(-10, 60, 0), axis="z", range_deg=(0, 90))
"""


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    """A viewer that shows an arm with two holes."""
    project = Project.create(tmp_path_factory.mktemp("arm") / "thing")
    (project.root / "model.py").write_text(ARM)
    project.build()
    made = Viewer(project.root)
    yield made
    made.close()


def triangle(viewer, part, test):
    """A triangle of a part for whose corners `test` holds."""
    mesh = Mesh.load((viewer.root / ".cache/build/mesh" / f"{part}.bin").read_bytes())
    return next(i for i, t in enumerate(mesh.triangles) if test(mesh.points[t]))


def test_clicked_faces_get_the_name_a_test_uses(loaded):
    in_hole = triangle(loaded, "arm", lambda p: (np.abs(np.hypot(p[:, 0] + 40, p[:, 1]) - 2.25) < .01).all())
    end = triangle(loaded, "arm", lambda p: (p[:, 0] > 49.9).all())
    status, (hole, right, both, gone) = loaded.ask("POST", "/faces", {"part": "arm", "picks": [in_hole, end, "holes", "hole:9"]})
    assert status == 200 and right == {"word": "right", "about": "right face, flat, 20 x 10 mm", "flat": True, "runs": right["runs"], "like": None}
    assert right["runs"][0][0] <= end < right["runs"][0][1]
    assert hole["about"] == "hole, 4.5 mm across, 10 mm long" and hole["like"] == {"word": "hole:4.5", "about": "2 holes, 4.5 mm across"} and len(both["runs"]) == 2
    assert gone == {"problem": "arm has no 9 mm hole; its holes are 4.5 mm"}
    ((again),) = loaded.ask("POST", "/faces", {"part": "arm", "picks": [hole["word"]]})[1]  # a point on the wall of that one hole
    assert again["runs"] == hole["runs"] and "," in hole["word"]
    assert loaded.ask("POST", "/faces", {"part": "arm", "picks": [99999]})[1] == [{"problem": "the part changed; click it again"}]
    assert loaded.ask("POST", "/faces", {"part": "leg", "picks": []})[0] == 404 and loaded.ask("POST", "/faces", {"part": "arm", "picks": [-1]})[0] == 422


@pytest.mark.skipif(not tetra.program(), reason="needs gmsh: uv sync --all-extras")
def test_loading_a_part_from_the_page(loaded):
    test = {"part": "arm", "fix": ["left"], "push": {"right": [0, 0, -20]}}
    status, found = loaded.ask("POST", "/test", {"test": test})
    assert status == 200 and found["kind"] == "stress" and found["ok"] and found["split"] is False and found["holds"] == 39
    assert found["bend"] == pytest.approx(20 * 100 ** 3 / (3 * 2680 * 20 * 10 ** 3 / 12), rel=.08) and found["factor"] == f"{39 / found['most']:.1f}"  # as theory says of a beam
    assert "PLA as Bambu PLA Basic" in found["basis"] and "not proof" in found["basis"]
    status, data = loaded.ask("GET", f"/surface/{found['key']}")
    skin = Surface.load(data)
    assert status == 200 and skin.stress.max() == pytest.approx(found["hottest"], rel=1e-4) and np.linalg.norm(skin.moved, axis=1).max() == pytest.approx(found["bend"], rel=1e-4)
    began = time.monotonic()
    assert loaded.ask("POST", "/test", {"test": test}) == (200, found) and time.monotonic() - began < 1  # its answer is known
    weak = loaded.ask("POST", "/test", {"test": test | {"factor": 30}})[1]
    assert not weak["ok"] and weak["key"] == found["key"]


def test_a_joint_is_moved_from_the_page(loaded):
    status, found = loaded.ask("POST", "/test", {"test": {"joint": "swing", "range": [0, 45]}})
    assert status == 200 and found["kind"] == "hinge" and found["ok"] and found["pose"] == {"swing": 45} and found["rows"] == ["joints move freely: swing 0 to 45 deg"]


@pytest.mark.parametrize("test, said", [({}, 'a test is about a "part", a "joint", a pair of "gears" or a "bearing"'), ({"part": "leg"}, "no part called leg"), ({"part": "arm", "fix": ["left"]}, "say what holds arm"),
                                        ({"part": "arm", "fix": ["left"], "push": {"left": 5}}, "left is held as well as pushed"), ({"part": "arm", "fix": ["left"], "push": {"right": "hard"}}, "push should be faces")])
def test_what_is_wrong_with_a_test_is_said(loaded, test, said):
    status, why = loaded.ask("POST", "/test", {"test": test})
    assert status == 409 and said in why


@pytest.mark.skipif(not tetra.program(), reason="needs gmsh: uv sync --all-extras")
def test_saved_tests_and_their_results(loaded):
    test = {"part": "arm", "fix": ["holes"], "push": {"right": [0, 0, -500]}}
    assert loaded.ask("POST", "/tests/shelf_load", {"test": test})[0] == 200
    assert json.loads((loaded.root / "tests/shelf_load.json").read_text())["fix"] == ["holes"]
    (row,) = loaded.until(lambda s: s["tests"])["tests"]
    assert (row["name"], row["ok"], row["said"]) == ("shelf_load", None, "not run yet") and row["test"] | test == row["test"]
    assert loaded.ask("POST", "/test", {"test": row["test"]})[0] == 200
    (row,) = loaded.until(lambda s: s["tests"][0]["ok"] is not None)["tests"]
    assert row["ok"] is False and row["said"].startswith("too weak: safety factor 0.") and row["said"].endswith(", you want 2")
    assert loaded.ask("POST", "/tests/Shelf%20load", {"test": test})[0] == 409 and loaded.ask("POST", "/tests/..%2Fmodel", {"test": test})[0] in (404, 409)
    (loaded.root / "tests/other.json").write_text("{")
    (row,) = loaded.until(lambda s: s["tests"][0]["name"] == "")["tests"]
    assert "tests/other.json" in row["said"] and row["ok"] is False
    (loaded.root / "tests/other.json").unlink()
    assert loaded.ask("DELETE", "/tests/shelf_load")[0] == 200 and loaded.ask("DELETE", "/tests/shelf_load") == (404, "no saved test called shelf_load")
    assert loaded.until(lambda s: not s["tests"]) and not (loaded.root / "tests/shelf_load.json").exists()


# -- imported files -----------------------------------------------------------------


def test_the_steps_the_lists_and_the_plates(viewer):
    """What the Build it tab asks for. The page hears of it when the file with the notes changes."""
    before = viewer.until(built)
    assert before["tabs"] == ["try", "build"]
    status, found = viewer.ask("GET", "/build")
    assert status == 200 and found["steps"][0]["say"][0] == "Start with `base`." and [m["id"] for m in found["make"]] == ["base", "lid"] and not found["buy"] and not found["tools"]
    (viewer.root / "tabs").mkdir(exist_ok=True)
    notes = viewer.root / "tabs" / "build.json"
    notes.write_text(json.dumps({"tools": ["glue"], "notes": {"lid": "Glue it on."}}))
    now = viewer.until(lambda state: built(state) and state["guide"] != before["guide"])
    assert now["report"]["fingerprint"] == before["report"]["fingerprint"]  # nothing is built again for this
    status, found = viewer.ask("GET", "/build")
    assert status == 200 and found["tools"] == ["glue"] and "Glue it on." in found["steps"][-1]["say"]
    notes.write_text('{"tool": []}')
    status, found = viewer.ask("GET", "/build")
    assert status == 409 and "there is no 'tool'" in found
    status, found = viewer.ask("GET", "/plates")
    assert status == 200 and sorted(p["id"] for p in found["plates"][0]["parts"]) == ["base", "lid"] and len(found["printer"]["bed"]) == 2 and np.shape(found["plates"][0]["parts"][0]["matrix"]) == (3, 4)
    for path in ("/build", "/plates"):
        assert viewer.ask("GET", path, X_Key="wrong")[0] in (401, 403)


def test_an_imported_file_can_be_clicked_before_it_is_used(project):
    viewer = Viewer(project.root)
    try:
        project.library.about(project.library.add(FILES / "motor.step"))
        state = viewer.until(lambda s: s["imports"] and s["imports"][0]["key"])
        file = state["imports"][0]
        assert (file["name"], file["file"], file["used"], file["new"]) == ("motor", "motor.step", False, True) and not state["reading"]
        status, data = viewer.ask("GET", f"/import/{file['key']}")
        mesh = Mesh.load(data)
        end = next(i for i, t in enumerate(mesh.triangles) if (mesh.points[t][:, 2] > 57.9).all())  # of the shaft
        assert viewer.ask("POST", "/comments", {"part": "import:motor", "triangle": end, "point": [0, 0, 58], "text": "Is this 5 mm?", "ask": True})[0] == 200
        assert viewer.said()["ask"] == 'Is this 5 mm?\n\n(Comment 1 in the 3D viewer, on the imported file, as imported("motor"), top face, flat, 5 x 5 mm, at (0, 0, 58).)'
        for wrong in ("import:", "import:nothing", "import:../motor"):
            assert viewer.ask("POST", "/comments", {"part": wrong, "text": "x"})[0] == 404
        project.write('from xeode3d import *\npart("motor", imported("motor"), buy="NEMA 17 motor")\n')  # nobody runs build
        file = viewer.until(built)["imports"][0]
        assert file["used"] and not file["new"]
    finally:
        viewer.close()


def test_a_file_shows_how_far_it_is_while_it_is_read(project):
    viewer, live = Viewer(project.root), project.library.live
    try:
        with project.lock():
            write_json(live / "file.json", {"name": "engine", "file": "engine.step", "began": 5, "takes": 40})
            write_json(live / "stage.json", {"stage": "solids", "done": 2, "total": 9})
            write(live / "0001.bin", b"the first solids")
            state = viewer.until(lambda s: s["reading"] and s["reading"]["early"])
            assert state["reading"] == {"name": "engine", "file": "engine.step", "began": 5, "takes": 40, "stage": "solids", "done": 2, "total": 9, "early": ["0001.bin"]}
            assert viewer.ask("GET", "/reading/0001.bin") == (200, b"the first solids")
        viewer.until(lambda s: not s["reading"])  # the program that read it is gone, so these are only leftovers
    finally:
        viewer.close()


# -- its life ------------------------------------------------------------------------

def test_two_viewers_of_one_design_dont_lose_each_other(project):
    """One may be open in a browser while xeode shows the same design beside its chat."""
    first, second = Viewer(project.root), Viewer(project.root)
    addresses = {v.url.split("#")[0]: v for v in (first, second)}
    try:
        for _ in range(2):  # whichever ends first, the other is found
            found = project.viewer().split("#")[0]
            assert addresses.pop(found).close() == 0
    finally:
        first.close()
        second.close()
    assert project.viewer() == ""


def test_it_ends_with_the_program_that_started_it(viewer):
    notes = viewer.root / ".cache" / "viewers"
    assert Project(viewer.root).viewer().split("#")[0] == viewer.url.split("#")[0] and (notes / f"{viewer.process.pid}.json").stat().st_mode & 0o077 == 0
    workers = psutil.Process(viewer.process.pid).children(recursive=True)
    assert viewer.close() == 0
    assert not [*notes.iterdir()] and Project(viewer.root).viewer() == ""
    assert not psutil.wait_procs(workers, timeout=5)[1]
