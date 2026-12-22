import json
import time
import struct
import sys
import zlib

import httpx
import pytest
from conftest import completed, message
from prompt_toolkit.document import Document
from test_agent import BIG, FakeUI, call, make, outputs, patch, root  # noqa: F401

from xeode import codemap, commands, insight, mentions, themes
from xeode.agent import Stopped
from xeode.api import ApiError
from xeode.cli import App
from xeode.config import home
from xeode.context import text_of
from xeode.journal import UndoConflict
from xeode.prompt import Complete, match_files
from xeode.session import Session

mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS sandbox")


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


@mac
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


@mac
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


@mac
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


def test_mentioned_secrets_and_outside_files_still_ask(root, tmp_path):
    (root / ".env").write_text("KEY=hunter2")
    (tmp_path / "out.txt").write_text("outside")
    agent, api = make(root, completed(message("ok")), ui=FakeUI((False, "")))
    agent.turn("use @.env and @../out.txt")
    assert len(agent.ui.asked) == 2 and "hunter2" not in json.dumps(api.bodies) and len(api.bodies[0]["input"]) == 3


@mac
def test_large_images_are_shrunk(root):
    png(root / "big.png", 1500), png(root / "small.png", 40)
    agent, api = make(root, completed(message("ok")))
    agent.turn("look at @big.png and @small.png")
    parts = api.bodies[0]["input"][-1]["content"]
    assert [p["type"] for p in parts] == ["input_text", "input_image", "input_image"]
    import base64
    sizes = [struct.unpack(">II", base64.b64decode(p["image_url"].split(",")[1])[16:24]) for p in parts[1:]]
    assert sizes == [(1024, 1024), (40, 40)]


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
    app.shell("!echo unshared; touch made")
    assert (root / "made").exists() and not agent.context.entries
    app.shell("!!echo shared; exit 3")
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


@mac
@pytest.mark.parametrize("command, wanted", [
    ("cat a.py", "x1 = 1"),
    (f"{sys.executable} -m pytest -q -p no:cacheprovider test_one.py", "1 passed"),
    (f'{sys.executable} -c "{SQLITE}"', "made"),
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


@mac
def test_long_and_endless_output_and_leftover_processes(root):
    agent, _ = make(root)
    status, text = agent.tools.execute("seq 1 60000", 30)
    assert status == "exit 0" and text.endswith("60000\n") and text.count("\n") == 60000
    assert "too much" in agent.tools.execute("yes", 30)[0]
    began = time.monotonic()
    assert agent.tools.execute("sleep 60 & echo started", 30) == ("exit 0", "started\n")
    assert "timed out" in agent.tools.execute("echo a; sleep 60", 1)[0]
    assert time.monotonic() - began < 10
