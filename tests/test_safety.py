import ntpath
import os
import socket
import subprocess
import threading
import time
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest
from conftest import PYTHON, contained, link, mac, pc, program, sh, unlink

from xeode import sandbox, windows
from xeode import git as settings
from xeode.config import WINDOWS
from xeode.journal import Journal, UndoConflict, git_root


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    run = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=root, check=True, capture_output=True)
    run("init", "-q")
    (root / "a.txt").write_text("1\n2\n3\n4\n5\n6\n7\n8\n")
    run("add", "-A")
    run("commit", "-qm", "x")
    return root


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def change(journal, root, path, text):
    before = journal.state(root / path)
    (root / path).write_text(text)
    journal.record(path, before, journal.state(root / path))


def test_checkpoint_leaves_git_state_alone(repo, tmp_path):
    (repo / "a.txt").write_text("mine\n")
    (repo / "new.txt").write_text("untracked\n")
    (repo / "staged.txt").write_text("s\n")
    git(repo, "add", "staged.txt")
    before = (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), (repo / ".git/index").read_bytes())
    commit = Journal(repo, tmp_path / "j", "s1").checkpoint("t")
    assert before == (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), (repo / ".git/index").read_bytes())
    assert git(repo, "show", f"{commit}:new.txt") == "untracked\n"


def test_undo_keeps_uncommitted_work(repo, tmp_path):
    (repo / "a.txt").write_text("1\nMINE\n3\n4\n5\n6\n7\n8\n")
    journal = Journal(repo, tmp_path / "j", "s")
    journal.begin_turn()
    change(journal, repo, "a.txt", "1\nMINE\n3\n4\n5\n6\n7\nAGENT\n")
    change(journal, repo, "b.txt", "new\n")
    assert journal.undo() == ["a.txt", "b.txt"]
    assert (repo / "a.txt").read_text() == "1\nMINE\n3\n4\n5\n6\n7\n8\n" and not (repo / "b.txt").exists()
    assert journal.undo() == []


def test_undo_merges_later_edits_or_refuses(repo, tmp_path):
    journal = Journal(repo, tmp_path / "j", "s")
    journal.begin_turn()
    change(journal, repo, "b.txt", "new\n")
    change(journal, repo, "a.txt", "AGENT\n2\n3\n4\n5\n6\n7\n8\n")
    (repo / "a.txt").write_text("AGENT\n2\n3\n4\n5\n6\n7\nLATER\n")
    (repo / "b.txt").write_text("user changed this\n")
    with pytest.raises(UndoConflict):
        journal.undo()
    assert (repo / "a.txt").read_text().startswith("AGENT")  # all or nothing
    (repo / "b.txt").write_text("new\n")
    journal.undo()
    assert (repo / "a.txt").read_text() == "1\n2\n3\n4\n5\n6\n7\nLATER\n"


def test_command_changes_are_undone(repo, tmp_path):
    journal = Journal(repo, tmp_path / "j", "s")
    journal.begin_turn()
    before = journal.snapshot()
    (repo / "a.txt").unlink()
    (repo / "made.txt").write_text("x")
    assert sorted(journal.record_since(before)) == ["a.txt", "made.txt"]
    Journal(repo, tmp_path / "j", "s").undo()  # survives a restart
    assert (repo / "a.txt").exists() and not (repo / "made.txt").exists()


@pytest.mark.parametrize("script", [
    "rm work && ln -s /etc/hosts work", "ln -s work new", "rm link", "rm link && echo real > link", "ln -sfn work link",
    "rm work && mkdir work && echo b > work/b", "rm -r d && echo file > d", "rm -r d && ln -s /etc d", "chmod +x work && echo more >> work"])
