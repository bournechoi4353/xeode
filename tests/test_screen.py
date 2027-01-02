import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import servers
from conftest import FakeAPI, completed, message, shell
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.output import DummyOutput
from test_agent import call, patch

from xeode import screen, themes, windows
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

@pytest.mark.parametrize("request_text,schedule", [
    ("I'll be gone until 2pm, keep making progress until then", "until 14:00"),
    ("테스트를 앞으로 세 시간 동안 계속 고쳐줘", "for 3 hours"),
])
def test_model_starts_long_work(root, request_text, schedule):
    def steps(ui, press):
        press(request_text + "\r")
        until(lambda: "WATCH DONE" in str(shown(ui)))
        idle(ui)
        assert "Long work until" in str(shown(ui))
        agent = ui.app.agent
        assert agent.watch is agent.tools.deadline is agent.tools.long_work is None

    _, _, api = use(root, steps, completed(call("long_work", request=request_text, schedule=schedule)),
                    completed(message("Progress\nWATCH NEXT")), completed(message("Finished\nWATCH DONE")))
    first, second, third = api.bodies
    assert "long_work" in json.dumps(first["tools"])
    assert "long_work" not in json.dumps(second["tools"])
    assert "Long-running chat" in json.dumps(second["input"])
    assert "Next checkpoint" in json.dumps(third["input"])
    assert sum(item.get("role") == "user" for item in second["input"]) == 1

@pytest.mark.parametrize("quote,schedule", [
    ("not in message", "for 3 hours"), ("hello", "for 169 hours"), ("hello", "until 25:00"),
])
def test_invalid_long_work_stays_normal(root, quote, schedule):
    def steps(ui, press):
        press("hello\r")
        until(lambda: "normal reply" in str(shown(ui)))
        idle(ui)
        assert ui.app.agent.watch is ui.app.agent.tools.deadline is None

    _, _, api = use(root, steps, completed(call("long_work", request=quote, schedule=schedule)),
                    completed(message("normal reply")))
    assert "error: bad arguments" in json.dumps(api.bodies[1])
    assert "Long-running chat" not in json.dumps(api.bodies[1])

def test_natural_why_explains_work_not_command_routing(root):
    request = "Explain my last turn's token usage"
    def steps(ui, press):
        press("read a.py\r")
        until(lambda: "File checked" in str(shown(ui)))
        idle(ui)
        for i, line in enumerate((request, request, "/why"), 1):
            press(line + "\r")
            until(lambda: str(shown(ui)).count("Last turn:") == i)
            idle(ui)
            assert str(shown(ui)).count("Last turn: 140 new tokens in 2 requests") == i

    use(root, steps, completed(call("read", path="a.py")), completed(message("File checked")),
        *(completed(call("chat_command", i, request=request, line="/why")) for i in (2, 3)))

def test_natural_chat_commands(root):
    cost = "이번 세션 비용을 보여줘"
    rename = "Cambia el nombre de este chat a Migración"
    def steps(ui, press):
        press(cost + "\r")
        until(lambda: "Illustrative USD" in str(shown(ui)))
        idle(ui)
        for answer in ("n", "y"):
            press(rename + "\r")
            until(lambda: ui.question, "command approval even in Auto")
            time.sleep(2 * screen.SETTLED + 0.1)
            press(answer)
            idle(ui)
            assert (Session.title(ui.app.agent.session.dir) == "Migración") == (answer == "y")
        press("/cost\r")
        until(lambda: str(shown(ui)).count("Illustrative USD") == 2)
        idle(ui)

    _, _, api = use(root, steps, completed(call("chat_command", request=cost, line="/cost")),
                    *(completed(call("chat_command", i, request=rename, line="/rename Migración"))
                      for i in (2, 3)), auto=True)
    assert len(api.bodies) == 3
    assert "/rename NAME" in json.dumps(api.bodies[0]["tools"])

@pytest.mark.parametrize("quote,line", [("wrong", "/cost"), ("hello", "!ls"), ("hello", "/cost\n/quit"),
                                       ("hello", "/not_real")])
def test_invalid_chat_command(root, quote, line):
    def steps(ui, press):
        press("hello\r")
        until(lambda: "Rejected an invalid chat command" in str(shown(ui)))
        idle(ui)
        assert not ui.question and ui.app.agent.pending_command is None
    use(root, steps, completed(call("chat_command", request=quote, line=line)))

def test_chat_command_custom_prompt_runs_once_in_plan(root):
    folder = root / ".xeode" / "commands"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "audit.md").write_text("Inspect $ARGUMENTS for bugs.")
    request = "Fais un audit de a.py"

    def steps(ui, press):
        press("/mode plan\r")
        until(lambda: ui.app.agent.tools.planning)
        idle(ui)
        press(request + "\r")
        until(lambda: ui.question)
        assert "/audit a.py" in ui.question.text
        time.sleep(2 * screen.SETTLED + 0.1)
        press("y")
        until(lambda: "Audit finished" in str(shown(ui)))
        idle(ui)
        assert ui.app.agent.tools.planning

    _, _, api = use(root, steps, completed(call("chat_command", request=request, line="/audit a.py")),
                    completed(message("Audit finished")))
    first, second = api.bodies
    assert "/audit" in json.dumps(first["tools"])
    assert "chat_command" not in json.dumps(second["tools"])
    assert "Inspect a.py for bugs." in json.dumps(second["input"])

def test_chat_command_after_tool_is_rejected(root):
    def steps(ui, press):
        press("read a.py\r")
        until(lambda: "Chat command rejected" in str(shown(ui)))
        idle(ui)
        assert not ui.question
    use(root, steps, completed(call("read", path="a.py")),
        completed(call("chat_command", 2, request="read a.py", line="/mode full")))

