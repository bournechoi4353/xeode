import json
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from conftest import FakeAPI, completed, message
from prompt_toolkit.data_structures import Point
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.output import DummyOutput
from test_agent import call, patch

from xeode import screen, themes
from xeode.cli import App
from xeode.config import Config
from xeode.render import Block, markdown, plain_text, read_diff, replay, width_of, wrap
from xeode.screen import Screen, day_of
from xeode.session import Session, saved_events


def text(lines):
    return ["".join(p[1] for p in line.parts).rstrip() for line in lines]


# -- drawing ----------------------------------------------------------------

def test_wrapping_keeps_words_whole_and_copies_back_unbroken():
    source = "The quick brown fox jumps\n    over thelazydogthatislongerthanaline"
    lines = wrap([("", source)], 14, [("", "> ")], [("", "  ")])
    assert all(width_of(t) <= 14 for t in text(lines)) and text(lines)[0] == "> The quick"
    assert plain_text(lines, (0, 0), (len(lines) - 1, 99)) == source


def test_wide_characters_fit():
    lines = wrap([("", "日本語のテキスト and more")], 7)
    assert all(width_of(t) <= 7 for t in text(lines))
    assert wrap([("", "日本")], 1)  # too narrow for even one, but it must still end


def test_markdown_blocks():
    lines = text(markdown("# Title\nSome **bold** `x*y` and 2**3**4\n- one\n1. two\n\n```py\na = 1\n# no heading\n```\n"
                          "| a | b |\n|---|---|\n| long cell | `c` |\n\n[docs](https://e.com) [file](a.py)", 40))
    assert lines == ["Title", "Some bold x*y and 2**3**4", "• one", "1. two", "", "  py", "  a = 1", "  # no heading",
                     "a         │ b", "──────────┼──", "long cell │ c", "", "docs (https://e.com) file"]


def test_tables_shrink_to_fit():
    assert all(width_of(t) <= 30 for t in text(markdown("|a|b|\n|-|-|\n|" + "word " * 20 + "|" + "x" * 50 + "|", 30)))


def test_diff_content_cannot_pass_for_a_header():
    diff = "--- a.sql\n+++ a.sql\n@@ -1,2 +1,2 @@\n--- old comment\n+++ new\n same"
    assert read_diff(diff) == [("a.sql", [("remove", 1, "-- old comment"), ("add", 1, "++ new"), ("", 2, "same")])]


def test_long_blocks_fold_but_waiting_changes_show_everything():
    diff = "--- a\n+++ a\n@@ -0,0 +1,40 @@\n" + "\n".join(f"+line {i}" for i in range(40))
    folded, whole = (text(Block("diff", diff, open=o).lines(60, None)) for o in (False, True))
    assert "▸ 27 more lines" in folded[-1] and not any("line 39" in t for t in folded)
    assert any("line 39" in t for t in whole)


def test_chats_are_grouped_by_day():
    now = time.mktime((2026, 12, 22, 0, 30, 0, 0, 0, -1))
    assert [day_of(now - hours * 3600, now) for hours in (0.1, 1, 24, 26, 24 * 6, 24 * 60)] == [
        "Today", "Yesterday", "Yesterday", "Last 7 days", "Last 7 days", "October 2026"]


@pytest.mark.parametrize("name", ["default", "light", "mono", "colorblind"])
def test_every_theme_styles_the_same_things(name):
    assert set(themes.DARK) == set(themes.LIGHT) == set(themes.MONO)
    themes.screen(name)


# -- the running app --------------------------------------------------------

@pytest.fixture
def root(tmp_path):
    path = (tmp_path / "proj").resolve()
    path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    (path / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(50)))
    return path


def until(check, what="that"):
    end = time.monotonic() + 8
    while not check():
        assert time.monotonic() < end, f"{what} never happened"
        time.sleep(0.01)


def use(root, steps, *replies, auto=False):
    """Run the app on this thread, as it really runs, while `steps` presses keys on another."""
    failures = []
    with create_pipe_input() as pipe:
        ui = Screen(auto=auto, input=pipe, output=DummyOutput())
        api = FakeAPI(*replies)
        app = App(api.client(), Config(model="gpt-6.2-test"), ui, root)
        app.open()

        def drive():
            try:
                until(lambda: ui.stats and ui.view and ui.view.is_running, "starting")
                steps(ui, pipe.send_text)
            except BaseException as e:
                failures.append(e)
            finally:
                ui.quit()
        thread = threading.Thread(target=drive)
        thread.start()
        ui.run(app)
        thread.join()
        app.close()
    if failures:
        raise failures[0]
    return ui, app, api


def shown(ui):
    return [(b.kind, b.text or b.rows) for b in ui.blocks]


def idle(ui):
    until(lambda: not ui.jobs and not ui.working, "finishing")


