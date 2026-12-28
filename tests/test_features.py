import base64
import json
import os
import re
import time
import struct
import sys
import zlib
from types import SimpleNamespace

import httpx
import pytest
from conftest import completed, contained, link, message, signed_in_store
from prompt_toolkit.document import Document
from test_agent import BIG, FakeUI, call, make, outputs, patch, root  # noqa: F401

from xeode import cli, codemap, commands, insight, sandbox, themes
from xeode.agent import Stopped
from xeode.api import ApiError
from xeode.cli import App
from xeode.config import WINDOWS, Config, home
from xeode.context import text_of
from xeode.credentials import MemoryStore
from xeode.journal import UndoConflict
from xeode.output import estimate
from xeode.prompt import Complete, match_files
from xeode.session import Session
from xeode.ui import Terminal


def edit(old, new, n=1):
    return completed(patch(f"*** Update File: a.py\n-x1 = {old}\n+x1 = {new}", n))


def app_for(agent):
    app = App(agent.client, agent.config, agent.ui, agent.session.root)
    app.agent = agent
    return app


def run(app, line):
    app.ui.shown.clear()
    app.command(line)
    return "\n".join(app.ui.shown)


def x1(root):
    return (root / "a.py").read_text().split("\n")[1]


def png(path, size):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = zlib.compress((b"\0" + b"\x50" * size * 3) * size)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", rows) + chunk(b"IEND", b""))


# -- undo, redo and rewind ----------------------------------------------------


def three_edits(root):
    agent, api = make(root, *(r for n in range(3) for r in (edit(n + 1, n + 2, n), completed(message(f"did {n}")))),
                      completed(message("after")))
    for n in range(3):
        agent.turn(f"edit {n}")
    return agent, api


def test_redo_walks_forward_and_new_work_replaces_it(root):
    agent, _ = three_edits(root)
    journal = agent.journal
    assert x1(root) == "x1 = 4"
    journal.undo(), journal.undo()
    assert x1(root) == "x1 = 2"
    journal.redo()
    assert x1(root) == "x1 = 3"
    journal.begin_turn()
    agent.tools.call(patch("*** Update File: a.py\n-x1 = 3\n+x1 = 9"))
    assert journal.redo() == [] and x1(root) == "x1 = 9"
    journal.undo()
    assert x1(root) == "x1 = 3" and journal.redo() and x1(root) == "x1 = 9"


def test_redo_keeps_or_refuses_user_edits(root):
    agent, _ = three_edits(root)
    agent.journal.undo()
    file = root / "a.py"
    file.write_text(file.read_text() + "mine = 1\n")
    agent.journal.redo()
    assert x1(root) == "x1 = 4" and "mine = 1" in file.read_text()
    agent.journal.undo()
    file.write_text(file.read_text().replace("x1 = 3", "x1 = 77"))
    with pytest.raises(UndoConflict):
        agent.journal.redo()
    assert x1(root) == "x1 = 77"


def test_rewind_restores_chat_and_files_and_keeps_the_cache(root):
    agent, api = three_edits(root)
    app = app_for(agent)
    assert "2. edit 1" in run(app, "/rewind")
    assert "a.py" in run(app, "/rewind 2")
    assert x1(root) == "x1 = 2" and app.draft == "edit 1"
    again = Session(root, agent.session.id)
    assert again.context.items() == agent.context.items() and again.context.cached == agent.context.cached
    agent.turn("something else")
    sent = json.dumps(api.bodies[-1]["input"])
    assert "edit 0" in sent and "edit 1" not in sent
    assert api.bodies[2]["input"][:-1] == api.bodies[-1]["input"][:-1]  # what's left is unchanged
    assert agent.journal.turn == 4


def test_rewind_chat_only_says_files_were_kept(root):
    agent, _ = three_edits(root)
    run(app_for(agent), "/rewind 2 chat")
    assert x1(root) == "x1 = 4" and "files changed" in text_of(agent.context.entries[-1].item)


def test_rewind_conflict_changes_nothing(root):
    agent, _ = three_edits(root)
    before = agent.context.items()
    (root / "a.py").write_text((root / "a.py").read_text().replace("x1 = 4", "x1 = 50"))
    app = app_for(agent)
    assert "Nothing was changed" in run(app, "/rewind 1")
    assert agent.context.items() == before and x1(root) == "x1 = 50" and app.draft == ""