def test_links_and_folders_come_back(repo, tmp_path, script):
    (repo / "work").write_text("mine\n")
    (repo / "d").mkdir()
    (repo / "d/x").write_text("x\n")
    if not WINDOWS:
        (repo / "link").symlink_to("a.txt")
    elif "ln" in script or "link" in script or "chmod" in script:
        pytest.skip("on Windows, commands make no links, and files have no such rights")

    def look():
        kind = lambda p: os.readlink(p) if p.is_symlink() else (p.read_text(), os.access(p, os.X_OK)) if p.is_file() else "folder"
        return {str(p.relative_to(repo)): kind(p) for p in repo.rglob("*") if ".git" not in p.parts}
    journal, was = Journal(repo, tmp_path / "j", "s"), look()
    journal.begin_turn()
    before = journal.snapshot()
    sh(script, repo)
    now = look()
    assert journal.record_since(before) and now != was
    assert journal.undo() and look() == was
    assert journal.redo() and look() == now


@pytest.mark.parametrize("script, changed", [
    ("rm .gitignore", [".gitignore"]), ("git add -f .env build/x", []), ("git checkout -q HEAD~1 && echo n > new", [".gitignore", "new"]), ("echo a.txt >> .gitignore && git rm -q --cached a.txt", [".gitignore"])])
def test_an_undo_keeps_what_git_ignored(repo, tmp_path, script, changed):
    """A command that changes what git ignores doesn't make those files, nor does it delete those that are ignored from then on."""
    (repo / ".gitignore").write_text(".env\nbuild/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rules")
    (repo / "build").mkdir()
    (repo / "build/x").write_text("built")
    (repo / ".env").write_text("KEY=1")
    journal = Journal(repo, tmp_path / "j", "s")
    journal.begin_turn()
    before = journal.snapshot()
    sh(script, repo)
    assert sorted(journal.record_since(before)) == changed
    (repo / "a.txt").write_text("mine")  # an undo has nothing to do with it
    assert journal.undo() == changed and (repo / ".gitignore").read_text() == ".env\nbuild/\n"
    assert [(repo / name).read_text() for name in (".env", "build/x", "a.txt")] == ["KEY=1", "built", "mine"]


def test_a_change_in_the_same_second(repo, tmp_path):
    """Git tells by the time of its index that such a file could have changed after it had looked."""
    journal, began = Journal(repo, tmp_path / "j", "s"), 0
    while int(time.time()) != began:
        began = int(time.time())
        (repo / "a.txt").write_text(f"limit = {began % 5}\n", newline="\n")
        git(repo, "commit", "-qam", "limit")
        (repo / "a.txt").write_text("limit = 8\n", newline="\n")
        first = journal.snapshot()  # git writes that one's index now, and
        (repo / "a.txt").write_text("limit = 9\n", newline="\n")
    time.sleep(1.05 - time.time() % 1)
    second = journal.snapshot(first)
    assert [git(repo, "show", f"{journal.tree(one)}:a.txt") for one in (first, second, journal.snapshot())] == ["limit = 8\n", "limit = 9\n", "limit = 9\n"]


def test_few_programs_start_around_a_command(repo, tmp_path, monkeypatch):
    """On Windows each one takes about 40 ms."""
    journal, began = Journal(repo, tmp_path / "j", "s"), []

    class Counted(subprocess.Popen):
        def __init__(self, args, **more):
            began.append(args)
            super().__init__(args, **more)
    os.utime(repo / "a.txt", (10**9, 10**9))  # git looks twice at a file that is as new as its index
    git(repo, "add", "-A")
    monkeypatch.setattr(subprocess, "Popen", Counted)
    assert journal.record_since(journal.snapshot()) == [] and len(began) == 3
    began.clear()
    before = journal.snapshot()
    for i in range(70):
        (repo / f"{i}.txt").write_text(f"{i}")
    (repo / "a.txt").unlink()
    assert len(journal.record_since(before)) == 71 and len(began) == 7