def test_a_message_is_answered_and_listed(root):
    def steps(ui, press):
        press("hello there\r")
        until(lambda: any(b.kind == "note" for b in ui.blocks), "the reply")
        idle(ui)
        until(lambda: ui.title == "hello there" and [c.title for c in ui.chats] == ["hello there"], "the chat in the list")
    ui, _, api = use(root, steps, completed(message("**Hi**")))
    assert shown(ui)[:2] == [("user", "hello there"), ("reply", "**Hi**")]
    assert len(api.bodies) == 1


EDIT = patch("*** Update File: a.py\n@@\n x0 = 0\n-x1 = 1\n+x1 = 'one'", 1)


def test_an_edit_waits_for_an_answer(root):
    def steps(ui, press):
        press("change it\r")
        until(lambda: ui.question, "the question")
        assert "x1 = 1" in (root / "a.py").read_text() and ui.blocks[-1].kind == "diff" and ui.blocks[-1].open
        press("y")  # too soon: this could be the end of something being typed
        time.sleep(screen.SETTLED + 0.1)
        assert ui.question and ui.box.text == "y"
        press("\x7f")
        time.sleep(screen.SETTLED + 0.1)
        press("y")
        until(lambda: not ui.question, "accepting")
        idle(ui)
    use(root, steps, completed(EDIT), completed(message("Done")))
    assert "x1 = 'one'" in (root / "a.py").read_text()


def test_typing_something_else_declines_and_tells_the_model(root):
    def steps(ui, press):
        press("change it\r")
        until(lambda: ui.question, "the question")
        time.sleep(2 * screen.SETTLED + 0.1)
        press("use two instead\r")
        idle(ui)
    _, _, api = use(root, steps, completed(EDIT), completed(message("OK")))
    assert "x1 = 1" in (root / "a.py").read_text()
    assert "use two instead" in json.dumps(api.bodies[1]["input"])


def test_a_question_does_not_cut_into_a_message(root, monkeypatch):
    monkeypatch.setattr(screen, "PAUSE", 0.6)

    def steps(ui, press):
        gate.wait()
        press("half a mess")
        until(lambda: ui.box.text, "typing")
        go.set()
        time.sleep(0.3)
        assert not ui.question and ui.box.text == "half a mess"
        until(lambda: ui.question, "the question")
        assert ui.box.text == ""
        time.sleep(screen.SETTLED + 0.1)
        press("n")
        idle(ui)
        until(lambda: ui.box.text == "half a mess", "getting the draft back")
    gate, go = threading.Event(), threading.Event()

    def slow(_):
        gate.set()
        go.wait(5)
        return completed(EDIT)

    def start(ui, press):
        press("change it\r")
        steps(ui, press)
    use(root, start, slow, completed(message("OK")))


def test_stopping_gives_queued_messages_back(root):
    started = threading.Event()

    def stream():
        yield b": waiting\n\n"
        started.set()
        time.sleep(30)

    def steps(ui, press):
        press("first\r")
        started.wait(5)
        press("second\r")
        until(lambda: ui.jobs, "queueing")
        press("\x1b")
        idle(ui)
        until(lambda: ui.box.text == "second", "getting it back")
        assert any(b.kind == "warn" and b.text.startswith("Stopped") for b in ui.blocks)
    began = time.monotonic()
    _, _, api = use(root, steps, httpx.Response(200, content=stream()))
    assert time.monotonic() - began < 10 and len(api.bodies) == 1


def make_chats(root, *titles):
    ids = []
    for i, title in enumerate(titles):
        session = Session(root, f"20260101-00000{i}-aaaa")
        session.reset([{"type": "message", "role": "developer", "content": "rules"}], [])
        session.set(model="gpt-6.2-test", effort="low")
        session.add([{"type": "message", "role": "user", "content": title}], turn=1)
        session.add([message(f"answer to {title}")])
        os.utime(session.events, (time.time() - 100 + i,) * 2)
        ids.append(session.id)
    return ids


def test_opening_searching_renaming_and_deleting_chats(root):
    ids = make_chats(root, "fix the login", "write some tests")

    def steps(ui, press):
        until(lambda: len(ui.chats) == 2, "listing")
        press("\tlogin")
        until(lambda: ui.search == "login", "searching")
        press("\r")
        until(lambda: ui.current == ids[0], "opening")
        idle(ui)
        assert shown(ui) == [("user", "fix the login"), ("reply", "answer to fix the login")]
        press("/rename Login bug\r")
        until(lambda: ui.title == "Login bug", "renaming")
        idle(ui)
        press("\ttests")
        until(lambda: ui.search == "tests", "searching")
        press("\x18")
        until(lambda: ui.question, "the question")
        assert ui.question.choices[0] == ("n", "Keep")  # Enter must not delete
        time.sleep(screen.SETTLED + 0.1)
        press("y")
        until(lambda: len(ui.chats) == 1, "deleting")
    use(root, steps)
    assert [c.title for c in Session.chats(root)] == ["Login bug"]