def test_rewind_restores_settings_the_model_was_told(root):
    agent, api = make(root, *(completed(message(str(n))) for n in range(4)))
    agent.turn("one")
    agent.set_effort("high")
    agent.session.set(plan=True)
    agent.turn("two")
    agent.turn("three")
    # The notes come before message two, so they stay when going back to it.
    agent.rewind(agent.points()[1])
    agent.rewind(agent.points()[0])
    assert agent.session.settings["effort"] == "high" and not agent.points()  # a setting, not conversation
    agent.turn("four")
    assert json.dumps(api.bodies[-1]["input"]).count("Plan mode is on") == 1


# -- plan mode, checks and side questions -------------------------------------


@contained
def test_plan_mode_is_read_only(root):
    agent, api = make(root, completed(patch("*** Update File: a.py\n-x1 = 1\n+x1 = 2"),
                                      call("run", 2, command="echo hi > new.txt; head -1 a.py")),
                      completed(message("the plan")), edit(1, 2), completed(message("done")))
    app = app_for(agent)
    run(app, "/plan change x1")
    first, second = outputs(api.bodies[1])
    assert "plan mode" in first and "x0 = 0" in second
    assert x1(root) == "x1 = 1" and not (root / "new.txt").exists()
    assert "Plan mode is on" in json.dumps(api.bodies[0]["input"])
    run(app, "/go")
    assert x1(root) == "x1 = 2" and "Plan mode is off" in json.dumps(api.bodies[2]["input"])
    assert api.bodies[2]["tools"] == api.bodies[0]["tools"]
    assert api.bodies[2]["input"][:len(api.bodies[1]["input"])] == api.bodies[1]["input"]


def test_plan_mode_survives_a_summary(root):
    agent, api = make(root, completed(call("read", path="a.py"), usage=BIG), completed(message("SUM")),
                      completed(message("plan")))
    agent.session.set(plan=True)
    agent.turn("go")
    assert "Plan mode is on" in json.dumps(api.bodies[2]["input"])


@contained
def test_check_reports_only_failures(root):
    agent, api = make(root, completed(message("no edit")), edit(1, 2), completed(message("done?")), edit(2, 3, 2),
                      completed(message("fixed")))
    run(app_for(agent), "/check echo checking; grep -q 'x1 = 3' a.py")
    assert not (root / ".xeode").exists()
    agent.turn("just talk")
    assert len(api.bodies) == 1 and "xeode runs" in json.dumps(api.bodies[0]["input"])
    assert agent.turn("edit") == "fixed" and len(api.bodies) == 5
    assert "automatic check" in text_of(api.bodies[3]["input"][-1])
    assert "automatic check" not in text_of(api.bodies[4]["input"][-1])


@contained
@pytest.mark.parametrize("check, good", [
    ("cat a.py | grep -q nothing | tail -3", False), ("echo '1 failed, 2 passed in 0.01s'; true", False),
    ("yes 'all is well' | head -3", True), ("echo '2 passed, 1 xfailed in 0.01s' | tail -1", True)])
def test_check_sees_through_pipes(root, check, good):
    agent, api = make(root, edit(1, 2), completed(message("a")), completed(message("b")), check_retries=1)
    agent.check_path.write_text(check)
    assert agent.turn("edit") == ("a" if good else "b") and len(api.bodies) == (2 if good else 3)


@contained
def test_check_stops_after_its_retries(root):
    agent, api = make(root, edit(1, 2), completed(message("a")), edit(2, 3, 2), completed(message("b")), check_retries=1)
    agent.check_path.write_text("false")
    assert agent.turn("edit") == "b" and len(api.bodies) == 4
    assert any("still fails" in s for s in agent.ui.shown)


def test_btw_leaves_no_trace(root):
    agent, api = make(root, completed(message("a")), completed(message("aside")), completed(message("b")))
    agent.turn("one")
    before = agent.context.items()
    run(app_for(agent), "/btw what is x?")
    body = api.bodies[1]
    assert body["tool_choice"] == "none" and "what is x?" in json.dumps(body) and body["input"][:len(before)] == before
    assert agent.context.items() == before


# -- mentions and images ------------------------------------------------------


def test_mentions_attach_files_and_ranges(root):
    (root / "my notes.txt").write_text("spaced\n")
    agent, api = make(root, completed(message("ok")))
    agent.turn('see @a.py#2-3, (@"my notes.txt") and @nobody, me@a.py or `@a.py`.')
    typed_, attached = api.bodies[0]["input"][-2:]
    assert text_of(typed_).startswith("see @a.py")
    text = text_of(attached)
    assert "a.py:2-3 of 50\nx1 = 1\nx2 = 2" in text and "spaced" in text and "x5" not in text
    assert "unchanged" in agent.tools.call(call("read", path="a.py", start=2, end=3))
    assert agent.session.settings["saved"]["not repeated"] > 0
    assert Session.recent(root)[0][1].startswith("see @a.py")