def test_files_come_back_as_they_were(repo, tmp_path):
    """Whatever they are called and hold, and also where git keeps them with other line endings."""
    (repo / ".gitattributes").write_text("*.txt text=auto\n*.odd filter=turn\n")
    for way in ("clean", "smudge"):
        git(repo, "config", f"filter.turn.{way}", "tr a-z n-za-m")
    held = {"windows.txt": b"1\r\n2\r\n", "plain.txt": b"1\n2\n", "empty.txt": b"", "x.odd": b"abc\n", "bytes": bytes(range(256)) * 3,
            "a b/-n [1] ä.txt": b"\n\nxeode-\n", "last.md": b"no end", **({} if WINDOWS else {"two\nlines.txt": b"1\r\n"})}
    for name, data in held.items():
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_bytes(data)
    journal = Journal(repo, tmp_path / "j", "s")
    for change in (lambda path: path.unlink(), lambda path: path.write_bytes(path.read_bytes() + b"more\r\n")):
        journal.begin_turn()
        before = journal.snapshot()
        for name in held:
            change(repo / name)
        now = {name: (repo / name).read_bytes() if (repo / name).exists() else None for name in held}
        assert sorted(journal.record_since(before)) == sorted(held)
        journal.undo()
        assert {name: (repo / name).read_bytes() for name in held} == held
        journal.redo()
        assert {name: (repo / name).read_bytes() if (repo / name).exists() else None for name in held} == now
        journal.undo()


def commanded(repo, tmp_path, script):
    """A journal with what a command changed."""
    journal = Journal(repo, tmp_path / "j", "s")
    journal.begin_turn()
    before = journal.snapshot()
    sh(script, repo)
    journal.record_since(before)
    return journal


def test_undo_never_leaves_the_project(repo, tmp_path):
    (repo / "d").mkdir()
    (repo / "d/x").write_text("x\n")
    other = tmp_path / "other"
    other.mkdir()
    journal = commanded(repo, tmp_path, "rm d/x")
    (repo / "d").rmdir()
    link(repo / "d", other)
    with pytest.raises(UndoConflict, match="d is a link now"):
        journal.undo()
    assert not (other / "x").exists()
    unlink(repo / "d")
    assert journal.undo() == ["d/x"] and (repo / "d/x").read_text() == "x\n"


def test_undo_does_not_remove_what_it_does_not_know(repo, tmp_path):
    journal = commanded(repo, tmp_path, "rm a.txt && mkdir a.txt")
    (repo / "a.txt/later").write_text("the user's\n")
    with pytest.raises(UndoConflict, match="a folder with other files is in its place"):
        journal.undo()
    assert (repo / "a.txt/later").read_text() == "the user's\n"


@mac
def test_an_undo_that_fails_changes_nothing(repo, tmp_path):
    (repo / "shut").mkdir()
    (repo / "shut/b").write_text("b\n")
    journal = commanded(repo, tmp_path, "echo 1 > a.txt; echo 2 > shut/b; ln -s a.txt new")
    (repo / "shut").chmod(0o555)
    with pytest.raises(UndoConflict, match="shut/b couldn't be written"):
        journal.undo()
    (repo / "shut").chmod(0o755)
    assert (repo / "a.txt").read_text() == "1\n" and (repo / "shut/b").read_text() == "2\n" and os.readlink(repo / "new") == "a.txt"
    assert len(journal.undo()) == 3 and (repo / "shut/b").read_text() == "b\n" and not (repo / "new").is_symlink()


@mac
def test_undo_leaves_alone_who_may_read_a_file(repo, tmp_path):
    (repo / "a.txt").chmod(0o600)
    journal = commanded(repo, tmp_path, "echo x > a.txt")
    journal.undo()
    assert (repo / "a.txt").stat().st_mode & 0o777 == 0o600 and (repo / "a.txt").read_text().startswith("1\n2")


@mac
def test_what_git_cannot_save_keeps_nothing_else_from_undo(repo, tmp_path):
    """A repository without a commit, and a file that can't be read at first and must not be taken for a new one afterwards."""
    (repo / "a.txt").write_text("mine\n")
    (repo / "shut").write_text("private\n")
    (repo / "shut").chmod(0)
    journal = commanded(repo, tmp_path, "chmod 600 shut; git init -q new; echo hi > new/f; echo changed > a.txt")
    assert journal.unsaved == {"shut", "new/"} and journal.undo() == ["a.txt"]
    assert (repo / "a.txt").read_text() == "mine\n" and (repo / "shut").read_text() == "private\n" and (repo / "new/f").exists()


