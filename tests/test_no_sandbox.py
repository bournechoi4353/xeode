from xeode import cli, prompts, windows
from xeode.config import Config
from xeode.context import text_of
from xeode.ui import Terminal
from test_agent import call, make, root


def test_host_commands_and_checks(root, tmp_path, monkeypatch):
    ui = Terminal(auto=True, interactive=False)
    ui.no_sandbox = True
    agent, _ = make(root, ui=ui)
    monkeypatch.setenv("XEODE_TEST_SECRET", "inherited")
    outside = tmp_path / "outside"
    for network in (False, True):
        assert agent.tools.call(call("run", command='echo "$XEODE_TEST_SECRET" > ../outside; echo ok', network=network)) == "ok"
        assert outside.read_text().strip() == "inherited"
    assert "inherited" in agent.tools.call(call("read", path=str(outside)))
    assert agent.tools.execute("false | true", 5, whole=True)[0] == "exit 1"
    assert agent.tools.run("echo /tmp/example") == "/tmp/example"
    ui.auto = False
    assert not agent.tools.unrestricted
    ui.auto = True
    agent.session.set(plan=True)
    assert not agent.tools.unrestricted


def test_permission_is_not_saved(root):
    agent, _ = make(root)
    ui = Terminal(auto=True, interactive=False)
    ui.no_sandbox = True
    resumed, _ = make(root, ui=ui, session=agent.session.id)
    assert prompts.HOST_RULE in text_of(resumed.context.prefix[0])
    normal, _ = make(root, session=agent.session.id)
    assert not normal.tools.unrestricted
    assert prompts.SANDBOX_RULE in text_of(normal.context.prefix[0])


def test_normal_auto_network_stays_sandboxed(root, tmp_path, monkeypatch):
    agent, _ = make(root, ui=Terminal(auto=True, interactive=False))
    outside = tmp_path / "outside"
    outside.write_text("private")
    assert "Blocked in Auto" in agent.tools.call(call("read", path=str(outside)))
    monkeypatch.setenv("GH_TOKEN", "private")
    monkeypatch.setenv("SSH_AUTH_SOCK", "private")
    monkeypatch.setattr(cli.git, "Lender", lambda *a: (_ for _ in ()).throw(AssertionError("borrowed login")))
    assert agent.tools.call(call("run", command='echo "hi$GH_TOKEN$SSH_AUTH_SOCK"', network=True)) == "hi"
    agent.tools.call(call("run", command="echo changed > ../outside", network=True))
    assert outside.read_text() == "private"


def test_windows_host_shell_preserves_user_folders(root, monkeypatch):
    monkeypatch.setattr(windows, "git_programs", lambda: root / "bin")
    _, env = windows.bash("echo ok", unrestricted=True)
    assert "LOCALAPPDATA=" not in env["XEODE_RUN0"]


def test_mode_full_is_temporary_and_explicit(root):
    agent, _ = make(root)
    app = cli.App(agent.client, agent.config, agent.ui, root)
    app.agent = agent
    app.ui.answer = False, ""
    app.command("/mode full")
    assert app.ui.asked and not agent.tools.unrestricted
    app.ui.answer = True, ""
    app.command("/mode full always")
    assert not agent.tools.unrestricted
    app.command("/mode full")
    assert agent.tools.unrestricted and prompts.HOST_RULE in text_of(agent.context.prefix[0])
    app.command("/mode auto")
    assert app.ui.auto and not agent.tools.unrestricted
    assert prompts.SANDBOX_RULE in text_of(agent.context.prefix[0])
    assert not Config.load().full_access_projects

def test_access_picker_remembers_only_this_project(root, monkeypatch):
    agent, _ = make(root)
    app = cli.App(agent.client, agent.config, agent.ui, root)
    app.agent = agent
    monkeypatch.setattr(app.ui, "pick", lambda *args: "full")
    app.command("/access")
    assert agent.tools.unrestricted and prompts.HOST_RULE in text_of(agent.context.prefix[0])
    assert "FULL ACCESS" in app.status() if hasattr(app, "status") else app.mode == "auto"
    for path, interactive, expected in ((root, True, True), (root.parent, True, False), (root, False, False)):
        ui = Terminal(interactive=interactive)
        cli.restore_access(ui, Config.load(), path)
        assert ui.no_sandbox == ui.auto == expected
    app.command("/access sandbox")
    assert not agent.tools.unrestricted and not Config.load().full_access_projects
    assert prompts.SANDBOX_RULE in text_of(agent.context.prefix[0])


def test_access_decline_cancel_and_plan(root, monkeypatch):
    agent, _ = make(root)
    app = cli.App(agent.client, agent.config, agent.ui, root)
    app.agent = agent
    app.set_mode("auto")
    app.ui.answer = False, ""
    app.command("/access full")
    assert app.ui.asked and not agent.tools.unrestricted
    monkeypatch.setattr(app.ui, "pick", lambda *args: "")
    app.command("/access")
    app.command("/access typo")
    assert not Config.load().full_access_projects
    app.ui.answer = True, ""
    app.set_mode("plan")
    app.command("/access full")
    assert app.mode == "plan" and not agent.tools.unrestricted
    app.set_mode("auto")
    assert agent.tools.unrestricted