def test_a_3d_model_is_not_sent_as_pages_of_numbers(root, monkeypatch):
    (root / "my motor.STEP").write_bytes(b"ISO-10303-21;\n" + b"#1 = CARTESIAN_POINT('',(0.,0.,0.));\n" * 5_000)
    monkeypatch.setattr("shutil.which", lambda name, **_: f"/bin/{name}")
    agent, api = make(root, completed(message("ok")))
    agent.turn('make a bracket for @"my motor.STEP"')
    text = text_of(api.bodies[0]["input"][-1])
    assert "my motor.STEP is a 3D model or a drawing, 185 kB; `xeode3d -C DIR import 'my motor.STEP'` brings it into the design in DIR and tells what is in it" in text and "CARTESIAN" not in text
    assert "CARTESIAN" in agent.tools.read("my motor.STEP", 2, 3)  # but it can still be read
    monkeypatch.setattr("shutil.which", lambda name, **_: None)
    assert "give line numbers" in agent.tools.read("my motor.STEP")


def test_mentioned_secrets_and_outside_files_still_ask(root, tmp_path):
    (root / ".env").write_text("KEY=hunter2")
    (tmp_path / "out.txt").write_text("outside")
    agent, api = make(root, completed(message("ok")), ui=FakeUI((False, "")))
    agent.turn("use @.env and @../out.txt")
    assert len(agent.ui.asked) == 2 and "hunter2" not in json.dumps(api.bodies) and len(api.bodies[0]["input"]) == 3


def test_large_images_are_shrunk(root):
    png(root / "big.png", 1500), png(root / "small.png", 40)
    agent, api = make(root, completed(message("ok")))
    agent.turn("look at @big.png and @small.png")
    parts = api.bodies[0]["input"][-1]["content"]
    assert [p["type"] for p in parts] == ["input_text", "input_image", "input_image"]
    import base64
    sizes = [struct.unpack(">II", base64.b64decode(p["image_url"].split(",")[1])[16:24]) for p in parts[1:]]
    assert sizes == [(1024, 1024), (40, 40)]


def test_shrinking_an_image_follows_no_link(root, tmp_path):
    png(root / "big.png", 1500)
    (mine := tmp_path / "mine").write_text("precious")
    agent, _ = make(root, completed(message("ok")))
    for name in ("image.png", "image.jpeg"):  # what a command may have left where it can write
        link(agent.session.tmp / name, mine)
    agent.turn("Look at @big.png")
    assert mine.read_text() == "precious"


def test_a_refused_image_does_not_break_the_session(root):
    png(root / "p.png", 8)
    bad = httpx.Response(400, json={"error": {"code": "x", "message": "no images"}})
    agent, api = make(root, bad, completed(message("ok")))
    with pytest.raises(ApiError):
        agent.turn("see @p.png")
    assert agent.turn("never mind") == "ok" and "input_image" not in json.dumps(api.bodies[1])


# -- cost ---------------------------------------------------------------------


class Asker(FakeUI):
    def __init__(self, answer):
        super().__init__()
        self.reply, self.questions = answer, []

    def ask(self, question):
        self.questions.append(question)
        return self.reply


def test_expensive_messages_ask_first(root):
    big = {"input_tokens": 30_000, "output_tokens": 10}
    agent, api = make(root, completed(message("a"), usage=big), completed(message("b"), usage=big), ui=Asker(False))
    agent.turn("one")
    agent.turn("two")
    assert agent.ui.questions == []  # large, but cached
    agent.session.last_reply -= 3600
    before = agent.context.items()
    with pytest.raises(Stopped, match="Not sent"):
        agent.turn("three")
    assert "30," in agent.ui.questions[0] and "expired" in agent.ui.questions[0]
    assert len(api.bodies) == 2 and agent.context.items() == before
    agent.session.last_reply += 3600
    agent.set_model("gpt-6.2-other")
    with pytest.raises(Stopped):
        agent.turn("three")
    assert "cache is lost" in agent.ui.questions[1]


def test_savings_totals(root):
    agent, _ = make(root, input_cents_per_million=250)
    app = app_for(agent)
    assert "all projects: 0 tokens ($0.00)" in run(app, "/cost")
    agent.session.saved("shortened", 200_000)
    agent.session.saved("duplicates", 200_000)
    other = Session(root)
    other.saved("shortened", 100_000)
    other.saved("shortened", 500_000)
    other.set(effort="low")
    with other.events.open("ab") as events:
        events.write(b'{"saved":')
    Session(root.parent, agent.session.id).saved("archived", 1_000_000)
    text = run(app, "/cost")
    assert "this session: 400,000 tokens ($1.00)" in text
    assert "this project: 1,000,000 tokens ($2.50)" in text
    assert "all projects: 2,000,000 tokens ($5.00)" in text
    assert "illustrative, not plan savings" in text
    assert insight.dollars(1, 250) == "<$0.01"
    assert insight.dollars(4000, 250) == "$0.01"
    assert insight.dollars(4000, 0) == "$0.00"

