"""3D designs: opening xeode3d's viewer, and taking what the user asks for there as their next message."""
import json
import os
import sys
import time
from pathlib import Path

import pytest
from conftest import completed, message
from test_agent import FakeUI, call, make, root  # noqa: F401
from test_screen import idle, shown, until, use

from xeode import context
from xeode.viewer import Viewers

# Stands in for xeode3d. Linked, it notes what it hears, and passes on a comment when a file called ask appears.
FAKE = """#!{python} -I
import json, os, sys, threading, time
folder = sys.argv[sys.argv.index("-C") + 1]
if "--linked" not in sys.argv:
    print("viewer wanted: " + os.path.abspath(folder) if os.environ.get("XEODE") else "not in xeode")
    sys.exit()
if os.path.exists(os.path.join(folder, "broken")):
    print("no room for a viewer")
    sys.exit(1)
heard = open(os.path.join(folder, "heard"), "a", buffering=1)
heard.write(json.dumps({{"started": sys.argv[1:], "secret": os.environ.get("MY_API_KEY")}}) + "\\n")
print(json.dumps({{"url": "http://127.0.0.1:1/#KEY"}}), flush=True)
def asks():
    while True:
        try:
            text = open(os.path.join(folder, "ask")).read()
            os.remove(os.path.join(folder, "ask"))
            print(json.dumps({{"ask": text, "id": 7}}), flush=True)
        except OSError:
            time.sleep(.02)
threading.Thread(target=asks, daemon=True).start()
for line in sys.stdin:
    heard.write(line)
heard.write('"closed"\\n')
"""


@pytest.fixture
def stand(root, tmp_path, monkeypatch):  # noqa: F811
    """A design in the project, and an xeode3d on the PATH."""
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "xeode3d"
    program.write_text(FAKE.format(python=sys.executable))
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("MY_API_KEY", "hidden")
    design = root / "stand"
    design.mkdir()
    (design / "design.json").write_text("{}")
    (design / "sketch.txt").write_text("box base 1 2 3\n")
    return design


def heard(design):
    return [json.loads(line) for line in (design / "heard").read_text().splitlines()]


def ask(design, text):
    (design / "half").write_text(text)
    (design / "half").rename(design / "ask")


def test_a_comment_in_the_viewer_becomes_the_next_message(root, stand):  # noqa: F811
    text = "Make this thinner\n\n(Comment 7 in the 3D viewer, on lid (stand/model.py line 5), top face)"

    def steps(ui, press):
        press("design a stand\r")
        idle(ui)
        ask(stand, text)
        until(lambda: any(b.kind == "user" and "thinner" in b.text for b in ui.blocks), "the comment")
        idle(ui)
        until(lambda: any("answered" in h for h in heard(stand)), "telling the viewer")
    ui, _, api = use(root, steps, completed(call("run", command="xeode3d -C stand view")), completed(message("Here it is.")), completed(message("It is 2 mm now.")), auto=True)
    assert len(api.bodies) == 3 and context.text_of(api.bodies[2]["input"][-1]) == text
    said = json.dumps(api.bodies)
    assert "the viewer is open in the user's browser" in said and "KEY" not in said and "viewer wanted" not in said  # the model has no use for the link
    assert any(kind == "info" and "http://127.0.0.1:1/#KEY" in t for kind, t in shown(ui))
    first, *rest = heard(stand)
    assert first == {"started": ["-C", "stand", "view", "--linked", "--asks"], "secret": None}
    # The viewer opened during the first turn. It hears of that turn's end, then of the comment's.
    assert rest == [{"chat": ""}, {"chat": "working"}, {"answered": 7, "reply": "It is 2 mm now.", "done": True}, {"chat": ""}, "closed"]


@pytest.mark.parametrize("text", ["!touch pwned", "/quit"])
def test_a_comment_is_never_a_command(root, stand, text):  # noqa: F811
    def steps(ui, press):
        press("/view\r")
        until(lambda: any("in your browser" in str(b.text) for b in ui.blocks), "opening")
        idle(ui)
        ask(stand, text)
        until(lambda: any(b.kind == "reply" for b in ui.blocks), "the reply")
        idle(ui)
    _, _, api = use(root, steps, completed(message("I can't do that.")))
    assert context.text_of(api.bodies[0]["input"][-1]) == f"In the 3D viewer: {text}" and not (root / "pwned").exists()


