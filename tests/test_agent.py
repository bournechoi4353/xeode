import json
import subprocess

import pytest
from conftest import FakeAPI, completed, message

from xeode import record
from xeode.agent import Agent, Stopped
from xeode.api import ApiError
from xeode.cli import App
from xeode.config import Config
from xeode import context as history
from xeode.context import CALLS, DROPPED, Context, text_of
from xeode.output import estimate
from xeode.render import replay
from xeode.session import Failures, Session, saved_events
from xeode.ui import Terminal


class FakeUI(Terminal):
    def __init__(self, answer=(True, ""), auto=False):
        super().__init__(auto=auto, interactive=False)
        self.answer, self.asked, self.shown = answer, [], []

    def confirm(self, question, *, key, auto):
        self.asked.append(question)
        return self.answer(question) if callable(self.answer) else self.answer

    def info(self, text):
        self.shown.append(text)

    warn = activity = info

    def show_diff(self, diff):
        self.shown.append(diff)


def call(name, n=1, **args):
    return {"type": "function_call", "id": f"fc{n}", "call_id": f"c{n}", "namespace": "code", "name": name,
            "arguments": json.dumps(args), "status": "completed"}


def patch(body, n=1):
    return {"type": "custom_tool_call", "id": f"ct{n}", "call_id": f"c{n}", "namespace": "code", "name": "patch",
            "input": f"*** Begin Patch\n{body}\n*** End Patch"}


REASONING = {"type": "reasoning", "id": "r", "encrypted_content": "ENC", "summary": []}


@pytest.fixture
def root(tmp_path):
    path = (tmp_path / "proj").resolve()
    path.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    (path / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(50)))
    return path


def make(root, *replies, ui=None, session=None, **settings):
    config = Config(model="gpt-6.2-test", **settings)
    api = FakeAPI(*replies)
    return Agent(api.client(), config, Session(root, session), ui or FakeUI()), api


def outputs(body):
    return [i["output"] for i in body["input"] if i.get("type") in CALLS.values()]


def test_fixes_a_file_end_to_end(root):
    agent, api = make(
        root, completed(REASONING, call("read", path="a.py", start=1, end=3)),
        completed(patch("*** Update File: a.py\n x0 = 0\n-x1 = 1\n+x1 = 100")),
        completed(call("run", 2, command="python3 -c 'import a; print(a.x1)' 2>&1 | tail -1")),
        completed(message("Done.")))
    assert agent.turn("fix x1") == "Done."
    assert (root / "a.py").read_text().startswith("x0 = 0\nx1 = 100\n")
    assert outputs(api.bodies[-1])[1:] == ["applied: a.py +1 -1", "100"]
    assert agent.journal.undo() and "x1 = 1\n" in (root / "a.py").read_text()


def test_history_only_grows_and_prefix_is_identical(root):
    agent, api = make(root, completed(REASONING, call("search", pattern="x4")), completed(message("a")),
                      completed(message("b")))
    agent.turn("one")
    agent.turn("two")
    for earlier, later in zip(api.bodies, api.bodies[1:]):
        size = len(earlier["input"])
        assert json.dumps(later["input"][:size]) == json.dumps(earlier["input"])
        assert {k: v for k, v in later.items() if k != "input"} == {k: v for k, v in earlier.items() if k != "input"}
    assert REASONING in api.bodies[-1]["input"]
    assert "instructions" not in api.bodies[0]


def test_reads(root):
    agent, _ = make(root)
    read = lambda **a: agent.tools.call(call("read", **a))
    assert read(path="a.py", start=2, end=3) == "a.py:2-3 of 50\nx1 = 1\nx2 = 2"
    assert "unchanged" in read(path="a.py", start=2, end=2)
    (root / "a.py").write_text("changed\n")
    assert read(path="a.py", start=1, end=1) == "a.py:1-1\nchanged"
    (root / "big.py").write_text("some code here\n" * 5000)
    text = read(path="big.py")
    assert "read from" in text and len(text) < 20_000
    assert read(path="nope").startswith("error") and read(path="a.py", start=9).startswith("error")
    assert read().startswith("error: bad arguments") and read(path="a.py", bogus=1).startswith("error: bad arguments")


