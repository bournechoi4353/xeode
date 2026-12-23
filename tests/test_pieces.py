"""Each piece of a 3D design gets a round of its own. A small stand-in plays xeode3d here."""
import json
import os
import sys

import pytest
from conftest import completed, message
from test_agent import FakeUI, call, make, root  # noqa: F401
from test_features import png

from xeode.cli import App
from xeode.config import Config, home
from xeode.context import pictures, text_of
from xeode.session import Session

STAND_IN = '''#!%s
import json, pathlib, sys
args, where = sys.argv[1:], "."
if args[0] == "--help":
    sys.exit(print("guide to", args[1]))
if args[0] == "-C":
    where, args = args[1], args[2:]
run, folder = "xeode3d" + (f" -C {where}" if where != "." else ""), pathlib.Path(where)
file, every = folder / "pieces.json", ["loads", "drive", "whole"]
if args[0] == "build":
    (folder / ".cache/build").mkdir(parents=True, exist_ok=True)
    (folder / ".cache/build/report.json").write_text("{}")
    if not file.exists() and not (folder / "old").exists():
        file.write_text("{}")
    sys.exit(print("built"))
if (folder / "broken").exists():
    sys.exit("model.py line 3: no such face")
state = {"done": [], "left": [], "now": ""} | json.loads(file.read_text())
def give():
    left = [p for p in every if p not in state["done"] + state["left"]]
    if not left:
        return "every piece is settled\\nNow answer the user in two or three sentences."
    still, state["now"] = state["now"] == left[0], left[0]
    first = f"piece {every.index(left[0]) + 1} of 3{' is still open' if still else ''}: {left[0]}, about {left[0]}"
    lacking = f"- nothing has tested {left[0]} yet\\nGo on with it, and close it: {run} pieces done {left[0]} \\"what\\"\\n" if still else ""
    return f"{first}\\n{lacking}\\nWork on {left[0]} alone.\\npicture: {where}/{left[0]}.png\\n\\nWhen it is settled, close it: {run} pieces done {left[0]} \\"what limits it\\"\\nThat gives the next one."
what = args[1] if len(args) > 1 else "list"
if what == "list":
    print("\\n".join(f"{p}: {'settled' if p in state['done'] else 'to do'}" for p in every))
elif what == "next":
    print(give())
else:
    id = args[2] if what == "done" else state["now"]
    state["done" if what == "done" else "left"].append(id)
    state["now"] = ""
    print(f"{id} {'is settled' if what == 'done' else 'stays open'}\\n\\n{give()}")
file.write_text(json.dumps(state))
''' % sys.executable


@pytest.fixture
def design(root, tmp_path, monkeypatch):  # noqa: F811
    folder, program = root / "gearbox", tmp_path / "bin" / "xeode3d"
    folder.mkdir()
    program.parent.mkdir()
    program.write_text(STAND_IN)
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}:{os.environ['PATH']}")
    (folder / "design.json").write_text("{}")
    (folder / "model.py").write_text("width = 40\n")
    (folder / "params.json").write_text('{"width": 40}')
    for name in ("loads", "drive", "whole"):
        png(folder / f"{name}.png", 8)
    return folder


def run(what, n=1, where="-C gearbox "):
    return completed(call("run", n, command=f"xeode3d {where}{what}"))


def said(body):
    """What a request held, without the fixed start."""
    return "\n".join(text_of(i) for i in body["input"][2:])


def heads(agent):
    return [s for s in agent.ui.shown if s.startswith(("Piece", "The design stands"))]