def test_works_without_git(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    (root / "f").write_text("a\n")
    journal = Journal(root, tmp_path / "j", "s")
    journal.begin_turn()
    assert journal.checkpoint("x") is None
    change(journal, root, "f", "b\n")
    journal.undo()
    assert (root / "f").read_text() == "a\n"


def test_a_planted_program_is_not_run(repo, tmp_path, monkeypatch):
    """A virtual environment that is on has its folder on the PATH. Commands use what is in it, but xeode runs its git outside the sandbox."""
    opened = tmp_path / "opened"
    for folder in (repo / ".venv/bin", opened / "bin"):
        folder.mkdir(parents=True)
        planted = program(folder / "git", f"#!/bin/sh\ntouch '{tmp_path.as_posix()}/ran'\n")
    link(tmp_path / "link", repo / ".venv")
    (repo / "sub/.git").mkdir(parents=True)  # git doesn't take this for a repository, so the project is the folder above
    path = os.pathsep.join([str(repo / ".venv/bin"), str(tmp_path / "link/bin"), str(opened / "bin"), ".venv/bin", "", os.environ["PATH"]])
    monkeypatch.setenv("PATH", path)
    sandbox.keep_out(repo / "sub", [str(opened)])
    assert git_root(repo) == repo and not (tmp_path / "ran").exists()
    assert Path(sandbox.which("git")).with_suffix("") == repo / ".venv/bin/git" and sandbox.environment(tmp_path)["PATH"].endswith(path)
    if WINDOWS:  # which would look in the current folder before the PATH
        import shutil
        shutil.copy(windows.git_programs() / "bin/git.exe", repo / "planted.exe")
        monkeypatch.chdir(repo)
        with pytest.raises(FileNotFoundError):
            subprocess.run(["planted", "--version"])
        assert not shutil.which("planted") and "xeode" not in sandbox.environment(tmp_path).get("NODEFAULTCURRENTDIRECTORYINEXEPATH", "")


def test_tools_of_the_user_stay_on_the_path(repo, tmp_path, monkeypatch):
    """Also where the home folder is a repository, as it is for people who keep their settings in git."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".local/bin").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE" if WINDOWS else "HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / ".local/bin"))
    sandbox.keep_out(repo)
    assert os.environ["PATH"].split(os.pathsep)[-1] == str(tmp_path / ".local/bin")


def test_a_link_where_commands_can_write_opens_nothing(tmp_path):
    project, opened, far = (tmp_path / name for name in ("project", "opened", "far"))
    for folder in (project, opened / "real", far):
        folder.mkdir(parents=True)
    link(tmp_path / "mine", far)  # by the user, as nobody else can write there
    link(opened / "theirs", far)
    link(project / "theirs", far)
    leads = lambda *names: sandbox._opened([str(tmp_path / name) for name in names], [project])
    assert leads("mine", "opened") == [str(far), str(opened)]
    assert leads("opened", "opened/real") == [str(opened), str(opened / "real")]
    assert leads("opened", "opened/theirs", "project/theirs") == [str(opened)]


def test_an_opened_folder_can_be_written_in_other_letters_on_windows(monkeypatch):
    on_disk = {name.lower(): name for name in (r"C:\Users\me\proj", r"C:\Users\me\.cache\uv", r"D:\data")}
    monkeypatch.setattr(sandbox, "os", SimpleNamespace(path=ntpath))
    monkeypatch.setattr(sandbox, "Path", PureWindowsPath)
    monkeypatch.setattr(sandbox, "_real", lambda path: on_disk.get(ntpath.normpath(path).lower(), r"C:\elsewhere"))
    leads = lambda name: sandbox._opened([name], [PureWindowsPath(r"C:\Users\me\proj")])
    assert [leads(name) for name in (r"C:\Users\me\.cache\uv", "c:/users/me/.cache/uv", "d:/DATA")] == [[r"C:\Users\me\.cache\uv"], [r"C:\Users\me\.cache\uv"], [r"D:\data"]]
    assert leads(r"c:\users\ME\proj\theirs") == []  # a link in the project


@pytest.fixture
def run(repo, tmp_path, xeode_home):
    """Run a script in the sandbox, with the repository as the project."""
    tmp = xeode_home / "session" / "tmp"
    tmp.mkdir(parents=True)
    (xeode_home / "secret").write_text("confidential")

    def go(script, network=False, **rules):
        if WINDOWS:
            rules["closed"], rules["held"] = settings.Settings(repo, repo / ".git", True).closed(False, False)
        command, code = sandbox.command(script, repo, tmp, private=xeode_home, network=network, **rules), windows.NOT_BEGUN
        while code == windows.NOT_BEGUN:
            process = command.start(repo, sandbox.environment(tmp))
            last = threading.Timer(30, process.end)
            last.start()
            said = sandbox.text(process.stdout.read())
            last.cancel()
            code = process.wait(10)
            process.end()
            process.close()
        return SimpleNamespace(returncode=code, stdout=said)
    return go


@pytest.fixture
def port():
    """A program of the user's that listens on this computer. Returns its port, and who came."""
    came = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        def listen():
            try:
                while True:
                    came.append(server.accept()[1])
            except OSError:
                pass
        threading.Thread(target=listen, daemon=True).start()
        yield server.getsockname()[1], came


CONNECT = f"{PYTHON} -c 'import socket; socket.create_connection((\"127.0.0.1\", PORT), 3)' 2>&1"


@contained
class TestSandbox:
    def test_auto_can_connect_without_prompting(self, repo, port):
        from test_agent import call, make
        from xeode.ui import Terminal
        agent, _ = make(repo, ui=Terminal(auto=True, interactive=False))
        connect = CONNECT.replace("PORT", str(port[0]))
        agent.tools.call(call("run", command=connect))
        assert not port[1]
        agent.tools.call(call("run", command=connect, network=True))
        assert len(port[1]) == 1

    def test_allowed(self, run):
        assert run("echo hi > made && cat made").stdout == "hi\n"
        assert run('echo t > "$TMPDIR/x" && cat "$TMPDIR/x"').stdout == "t\n"
        assert run("git add -A && git -c user.name=t -c user.email=t@t commit -qm y && git log --oneline | wc -l").stdout.strip() == "2"
        assert run(f"{PYTHON} -c 'print(1)' 2>/dev/null").stdout.strip() == "1"
        assert run("echo x > /dev/null").returncode == 0

    def test_outside_writes_fail(self, run, tmp_path):
        assert run(f"echo x > '{tmp_path}/escape'").returncode != 0
        assert run(f"ln -s '{tmp_path}' link && echo x > link/escape").returncode != 0
        assert not (tmp_path / "escape").exists()

    @mac  # on Windows, /tmp is a folder that goes away with the command
    def test_tmp_is_closed(self, run):
        assert run("echo x > /tmp/xeode-escape").returncode != 0

    def test_git_hooks_and_config_protected(self, run, repo):
        (repo / ".git/hooks").mkdir(exist_ok=True)
        before = (repo / ".git/config").read_bytes()
        for script in ("echo x > .git/hooks/pre-commit", "git config core.pager evil", "mv .git/hooks .git/h2", "mv .git .git2", "rm .git/config"):
            assert run(script).returncode != 0, script
        assert (repo / ".git/config").read_bytes() == before and not (repo / ".git/hooks/pre-commit").exists()

    def test_network_blocked(self, run, port):
        assert run("curl -sS -m 5 https://example.com").returncode != 0
        assert run(CONNECT.replace("PORT", str(port[0]))).returncode != 0 and not port[1]
        assert run(CONNECT.replace("PORT", str(port[0])), network=True).returncode == 0 and len(port[1]) == 1

    def test_private_data_blocked(self, run, xeode_home):
        assert "confidential" not in run(f"cat '{xeode_home}/secret'").stdout

    @mac  # on Windows, what is closed is closed to writing as well
    def test_what_is_private_stays_so_in_an_opened_folder(self, run, tmp_path, xeode_home):
        opened = [str(tmp_path)]
        assert run(f"echo x > '{tmp_path}/fine'", writable=opened).returncode == 0
        for script in ("echo x > 'HOME/mcp.json'", "rm 'HOME/secret'", "mv 'HOME' 'HOME2'"):
            assert run(script.replace("HOME", str(xeode_home)), writable=opened).returncode != 0, script
        assert (xeode_home / "secret").exists() and not (xeode_home / "mcp.json").exists()

    @mac
    @pytest.mark.parametrize("name", ["home/session/tmp", "repo", "outer/opened", "outer"])
    def test_an_open_folder_stays_in_its_place(self, run, tmp_path, name):
        """With a link there, the next command could write wherever that leads."""
        opened, place = [str(tmp_path / "outer/opened"), str(tmp_path / "outer")], tmp_path / name
        for folder in ("outer/opened", "elsewhere"):
            (tmp_path / folder).mkdir(parents=True)
        for script in (f"mv '{place}' '{place}.old'", f"mv '{place}' \"$TMPDIR/old\"", f"mv '{place}' '{tmp_path}/repo/old'", f"rm -rf '{place}'"):
            run(f"{script}; ln -s '{tmp_path}/elsewhere' '{place}'", writable=opened)
            assert place.is_dir() and not place.is_symlink(), script

    @mac
    def test_no_link_comes_where_a_folder_is_missing(self, run, tmp_path):
        later, opened = tmp_path / "later", [str(tmp_path / "later")]
        (tmp_path / "elsewhere").mkdir()
        for script in (f"ln -s '{tmp_path}/elsewhere' '{later}'", f"ln -s '{tmp_path}/elsewhere' made; mv made '{later}'"):
            assert run(script, writable=opened).returncode != 0 and not later.is_symlink(), script
        assert run(f"mkdir '{later}' && echo x > '{later}/file'", writable=opened).returncode == 0 and (later / "file").exists()

    @mac
    def test_a_link_of_the_user_to_an_open_folder_stays(self, run, repo, tmp_path):
        for folder in ("big", "elsewhere"):
            (tmp_path / folder).mkdir()
        (repo / "data").symlink_to("../big")
        opened = [str(repo / "data")]
        assert run("echo x > data/file", writable=opened).returncode == 0 and (tmp_path / "big/file").exists()
        assert run(f"rm data; ln -sfn '{tmp_path}/elsewhere' data; mv data old", writable=opened).returncode != 0
        assert os.readlink(repo / "data") == "../big"

    def test_rules_are_only_made_for_folders_in_their_place(self, run, repo, tmp_path):
        moved = tmp_path / "moved"
        repo.rename(moved)
        link(repo, moved)
        with pytest.raises(sandbox.SandboxUnavailable, match="start xeode again"):
            run("true")

    def test_secret_environment_removed(self, run, monkeypatch):
        monkeypatch.setenv("MY_API_KEY", "leak")
        monkeypatch.setenv("GITHUB_TOKEN", "leak")
        assert "leak" not in run("env").stdout

    @mac
    def test_keychain_blocked(self, run):
        assert run("ls ~/Library/Keychains").returncode != 0
        # With no Keychain service the search itself is invalid, rather than just finding nothing.
        assert "not valid" in run("security find-generic-password -s xeode-none").stdout

    @mac
    def test_helpers_blocked(self, run):
        assert run("open -a Calculator").returncode != 0
        assert run("launchctl list").returncode != 0
        assert run("osascript -e 'tell application \"Finder\" to get name of startup disk'").returncode != 0


@pc
class TestWindowsSandbox:
    def test_only_the_project_can_be_read(self, run, repo, tmp_path):
        (tmp_path / "of the user.txt").write_text("confidential")
        for name in (tmp_path / "of the user.txt", f"\\\\?\\{tmp_path}\\of the user.txt", f"\\\\localhost\\{str(tmp_path).replace(':', '$', 1)}\\of the user.txt"):
            said = run(f"cat '{name}'")
            assert said.returncode != 0 and "confidential" not in said.stdout
        assert "confidential" not in run(f"cmd //c type '{tmp_path}\\of the user.txt'").stdout
        assert "confidential" in run(f"cat '{tmp_path}/of the user.txt'", readable=[str(tmp_path / "of the user.txt")]).stdout  # the user opened it
        assert run("cat a.txt").stdout.startswith("1") and run("ls /c/Windows/System32/cmd.exe").returncode == 0

    def test_a_project_cannot_open_folders_for_itself(self, run, repo, tmp_path):
        """A virtual environment names the Python it is based on, and a command can write that down as it likes."""
        (tmp_path / "of the user.txt").write_text("confidential")
        run(f"mkdir .venv && echo 'home = {tmp_path}' > .venv/pyvenv.cfg")
        assert "confidential" not in run(f"cat '{tmp_path}/of the user.txt'").stdout
        assert windows._python_of(repo / ".venv") == []

    def test_a_project_in_a_folder_with_tools(self, run, tmp_path, monkeypatch):
        """That folder may be read. When it was also on the list of those above the project, which only show names, it was closed."""
        program(tmp_path / "bin/mytool", "#!/bin/bash\necho works\n")
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'};{os.environ['PATH']}")
        assert "works" in run("mytool && cat a.txt").stdout and "works" in run("mytool && cat a.txt", readonly=True).stdout

    def test_nothing_that_runs_later_can_be_set_up(self, run):
        name, starts = "xeode-test-that-must-not-be-there", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
        folder = Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Startup", f"{name}.cmd")
        there = lambda: [subprocess.run(args, capture_output=True).returncode for args in (
            ["schtasks", "/query", "/tn", name], ["reg", "query", starts, "/v", name], ["reg", "query", r"HKCU\Environment", "/v", name])] + [1 - folder.exists()]
        try:
            for script in (f"schtasks //create //tn {name} //tr 'cmd /c exit' //sc once //st 23:59 //f", f"reg add '{starts}' //v {name} //d nothing //f",
                           f"reg add 'HKCU\\Environment' //v {name} //d nothing //f", f"echo exit > '{folder}'"):
                assert run(script).returncode != 0, script
            assert there() == [1, 1, 1, 1]
        finally:
            for args in (["schtasks", "/delete", "/tn", name, "/f"], ["reg", "delete", starts, "/v", name, "/f"], ["reg", "delete", r"HKCU\Environment", "/v", name, "/f"]):
                subprocess.run(args, capture_output=True)
            folder.unlink(missing_ok=True)

    def test_other_programs_are_out_of_reach(self, run):
        other = subprocess.Popen(["ping", "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
        try:
            assert run(f"taskkill //f //pid {other.pid}").returncode != 0
            assert "Error" in run(f"python -c 'import os; os.kill({other.pid}, 9)'").stdout and other.poll() is None
        finally:
            other.kill()

    def test_all_that_it_started_ends_with_it(self, run, repo):
        late = "import time; time.sleep(1.5); open('late', 'w')"
        flags = "DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP"
        said = run(f"""python - <<'PY'
import subprocess, sys
for flags in ({flags.replace('DETACHED', 'subprocess.DETACHED')}, subprocess.CREATE_BREAKAWAY_FROM_JOB):
    try:
        subprocess.Popen([sys.executable, "-c", {late!r}], creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        print("refused")
print("left")
PY""")
        time.sleep(2)
        assert "left" in said.stdout and not (repo / "late").exists()