def test_used_totals(root):
    agent, _ = make(root, input_cents_per_million=100, cached_cents_per_million=50, output_cents_per_million=200)
    app = app_for(agent)
    agent.spent = cli.usage.Usage(input=6000, cached=2000, output=2500, reasoning=1000)
    cli.usage.log(agent.spent, session=agent.session.id, project=str(root), model=agent.model, kind="turn")
    cli.usage.log(cli.usage.Usage(input=20_000, cached=20_000), session="other", project=str(root), model=agent.model, kind="turn")
    cli.usage.log(cli.usage.Usage(output=5000), session="third", project="elsewhere", model=agent.model, kind="turn")
    text = run(app, "/cost")
    assert "this session: 8,500 tokens used (est. $0.01)" in text
    assert "this project: 28,500 tokens used (est. $0.02)" in text
    assert "all projects: 33,500 tokens used (est. $0.03)" in text

def test_cost_after_resuming_twice(root):
    agent, _ = make(root, completed(message("ok"), usage={"input_tokens": 3000, "output_tokens": 200}))
    agent.turn("hello")
    agent.session.saved("shortened", 4000)
    for _ in range(2):
        resumed, _ = make(root, session=agent.session.id)
        text = run(app_for(resumed), "/cost")
        assert text.count("3,200 tokens used (est. $0.02)") == 3
        assert text.count("4,000 tokens ($0.02)") == 3

@pytest.mark.parametrize("kind", ["input", "cached", "output"])
@pytest.mark.parametrize("value", ["-1", "true", "2.5"])
def test_invalid_savings_rate(kind, value):
    key = f"{kind}_cents_per_million"
    Config.path().write_text(f"{key} = {value}")
    with pytest.raises(SystemExit, match=key):
        Config.load()

def test_why_and_savings(root):
    agent, _ = make(root, completed(call("run", command="seq 1 3000")), completed(
        message("ok"), usage={"input_tokens": 9000, "output_tokens": 8000,
                              "output_tokens_details": {"reasoning_tokens": 7000}}))
    app = app_for(agent)
    assert "Nothing to explain" in run(app, "/why")
    agent.turn("count")
    text = run(app, "/why")
    assert "2 requests" in text and "tool results" in text and "/effort low" in text
    assert "shortened" in run(app, "/cost") and 0 < insight.saved(agent) <= 10_000
    assert "avoided" in app.toolbar() or len(app.toolbar()) <= 80


# -- the user's own commands and shell ----------------------------------------


def test_custom_commands(root, tmp_path):
    folder = root / ".xeode" / "commands"
    folder.mkdir(parents=True)
    (home() / "commands").mkdir()
    (home() / "commands" / "fix-it.md").write_text("mine")
    (folder / "fix-it.md").write_text("---\ndescription: Fix an issue\n---\nFix $1 in $2. All: $ARGUMENTS. Costs $10.")
    (folder / "review.md").write_text("Review it.")
    (folder / "undo.md").write_text("not the built-in")
    (tmp_path / "secret.md").write_text("private")
    if not WINDOWS:
        (folder / "leak.md").symlink_to(tmp_path / "secret.md")
    found = commands.load(root)
    assert set(found) == {"fix-it", "review", "undo"} and found["fix-it"].about == "Fix an issue (project)"
    assert found["fix-it"].fill('12 "a b"') == 'Fix 12 in a b. All: 12 "a b". Costs $10.'
    assert found["review"].fill("now") == "Review it.\n\nnow"
    agent, api = make(root, completed(message("ok")))
    app = app_for(agent)
    run(app, "/fix-it 7 x")
    assert "Fix 7 in x." in text_of(api.bodies[0]["input"][-1])
    assert "Nothing to undo" in run(app, "/undo") and "Fix an issue" in run(app, "/help")


def test_shell_output_is_shared_only_when_asked(root, capfd):
    agent, api = make(root, completed(message("ok")))
    app = app_for(agent)
    app.shell("!mkdir made")
    app.shell("!echo unshared")
    assert (root / "made").exists() and not agent.context.entries
    app.shell("!!echo shared&& exit 3" if WINDOWS else "!!echo shared; exit 3")
    assert "unshared" in (out := capfd.readouterr().out) and "shared" in out
    agent.turn("why?")
    assert "exit 3\nshared" in json.dumps(api.bodies[0]["input"]).replace("\\n", "\n")
    assert Session.recent(root)[0][1] == "why?" and "unshared" not in json.dumps(api.bodies)