def test_long_work_cannot_reinterpret_rejected_duration(root):
    invalid = "Work for 169 hours on the migration"
    valid = "Fix the tests, keep going for two hours"

    def steps(ui, press):
        press(invalid + "\r")
        until(lambda: "choose a shorter duration" in str(shown(ui)))
        idle(ui)
        assert "Long work until" not in str(shown(ui))
        press(valid + "\r")
        until(lambda: "WATCH DONE" in str(shown(ui)))
        idle(ui)
        assert ui.app.agent.watch is ui.app.agent.tools.deadline is None

    _, _, api = use(root, steps,
                    completed(call("long_work", request=invalid, schedule="for 168 hours")),
                    completed(message("choose a shorter duration")),
                    completed(call("long_work", 2, request=valid, schedule="for 2 hours")),
                    completed(message("Finished\nWATCH DONE")))
    assert "long_work" not in json.dumps(api.bodies[0]["tools"])
    assert "unknown tool long_work" in json.dumps(api.bodies[1])
    assert "Long-running chat" in json.dumps(api.bodies[3])

def test_tool_output_cannot_start_long_work(root):
    def steps(ui, press):
        press("read a.py\r")
        until(lambda: "normal reply" in str(shown(ui)))
        idle(ui)

    _, _, api = use(root, steps, completed(call("read", path="a.py")),
                    completed(call("long_work", 2, request="read a.py", schedule="for 2 hours")),
                    completed(message("normal reply")))
    assert api.bodies[0]["tools"] == api.bodies[1]["tools"]
    assert "unknown tool long_work" in json.dumps(api.bodies[2])
    assert "Long-running chat" not in json.dumps(api.bodies[2])

def test_chat_long_work_continues_then_restores_normal_turns(root):
    def steps(ui, press):
        ui.app.agent.config.max_steps = 1
        press("Keep working until 2:00pm. Inspect a.py\r")
        until(lambda: "WATCH DONE" in str(shown(ui)))
        idle(ui)
        assert ui.app.agent.watch is ui.app.agent.tools.deadline is None
        press("hello\r")
        until(lambda: "regular reply" in str(shown(ui)))
        idle(ui)

    ui, app, api = use(root, steps, completed(call("read", path="a.py")),
                       completed(message("Verified\nWATCH DONE")), completed(message("regular reply")))
    assert len(api.bodies) == 3
    assert "Long-running chat" in json.dumps(api.bodies[0])
    assert "x49 = 49" in json.dumps(api.bodies[1])
    assert "Long-running chat" not in json.dumps(api.bodies[2])


def test_savings_gauge(root):
    def steps(ui, press):
        def sidebar(height):
            rows = ui._draw_side(32, height)
            assert len(rows) == height
            return "\n".join("".join(p[1] for p in row) for row in rows)
        assert "Saved 0 · est. $0.00" in sidebar(24)
        assert "Used 0 · est. $0.00" in sidebar(24)
        assert "░" * 12 + " 0% avoided" in sidebar(24)
        press("hello\r")
        until(lambda: ui.stats["total"] == 310_000, "measuring usage")
        idle(ui)
        assert "Used 310.0k · est. $1.28" in sidebar(12)
        ui.sidebar = False
        narrow = "".join(p[1] for p in ui._draw_hints(40, 1)[0])
        assert "Used ~$1.28" in narrow and "Saved ~$0.00" in narrow
        ui.stats.update(saved=200_000, uncached=200_000, fresh=800_000)
        for height in (13, 24):
            assert "Used 310.0k · est. $1.28" in sidebar(height)
            assert "Saved 200.0k · est. $1.00" in sidebar(height)
            assert "██████░░░░░░ 50% avoided" in sidebar(height)
        assert "Saved" in sidebar(11)
        assert "Saved" not in sidebar(10)
        assert all(width_of(row[0][1]) < 18 for row in ui._gauge(18))
        ui.stats.update(saved=1, uncached=0)
        assert "<$0.01" in sidebar(24) and "100% avoided" in sidebar(24)
        ui.sidebar = False
        assert "Saved 1" in "".join(p[1] for p in ui._draw_hints(80, 1)[0])
        ui._gauge(32)[1][0][2]()
        until(lambda: any("310,000 tokens used (est. $1.28)" in str(b.text) for b in ui.blocks), "opening /cost")
    use(root, steps, completed(message("ok"), usage={"input_tokens": 300_000, "output_tokens": 10_000,
                                                     "input_tokens_details": {"cached_tokens": 100_000},
                                                     "output_tokens_details": {"reasoning_tokens": 5000}}))

def test_main_chat_delegates_and_collects_reports(root):
    together = threading.Barrier(2, timeout=5)

    def inspect(body):
        together.wait()
        if "Trace login" in str(body["input"][-1]):
            return completed(message("login findings"))
        return httpx.Response(400, json={"error": {"message": "expiry unavailable"}})

    def steps(ui, press):
        press("Use two agents to investigate login and expiry\r")
        until(lambda: ("reply", "combined answer") in shown(ui))
        idle(ui)
        assert [t.state for t in ui.agents] == ["Done", "Failed"]
        assert all(ui.app.agent.session.id in t.shared for t in ui.agents)
        for bad in ([], "login", ["ok", " "], [1], ["one"] * 5):
            with pytest.raises(ValueError, match="nonempty"):
                ui.spawn_agents(bad)

    _, _, api = use(root, steps, completed(call("spawn_agents", tasks=["Trace login", "Check expiry"])),
                    inspect, inspect, completed(message("combined answer")))
    assert "spawn_agents" in str(api.bodies[0]["tools"])
    for body in api.bodies[1:3]:
        assert {t["name"] for t in body["tools"][0]["tools"]} == {"read", "search", "patch", "run", "send_message"}
    result = str(api.bodies[-1]["input"])
    assert "login findings" in result and "expiry unavailable" in result and "Failed" in result