def test_search(root):
    (root / ".gitignore").write_text("skip/\n")
    (root / "skip").mkdir()
    (root / "skip/z.py").write_text("x4 = 1\n")
    (root / ".env").write_text("x4_SECRET=1\n")
    agent, _ = make(root)
    search = lambda **a: agent.tools.call(call("search", **a))
    assert search(pattern="^x4 ") == "a.py\n5: x4 = 4"
    assert search(pattern="SECRET") == "no matches"
    assert "a.py" in search() and "skip" not in search()
    assert "more in this file" in search(pattern="x")
    assert search(pattern="(").startswith("error: invalid regex")


@pytest.mark.parametrize("body", [
    "*** Add File: ../evil\n+x", "*** Add File: /tmp/evil\n+x", "*** Add File: link/evil\n+x",
    "*** Add File: .git/hooks/x\n+x", "*** Add File: .GIT/x\n+x", "*** Update File: filelink\n-a\n+b"])
def test_patch_cannot_escape(root, tmp_path, body):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/f").write_text("a\n")
    (root / "link").symlink_to(tmp_path / "outside")
    (root / "filelink").symlink_to(tmp_path / "outside/f")
    agent, _ = make(root)
    assert agent.tools.call(patch(body)).startswith("error")
    assert (tmp_path / "outside/f").read_text() == "a\n" and not (tmp_path / "outside/evil").exists()
    assert not agent.ui.asked


def test_patch_is_all_or_nothing(root):
    agent, _ = make(root)
    out = agent.tools.call(patch("*** Add File: new\n+x\n*** Update File: a.py\n-missing\n+y"))
    assert out.startswith("error") and not (root / "new").exists()


def test_move_and_delete(root):
    agent, _ = make(root)
    agent.journal.begin_turn()
    agent.tools.call(patch("*** Update File: a.py\n*** Move to: sub/b.py\n-x0 = 0\n+x0 = 9"))
    assert not (root / "a.py").exists() and (root / "sub/b.py").read_text().startswith("x0 = 9")
    agent.journal.undo()
    assert (root / "a.py").read_text().startswith("x0 = 0") and not (root / "sub/b.py").exists()


def test_refusals_have_no_effect(root):
    agent, _ = make(root, ui=FakeUI((False, " and said: use b.py")))
    assert "use b.py" in agent.tools.call(patch("*** Add File: new\n+x"))
    assert "declined" in agent.tools.call(call("run", command="touch made"))
    assert not (root / "new").exists() and not (root / "made").exists()


def test_file_changed_during_approval(root):
    def answer(question):
        (root / "a.py").write_text("user edit\n")
        return True, ""
    agent, _ = make(root, ui=FakeUI(answer))
    assert "changed while waiting" in agent.tools.call(patch("*** Update File: a.py\n-x0 = 0\n+x0 = 9"))
    assert (root / "a.py").read_text() == "user edit\n"


def test_auto_mode_still_guards_network_and_outside_reads(root, tmp_path):
    (tmp_path / "outside.txt").write_text("x")
    (root / ".env").write_text("K=1")
    agent, _ = make(root, ui=Terminal(auto=True, interactive=False))
    assert agent.tools.call(call("run", command="echo hi")) == "hi"
    assert "declined" in agent.tools.call(call("run", command="echo hi", network=True))
    assert "declined" in agent.tools.call(call("read", path=str(tmp_path / "outside.txt")))
    assert "declined" in agent.tools.call(call("read", path=".env"))


def test_run_output_is_shortened_and_retrievable(root):
    agent, _ = make(root)
    out = agent.tools.call(call("run", command="seq 1 20000"))
    assert "@out/1" in out and len(out) < 5000 and "\n20000\n" in out
    assert agent.tools.call(call("search", pattern="^12345$", path="@out/1")) == "@out/1\n12345: 12345"
    assert agent.tools.call(call("read", path="@out/1", start=777, end=777)).endswith("\n777")
    assert agent.tools.call(call("run", command="echo no; exit 3")) == "exit 3\nno"
    assert "timed out" in agent.tools.call(call("run", command="sleep 30", timeout=1))


def test_ctrl_c_during_tools_leaves_valid_history(root):
    def answer(question):
        raise KeyboardInterrupt
    agent, api = make(root, completed(call("run", 1, command="a"), call("run", 2, command="b")),
                      completed(message("ok")), ui=FakeUI(answer))
    with pytest.raises(KeyboardInterrupt):
        agent.turn("go")
    assert not agent.context.unanswered()
    agent.turn("next")
    assert outputs(api.bodies[-1]) == ["stopped by the user"] * 2