def test_a_comment_waits_for_the_work_that_is_going_on(root, stand):  # noqa: F811
    def slow(_):
        ask(stand, "Rounder")
        until(lambda: any(kind == "ask" for kind, _ in seen["ui"].jobs), "queueing")
        return completed(message("First done."))
    seen = {}

    def steps(ui, press):
        seen["ui"] = ui
        press("/view\r")
        until(lambda: (stand / "heard").exists(), "opening")
        idle(ui)
        press("something else\r")
        until(lambda: sum(b.kind == "reply" for b in ui.blocks) == 2, "both replies")
        idle(ui)
    ui, *_ = use(root, steps, slow, completed(message("Second done.")))
    assert [t for kind, t in shown(ui) if kind in ("user", "reply")] == ["/view", "something else", "First done.", "Rounder", "Second done."]


def test_the_viewer_knows_when_an_answer_is_needed(root, stand):  # noqa: F811
    def steps(ui, press):
        press("/view\r")
        until(lambda: (stand / "heard").exists(), "opening")
        idle(ui)
        press("run it\r")
        until(lambda: ui.question, "the question")
        until(lambda: heard(stand)[-1] == {"chat": "waiting"}, "saying so")
        ui._answer("n")
        idle(ui)
    use(root, steps, completed(call("run", command="echo hi")), completed(message("OK")))
    assert [h["chat"] for h in heard(stand) if "chat" in h][-3:] == ["waiting", "working", ""]


def test_opening_it_again_uses_the_same_one(root, stand):  # noqa: F811
    viewers = Viewers()
    began = time.monotonic()
    assert viewers.open(root, stand) == viewers.open(root, stand) == ("http://127.0.0.1:1/#KEY", "")
    process = viewers.open_ones[stand].process
    viewers.close()
    assert process.returncode == 0 and time.monotonic() - began < 5
    assert heard(stand) == [{"started": ["-C", "stand", "view", "--linked"], "secret": None}, {"open": True}, "closed"]


def test_when_it_cannot_open(root, stand, monkeypatch):  # noqa: F811
    (stand / "broken").touch()
    assert Viewers().open(root, stand) == ("", "no room for a viewer")
    planted = root / "bin"
    planted.mkdir()
    program = Path(os.environ["PATH"].split(os.pathsep)[0], "xeode3d")
    program.rename(planted / "xeode3d")
    without = [folder for folder in os.environ["PATH"].split(os.pathsep) if not Path(folder, "xeode3d").exists()]  # a real one may be installed
    monkeypatch.setenv("PATH", os.pathsep.join(without))
    assert Viewers().open(root, stand) == ("", "xeode3d isn't installed")
    monkeypatch.setenv("PATH", f"{planted}{os.pathsep}{os.environ['PATH']}")
    assert "wasn't trusted" in Viewers().open(root, stand)[1] and not (stand / "heard").exists()


def test_the_viewer_is_only_opened_where_it_makes_sense(root, stand, tmp_path):  # noqa: F811
    (tmp_path / "other").mkdir()
    tools = make(root, ui=FakeUI())[0].tools
    view = lambda command: tools.run(command)
    assert "nobody is at the screen" in view("xeode3d -C stand view")
    opened = []
    tools.ui.show_design = lambda root, folder: opened.append(folder) or "open"
    assert view("xeode3d -C stand view") == "open" and opened == [stand]
    assert view(f"echo 'viewer wanted: {stand}'") == f"viewer wanted: {stand}"  # any other program's output is left alone
    assert "inside the project" in view(f"echo 'viewer wanted: {tmp_path / 'other'}' # xeode3d")
    tools.session.set(plan=True)
    assert "plan mode" in view("xeode3d -C stand view") and len(opened) == 1


def test_the_view_command_finds_designs(root, stand):  # noqa: F811
    from test_features import app_for
    agent = make(root, ui=FakeUI())[0]
    app, opened = app_for(agent), []
    app.ui.show_design = lambda root, folder: opened.append(folder)
    app.command("/view")
    app.command("/view stand/")
    assert opened == [stand, stand]
    (root / "lamp").mkdir()
    for name in ("design.json", "model.py"):
        (root / "lamp" / name).touch()
    app.command("/view")
    app.command("/view nothing")
    assert len(opened) == 2 and all("Use /view DIR, with one of: lamp, stand" in s for s in app.ui.shown[-2:])