def test_chat_agent_batches_reuse_shared_panes_and_stop_together(root):
    started, release = threading.Event(), threading.Event()

    def slow(_):
        started.set()
        assert release.wait(6)
        return completed(message("late"))

    def steps(ui, press):
        press("Use four agents to review the project\r")
        until(lambda: ("reply", "first review") in shown(ui))
        idle(ui)
        parent = ui.app.agent.session.id
        until(lambda: [chat.id for chat in ui.chats] == [parent], "listing just the main chat")
        assert Session.recent(root) == [(parent, "Use four agents to review the project")]
        for task in ui.agents:
            saved = Session(root, task.session_id)
            assert saved.settings["parent_chat"] == parent
            assert saved.context.entries
        press("Use another agent to check login\r")
        try:
            assert started.wait(4)
            until(lambda: [t.number for t in ui.agents] == [2, 3, 4, 5])
            ui.stop()
            until(lambda: ui.agents[-1].cancel.is_set())
        finally:
            release.set()
        until(lambda: ui.agents[-1].state == "Stopped")
        idle(ui)
        assert [chat.id for chat in Session.chats(root)] == [parent]

    use(root, steps, completed(call("spawn_agents", tasks=list("abcd"))),
        *(completed(message("review")) for _ in range(4)), completed(message("first review")),
        completed(call("spawn_agents", n=2, tasks=["Check login"])), slow)

def test_retry_after_interrupting_a_full_batch(root):
    release = threading.Event()

    def slow(_):
        assert release.wait(6)
        return completed(message("late"))

    def steps(ui, press):
        press("Use four agents to review login\r")
        try:
            until(lambda: sum(t.state == "Done" for t in ui.agents) == 3)
            ui.stop()
            until(lambda: any(t.cancel.is_set() for t in ui.agents))
        finally:
            release.set()
        until(lambda: not any(t.active for t in ui.agents))
        idle(ui)
        press("Retry with four agents\r")
        until(lambda: ("reply", "retry complete") in shown(ui))
        idle(ui)
        assert [t.number for t in ui.agents] == [5, 6, 7, 8]

    use(root, steps, completed(call("spawn_agents", tasks=list("abcd"))),
        slow, *(completed(message("early")) for _ in range(3)),
        completed(call("spawn_agents", n=2, tasks=list("abcd"))),
        *(completed(message("retried")) for _ in range(4)), completed(message("retry complete")))

def test_agent_panes_run_beside_main_chat(root):
    main, worker, release = threading.Event(), threading.Event(), threading.Event()

    def busy(_):
        main.set()
        assert release.wait(6)
        return completed(message("main done"))

    def inspect(_):
        worker.set()
        assert release.wait(6)
        return completed(call("read", path="a.py", start=1, end=2, symbol=""))

    def steps(ui, press):
        try:
            press("main job\r")
            assert main.wait(4)
            press("/agent Check variables\r")
            assert worker.wait(4)
            press("/agent Test coverage\r")
            until(lambda: len(ui.agents) == 2 and not ui.agents[1].active)
            assert ui.working and ui.agents[0].active
            assert [chat.id for chat in Session.chats(root)] == [ui.app.agent.session.id]
            assert ui.agents[1].state == "Done", ui.agents[1].detail
            assert "Main ·" in str(ui._draw_header(55, 2))
            assert ui._agent_width() and ui._column()[1] > ui._agent_width()
            assert not ui._side()
            original = ui._size
            try:
                ui._size = lambda: SimpleNamespace(columns=150, rows=40)
                assert ui._side() == 32 and ui._agent_width() == 40
                assert ui._column()[1] + ui._column()[0] + ui._right() == 78
                ui._size = lambda: SimpleNamespace(columns=65, rows=25)
                assert not ui._agent_width() and not ui._side()
            finally:
                ui._size = original
            for w, h in ((26, 24), (60, 2)):
                rows = ui._draw_agents(w, h)
                assert len(rows) <= h and all(width_of("".join(p[1] for p in row)) <= w for row in rows)
                assert "Check variables" in str(rows) and "Test coverage" in str(rows)
            assert "coverage result" in str(ui._draw_agents(26, 24))
            assert "coverage result" not in str(shown(ui))
            ui._draw_agents(26, 24)[13][0][2]()  # defer the second report until the main reply
            until(lambda: ("command", "/agents 2") in ui.jobs)
        finally:
            release.set()
        until(lambda: not ui.agents[0].active and ("reply", "main done") in shown(ui))
        assert ui.agents[0].state == "Done", ui.agents[0].detail
        idle(ui)
        ui._draw_agents(26, 24)[2][0][2]()  # click first pane
        until(lambda: "variables result" in str(shown(ui)))
        press("/agents 1\r/agents clear\rsummarize\r")
        until(lambda: ("reply", "summary") in shown(ui))
        idle(ui)
        assert not ui.agents and not ui._agent_width()

    _, app, api = use(root, steps, busy, inspect, completed(message("coverage result")),
                      completed(message("variables result")), completed(message("summary")))
    assert len(api.bodies) == 5 and app.agent.spent.requests == 2
    for body in api.bodies[1:4]:
        assert {t["name"] for t in body["tools"][0]["tools"]} == {"read", "search", "patch", "run"}
        assert "main job" not in str(body)
    assert "x0 = 0" in str(api.bodies[3])
    assert str(api.bodies[-1]).count("variables result") == 1 and "coverage result" in str(api.bodies[-1])
    assert "coverage result" not in str(api.bodies[0])