# -- map, themes and completion -----------------------------------------------


def test_code_map(root):
    (root / "core.py").write_text("class Engine:\n    def start(self): pass\n    def _hidden(self): pass\ndef helper(): pass\n")
    (root / "app.ts").write_text("import x\nexport const useEngine = () => Engine\nexport function boot() {}\n")
    (root / "main.go").write_text("func (s *Srv) Serve() {}\ntype Engine struct{}\n")
    agent, _ = make(root)
    files = agent.tools.files(root)
    text = codemap.build(root, files, 500)
    assert "core.py: Engine, start, helper" in text and "app.ts: useEngine, boot" in text and "main.go: Serve, Engine" in text
    assert text == codemap.build(root, files, 500) and codemap.build(root, files, 5) == ""
    assert "Code map" not in json.dumps(agent.context.prefix)
    assert "Code map" in json.dumps(make(root, map_tokens=300)[0].context.prefix)


def test_themes(root):
    folder = home() / "themes"
    folder.mkdir()
    (folder / "sea.toml").write_text('accent = "38;5;39"\n')
    (folder / "bad.toml").write_text('accent = "\\u001b[2J"\n')
    assert themes.load("sea")["accent"] == "38;5;39" and themes.load("sea")["add"] == themes.DEFAULT["add"]
    for name in ("bad", "missing", "../sea"):
        with pytest.raises(ValueError):
            themes.load(name)


def test_completion(root):
    (root / "src").mkdir()
    (root / "src" / "agent loop.py").write_text("")
    agent, _ = make(root)
    complete = Complete(app_for(agent))
    offer = lambda text: [c.text for c in complete.get_completions(Document(text), None)]
    assert offer("/rew") == ["/rewind"] and offer("/effort h") == ["high"] and "light" in offer("/theme ")
    assert offer("fix @a.p")[0] == "@a.py" and offer("fix @loop") == ['@"src/agent loop.py"']
    assert offer("me@a") == [] and offer("hello") == []
    assert match_files("ag", ["x/ag.py", "tag.py", "a/z/g"]) == ["x/ag.py", "tag.py", "a/z/g"]


# -- ordinary commands must work in the sandbox --------------------------------

SQLITE = ("import os, sqlite3, tempfile; os.chdir(tempfile.mkdtemp()); "
          "sqlite3.connect('x.db').execute('create table t (a)'); print('made')")


@contained
@pytest.mark.parametrize("command, wanted", [
    ("cat a.py", "x1 = 1"),
    (f"{sys.executable.replace(os.sep, '/')} -m pytest -q -p no:cacheprovider test_one.py", "1 passed"),
    (f'{sys.executable.replace(os.sep, "/")} -c "{SQLITE}"', "made"),
    ('cd "$(mktemp -d)" && echo hi > f && cat f && pwd -P', "xeode-"),
    ('f=$(mktemp) && echo hi > "$f" && cat "$f"', "hi"),
    ("sh -c 'echo out; echo err >&2'", "out\nerr"),
])
def test_ordinary_commands_work(root, command, wanted):
    agent, _ = make(root)
    (root / "a.py").write_text("x1 = 1\n")
    (root / "test_one.py").write_text("def test_one(tmp_path):\n    (tmp_path / 'x').write_text('1')\n")
    status, text = agent.tools.execute(command, 60)
    assert status == "exit 0" and wanted in text, text


@contained
def test_long_and_endless_output_and_leftover_processes(root):
    agent, _ = make(root)
    status, text = agent.tools.execute("seq 1 60000", 30)
    assert status == "exit 0" and text.endswith("60000\n") and text.count("\n") == 60000
    assert "too much" in agent.tools.execute("yes", 30)[0]
    began = time.monotonic()
    assert agent.tools.execute("sleep 60 & echo started", 30) == ("exit 0", "started\n")
    assert "timed out" in agent.tools.execute("echo a; sleep 60", 1)[0]
    assert time.monotonic() - began < 10


# -- pictures in tool results --------------------------------------------------

@pytest.fixture
def toolbox(root):  # noqa: F811
    return make(root)[0].tools


def drawing(path, width=512, height=512):
    import struct
    import zlib
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * width) * height)) + chunk(b"IEND", b""))


def run_item(command):
    return {"type": "function_call", "name": "code.run", "arguments": json.dumps({"command": command}), "call_id": "c"}