def test_each_piece_gets_a_context_of_its_own(root, design):  # noqa: F811
    agent, api = make(root, completed(message("Hello.")), run("build"), completed(message("It stands.")), run('pieces done loads "9 N"'),
                      completed(call("run", 1, command="echo thinner"), call("run", 2, command='xeode3d -C gearbox pieces done drive "2 N·m"')),
                      run('pieces done whole "all fits"'), completed(message("A gearbox. Nobody tested the housing.")))
    agent.turn("hi, what can you do?")
    png(root / "sketch.png", 8)
    assert agent.turn("make a small gearbox like @sketch.png") == "A gearbox. Nobody tested the housing."
    stands, loads, drive, whole, end = (api.bodies[i] for i in (2, 3, 4, 5, 6))
    # The forces are worked out where the design was made; what comes after that starts afresh.
    assert "piece 1 of 3" not in said(stands) and "piece 1 of 3: loads" in said(loads) and "It stands." in said(loads) and "built" in said(loads)
    for body, name, number in ((drive, "drive", 2), (whole, "whole", 3)):
        text = said(body)
        assert f"piece {number} of 3: {name}, about {name}" in text and "It stands." not in text and "built" not in text and "thinner" not in text
        assert "make a small gearbox" in text and "what can you do" not in text  # that was before the design
        assert "guide to modeling\nguide to hardware\nguide to tests" in text and "gearbox/model.py:1-1\nwidth = 40" in text and '{"width": 40}' in text
        shown = [len(pictures(i)) for i in body["input"] if pictures(i)]
        assert shown == [1, 1]  # the sketch, and the piece
        assert [i["content"][0].get("prompt_cache_breakpoint") for i in body["input"][1:] if i["role"] == "developer"] == [{"mode": "explicit"}] * 2
    same = next(i for i, (a, b) in enumerate(zip(drive["input"], whole["input"])) if a != b)
    assert "guide to modeling" in text_of(whole["input"][same - 1])  # so everything up to there comes from the cache
    assert "every piece is settled" in said(end)
    assert [h.split(".")[0] for h in heads(agent)] == ["The design stands", "Piece 1 of 3: loads, about loads", "Piece 2 of 3: drive, about drive", "Piece 3 of 3: whole, about whole"]
    # Once all is settled, a small change is only a small change.
    api.replies += [run("build"), completed(message("Wider now."))]
    count = len(api.bodies)
    assert agent.turn("make it 2 mm wider") == "Wider now." and len(api.bodies) == count + 2


def test_a_piece_the_model_forgot_to_close(root, design):  # noqa: F811
    agent, api = make(root, run("build"), *(completed(message(f"Fine {n}.")) for n in range(3)), run("pieces done loads x", 2), run("pieces done drive x", 3),
                      *(completed(message(f"Good {n}.")) for n in range(3)))
    assert agent.turn("a gearbox") == "Good 2."
    again = [text_of(b["input"][-1]) for b in api.bodies[3:5]]
    assert all("piece 1 of 3 is still open: loads" in t and "- nothing has tested loads yet" in t and "Work on loads alone" not in t and "`xeode3d -C gearbox pieces next` tells all" in t for t in again)
    assert sum("whole stays open" in s for s in agent.ui.shown) == 1  # it was asked twice, then left


def test_a_model_that_asks_for_the_pieces_itself(root, design):  # noqa: F811
    agent, api = make(root, run("build"), run("pieces next", 2), run("pieces done loads x", 3), run("pieces done drive x", 4), run("pieces done whole x", 5), completed(message("Done.")))
    assert agent.turn("a gearbox") == "Done." and len(api.bodies) == 6
    assert said(api.bodies[2]).count("piece 1 of 3") == 1 and "piece 2 of 3" in said(api.bodies[3]) and "built" not in said(api.bodies[3])
    assert len(heads(agent)) == 4


def test_a_question_comes_first(root, design):  # noqa: F811
    ui = FakeUI()
    agent, api = make(root, run("build"), completed(message("Which motor do you have?")), run("build", 2), completed(message("It fits.")), run("pieces done loads x", 3),
                      run("pieces done drive x", 4), run("pieces done whole x", 5), completed(message("Done.")), ui=ui)
    ui.interactive = True
    assert agent.turn("a gearbox") == "Which motor do you have?" and any("wait for your answer" in s for s in ui.shown)
    assert agent.turn("a small one") == "Done."
    # It was handed out before the question, but the model never saw it, so now it gets all of it.
    assert "Work on loads alone." in said(api.bodies[4]) and heads(agent)[1] == "Piece 1 of 3: loads, about loads"
    assert "a gearbox" in said(api.bodies[5]) and "a small one" in said(api.bodies[5])