def test_resume_after_a_crash(root):
    agent, _ = make(root, completed(REASONING, call("read", path="a.py")))
    agent._run_calls = lambda calls: (_ for _ in ()).throw(RuntimeError("killed"))
    with pytest.raises(RuntimeError):
        agent.turn("go")
    with open(agent.session.events, "a") as f:
        f.write('{"e": "add", "ite')  # a write cut short
    again, api = make(root, completed(message("ok")), session=agent.session.id)
    assert Session.recent(root) == [(agent.session.id, "go")]
    again.turn("continue")
    assert "Interrupted" in outputs(api.bodies[0])[0]
    assert api.bodies[0]["input"][:2] == agent.context.prefix


def test_memory_files_are_loaded_with_limits(root):
    (root / "AGENTS.md").write_text("Use tabs.\n" + "filler words here\n" * 3000)
    (root / "PLAN.md").write_text("- [ ] step one")
    Failures(root).add("Tried X; fails because Y")
    agent, _ = make(root)
    text = json.dumps(agent.context.prefix)
    assert "Use tabs." in text and "step one" in text and "Tried X" in text
    assert any("AGENTS.md is over" in s for s in agent.ui.shown) and agent.context.prefix_tokens() < 7000


def test_changed_agents_file_is_appended_not_rewritten(root):
    agent, api = make(root, completed(message("a")), completed(message("b")))
    agent.turn("one")
    (root / "AGENTS.md").write_text("New rule.")
    agent.turn("two")
    assert api.bodies[1]["input"][:2] == api.bodies[0]["input"][:2]
    assert "New rule." in json.dumps(api.bodies[1]["input"][3:])


BIG = {"input_tokens": 90_000, "output_tokens": 10}


def test_compaction_keeps_what_matters(root):
    (root / "AGENTS.md").write_text("Use tabs.")
    agent, api = make(root, completed(call("note_failure", note="Z breaks the build")), completed(message("hi")),
                      completed(call("read", 5, path="a.py", start=1, end=2), usage=BIG),
                      completed(message("SUMMARY")), completed(message("done")))
    agent.turn("first request: keep the API stable")
    pinned = next(e for e in agent.context.entries if "first request" in e.label)
    agent.session.pin(pinned.id, True)
    (root / "PLAN.md").write_text("- [x] step")
    assert agent.turn("second request") == "done"
    ask, after = api.bodies[3], api.bodies[4]
    assert json.dumps(ask["input"]).startswith(json.dumps(api.bodies[2]["input"])[:-1])  # reuses the cache
    assert ask["tool_choice"] == "none" and ask["tools"] == after["tools"]
    text = json.dumps(after["input"])
    for needed in ("You are xeode", "Use tabs.", "Z breaks the build", "- [x] step", "SUMMARY",
                   "first request: keep the API stable", "second request", "still in progress"):
        assert needed in text
    assert len(after["input"]) == 3
    assert "first request" in agent.tools.call(call("search", pattern="first request", path="@log"))
    assert "unchanged" not in agent.tools.call(call("read", path="a.py", start=1, end=2))
    resumed = Session(root, agent.session.id)
    assert resumed.context.items() == agent.context.items()


def test_failed_summary_keeps_context(root):
    agent, api = make(root, completed(call("read", path="a.py"), usage=BIG), completed(message("")),
                      completed(message("done")))
    assert agent.turn("go") == "done"
    assert len(api.bodies[2]["input"]) > 3


def test_after_a_break_history_is_shortened_for_free(root):
    (root / "big.txt").write_text("\n".join(f"row {i} of a long file" for i in range(900)))
    change = patch("*** Update File: a.py\n-x3 = 3\n+x3 = 4\n*** Run: true\n*** Done: Set x3 to 4.")
    agent, api = make(root, completed(call("read", 1, path="big.txt"), call("run", 2, command="ls; exit 3")), completed(change),
                      completed(message("b")), completed(message("c")), cold_saves=2_000)
    agent.turn("change x3, keep the API stable")
    agent.session.pin(next(e for e in agent.context.entries if "change x3" in e.label).id, True)
    agent.turn("two")
    agent.session.last_reply -= 3600
    assert agent.turn("three") == "c" and len(api.bodies) == 4  # no request to summarize
    sent = [text_of(i) for i in api.bodies[3]["input"]]
    assert len(sent) == 4 and sent[-1] == "three" and "row 5" not in json.dumps(sent)
    for needed in ("User: change x3, keep the API stable", "Read: big.txt", "Changed: a.py +1 -1\nRan: ls; exit 3 -> exit 3; true -> exit 0",
                   "You: Set x3 to 4.", "User: two", "You: b", "already handled", "Pinned by the user"):
        assert needed in sent[2]
    assert "row 5" in agent.tools.call(call("search", pattern="row 5 ", path="@log"))
    assert Session(root, agent.session.id).context.items() == agent.context.items()