def test_reading_an_image_shows_it_once(toolbox):
    from xeode import context
    drawing(toolbox.root / "look.png")
    call = {"type": "function_call", "name": "code.read", "arguments": '{"path": "look.png"}', "call_id": "c"}
    item = context.result(call, toolbox.call(call), toolbox.shown)
    assert [p["type"] for p in item["output"]] == ["input_text", "input_image"]
    assert context.text_of(item) == "look.png is attached" and 300 < context.item_tokens(item) < 330
    assert "already saw" in toolbox.call(call) and not toolbox.shown
    drawing(toolbox.root / "look.png", 256, 256)
    assert "attached" in toolbox.call(call) and toolbox.shown


def test_a_picture_xeode3d_drew_comes_with_the_output(toolbox, tmp_path):
    drawing(toolbox.root / "look.png")
    said = toolbox.call(run_item(f"echo built; echo 'picture: {toolbox.root}/look.png' # xeode3d build"))
    assert said == "built\nlook.png is attached" and len(toolbox.shown) == 1
    # Other commands can't have files sent, and neither can a path outside the project.
    toolbox.forget()
    assert toolbox.call(run_item(f"echo 'picture: {toolbox.root}/look.png'")) and not toolbox.shown
    drawing(tmp_path / "other.png")
    assert toolbox.call(run_item(f"echo 'picture: {tmp_path}/other.png' # xeode3d")) and not toolbox.shown


def test_a_patch_ending_in_a_build_brings_its_picture(toolbox):
    drawing(toolbox.root / "look.png")
    patch = "*** Begin Patch\n*** Add File: model.py\n+x = 1\n*** Run: echo 'picture: look.png' # xeode3d build{}\n*** End Patch"
    call = {"type": "custom_tool_call", "name": "code.patch", "call_id": "c"}
    assert toolbox.call(call | {"input": patch.format("")}).endswith("look.png is attached") and toolbox.shown
    # A design that builds can still be wrong, so a closing message written in advance is never sent.
    done = patch.replace("Add File: model.py\n+x = 1", "Update File: model.py\n@@\n-x = 1\n+x = 2").format("\n*** Done: Made a stand.")
    said = toolbox.call(call | {"input": done})
    assert "already saw" in said and "Done was not sent" in said and not toolbox.closing


# -- work on a 3D design isn't held back to save tokens -------------------------

LONG = "i=0; while [ $i -lt 3000 ]; do echo part $i is fine; i=$((i+1)); done"


def test_a_design_shows_the_model_everything(toolbox):
    turn = lambda: toolbox.journal.begin_turn()
    (toolbox.root / "model.py").write_text("".join(f"part_{i} = box({i}, 2, 3)  # {'x' * 20}\n" for i in range(900)))
    look = {"type": "function_call", "name": "code.read", "arguments": '{"path": "model.py"}', "call_id": "c"}
    turn()
    assert "left out" in toolbox.call(run_item(LONG)) and "read from" in toolbox.call(look)
    said = toolbox.call(run_item(LONG + "  # xeode3d build"))
    assert "left out" not in said and "part 1500 is fine" in said and toolbox.designing
    toolbox.forget()
    assert "part_899" in toolbox.call(look)
    turn()  # "make it thicker" comes without a command from xeode3d at first
    assert toolbox.designing and "left out" not in toolbox.call(run_item(LONG))
    turn()
    assert not toolbox.designing and "left out" in toolbox.call(run_item(LONG))


def test_even_a_design_cannot_fill_the_context_by_mistake(toolbox):
    said = toolbox.call(run_item("i=0; while [ $i -lt 40000 ]; do echo vertex $i 1.25 3.5; i=$((i+1)); done  # xeode3d"))
    assert "left out" in said and "full output" in said and 50_000 < estimate(said) < 62_000


def test_pictures_for_a_design_are_larger(toolbox):
    from xeode import context, images
    drawing(toolbox.root / "sketch.png", 3000, 1500)
    size = lambda part: struct.unpack(">II", base64.b64decode(part["image_url"].split(",")[1])[16:24])
    look = {"type": "function_call", "name": "code.read", "arguments": '{"path": "sketch.png"}', "call_id": "c"}
    toolbox.call(look)
    assert size(toolbox.shown[0]) == (1024, 512)
    # The user sent it before anyone knew that this is a design. Small writing has to be readable, so it goes again.
    drawing(toolbox.root / "look.png", 1536, 1536)
    said = toolbox.call(run_item("echo 'picture: look.png' # xeode3d build"))
    assert said == "look.png is attached\nsketch.png is attached again, larger"
    assert [size(p) for p in toolbox.shown] == [(1536, 1536), (2048, 1024)]
    assert "again" not in toolbox.call(run_item("echo built # xeode3d build")) and not toolbox.shown
    assert images.tokens(toolbox.shown[0] if toolbox.shown else toolbox.picture("look.png")) == 48 * 48 * 6 // 5
    toolbox.forget()
    toolbox.call(look)
    assert size(toolbox.shown[0]) == (3000, 1500)
    assert context.item_tokens(context.result(look, "here", toolbox.shown)) > 5_000