def test_agent_view_resizes_and_stops_from_visible_pane(root, monkeypatch):
    release = threading.Event()

    def slow(_):
        assert release.wait(6)
        return completed(message("done"))

    def steps(ui, press):
        def visible_agent():
            for window in ui.view.layout.visible_windows:
                pane = window.content
                if getattr(pane, "draw", None) == ui._draw_agents and "Inspect login" in str(pane.rows):
                    return pane

        try:
            monkeypatch.setattr(ui.view.output, "get_size", lambda: Size(rows=24, columns=64))
            press("/agent Inspect login\r")
            until(lambda: visible_agent() and len(visible_agent().rows) == 1, "compact agent row")
            monkeypatch.setattr(ui.view.output, "get_size", lambda: Size(rows=30, columns=144))
            ui.view.invalidate()
            until(lambda: visible_agent() and " Stop " in str(visible_agent().rows), "right pane")
            pane = visible_agent()
            row = next(i for i, parts in enumerate(pane.rows) if " Stop " in str(parts))
            event = SimpleNamespace(position=Point(36, row), event_type=MouseEventType.MOUSE_UP,
                                    button=MouseButton.LEFT)
            ui._later(lambda: pane.mouse_handler(event))
            until(lambda: ui.agents[0].cancel.is_set(), "clicking Stop")
        finally:
            release.set()
        until(lambda: ui.agents[0].state == "Stopped")
        press("/agents clear\r")
        until(lambda: not ui.agents and not visible_agent())

    use(root, steps, slow)

def test_agent_stop_failure_and_plan_boundary(root):
    started, release = threading.Event(), threading.Event()

    def slow(_):
        started.set()
        assert release.wait(5)
        return completed(call("search", pattern="x0"))

    def steps(ui, press):
        press("/agent Inspect files\r")
        try:
            assert started.wait(4)
            press("/agents stop 1\r/agents clear\r")
            until(lambda: ui.agents[0].cancel.is_set())
            idle(ui)
            assert ui.agents[0].active
        finally:
            release.set()
        until(lambda: ui.agents[0].state == "Stopped")
        press("/plan\r")
        until(lambda: ui.mode == "plan")
        press("/agent Try editing\r")
        until(lambda: len(ui.agents) == 2 and not ui.agents[1].active)
        assert "unavailable" in ui.agents[1].detail
        press("/agent Check login\r")
        until(lambda: len(ui.agents) == 3 and ui.agents[2].state == "Failed")
        press("/agent Fourth\r/agent Fifth\r/agents 9\r")
        until(lambda: "panes are occupied" in str(shown(ui)) and "number from /agents" in str(shown(ui)))
        until(lambda: not ui.agents[-1].active)
        assert len(ui.agents) == 4
        with pytest.raises(ValueError, match="occupied"):
            ui.spawn_agents(["another"])
        press("/agents clear\r")
        until(lambda: not ui.agents)

    failed = httpx.Response(400, json={"error": {"message": "refused"}})
    _, _, api = use(root, steps, slow, completed(EDIT), failed, completed(message("done")), auto=True)
    assert len(api.bodies) == 4 and "x1 = 1" in (root / "a.py").read_text()
    assert {t["name"] for t in api.bodies[1]["tools"][0]["tools"]} == {"read", "search"}

@pytest.mark.parametrize("approve", [False, True])
def test_delegated_patch_uses_main_approval(root, approve):
    def steps(ui, press):
        press("Use an agent to update a.py\r")
        until(lambda: ui.question)
        assert "Agent 1" in ui.question.text and "Apply" in ui.question.text
        assert ui.blocks[-1].kind == "diff" and "x1 = 1" in (root / "a.py").read_text()
        time.sleep(screen.SETTLED + 0.1)
        press("y" if approve else "n")
        until(lambda: ("reply", "report received") in shown(ui))
        idle(ui)
        assert ui.agents[0].changed == approve

    _, _, api = use(root, steps, completed(call("spawn_agents", tasks=["Update a.py"])),
                    completed(EDIT), completed(message("Updated a.py" if approve else "Declined")),
                    completed(message("report received")))
    assert ("x1 = 'one'" in (root / "a.py").read_text()) == approve
    assert ("user declined" in str(api.bodies[2])) != approve

@pytest.mark.parametrize("full", [False, True])
def test_coding_agent_writes_and_tests_in_inherited_sandbox(root, full, monkeypatch):
    from xeode import sandbox
    actual = sandbox.command
    calls = []

    def capture(*args, **kwargs):
        calls.append(kwargs)
        return actual(*args, **kwargs)

    monkeypatch.setattr(sandbox, "command", capture)

    def steps(ui, press):
        ui.no_sandbox = full
        press("Implement flag.txt with an agent\r")
        until(lambda: ("reply", "Created flag.txt") in shown(ui))
        idle(ui)
        assert ui.agents[0].state == "Done"

    _, _, api = use(root, steps, completed(call("spawn_agents", tasks=["Create flag.txt"])),
                    completed(patch("*** Add File: flag.txt\n+ok")), completed(call("run", 2, command="grep -q ok flag.txt && echo verified")),
                    completed(message("Created and tested flag.txt")), completed(message("Created flag.txt")), auto=True)
    assert (root / "flag.txt").read_text().strip() == "ok"
    result = api.bodies[3]["input"][-1]
    assert result["output"].strip() == "verified" and len(api.bodies) == 5
    assert calls[0]["unrestricted"] == full

def test_parallel_approvals_do_not_cross_agents(root):
    ready = threading.Barrier(2, timeout=5)

    def edit(body):
        ready.wait()
        number = 1 if "You are agent 1." in str(body["input"]) else 2
        return completed(patch(f"*** Add File: agent{number}.txt\n+created"))

    def steps(ui, press):
        press("Use two agents to create separate files\r")
        seen = set()
        for _ in range(2):
            until(lambda: ui.question and ui.question.text not in seen)
            question = ui.question.text
            seen.add(question)
            number = 1 if "Agent 1" in question else 2
            assert f"agent{number}.txt" in question
            time.sleep(screen.SETTLED + 0.1)
            press("y" if number == 1 else "n")
        until(lambda: ("reply", "team finished") in shown(ui))
        idle(ui)
        assert [task.changed for task in ui.agents] == [True, False]

    use(root, steps, completed(call("spawn_agents", tasks=["Write first", "Write second"])),
        edit, edit, completed(message("first response")), completed(message("second response")),
        completed(message("team finished")))
    assert (root / "agent1.txt").exists() and not (root / "agent2.txt").exists()