def test_a_chat_open_elsewhere_is_left_alone(root):
    ids = make_chats(root, "busy one")
    lock = App._claim(Session(root, ids[0]).dir)

    def steps(ui, press):
        until(lambda: ui.chats, "listing")
        ui._queue("open", ids[0])
        until(lambda: "another window" in ui.notice, "saying so")
        idle(ui)
        assert ui.current != ids[0]
        ui._queue("delete", ids[0])
        until(lambda: ui.question, "the question")
        ui._answer("y")
        idle(ui)
    use(root, steps)
    lock.close()
    assert len(Session.chats(root)) == 1


def test_unused_chats_are_not_kept(root):
    def steps(ui, press):
        for _ in range(3):
            press("\x0e")
            time.sleep(0.05)
            idle(ui)
    _, app, _ = use(root, steps)
    assert not list(app.agent.session.dir.parent.iterdir())


def test_the_menu_completes_and_picks(root):
    def steps(ui, press):
        press("/eff")
        until(lambda: ui.items and ui.items[0].value == "/effort", "the menu")
        press("\r")
        until(lambda: ui.picking and ui.items and ui.items[ui.index].value == "medium", "the choices")
        press("x\x1b[B\r")  # other keys do nothing
        until(lambda: ui.stats["effort"] == "high", "changing it")
        assert not ui.box.text
        until(lambda: "a.py" in ui.files, "listing files")
        press("look at @a.p")
        until(lambda: ui.items, "the menu")
        press("\r")
        until(lambda: ui.box.text == "look at @a.py ", "completing")
    use(root, steps)


def test_your_own_commands_run_inside_the_view(root):
    def steps(ui, press):
        press("!echo out; echo err >&2; exit 3\r")
        until(lambda: any(b.kind == "steps" for b in ui.blocks), "running")
        idle(ui)
    ui, _, api = use(root, steps)
    assert shown(ui)[1:] == [("output", "out\nerr\n"), ("steps", ["exit 3"])] and not api.bodies


def test_dragging_selects_and_copies(root, monkeypatch):
    copied = []
    monkeypatch.setattr(screen, "copy", lambda text, output: copied.append(text))
    make_chats(root, "a question")

    def steps(ui, press):
        until(lambda: ui.chats, "listing")
        ui._queue("open", ui.chats[0].id)
        until(lambda: ui.lines, "drawing")
        row = next(i for i, t in enumerate(text(ui.lines)) if "answer to" in t)
        pad = ui._column()[0]
        for kind, x in ((MouseEventType.MOUSE_DOWN, 0), (MouseEventType.MOUSE_MOVE, 3), (MouseEventType.MOUSE_MOVE, 6),
                        (MouseEventType.MOUSE_UP, 6)):
            event = SimpleNamespace(position=Point(pad + x, row), event_type=kind, button=MouseButton.LEFT)
            ui._later(lambda event=event: ui.chat.mouse_handler(event))
        until(lambda: copied, "copying")
    use(root, steps)
    assert copied == ["answer"]


def test_a_broken_display_ends_the_program_with_its_error(root):
    def steps(ui, press):
        def fail():
            raise RuntimeError("boom")
        ui._later(fail)
        until(ui.closed.is_set, "closing")
    with pytest.raises(RuntimeError, match="boom"):
        use(root, steps)


def test_saved_chats_show_what_happened(root):
    _, app, _ = use(root, lambda ui, press: (press("go\r"), until(lambda: any(b.kind == "note" for b in ui.blocks))),
                    completed(call("read", 1, path="a.py", start=1, end=2), call("run", 2, command="true")),
                    completed(patch("*** Update File: a.py\n@@\n-x1 = 1\n+x1 = 2", 3)),
                    completed(patch("*** Update File: a.py\n@@\n-nope\n+x1 = 2", 4)),
                    completed(message("Done")), auto=True)
    blocks = replay(saved_events(app.agent.session.events))
    assert [b.kind for b in blocks] == ["user", "steps", "diff", "steps", "reply"]
    assert blocks[1].rows == ["read a.py:1-2", "Run: true"] and "edit not made" in blocks[3].rows[0]


def test_rewound_messages_leave_the_view(root):
    session = Session(root)
    session.reset([], [])
    for n in (1, 2):
        session.add([{"type": "message", "role": "user", "content": f"q{n}"}], turn=n)
        session.add([message(f"a{n}")])
    session.rewind(session.context.entries[2].id)
    assert [b.text for b in replay(saved_events(session.events))] == ["q1", "a1"]