def test_every_picture_of_a_command_is_attached(toolbox):
    for i in (1, 2):
        drawing(toolbox.root / f"look{i}.png", 64 * i, 64)
    said = toolbox.call(run_item("printf 'picture: look1.png\\npicture: look2.png\\n' # xeode3d render"))
    assert said == "look1.png is attached\nlook2.png is attached" and len(toolbox.shown) == 2


def test_a_design_gets_more_steps_room_and_words(root):  # noqa: F811
    build = lambda n: completed(call("run", n, command=f"{LONG}  # xeode3d build {n}"))
    agent, api = make(root, *(build(n) for n in range(5)), completed(message("Built.")), completed(message("Yes.")),
                      max_steps=3, compact_at=5_000)
    assert agent.compact_at == 5_000
    assert agent.turn("a stand") == "Built." and agent.compact_at > 100_000
    words = [b["text"]["verbosity"] for b in api.bodies]
    assert words == ["low"] + ["medium"] * 5 and not any("tool_choice" in b for b in api.bodies)
    # Changing it back would lose the cache, so it stays for as long as the history does.
    agent.turn("is it strong?")
    agent.journal.begin_turn()
    assert not agent.tools.designing and agent.compact_at == 5_000 and agent.body()["text"]["verbosity"] == "medium"
    agent.restart([])
    assert agent.body()["text"]["verbosity"] == "low"


def test_normal_work_keeps_its_limits(root):  # noqa: F811
    agent, api = make(root, *(completed(call("run", n, command=f"echo {n}")) for n in range(3)), max_steps=3)
    with pytest.raises(Stopped, match="after 3 steps"):
        agent.turn("go on")
    assert {b["text"]["verbosity"] for b in api.bodies} == {"low"} and agent.compact_at == agent.config.compact_at


def test_the_model_hears_about_xeode3d_only_if_it_is_installed(tmp_path, monkeypatch):
    from xeode import agent
    seen = {}
    for installed in (None, "/bin/xeode3d"):
        monkeypatch.setattr(sandbox.shutil, "which", lambda name, **_: installed)
        root = tmp_path / str(installed is None)
        root.mkdir()
        from xeode.config import Config
        from xeode.context import text_of
        from xeode.session import Session
        made = agent.Agent(None, Config(model="gpt-6.2-test"), Session(root), Terminal(interactive=False))
        seen[installed] = "xeode3d" in text_of(made.context.prefix[1])
    assert seen == {None: False, "/bin/xeode3d": True}


# -- what a turn used, and what is sent ----------------------------------------

def test_the_receipt_counts_one_turn(root):  # noqa: F811
    agent, _ = make(root, completed(call("run", command="seq 1 20000")), completed(message("Done")), completed(message("Hi")))
    app = app_for(agent)
    app.work("count")
    first = app.ui.shown[-1]
    assert first.startswith("Tokens used: 140 new, 80 cached (about ") and "2 requests" in first
    kept, percent = re.search(r"about ([\d,]+) more kept out, (\d+)%", first).groups()
    kept = int(kept.replace(",", ""))
    assert kept == insight.saved(agent) and int(percent) == kept * 100 // (kept + 140)
    app.work("hello")
    assert app.ui.shown[-1].startswith("Tokens used: 70 new, 40 cached, 1 request,")  # nothing was kept out this time


def test_the_receipt_leaves_out_what_is_next_to_nothing(root):  # noqa: F811
    agent, _ = make(root, completed(message("Hi")), completed(message("Hi")))
    app = app_for(agent)
    before, kept = agent.spent, insight.saved(agent)
    app.work("hello")
    app.work("again")
    agent.session.saved("shortened", 1)
    assert insight.saved(agent) - kept == 1 and "kept out" not in insight.receipt(agent, before, kept)


def test_piped_text_is_read(root, monkeypatch, tmp_path):  # noqa: F811
    ui, read = Terminal(interactive=False), lambda file: (monkeypatch.setattr(sys, "stdin", file), cli.piped(ui))[1]
    (tmp_path / "log").write_bytes(b"first\nlast\n")
    assert read(open(tmp_path / "log")) == "first\nlast" and read(open(os.devnull)) == ""
    there, here = os.pipe()
    os.write(here, b"from a pipe")
    os.close(here)
    assert read(open(there)) == "from a pipe"
    monkeypatch.setattr(sys, "stdin", None)
    assert cli.piped(ui) == ""