def test_pending_worker_approval_is_cancelled_without_writing(root):
    def steps(ui, press):
        press("Use an agent to update a.py\r")
        until(lambda: ui.question)
        ui.stop()
        until(lambda: not ui.question and ui.agents[0].state == "Stopped")
        idle(ui)
        assert "x1 = 1" in (root / "a.py").read_text()
        press("Retry in main chat\r")
        until(lambda: ui.question)
        assert "Agent 1" not in ui.question.text
        time.sleep(screen.SETTLED + 0.1)
        press("y")
        until(lambda: ("reply", "updated") in shown(ui))
        idle(ui)
        assert "x1 = 'one'" in (root / "a.py").read_text()

    use(root, steps, completed(call("spawn_agents", tasks=["Update a.py"])), completed(EDIT),
        completed(EDIT), completed(message("updated")))

def test_team_limits_messages():
    from xeode.agents import Task, Team
    a, b = Task(1, "one"), Task(2, "two")
    team = Team([a, b])
    for text in (" ", "x" * 1001, 123):
        with pytest.raises(ValueError, match="characters"):
            team.send(1, 2, text)
    for _ in range(25):
        team.send(1, 2, "update")
    with pytest.raises(ValueError, match="limit"):
        team.send(2, 1, "reply")
    assert not a.inbox and len(b.inbox) == 25

def test_teammates_handoff_and_patch_conflict(root):
    delivered = threading.Event()

    def work(body):
        inputs = str(body["input"])
        if "function_call_output" in inputs or "custom_tool_call_output" in inputs:
            if "Queued for agent 2" in inputs:
                delivered.set()
                return completed(message("Updated a.py"))
            return completed(message("Conflict reported"))
        if "You are agent 1." in inputs:
            return completed(EDIT, call("send_message", 2, recipient=2, text="x1 is now a string"))
        assert delivered.wait(5)
        return completed(patch("*** Update File: a.py\n@@\n-x2 = 2\n+x2 = 'two'\n*** Add File: stray\n+bad"))

    def steps(ui, press):
        press("Use two agents on the variables\r")
        until(lambda: ("reply", "team report") in shown(ui))
        idle(ui)
        assert [t.state for t in ui.agents] == ["Done", "Done"]
        with pytest.raises(ValueError, match="stopped"):
            ui.agents[0].send_message(2, "too late")
        for target in (1, 3, True):
            with pytest.raises(ValueError, match="another agent"):
                ui.agents[0].send_message(target, "bad")

    _, _, api = use(root, steps, completed(call("spawn_agents", tasks=["Check x1", "Check x2"])),
                    work, work, work, work, completed(message("team report")), auto=True)
    assert "Agent 1: x1 is now a string" in str(api.bodies[4]["input"])
    assert "belongs to agent 1" in str(api.bodies[4]["input"])
    assert "x1 = 'one'\nx2 = 2" in (root / "a.py").read_text()
    assert not (root / "stray").exists()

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

def test_long_chat_expires_while_waiting_for_edit_approval(root):
    def steps(ui, press):
        press("Continue until midnight. Change a.py\r")
        until(lambda: ui.question, "edit approval")
        ui.app.agent.watch.ends = 0
        until(lambda: not ui.question, "approval timeout")
        idle(ui)
        assert "Chat deadline reached" in str(shown(ui))
        assert ui.app.agent.watch is ui.app.agent.tools.deadline is None
        press("hello\r")
        until(lambda: "normal reply" in str(shown(ui)))
        idle(ui)

    _, _, api = use(root, steps, completed(EDIT), completed(message("normal reply")))
    assert len(api.bodies) == 2
    assert "x1 = 1" in (root / "a.py").read_text()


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


def test_a_command_is_no_answer_to_a_question(root):
    def steps(ui, press):
        press("change it\r")
        until(lambda: ui.question, "the question")
        for text in ("/cost", "!ls"):
            time.sleep(2 * screen.SETTLED + 0.1)
            press(text + "\r")
            until(lambda: "question first" in ui.notice, "the notice")
            assert ui.question and ui.box.text == text
            press("\x15")  # Ctrl-U clears the line
            until(lambda: not ui.box.text, "clearing")
            ui.notice = ""
        press("/tmp is not the place\r")
        idle(ui)
    _, _, api = use(root, steps, completed(EDIT), completed(message("OK")))
    assert "said: /tmp is not the place" in json.dumps(api.bodies[1]["input"])


SHIFT_TAB = "\x1b[Z"


def test_shift_tab_goes_through_the_modes(root):
    def steps(ui, press):
        for mode, says in (("auto", "sandboxed internet"), ("plan", "changes no files"), ("ask", "asks before")):
            press(SHIFT_TAB)
            if mode == "plan":
                until(lambda: ui.question, "full access confirmation")
                assert not ui.app.agent.tools.unrestricted
                press(SHIFT_TAB)
            until(lambda: ui.mode == mode, mode)
            idle(ui)
            assert says in ui.notice and ui.app.mode == mode
            edge = "".join(p[1] for p in ui._edge("╭", "╮")[0])
            assert (mode.capitalize() in edge) == (mode != "ask")
        press("/mode\r")
        until(lambda: ui.picking and [i.value for i in ui.items] == ["ask", "auto", "full", "plan"], "the choices")
        press("\x1b[B\r")
        until(lambda: ui.mode == "auto", "choosing")
    use(root, steps)


def test_project_access_picker_tracks_saved_access_not_temporary_mode(root):
    def steps(ui, press):
        press("/access full\r")
        until(lambda: ui.question, "confirm saved access")
        time.sleep(screen.SETTLED + 0.1)
        press("y")
        until(lambda: ui.app.agent.tools.unrestricted, "saved full access")
        idle(ui)
        press(SHIFT_TAB)
        until(lambda: ui.mode == "plan", "leaving full access")
        idle(ui)
        press("/access\r")
        until(lambda: ui.picking, "saved access picker")
        assert ui.items[ui.index].value == "full"
        press("\x1b[A\r")
        until(lambda: not ui.app.config.full_access_projects, "revoke saved access")
        idle(ui)
        assert not Config.load().full_access_projects and not ui.no_sandbox
    use(root, steps)

