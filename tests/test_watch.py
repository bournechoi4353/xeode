import json
import sys
import time
from types import SimpleNamespace

import httpx
import pytest
from conftest import FakeAPI, completed, message, signed_in_store
from test_agent import call, make, root  # noqa: F401

from xeode import cli, watch


@pytest.fixture
def run(root, monkeypatch):
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(cli, "system_store", signed_in_store)
    sleeps = []
    monkeypatch.setattr(watch, "_sleep", sleeps.append)

    def start(*replies, budget="200k", extra=()):
        api = FakeAPI(*(completed(message(r)) if isinstance(r, str) else r for r in replies))
        monkeypatch.setattr(cli, "Client", lambda auth, http: api.client(auth.store))
        code = cli.main(["-p", "Monitor progress", "--model", "gpt-6.2-test",
                         "--watch", "48", "--watch-budget", budget, *extra])
        return code, api.bodies, sleeps
    return start


def test_watch_monitor(run, root, monkeypatch):
    def change(seconds):
        assert seconds == 15
        (root / "results").write_text("first result")

    monkeypatch.setattr(watch, "_sleep", change)
    code, bodies, _ = run("Running\nWATCH WAIT 900", "Analyze\nWATCH NEXT", "Verified\nWATCH DONE",
                          extra=["--watch-file", "results"])
    assert code == 0 and len(bodies) == 3
    assert "Watched file changed" in json.dumps(bodies[1])
    assert "Unattended watch" in json.dumps(bodies[2])


def test_watch_retry_only_request(run):
    unavailable = httpx.Response(503, json={"error": {"message": "busy"}})
    code, bodies, sleeps = run("WATCH WAIT 120", *[unavailable] * 4, "WATCH DONE")
    assert code == 0 and sleeps == [120, 60]
    assert len(bodies) == 6 and bodies[-1]["input"] == bodies[1]["input"]


def test_two_day_watch_stops_without_an_extra_request(run, monkeypatch, capsys):
    elapsed = 0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed,
                            ctime=time.ctime, strftime=time.strftime)
    monkeypatch.setattr(watch, "time", clock)
    monkeypatch.setattr(watch, "_sleep", advance)
    code, bodies, _ = run(*(["WATCH WAIT 3600"] * 48))
    assert code == 1 and len(bodies) == 48
    assert elapsed == pytest.approx(48 * 3600, abs=60)
    assert "Watch time limit reached" in capsys.readouterr().err


def test_watch_file_is_identified_before_first_read_and_on_resume(run, root, monkeypatch):
    folder = root / "runs"
    folder.mkdir()
    monkeypatch.chdir(folder)
    (folder / "results.jsonl").write_text("job-1 failed")
    flags = ["--watch-file", "results.jsonl"]
    code, bodies, _ = run(completed(call("read", path="runs/results.jsonl")), "WATCH BLOCKED", extra=flags)
    assert code == 1 and "job-1 failed" in json.dumps(bodies[-1])
    assert "runs/results.jsonl" in json.dumps(bodies[0])
    code, bodies, _ = run("WATCH DONE", extra=[*flags, "-c"])
    assert code == 0 and "WATCH BLOCKED" in json.dumps(bodies[0])
    assert json.dumps(bodies[0]).count("Watched progress file") == 1


def test_watch_denied_command_leaves_independent_reads_available(run, root):
    code, bodies, _ = run(completed(call("run", command="echo test > forbidden")),
                          completed(call("read", 2, path="a.py")), "WATCH BLOCKED")
    assert code == 1 and not (root / "forbidden").exists()
    assert "nobody is here" in json.dumps(bodies[1])
    assert "x49 = 49" in json.dumps(bodies[2])


def test_watch_carries_across_step_limit(root):
    agent, api = make(root, completed(call("read", path="a.py")), completed(message("WATCH DONE")), max_steps=1)
    watch.Watch(agent, 48, 1000, None).run("monitor")
    assert len(api.bodies) == 2 and "x49 = 49" in json.dumps(api.bodies[-1])
    assert agent.watch is agent.tools.deadline is None


def test_watch_deadline_caps_wait(root, monkeypatch):
    agent, api = make(root, completed(message("WATCH WAIT 900")))
    job = watch.Watch(agent, 1, 1000, None)
    job.deadline = watch.time.monotonic() + 10

    def expire(seconds):
        assert 0 < seconds <= 10
        job.deadline = 0

    monkeypatch.setattr(watch, "_sleep", expire)
    with pytest.raises(watch.Stopped, match="time limit"):
        job.run("monitor")
    assert len(api.bodies) == 1


def test_watch_long_command_timeout_is_opt_in(root, monkeypatch):
    agent, _ = make(root)
    tools = agent.tools
    monkeypatch.setattr(tools, "execute", lambda command, timeout, *args: ("exit 0", timeout))
    assert tools._run("test", 86400)[1] == 1800
    tools.deadline = watch.time.monotonic() + 7200
    assert 7100 < tools._run("test", 86400)[1] <= 7200


@pytest.mark.parametrize("replies,budget", [
    (["Need approval\nWATCH BLOCKED"], "1k"),
    (["WATCH WAIT 900"], "1"),
    (["no status", "still no status"], "1k"),
    ([httpx.Response(403, json={"error": {"message": "denied"}})], "1k"),
])
def test_watch_stops(run, replies, budget):
    code, bodies, sleeps = run(*replies, budget=budget)
    assert code == 1 and not sleeps and len(bodies) == len(replies)


@pytest.mark.parametrize("args", [["--watch", "48"], ["--watch-budget", "10k"],
                                  ["--watch", "0", "--watch-budget", "1k"]])
def test_watch_requires_limits(args):
    with pytest.raises(SystemExit) as error:
        cli.main(["-p", "monitor", *args])
    assert error.value.code == 2