def test_pieces_can_be_switched_off(root, design):  # noqa: F811
    agent, api = make(root, run("build"), completed(message("It stands.")), pieces=False)
    assert agent.turn("a gearbox") == "It stands." and not heads(agent)
    app = App(api.client(), agent.config, FakeUI(), root)
    app.open()
    app.command("/pieces on")
    assert app.config.pieces and "pieces = true" in (home() / "config.toml").read_text() and Config.load().pieces
    app.command("/pieces")
    assert "gearbox:\nloads: to do\ndrive: to do\nwhole: to do" in app.ui.shown


def test_older_designs_and_broken_ones(root, design):  # noqa: F811
    (design / "old").touch()  # made before there were pieces
    agent, api = make(root, run("build"), completed(message("Thicker now.")))
    assert agent.turn("make it thicker") == "Thicker now." and not heads(agent)
    (design / "old").unlink()
    (design / "broken").touch()
    agent, api = make(root, run("build"), *(completed(message(f"Ready {n}.")) for n in range(3)))
    assert agent.turn("make it thinner") == "Ready 2."
    assert ["model.py line 3: no such face" in text_of(b["input"][-1]) for b in api.bodies] == [False, False, True, True]
    assert any("can't go on: model.py line 3" in s for s in agent.ui.shown)


def test_a_design_the_model_works_in_from_inside(root, design):  # noqa: F811
    inside = lambda what, n: completed(call("run", n, command=f"cd gearbox && xeode3d {what}"))
    agent, api = make(root, inside("build", 1), inside("pieces next", 2), inside("pieces done loads x", 3), inside("pieces done drive x", 4), inside("pieces done whole x", 5), completed(message("Done.")))
    assert agent.turn("a gearbox") == "Done."
    assert "The design is in gearbox: the commands above have to run there." in said(api.bodies[3]) and "gearbox/model.py:1-1" in said(api.bodies[3])


def test_a_stopped_design_goes_on_later(root, design):  # noqa: F811
    def stop(body):
        raise KeyboardInterrupt
    agent, api = make(root, run("build"), completed(message("It stands.")), run("pieces done loads x", 2), stop)
    with pytest.raises(KeyboardInterrupt):
        agent.turn("a gearbox")
    session = Session(root, agent.session.id)
    assert session.settings["piece"] == "drive" and [turn for turn, _ in session.asked] == [1]
    later, api = make(root, run("pieces done drive x", 3), run("pieces done whole x", 4), completed(message("Done.")), session=session.id)
    assert later.turn("go on") == "Done."
    assert "piece 2 of 3: drive" in said(api.bodies[0]) and "piece 3 of 3: whole" in said(api.bodies[1]) and "go on" in said(api.bodies[1])


def test_what_the_user_took_back_is_not_carried_along(root):  # noqa: F811
    agent, _ = make(root, *(completed(message(str(n))) for n in range(3)))
    (root / "b.txt").write_text("size 4")
    for text in ("one", "two, see @b.txt", "three"):
        agent.turn(text)
    assert [[text_of(e.item).splitlines()[0] for e in said] for _, said in agent.session.asked][1][0] == "two, see @b.txt" and len(agent.session.asked[1][1]) == 2
    assert [e.turn for e in agent.points()] == [1, 2, 3]
    agent.rewind(agent.points()[1])
    assert [turn for turn, _ in agent.session.asked] == [1] and [turn for turn, _ in Session(root, agent.session.id).asked] == [1]
    assert json.loads((agent.session.dir / "events.jsonl").read_text().splitlines()[-1])["e"] == "rewind"