def test_shift_tab_full_access_requires_confirmation_and_can_be_left(root):
    def steps(ui, press):
        press(SHIFT_TAB)
        until(lambda: ui.question, "full access confirmation")
        assert "credentials" in ui.question.text and ui.question.choices[0][0] == "n"
        time.sleep(screen.SETTLED + 0.1)
        press("y")
        until(lambda: ui.app.agent.tools.unrestricted, "full access")
        idle(ui)
        assert "Full access" in ui.notice
        assert "Full access" in "".join(p[1] for p in ui._draw_header(120, 1)[0])
        assert not Config.load().full_access_projects
        press(SHIFT_TAB)
        until(lambda: ui.mode == "plan", "leaving full access")
        idle(ui)
        assert not ui.no_sandbox and not ui.app.agent.tools.unrestricted
        press("/mode auto\r")
        until(lambda: ui.mode == "auto", "sandboxed auto")
        assert not ui.app.agent.tools.unrestricted
    use(root, steps, auto=True)

def test_vim_keys_work_as_soon_as_they_are_on(root):
    def steps(ui, press):
        for on in (True, False):
            press("/vim\r" if on else "i/vim\r")
            until(lambda: ui.app.config.vim == on and (ui.view.editing_mode.value == "VI") == on, "switching")
            idle(ui)
            press("hello")
            press("\x1b")
            time.sleep(0.5)
            press("d")
            time.sleep(0.5)
            press("d")
            until(lambda: ui.box.text == ("" if on else "hellodd"), "typing")
        ui.box.reset()
    use(root, steps)


def test_asking_can_be_switched_off_at_a_question(root):
    def steps(ui, press):
        press("change it\r")
        until(lambda: ui.question, "the question")
        assert ("s", "Stop asking") in ui.question.choices
        if how == "s":
            time.sleep(screen.SETTLED + 0.1)
        press(how)
        until(lambda: not ui.question, "accepting")
        idle(ui)
        assert ui.auto
        press("again\r")
        idle(ui)
        until(lambda: "x2 = 'two'" in (root / "a.py").read_text(), "the second edit")
        idle(ui)
    second = patch("*** Update File: a.py\n@@\n-x2 = 2\n+x2 = 'two'", 2)
    for how in ("s", SHIFT_TAB):
        (root / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(50)))
        use(root, steps, completed(EDIT), completed(message("Done")), completed(second), completed(message("Done")))
        assert "x1 = 'one'" in (root / "a.py").read_text()


def test_shift_tab_during_network_question_continues_in_sandbox(root):
    def steps(ui, press):
        press("fetch\r")
        until(lambda: ui.question, "network approval")
        assert "NETWORK ACCESS" in ui.question.text
        press(SHIFT_TAB)
        until(lambda: not ui.question, "switch to Auto without a second approval")
        until(lambda: (root / "received").exists(), "command ran")
        idle(ui)
        assert ui.auto and not ui.no_sandbox and not ui.allowed
    run = call("run", command="echo ok > received", network=True)
    use(root, steps, completed(run), completed(message("Done")))

def test_shift_tab_during_manual_agent_network_approval(root):
    def steps(ui, press):
        press("/agent Test connectivity\r")
        until(lambda: ui.question and "NETWORK ACCESS" in ui.question.text)
        press(SHIFT_TAB)
        until(lambda: ui.auto and not ui.question)
        until(lambda: ui.agents[0].state == "Done")
        assert (root / "received").exists()
        assert not ui.no_sandbox and not ui.allowed

    run = call("run", command="echo ok > received", network=True)
    use(root, steps, completed(run), completed(message("Done")))

def test_auto_network_does_not_prompt_or_persist_in_ask(root):
    def steps(ui, press):
        press("go\r")
        until(lambda: any(b.text == "Done" for b in ui.blocks), "two commands without asking")
        assert not ui.question and not ui.allowed
        idle(ui)
        press(SHIFT_TAB)
        until(lambda: ui.question, "full access confirmation")
        time.sleep(screen.SETTLED + 0.1)
        press("n")  # skip to plan
        until(lambda: ui.mode == "plan", "planning")
        idle(ui)
        press(SHIFT_TAB)
        until(lambda: ui.mode == "ask", "asking")
        idle(ui)
        press("once more\r")
        until(lambda: ui.question, "being asked again")
        assert ("a", "Always allow this command") in ui.question.choices
        time.sleep(screen.SETTLED + 0.1)
        press("n")
        idle(ui)
    run = lambda n: completed(call("run", n, command=f"echo {n}", network=True))
    use(root, steps, run(1), run(2), completed(message("Done")), run(3), completed(message("OK")), auto=True)


def test_a_question_hides_nothing(root):
    def steps(ui, press):
        press("go\r")
        until(lambda: ui.question, "the question")
        assert "echo a\\u001b[2K\\u202e" in ui.question.text and "\x1b" not in ui.question.text
        time.sleep(screen.SETTLED + 0.1)
        press("n")
        idle(ui)
    use(root, steps, completed(call("run", command="echo a\x1b[2K\u202e")), completed(message("OK")))


