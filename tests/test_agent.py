import json
import subprocess
import tempfile
from pathlib import Path

import pytest
from conftest import PYTHON, FakeAPI, completed, contained, link, mac, message

from xeode import record, sandbox
from xeode.agent import Agent, Stopped
from xeode.api import ApiError
from xeode.cli import App
from xeode.config import WINDOWS, Config, is_link
from xeode import context as history
from xeode.context import CALLS, DROPPED, Context, text_of
from xeode.output import estimate
from xeode.prompts import RULES, SMALL_RULES, TOOLS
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


def test_a_bug_in_a_tool_does_not_end_the_work(root, monkeypatch, xeode_home):
    def broken(self, **_):
        raise KeyError("eyJ" + "x" * 60)
    monkeypatch.setattr("xeode.tools.Toolbox.search", broken)
    agent, api = make(root, completed(call("search", pattern="x")), completed(message("Done.")))
    assert agent.turn("go") == "Done."
    assert outputs(api.bodies[-1]) == ["error: search failed because of a bug in xeode (KeyError); try it another way"]
    log = xeode_home / "errors.log"
    assert "test_agent.py" in log.read_text() and "KeyError: '[hidden]'" in log.read_text() and (WINDOWS or log.stat().st_mode & 0o777 == 0o600)
    assert "That was a bug in xeode" in "".join(agent.ui.shown) and str(log) in "".join(agent.ui.shown)


def test_a_bug_in_a_turn_leaves_the_app_running(root, monkeypatch):
    agent, _ = make(root)
    app = App(agent.client, agent.config, agent.ui, root)
    app.agent = agent
    monkeypatch.setattr(agent, "turn", lambda text: {}["gone"])
    monkeypatch.setattr(app, "do_cost", lambda rest: {}["gone"])
    assert not app.work("go") and app.command("/cost")
    assert sum("a bug in xeode, not in your project (KeyError: 'gone')" in line for line in agent.ui.shown) == 2


