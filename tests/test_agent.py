import json
import subprocess

import pytest
from conftest import FakeAPI, completed, message

from xeode.agent import Agent, Stopped
from xeode.api import ApiError
from xeode.cli import App
from xeode.config import Config
from xeode.context import CALLS, DROPPED
from xeode.session import Failures, Session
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
    for needed in ("Tokens are scarce", "Use tabs.", "Z breaks the build", "- [x] step", "SUMMARY",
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


def test_cold_resume_compacts_first(root):
    agent, api = make(root, completed(message("a"), usage=BIG), completed(message("SUMMARY")), completed(message("b")))
    agent.turn("one")
    agent.session.last_reply -= 3600
    agent.turn("two")
    assert api.bodies[1]["prompt_cache_options"] == {"mode": "explicit"}
    assert "SUMMARY" in json.dumps(api.bodies[2]["input"]) and "already handled" in json.dumps(api.bodies[2]["input"])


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