def test_mcp_servers_can_be_allowed_at_a_question(root):
    (root / "server.py").write_text(Path(servers.__file__).read_text())
    add = lambda n: completed(call("mcp", n, server="demo", tool="add", arguments={"a": n, "b": 1}))

    def allow(ui, press, says):
        until(lambda: ui.question, "a question")
        assert ("a", says) in ui.question.choices
        time.sleep(screen.SETTLED + 0.1)
        press("a")

    def steps(ui, press):
        press(f"/mcp add demo --env DEMO_KEY=abc12345 '{sys.executable}' ./server.py\r")
        until(lambda: any("demo is connected" in (b.text or "") for b in ui.blocks), "connecting")
        assert any("DEMO_KEY=[hidden]" in (b.text or "") for b in ui.blocks) and not any("abc12345" in (b.text or "") for b in ui.blocks)
        idle(ui)
        press("go\r")
        allow(ui, press, "Always allow this tool")
        until(lambda: any(b.text == "Two sums" for b in ui.blocks), "the end")  # the second sum didn't ask
        idle(ui)
        ui.app.servers.get("demo").close()  # it lies where commands can change it, so starting it again takes a yes
        press(SHIFT_TAB)
        until(lambda: ui.auto, "switching")
        ui.allowed.clear()
        press("go on\r")
        until(lambda: any(b.text == "Done" for b in ui.blocks), "the end")
        assert not ui.question and not ui.app.servers.get("demo").ready
        idle(ui)
    use(root, steps, add(1), add(2), completed(message("Two sums")), add(3), completed(message("Done")))


def test_a_new_chat_tells_what_the_project_suggests(root):
    (root / ".mcp.json").write_text('{"mcpServers": {"unreal-mcp": {"type": "http", "url": "http://127.0.0.1:8000/mcp"}}}')

    def steps(ui, press):
        page = "\n".join("".join(part[1] for part in line) for line in ui._draw_welcome(100, 40))
        assert "This project suggests an MCP server: unreal-mcp. See /mcp" in page
    use(root, steps)


def test_the_mode_cannot_change_under_a_plan(root):
    gate, go = threading.Event(), threading.Event()

    def slow(_):
        gate.set()
        go.wait(5)
        return completed(message("A plan"))

    def steps(ui, press):
        press("/plan think\r")
        gate.wait(5)
        press(SHIFT_TAB)
        until(lambda: "still planning" in ui.notice, "saying so")
        go.set()
        idle(ui)
        assert ui.mode == "plan"
    use(root, steps, slow)


def test_the_top_line_drops_buttons_that_do_not_fit(root):
    def steps(ui, press):
        def buttons(width):
            row = ui._draw_header(width, 2)[0]
            assert sum(width_of(p[1]) for p in row) <= width
            return "".join(p[1] for p in row)
        assert all(word in buttons(100) for word in ("Ask first ▾", "gpt-6.2-test ▾", "medium ▾"))
        assert "Ask first" not in buttons(42) and "medium ▾" in buttons(42)
        assert "medium" not in buttons(20)
        for width in range(12, 70):
            ui._column = lambda _=None, room=width: (0, room)
            ui.auto = True
            assert sum(width_of(p[1]) for p in ui._edge("╭", "╮")[0]) == width
    use(root, steps)


@pytest.mark.parametrize("answer", ["n", "no\r", "n\r"])
def test_a_question_does_not_cut_into_a_message(root, monkeypatch, answer):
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
        press(answer)
        idle(ui)
        until(lambda: ui.box.text == "half a mess", "getting the draft back")
        time.sleep(0.2)
        assert ui.box.text == "half a mess" and not ui.jobs  # and it wasn't sent
    gate, go = threading.Event(), threading.Event()

    def slow(_):
        gate.set()
        go.wait(5)
        return completed(EDIT)

    def start(ui, press):
        press("change it\r")
        steps(ui, press)
    _, _, api = use(root, start, slow, completed(message("OK")))
    assert len(api.bodies) == 2


@pytest.mark.parametrize("failed", [False, True])
def test_side_questions_between_steps(root, failed):
    started, release = threading.Event(), threading.Event()

    def slow(_):
        started.set()
        assert release.wait(5)
        return completed(call("read", path="a.py", start=1, end=2, symbol=""))

    def steps(ui, press):
        press("inspect a.py\r")
        assert started.wait(5)
        press("next task\x14what happened?\r/btw any news?\r")
        until(lambda: len(ui.jobs) == 3, "submitting questions")
        assert [k for k, _ in ui.jobs] == ["send", "side", "side"]
        release.set()
        until(lambda: ("reply", "next done") in shown(ui), "finishing both tasks")
        idle(ui)
        assert shown(ui).index(("reply", "news")) < shown(ui).index(("reply", "main done"))
        if failed:
            assert any(k == "warn" and "Side question" in t for k, t in shown(ui))
        else:
            assert ("reply", "side answer") in shown(ui)

    first = httpx.Response(400, json={"error": {"message": "refused"}}) if failed else completed(message("side answer"))
    _, app, api = use(root, steps, slow, first, completed(message("news")),
                      completed(message("main done")), completed(message("next done")))
    _, side, second, main, follow = api.bodies
    for body, question in ((side, "what happened?"), (second, "any news?")):
        assert body["tool_choice"] == "none" and question in str(body["input"][-1])
        assert body["input"][:-1] == main["input"]
        assert body["input"][-2]["type"] == "function_call_output"
    assert "next task" in str(follow)
    for text in ("what happened?", "any news?", "side answer"):
        assert text not in str(follow) and text not in app.agent.session.events.read_text()
    assert app.agent.spent.requests == 5 - failed

def test_viewer_gets_main_reply_not_side_answer(root):
    started, release = threading.Event(), threading.Event()
    answers = []

    def slow(_):
        started.set()
        assert release.wait(5)
        return completed(message("viewer reply"))

    def steps(ui, press):
        ui.viewers.answered = lambda *args: answers.append(args)
        ui._queue("ask", "viewer request")
        assert started.wait(5)
        assert "side" in ui._placeholder()
        press("private question?\r")
        until(lambda: ui.jobs, "asking on the side")
        release.set()
        idle(ui)
        assert ("reply", "private answer") in shown(ui)
        assert answers == [("viewer request", "viewer reply", True)]
    use(root, steps, slow, completed(message("private answer")))