def test_a_run_without_a_user_says_what_it_may_not_do(root):  # noqa: F811
    ui = Terminal(interactive=False)
    agent, _ = make(root, ui=ui)
    assert "Use read and search" in agent.tools.call(call("run", command="ls")) and ui.missed
    assert "Show the change" in agent.tools.call(patch("*** Add File: b.py\n+x = 1")) and not (root / "b.py").exists()


@pytest.mark.parametrize("place, says", [("home", "not in the one with its own files"), ("home/projects/x", "not in the one with its own files"),
                                         ("user", "not in your home folder"), (".", "not in your home folder or one above it")])
def test_xeode_starts_in_a_project_only(place, says, tmp_path, monkeypatch):
    """Commands may write to the folder that it starts in."""
    (tmp_path / "user").mkdir()
    (tmp_path / place).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cli, "system_store", signed_in_store)
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path / "user")
    monkeypatch.chdir(tmp_path / place)
    with pytest.raises(SystemExit, match=says):
        cli.main(["-p", "hello", "--model", "gpt-6.2-test"])


def test_the_project_is_named_by_where_it_really_is(root, tmp_path, monkeypatch):  # noqa: F811
    """However git writes that."""
    link(tmp_path / "way", root)
    seen = []
    monkeypatch.setattr(cli, "system_store", MemoryStore)
    monkeypatch.setattr(cli, "git_root", lambda _: tmp_path / "way")
    monkeypatch.setattr(cli, "inspect_prompt", lambda client, config, ui, root, text: seen.append(root))
    assert cli.main(["--inspect-prompt", "hello", "--model", "gpt-6.2-test"]) == 0 and seen == [root]


def test_inspect_shows_what_would_be_sent(root, monkeypatch, capsys):  # noqa: F811
    with monkeypatch.context() as patched:
        patched.chdir(root)
        patched.setattr(cli, "system_store", MemoryStore)  # signed out, and with nothing to send with
        patched.setattr(cli.httpx, "Client", lambda **_: None)
        assert cli.main(["--inspect-prompt", "explain @a.py", "--model", "gpt-6.2-test"]) == 0
    out, err = capsys.readouterr()
    shown = json.loads(out)
    assert "Nothing was sent" in err and not list((home() / "projects").glob("*/sessions/*"))
    agent, api = make(root, completed(message("It sets x")))
    agent.turn("explain @a.py")
    sent = api.bodies[0]
    assert shown == sent | {"reasoning": shown["reasoning"], "text": shown["text"]} and shown.keys() == sent.keys()


def test_the_first_model_is_asked_for_until_it_is_clear(monkeypatch, capsys):
    client = SimpleNamespace(models=lambda: [{"slug": "gpt-6.2-big", "display_name": "GPT-6.2 Big"}, {"slug": "gpt-6.1-small", "display_name": "GPT-6.1 Small"}])
    for answers, chosen in ((["hello", "3", "2"], "gpt-6.1-small"), ([""], "gpt-6.2-big"), (["GPT-6.1 small"], "gpt-6.1-small"), (["gpt-6.1-small"], "gpt-6.1-small")):
        waiting = list(answers)
        monkeypatch.setattr("builtins.input", lambda _: waiting.pop(0))
        config = Config()
        cli.choose_model(client, config, Terminal(interactive=True))
        assert config.model == chosen == Config.load().model and not waiting
        assert capsys.readouterr().out.count("Type a number from 1 to 2, or press Enter for GPT-6.2 Big.") == len(answers) - 1


def test_3d_needs_the_other_program_and_then_asks_the_model(root, monkeypatch):  # noqa: F811
    agent, api = make(root, completed(message("Built")))
    app = app_for(agent)
    monkeypatch.setattr(cli.shutil, "which", lambda name, **_: None)
    assert "isn't on your PATH" in run(app, "/3d a bracket")
    monkeypatch.setattr(cli.shutil, "which", lambda name, **_: f"/bin/{name}")
    assert "Say what to design" in run(app, "/3d") and not api.bodies
    run(app, "/3d a bracket")
    assert "Design this as a 3D model: a bracket" in json.dumps(api.bodies[0])
    assert Session.title(agent.session.dir) == "a bracket"


@pytest.mark.parametrize("args, says", [(["3d"], "say what to design"), (["login", "x"], "login takes nothing after it")])
def test_wrong_arguments_are_explained(args, says, capsys):
    with pytest.raises(SystemExit):
        cli.main(args)
    assert says in capsys.readouterr().err