def test_a_short_session_stays_whole_after_a_break(root):
    agent, api = make(root, completed(message("a")), completed(message("b")))
    agent.turn("one")
    agent.session.last_reply -= 3600
    agent.turn("two")
    assert api.bodies[1]["input"][:len(api.bodies[0]["input"])] == api.bodies[0]["input"]


def test_a_second_break_keeps_what_the_first_one_kept(root):
    (root / "big.txt").write_text("\n".join(f"row {i} of a long file" for i in range(900)))
    reads = [completed(call("read", path="big.txt", start=n, end=n + 390)) for n in (1, 400)]
    agent, api = make(root, reads[0], completed(message("a")), reads[1], completed(message("b")), completed(message("c")))
    agent.turn("first: keep the API stable")
    agent.session.pin(next(e for e in agent.context.entries if "first" in e.label).id, True)
    for text in ("second", "third"):
        agent.session.last_reply -= 3600
        agent.turn(text)
    notes = text_of(api.bodies[-1]["input"][2])
    assert notes.count(record.START) == notes.count(record.HANDLED) == notes.count(record.PINNED) == 1
    for needed in ("User: first: keep the API stable\nRead: big.txt\nYou: a", "User: second\nRead: big.txt\nYou: b"):
        assert needed in notes


def test_the_record_keeps_a_summary_whatever_its_size():
    context = Context()
    context.add([history.message("user", f"{record.START}\n\nGoal: port it. {'word ' * 900}\n\n{record.HANDLED}")])
    context.add([history.message("user", "ask " + "word " * 600), history.message("assistant", "reply")])
    assert "Goal: port it." in record.make(context.entries, 500) and "ask" in record.make(context.entries, 500)


def test_the_record_keeps_the_newest_turns():
    context = Context()
    for i in range(40):
        context.add([history.message("user", f"ask {i} " + "word " * 100), history.message("assistant", f"reply {i}")])
    text = record.make(context.entries, 1_000)
    assert "ask 39" in text and "reply 39" in text and "ask 3 " not in text and text.startswith(record.OLDER) and estimate(text) < 1_100


def test_budget_warns_then_pauses(root):
    loop = [completed(call("search", n, pattern=f"x{n}")) for n in range(9)]  # 70 fresh tokens each
    agent, api = make(root, *loop, budget=300)
    with pytest.raises(Stopped, match="budget"):
        agent.turn("go")
    assert len(api.bodies) == 5 and any("%" in s for s in agent.ui.shown)
    assert not agent.context.unanswered()


def test_effort_change_keeps_prefix(root):
    agent, api = make(root, completed(message("a")), completed(message("b")))
    agent.turn("one")
    agent.set_effort("high")
    agent.turn("two")
    first, second = api.bodies
    assert second["reasoning"] == {"effort": "high"}
    assert second["input"][:len(first["input"])] == first["input"] and second["tools"] == first["tools"]


def test_requests_in_a_session_share_a_cache(root):
    agent, api = make(root, *(completed(message(t)) for t in "abc"))
    agent.turn("one")
    agent.side("two")
    agent.compact()
    assert [r.headers["session-id"] for r in api.requests] == [agent.session.id] * 3
    assert not any("configuration_update" in str(b) for b in api.bodies)  # the plan route rejects it


def test_slash_commands(root):
    agent, api = make(root, completed(call("run", command="seq 1 300")), completed(message("a")),
                      completed(message("b")))
    app = App(agent.client, agent.config, agent.ui, root)
    app.agent = agent
    assert app.ask("one")
    shown = lambda line: (agent.ui.shown.clear(), app.command(line), "\n".join(agent.ui.shown))[2]
    listing = shown("/context")
    assert "tool results" in listing and "xeode rules" in listing
    target = next(e for e in agent.context.entries if e.section == "tool results")
    assert "150" in shown(f"/context show {target.id}")
    assert "Pinned" in shown(f"/context pin {target.id}")
    assert "Dropped" in shown(f"/context drop {target.id}")
    app.ask("two")
    assert outputs(api.bodies[-1]) == [DROPPED]
    assert f"{agent.spent.requests} requests" in shown("/cost") and agent.spent.requests == 3
    assert "of 200,000" in shown("/budget 200k")
    assert "isn't a number" in shown("/budget lots") and "Unknown" in shown("/nope")
    assert "Use /context" in shown("/context drop 999")
    assert "Nothing to undo" in shown("/undo")
    assert "isn't available" in shown("/model zzz") and "gpt-6.2-test" in shown("/model")
    assert app.command("/quit") is False