def test_regular_message_during_shell_is_still_a_task(root, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(app, line):
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(App, "shell", slow)
    def steps(ui, press):
        press("!echo hi\r")
        assert started.wait(5)
        press("inspect a.py\r")
        until(lambda: ui.jobs, "sending next task")
        release.set()
        until(lambda: ("reply", "finished") in shown(ui), "answering task")
    _, _, api = use(root, steps, completed(message("finished")))
    assert api.bodies[0].get("tool_choice") != "none"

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


def test_legacy_workers_are_not_chats_even_when_renamed(root):
    research = "You are a read-only research agent. Inspect the project with read and search."
    coding = "Rules\nYou are agent 12. Work only on your assignment in the shared checkout."
    normal, = make_chats(root, research)
    for i, rules in enumerate((research, coding)):
        worker = Session(root, f"worker-{i}")
        if i:
            worker.set(plan=False)
        worker.reset([{"type": "message", "role": "developer", "content": rules}], [])
        worker.add([{"type": "message", "role": "user", "content": "Check login"}], turn=1)
        if i:
            worker.rename("Old worker")
    assert Session.recent(root) == [(normal, research[:70])]
    assert Session.title(worker.dir) == "Old worker"

def test_resume_skips_newer_worker_even_after_rename_and_restart(root):
    parent, = make_chats(root, "Main task")
    worker = Session(root)
    worker.set(parent_chat=parent, plan=False)
    worker.reset([{"type": "message", "role": "developer", "content": "rules"}], [])
    worker.add([{"type": "message", "role": "user", "content": "Check login"}], turn=1)
    worker.rename("Investigate login")

    def steps(ui, press):
        until(lambda: ui.chats)
        assert [chat.id for chat in ui.chats] == [parent]
        press(f"/resume {worker.id}\r")
        until(lambda: "No such chat" in str(shown(ui)))
        assert ui.current != worker.id
        press("/resume 1\r")
        until(lambda: ui.current == parent)
        idle(ui)
        assert Session.recent(root, 1) == [(parent, "Main task")]

    use(root, steps)
    assert Session.title(worker.dir) == "Investigate login"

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
        ui._later(lambda: ui._answer("y"))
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


def test_keys_after_a_menu_are_not_lost(root):
    def steps(ui, press):
        def opened():
            press("/effort\r")
            until(lambda: ui.picking and ui.items, "the choices")
        for keys in ("\x1b", "\r"):
            opened()
            press(keys)
            until(lambda: not ui.picking, "closing")  # the display closes it, not the thread that asked
            press("hello")
            until(lambda: ui.box.text == "hello", "typing")
            time.sleep(0.3)
            assert ui.box.text == "hello"
            press("\x15")
            idle(ui)
        opened()
        press("\x1b")
        time.sleep(0.1)
        press("/")  # not Alt-/
        until(lambda: ui.box.text == "/" and not ui.picking, "closing and typing")
        press("\x15a\x1b\rb")
        until(lambda: ui.box.text == "a\nb", "Alt-Enter")
        press("\x15\x7f\x15")
        until(lambda: not ui.box.text, "clearing")
        idle(ui)
        opened()
        press("/eff")  # a new command ends the choice
        until(lambda: ui.box.text == "/eff" and ui.items and ui.items[0].value == "/effort", "the other menu")
        idle(ui)
        time.sleep(0.2)
        assert ui.items and not ui.picking
        press("ort low\r")
        until(lambda: ui.stats["effort"] == "low", "changing it")
    use(root, steps)


@pytest.mark.parametrize("typed, says, left", [("yes\r", "one", ""), ("no\r", "1", ""), ("yellow", "one", "ellow"), ("nope", "1", "ope")])
def test_an_answer_typed_in_full_is_not_a_message_too(root, typed, says, left):
    def steps(ui, press):
        press("change it\r")
        until(lambda: ui.question, "the question")
        time.sleep(screen.SETTLED + 0.1)
        for key in typed:
            press(key)
            time.sleep(0.03)
        idle(ui)
        time.sleep(0.3)
        idle(ui)
        assert ui.box.text == left
        press("\x15")
    ui, _, api = use(root, steps, completed(EDIT), completed(message("OK")))
    assert [b.text for b in ui.blocks if b.kind == "user"] == ["change it"] and len(api.bodies) == 2
    assert ("x1 = 'one'" in (root / "a.py").read_text()) == (says == "one")


@pytest.fixture
def bash(monkeypatch):
    """The commands below are for this shell. On Windows the user could have another one."""
    monkeypatch.setattr(windows, "shell", shell)


def test_your_own_commands_run_inside_the_view(root, bash):
    def steps(ui, press):
        press("!echo out; echo err >&2; exit 3\r")
        until(lambda: any(b.kind == "steps" for b in ui.blocks), "running")
        idle(ui)
    ui, _, api = use(root, steps)
    assert shown(ui)[1:] == [("output", "out\nerr\n"), ("steps", ["exit 3"])] and not api.bodies


def test_long_output_shows_its_end(root, bash):
    def steps(ui, press):
        press("!seq 1 20000\r")
        until(lambda: ui.blocks and ui.blocks[-1].text.endswith("\n20000\n"), "running")
        idle(ui)
    ui, _, _ = use(root, steps)
    lines = text(ui.blocks[-1].lines(60))
    assert "more lines" in lines[0] and lines[-1] == "  │ 20000" and len(lines) < 30
    kept = ui.blocks[-1].text.split("\n")
    assert len(ui.blocks[-1].text) <= screen.OUTPUT_LIMIT + 2 and kept[0] == "…" and int(kept[2]) == int(kept[1]) + 1


def test_progress_bars_do_not_pile_up(root, bash):
    def steps(ui, press):
        press("!for i in 10 50 100; do printf \"\\r$i%%\"; sleep 0.05; done; printf ' done\\r\\n'; sleep 0.05; printf 'a\\r'; sleep 0.05; printf '\\nb\\r'; sleep 0.05; printf 'c'\r")
        until(lambda: any(b.kind == "output" and b.text.endswith("c") for b in ui.blocks), "running")
        idle(ui)
    ui, _, _ = use(root, steps)
    assert ui.blocks[-1].text == "100% done\na\nc"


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