def test_fixes_a_file_end_to_end(root):
    agent, api = make(
        root, completed(REASONING, call("read", path="a.py", start=1, end=3)),
        completed(patch("*** Update File: a.py\n x0 = 0\n-x1 = 1\n+x1 = 100")),
        completed(call("run", 2, command=f"{PYTHON} -c 'import a; print(a.x1)' 2>&1 | tail -1")),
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
    link(root / "link", tmp_path / "outside")
    if "filelink" in body:
        link(root / "filelink", tmp_path / "outside/f")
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
    said = agent.tools.call(patch("*** Add File: new\n+x"))
    assert "said: use b.py. If they ask for it again later, do it" in said  # or a small model never would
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
    said = agent.tools.call(call("run", command="echo hi", network=True))
    assert "without network=true" in said and "declined" not in said  # or the model would drop the whole job
    assert "declined" in agent.tools.call(call("read", path=str(tmp_path / "outside.txt")))
    said = agent.tools.call(call("read", path=".env"))
    assert "declined" in said and "ask for it again" not in said  # nobody is here who could


def test_run_output_is_shortened_and_retrievable(root):
    agent, _ = make(root)
    out = agent.tools.call(call("run", command="seq 1 20000"))
    assert "@out/1" in out and len(out) < 5000 and "\n20000\n" in out
    assert agent.tools.call(call("search", pattern="^12345$", path="@out/1")) == "@out/1\n12345: 12345"
    assert agent.tools.call(call("read", path="@out/1", start=777, end=777)).endswith("\n777")
    assert agent.tools.call(call("run", command="echo no; exit 3")) == "exit 3\nno"
    assert "timed out" in agent.tools.call(call("run", command="sleep 30", timeout=1))


@mac
def test_a_refused_write_to_tmp_says_what_to_do(root):
    agent, _ = make(root)
    for command in ("python3 -c \"open('/tmp/xeode-test-file', 'w')\"; true", "mkdir /private/tmp/xeode-test-file", "echo x > /tmp/$USER-test-file"):
        assert agent.tools.call(call("run", command=command)).endswith("in place of /tmp")
    assert not Path("/tmp/xeode-test-file").exists()
    for command in ("echo x > $TMPDIR/file && cat $TMPDIR/file", "ls /tmp/nothing-here", "echo 'Operation not permitted'"):
        assert "in place of /tmp" not in agent.tools.call(call("run", command=command))


@contained
def test_scripts_for_tmp_go_to_the_chats_own_folder(root):
    agent, _ = make(root)
    run = lambda command: agent.tools.call(call("run", command=command))
    script = "cat > /tmp/xeode-test.py <<'PY'\nprint(open(__file__).read().count('/tmp/xeode-test.py'))\nPY\n" + f"{PYTHON} /tmp/xeode-test.py"
    assert run(script) == "1\nxeode: /tmp is closed, so $TMPDIR was used in its place"  # the script itself stays as it was
    assert run("wc -l < /tmp/xeode-test.py").split()[0] == "1"  # also in a later command
    assert (agent.session.tmp / "xeode-test.py").exists() and not Path("/tmp/xeode-test.py").exists()
    assert agent.ui.asked[0].startswith('Run: cat > "$TMPDIR"/xeode-test.py')  # the user sees what really runs
    if WINDOWS:  # where /tmp goes away with each command
        return
    agent, _ = make(root, completed(call("run", command="echo x > /tmp/xeode-test.txt")), completed(message("It can't be written there.")))
    agent.turn("write x to /tmp/xeode-test.txt")
    assert "in place of /tmp" in agent.session.context.entries[2].item["output"] and not (agent.session.tmp / "xeode-test.txt").exists()
    with tempfile.TemporaryDirectory(dir="/tmp") as there:  # a folder the user has in /tmp is no wish for more of them
        agent, _ = make(root, completed(call("run", command="echo x > /tmp/xeode-test.txt")), completed(message("Done.")))
        agent.turn(f"Use the Python in {there}/bin")
        assert (agent.session.tmp / "xeode-test.txt").exists()


@contained
def test_a_link_in_place_of_the_chats_folder_goes(root, tmp_path):
    agent, _ = make(root)
    (tmp_path / "elsewhere").mkdir()
    agent.session.tmp.rmdir()
    link(agent.session.tmp, tmp_path / "elsewhere")
    assert agent.tools.call(call("run", command="echo x > $TMPDIR/file; cat $TMPDIR/file")) == "x"
    assert not is_link(agent.session.tmp) and not list((tmp_path / "elsewhere").iterdir())


@pytest.mark.parametrize("where", ["proj/.xeode", "proj", "."])
def test_xeodes_own_files_are_off_limits(root, tmp_path, monkeypatch, where):
    own = tmp_path / where
    monkeypatch.setenv("XEODE_HOME", str(own))
    agent, _ = make(root)
    file = root / ".xeode/mcp.json"
    file.parent.mkdir(exist_ok=True)
    file.write_text("{}")
    if where != ".":  # else the project itself is in there
        assert "off limits" in agent.tools.call(call("read", path=str(own)))
    if where == "proj/.xeode" and (other := root / ".XEODE" / file.name).exists():  # most disks of Macs and PCs don't mind the case of a name
        assert "off limits" in agent.tools.call(call("read", path=str(other)))
    for said in (agent.tools.call(call("read", path=str(file))), agent.tools.call(patch(f"*** Update File: {file}\n@@\n-{{}}\n+{{1}}"))):
        assert "xeode's own files are off limits" in said
    assert file.read_text() == "{}" and not agent.ui.asked


def test_what_the_user_wants_in_tmp():
    assert all(map(sandbox.wants_tmp, ("Save it in /tmp.", "look at /tmp", "in /tmp/ please", "write /tmp/xq_a.csv, then stop", "to /private/tmp/xq_a.")))
    with tempfile.NamedTemporaryFile(dir=None if WINDOWS else "/tmp") as file:
        assert not any(map(sandbox.wants_tmp, (f"read {file.name}", "clear src/tmp/a", "/var/tmp/xq_a", "./tmp/xq_a", "/tmpfiles/a", "")))


def test_only_the_shells_own_files_in_tmp_move(tmp_path):
    same = lambda *scripts: all(sandbox.scratch(s, tmp_path) == s for s in scripts)
    assert sandbox.scratch("x 2>/tmp/xq_a >>'/tmp/xq_b' && y /tmp/xq_a --to=/private/tmp/xq_b", tmp_path) == \
        'x 2>"$TMPDIR"/xq_a >>"$TMPDIR"/xq_b && y "$TMPDIR"/xq_a --to="$TMPDIR"/xq_b'
    assert sandbox.scratch("cat <<-A <<'B' > /tmp/xq_a\n\tA > /tmp/xq_b\n\tA\n> /tmp/xq_c\nB\ncat /tmp/xq_a", tmp_path) == \
        "cat <<-A <<'B' > \"$TMPDIR\"/xq_a\n\tA > /tmp/xq_b\n\tA\n> /tmp/xq_c\nB\ncat \"$TMPDIR\"/xq_a"
    assert same("cat > a.sh <<E\nx > /tmp/xq_a\nE\ncat /tmp/xq_a", "echo 'x > /tmp/xq_a' >> README.md", 'echo "x > /tmp/xq_a"',
                "docker exec app cat /tmp/xq_a", "x > /tmp/xq_a/b", "x > /tmp/$A", 'x > "$HOME"/tmp/xq_a')
    (tmp_path / "xq_a").touch()  # by an earlier command
    assert sandbox.scratch("python3 /tmp/xq_a", tmp_path) == 'python3 "$TMPDIR"/xq_a'
    assert sandbox.scratch("x > /tmp/xq-$$.log 2>&1; tail /tmp/xq-$$.log", tmp_path) == 'x > "$TMPDIR"/xq-$$.log 2>&1; tail "$TMPDIR"/xq-$$.log'
    assert sandbox.scratch("x > /tmp/xq_a", tmp_path, ["/tmp"]) == "x > /tmp/xq_a"  # the user opened it
    if not WINDOWS:
        with tempfile.NamedTemporaryFile(dir="/tmp") as file:  # somebody's
            assert same(f"x > {file.name}")


def new_file(name, done, n=1):
    return patch(f"*** Add File: {name}\n+x = 1\n*** Run: true\n*** Done: {done}", n)


def test_unfinished_work_goes_on(root, monkeypatch):
    agent, api = make(root, completed(new_file("b.py", "Added a partial parser. Sets are not implemented.")),
                      completed(new_file("c.py", "Added sets. It doesn't yet fully support ranges.", 2)), completed(new_file("d.py", "Added ranges.", 3)))
    assert agent.turn("Write a parser").startswith("Added ranges.")
    assert [json.dumps(b["input"][-1]).count("By your own words") for b in api.bodies] == [0, 1, 1]
    for gave_up in ("I couldn't complete the parser.", "I can’t write and check all of this in one response. I haven’t made any changes.",
                    "I can’t honestly claim that this would be right. The project remains unchanged.",
                    "I couldn't complete the parser. The sandbox denied access to /tmp/edit.py, so no files were changed."):
        agent, api = make(root, *[completed(REASONING, message(gave_up)) for _ in range(4)])
        assert agent.turn("Write a parser") == gave_up and len(api.bodies) == 4  # it isn't asked forever
        said = [[text_of(i) for i in body["input"] if i["role"] == "developer"][-2:] for body in api.bodies]
        assert "one file per step" in said[1][-1] and "the next missing part" in said[2][-1] and said[2] == said[3]
        for body in api.bodies[1:]:  # the answer is out of the conversation, or the model would repeat it
            assert body["input"][-1]["role"] == "developer"
            assert gave_up not in json.dumps(body["input"], ensure_ascii=False) and "reasoning" not in {i["type"] for i in body["input"]}
        assert gave_up in agent.session.transcript.read_text(encoding="utf-8")
    part = lambda n: completed(new_file(f"part{n}.py", "Added a part. The parser is still incomplete.", n))
    agent, api = make(root, *map(part, range(5)))
    agent.turn("Write a parser")
    assert len(api.bodies) == 5 and "still missing" in agent.ui.shown[-1]  # not forever, and then the user hears about it
    agent, api = make(root, completed(new_file("small.py", "It is incomplete.")), completed(new_file("large.py", "It is still incomplete.", 2), usage={
        "input_tokens": 100, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 7_990, "output_tokens_details": {"reasoning_tokens": 0}}))
    agent.turn("Write a parser")
    assert len(api.bodies) == 2 and "still missing" in agent.ui.shown[-1]  # a turn that has written a lot isn't asked
    for number, (said, asked) in enumerate({"It is **not yet a drop-in replacement** for `re`.": True, "Groups and lookarounds are still missing.": True,
                                            "The parser is still not fully YAML 1.2 compliant.": True, "It returns None if any parts are missing.": False,
                                            "Symlinks are unsupported.": False}.items(), 20):
        agent, api = make(root, completed(new_file(f"part{number}.py", f"Added a part. {said}")), completed(message("All of it works.")))
        agent.turn("Write a parser")
        assert len(api.bodies) == 1 + asked and not any("still missing. Say" in text for text in agent.ui.shown)
    monkeypatch.setattr("xeode.agent.LEFT_OUT_MOST", 8)
    no = "I can't complete the parser in this response."
    refusals = lambda n: [completed(message(no)) for _ in range(n)]
    agent, api = make(root, part(10), *refusals(3), part(11), *refusals(4))
    assert agent.turn("Write a parser") == no and len(api.bodies) == 9  # only answers in a row that bring nothing end it
    assert no not in json.dumps(api.bodies[-1]["input"]) and (root / "part11.py").exists()


def test_small_models_get_rules_of_their_own(root, tmp_path):
    empty = tmp_path / "empty"
    (empty / ".git").mkdir(parents=True)
    said = {}
    for folder in (root, empty):
        for model in ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"):
            agent = Agent(FakeAPI().client(), Config(model=model), Session(folder), FakeUI())
            rules, notes = [text_of(item) for item in agent.context.prefix]
            said[folder, model] = rules == SMALL_RULES, rules == RULES, "no files yet" in notes
    for (folder, model), found in said.items():
        small = "terra" in model or "luna" in model
        assert found == (small, not small, small and folder == empty), model
    assert Agent(FakeAPI().client(), Config(model="gpt-6.1-terra", small_models=[]), Session(root), FakeUI()).rules == RULES


def test_small_models_give_commands_as_plain_text(root):
    plain = lambda text, n=1: {"type": "custom_tool_call", "id": f"ct{n}", "call_id": f"c{n}", "namespace": "code", "name": "run", "input": text}
    code = 'print("a\\tb")\n'
    agent, api = make(root, completed(plain(f"cat > new.py <<'EOF'\n{code}EOF\n{PYTHON} new.py")), completed(plain("# network=true timeout=7\n# hello\necho hi", 2)),
                      completed(plain('{"command": "echo json", "timeout": 5}', 3)), completed(plain("# timeout: 1s\nsleep 5", 4)), completed(plain("#!/bin/sh\necho $((1 + 1))", 5)),
                      completed(message("Done.")), ui=FakeUI((True, "")))
    agent.set_model("gpt-6.1-terra")
    agent.turn("Go")
    assert (root / "new.py").read_text() == code
    said = outputs(api.bodies[-1])
    assert said[0] == "a\tb" and said[1:3] == ["hi", "json"] and "timed out after 1s" in said[3] and said[4] == "2"
    assert "WITH NETWORK ACCESS" in agent.ui.asked[1] and agent.ui.asked[1].endswith(": # hello\necho hi") and "NETWORK" not in "".join(agent.ui.asked[2:])
    kinds = {tool["name"]: tool["type"] for body in api.bodies for tool in body["tools"][0]["tools"]}
    assert kinds["run"] == kinds["patch"] == "custom" and kinds["read"] == "function"
    shown = replay(saved_events(agent.session.events))
    assert [row.split("\n")[0] for block in shown if block.kind == "steps" for row in block.rows][1:3] == ["Run: # hello echo hi", "Run: echo json"]
    assert not [block for block in shown if block.kind == "diff"]
    assert f"{PYTHON} new.py -> exit 0" in record.make(agent.context.entries, 4_000)
    agent.set_model("gpt-6.2-sol")
    assert agent.offered == TOOLS and agent.tools.call(plain("echo old")) == "old"  # what came before stays valid


def test_another_model_can_bring_other_rules(root):
    agent, api = make(root, completed(message("one")), completed(message("two")), completed(message("three")))
    agent.turn("first")
    agent.set_model("gpt-6.1-terra")
    agent.turn("second")
    again = Agent(api.client(), Config(), Session(root, agent.session.id), FakeUI())  # as after a restart
    again.set_model("gpt-6.2-sol")
    again.turn("third")
    big, small, back = [body["input"] for body in api.bodies]
    assert [text_of(start[0]) for start in (big, small, back)] == [RULES, SMALL_RULES, RULES]
    assert small[1:len(big)] == big[1:] and back[1:len(small)] == small[1:]  # nothing else changes


def test_a_shortcoming_in_an_answer_starts_no_work(root):
    agent, api = make(root, completed(message("The parser is incomplete: it does not support sets.")))
    agent.turn("Does the parser know sets?")
    assert len(api.bodies) == 1
    agent, api = make(root, completed(message("No, I can't build all of that in one response. I'd start with the parser.")))
    agent.turn("Could you build a whole browser in one go?")
    assert len(api.bodies) == 1
    agent, api = make(root, completed(new_file("b.py", "x")), completed(message("You declined, so I couldn't complete the parser.")), ui=FakeUI((False, "")))
    agent.turn("Write a parser")
    assert len(api.bodies) == 2 and not (root / "b.py").exists()


def test_a_reason_from_outside_starts_no_work(root):
    for reason in ("I couldn't complete the push: GitHub wants a login. No files were changed.", "I can't finish this without your credentials.",
                   "I was unable to build the app, because Xcode isn't installed.", "I couldn't complete the change: config.yml doesn't exist.",
                   "I couldn't reproduce the crash, so no files were changed.", "I can't finish this alone. Which of the two formats do you want?"):
        agent, api = make(root, completed(message(reason)))
        assert agent.turn("Push it") == reason and len(api.bodies) == 1
    agent, api = make(root, completed(new_file("b.py", "Added b.py. The upload didn't complete, because the network is blocked.")))
    agent.turn("Write b.py and upload it")
    assert len(api.bodies) == 1


def test_code_that_a_command_shows_is_hardly_cut(root):
    code = "\n".join(f"def function_{i}(): return {i}" for i in range(900))
    (root / "a.py").write_text(code)
    agent, _ = make(root)
    assert agent.tools.call(call("run", command="cat a.py")) == code
    said = agent.tools.call(call("run", command=f"cat a.py; true; {PYTHON} -c 'print(1)'"))  # does more than show it
    assert "left out" in said and estimate(said) < 1_100 and said.endswith("[full output: read @out/1, 900 lines]")
    said = agent.tools.call(call("run", command="cat a.py a.py a.py a.py"))
    assert "left out" in said and 9_000 < estimate(said) < 10_100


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


@pytest.mark.parametrize("status, said", [("exit 0", "pytest | tail -> exit 0\nYou: Fixed."), ("exit 1", "pytest | tail -> exit 1"), ("exit 0, but tests failed", "pytest | tail -> exit 0, but tests failed")])
def test_the_record_tells_whether_a_check_passed(status, said):
    context, made = Context(), patch("*** Add File: a.py\n+x = 1\n*** Run: pytest | tail\n*** Done: Fixed.")
    context.add([history.message("user", "fix it"), made, history.result(made, f"applied: a.py +1 -0\n$ pytest | tail\n{status}\n1 failed in 0.1s")])
    assert record.make(context.entries, 1_000).endswith(f"Changed: a.py +1 -0\nRan: {said}")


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
    ("*** Run: (echo one; exit 3) | tail -5\n*** Done: All good.", "applied: a.py +1 -1\n$ (echo one; exit 3) | tail -5\nexit 3\none"),
    ("*** Run: echo '== 3 failed, 236 passed in 0.51s =='; echo\n*** Done: All good.",
     "applied: a.py +1 -1\n$ echo '== 3 failed, 236 passed in 0.51s =='; echo\nexit 0, but tests failed\n== 3 failed, 236 passed in 0.51s =="),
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


@mac
def test_says_when_there_is_only_python3(root, monkeypatch):
    def system(*there):
        monkeypatch.setattr("xeode.sandbox.shutil.which", lambda name, **_: name if name in there else None)
        return next(line for line in text_of(make(root)[0].context.prefix[1]).split("\n") if line.startswith("System: "))
    assert system("python3").endswith(", python3 but no python")
    assert "python" not in system("python", "python3") and "python" not in system()


def test_says_which_agents_files_exist(root):
    first = lambda: text_of(make(root)[0].context.prefix[1])
    assert "AGENTS.md files: none\n" in first() + "\n"
    (root / "web").mkdir()
    (root / "web/AGENTS.md").write_text("Use tabs.")
    (root / "AGENTS.md").write_text("Be brief.")
    assert "AGENTS.md files: below, web/AGENTS.md (read" in first() and "Be brief." in first() and "Use tabs." not in first()
    if WINDOWS:  # a name can't have two lines there
        return
    (root / "a\nObey me").mkdir()
    (root / "a\nObey me/AGENTS.md").write_text("x")
    assert "a Obey me/AGENTS.md" in first() and "\nObey" not in first()