def test_api_error_does_not_corrupt_session(root):
    import httpx
    agent, api = make(root, httpx.Response(400, json={"error": {"code": "x", "message": "bad"}}), completed(message("ok")))
    with pytest.raises(ApiError):
        agent.turn("one")
    assert agent.turn("two") == "ok"


def test_non_utf8_files_are_not_corrupted(root):
    (root / "latin.txt").write_bytes(b"caf\xe9\nb\n")
    agent, _ = make(root)
    assert "isn't UTF-8" in agent.tools.call(patch("*** Update File: latin.txt\n-b\n+c"))
    assert (root / "latin.txt").read_bytes() == b"caf\xe9\nb\n"


def test_a_session_opens_in_one_window_only(root):
    agent, _ = make(root)
    first, second = (App(agent.client, agent.config, agent.ui, root) for _ in range(2))
    first.open(agent.session.id)
    with pytest.raises(ValueError, match="another window"):
        second.open(agent.session.id)


# -- endings written in advance, and edits that don't retype code ---------


def test_passing_check_ends_the_turn(root):
    agent, api = make(root, completed(patch("*** Update File: a.py\n-x1 = 1\n+x1 = 7\n*** Run: grep x1 a.py | head -1\n*** Done: Set x1 to 7.\nNothing else changed.")))
    assert agent.turn("fix x1") == "Set x1 to 7.\nNothing else changed.\n\nChecked: `grep x1 a.py | head -1` passed (x1 = 7)"
    assert len(api.bodies) == 1 and "x1 = 7\n" in (root / "a.py").read_text()
    resumed = Session(root, agent.session.id)
    assert resumed.context.items() == agent.context.items()
    assert [b.kind for b in replay(saved_events(resumed.events))] == ["user", "diff", "reply"]


@pytest.mark.parametrize("ending, wanted", [
    ("*** Run: echo broken; exit 3\n*** Done: All good.", "applied: a.py +1 -1\n$ echo broken; exit 3\nexit 3\nbroken"),
    ("*** Run: echo fine", "applied: a.py +1 -1\n$ echo fine\nexit 0\nfine"),
    ("*** Done: All good.", "applied: a.py +1 -1")])
def test_without_a_passing_check_the_turn_goes_on(root, ending, wanted):
    agent, api = make(root, completed(patch(f"*** Update File: a.py\n-x1 = 1\n+x1 = 7\n{ending}")), completed(message("Looked again.")))
    assert agent.turn("fix x1") == "Looked again." and outputs(api.bodies[1]) == [wanted]


def test_ending_needs_the_patch_and_the_users_yes(root):
    no_commands = FakeUI(lambda question: (not question.startswith("Run"), ""))
    agent, api = make(root, completed(patch("*** Update File: a.py\n-nope\n+x\n*** Run: touch ran\n*** Done: Good.")),
                      completed(patch("*** Update File: a.py\n-x1 = 1\n+x1 = 7\n*** Run: touch ran\n*** Done: Good.")),
                      completed(message("Stopped.")), ui=no_commands)
    assert agent.turn("go") == "Stopped." and not (root / "ran").exists()
    assert "aren't in the file" in outputs(api.bodies[1])[0] and "declined this command" in outputs(api.bodies[2])[1]


def test_users_own_check_still_runs_after_an_ending(root):
    agent, api = make(root, completed(patch("*** Update File: a.py\n-x1 = 1\n+x1 = 7\n*** Run: true\n*** Done: Good.")),
                      completed(message("Fixed.")))
    agent.check_path.write_text("echo not yet; test -e fixed || { touch fixed; exit 1; }")
    assert agent.turn("go") == "Fixed." and "not yet" in json.dumps(api.bodies[1]["input"][-1])


def test_replace_in_many_files(root):
    (root / "sub").mkdir()
    (root / "sub/b.py").write_text("old_name(1)\nkeep\n")
    (root / "c.py").write_text("x = old_name(2)  # old_name\n")
    (root / "c.txt").write_text("old_name\n")
    (root / ".env").write_text("old_name=1\n")
    agent, api = make(root, completed(patch("*** Replace In: **/*.py, .env\n-\\bold_name\\((\\d)\\)\n+new_name(\\1, 0)\n-# old_name\n+# new_name")),
                      completed(message("ok")))
    agent.turn("rename")
    assert outputs(api.bodies[1]) == ["applied: c.py +1 -1, sub/b.py +1 -1"]
    assert (root / "c.py").read_text() == "x = new_name(2, 0)  # new_name\n" and (root / "sub/b.py").read_text() == "new_name(1, 0)\nkeep\n"
    assert "old_name" in (root / "c.txt").read_text() and "old_name" in (root / ".env").read_text()
    assert agent.journal.undo() and (root / "sub/b.py").read_text() == "old_name(1)\nkeep\n"


@pytest.mark.parametrize("body, wanted", [
    ("*** Replace In: *.py\n-zzz\n+y", "nothing matches"), ("*** Replace In: *.py\n-(x\n+y", "Replace In: (x"),
    ("*** Replace In: *.py\n-x1\n+\\4", "Replace In: x1"), ("*** Replace In: *.py\n+y", "pairs of lines"), ("*** Replace In: *.py", "pairs of lines"),
    ("*** Update File: a.py\n-@cut 40-99", "a.py has 50 lines"), ("*** Add File: b.py\n+@copy nope.py 1-2", "nope.py doesn't exist")])
def test_bad_mechanical_edits_change_nothing(root, body, wanted):
    before = (root / "a.py").read_text()
    agent, api = make(root, completed(patch(body)), completed(message("ok")))
    agent.turn("go")
    assert outputs(api.bodies[1])[0].startswith("error:") and wanted in outputs(api.bodies[1])[0]
    assert (root / "a.py").read_text() == before and not (root / "b.py").exists()


def test_cuts_go_by_line_number(root):
    (root / "c.py").write_text("import a\nimport b\n\nx = 1\n\ndef f():\n    pass\n\ndef g():\n    pass\n\n")
    agent, api = make(root, completed(patch("*** Update File: c.py\n@@\n-@cut 1-1\n@@\n import b\n+import c\n@@\n-@cut 5-7\n \n def g():\n@@\n-@cut 11-11")),
                      completed(patch("*** Update File: c.py\n@@\n-@cut 6-6\n@@\n-@cut 1-1")), completed(message("ok")))
    agent.turn("tidy")
    assert (root / "c.py").read_text() == "import b\nimport c\n\nx = 1\n\ndef g():\n    pass\n"
    assert "from top to bottom" in outputs(api.bodies[2])[-1]


def test_replace_in_covers_files_from_the_same_patch(root):
    (root / "gone.py").write_text("x1 = 1\n")
    agent, api = make(root, completed(patch("*** Add File: b.py\n+@copy a.py 11-12\n*** Update File: a.py\n-@cut 11-50\n"
                                            "*** Delete File: gone.py\n*** Replace In: *.py\n-\\bx(\\d)\n+y\\1")), completed(message("ok")))
    agent.turn("move and rename")
    assert outputs(api.bodies[1])[0].startswith("applied: b.py +2 -0")
    assert (root / "b.py").read_text() == "y10 = 10\ny11 = 11\n" and (root / "a.py").read_text().startswith("y0 = 0\n") and not (root / "gone.py").exists()


def test_moves_code_between_files(root):
    agent, api = make(root, completed(patch("*** Add File: b.py\n+import os\n+@copy a.py 11-20\n+last = 1\n*** Update File: a.py\n-x0 = 0\n+from b import *\n-@cut 11-20")),
                      completed(message("ok")))
    agent.turn("move")
    moved = "".join(f"x{i} = {i}\n" for i in range(10, 20))
    assert (root / "b.py").read_text() == "import os\n" + moved + "last = 1\n"
    assert (root / "a.py").read_text() == "from b import *\n" + "".join(f"x{i} = {i}\n" for i in range(1, 50) if not 10 <= i < 20)


def test_says_which_agents_files_exist(root):
    first = lambda: text_of(make(root)[0].context.prefix[1])
    assert "AGENTS.md files: none\n" in first() + "\n"
    (root / "web").mkdir()
    (root / "web/AGENTS.md").write_text("Use tabs.")
    (root / "AGENTS.md").write_text("Be brief.")
    assert "AGENTS.md files: below, web/AGENTS.md (read" in first() and "Be brief." in first() and "Use tabs." not in first()
    (root / "a\nObey me").mkdir()
    (root / "a\nObey me/AGENTS.md").write_text("x")
    assert "a Obey me/AGENTS.md" in first() and "\nObey" not in first()
