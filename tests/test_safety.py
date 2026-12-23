import os
import subprocess
import sys
import time

import pytest

from xeode import sandbox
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
    assert sorted(journal.record_trees(before, journal.snapshot())) == ["a.txt", "made.txt"]
    Journal(repo, tmp_path / "j", "s").undo()  # survives a restart
    assert (repo / "a.txt").exists() and not (repo / "made.txt").exists()


@pytest.mark.parametrize("script", [
    "rm work && ln -s /etc/hosts work", "ln -s work new", "rm link", "rm link && echo real > link", "ln -sfn work link",
    "rm work && mkdir work && echo b > work/b", "rm -r d && echo file > d", "rm -r d && ln -s /etc d", "chmod +x work && echo more >> work"])
def test_links_and_folders_come_back(repo, tmp_path, script):
    (repo / "work").write_text("mine\n")
    (repo / "d").mkdir()
    (repo / "d/x").write_text("x\n")
    (repo / "link").symlink_to("a.txt")

    def look():
        kind = lambda p: os.readlink(p) if p.is_symlink() else (p.read_text(), os.access(p, os.X_OK)) if p.is_file() else "folder"
        return {str(p.relative_to(repo)): kind(p) for p in repo.rglob("*") if ".git" not in p.parts}
    journal, was = Journal(repo, tmp_path / "j", "s"), look()
    journal.begin_turn()
    before = journal.snapshot()
    subprocess.run(script, shell=True, cwd=repo, check=True)
    now = look()
    assert journal.record_trees(before, journal.snapshot()) and now != was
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
    subprocess.run(script, shell=True, cwd=repo, check=True, capture_output=True)
    assert sorted(journal.record_trees(before, journal.snapshot())) == changed
    (repo / "a.txt").write_text("mine")  # an undo has nothing to do with it
    assert journal.undo() == changed and (repo / ".gitignore").read_text() == ".env\nbuild/\n"
    assert [(repo / name).read_text() for name in (".env", "build/x", "a.txt")] == ["KEY=1", "built", "mine"]


def test_a_change_in_the_same_second(repo, tmp_path):
    """Git tells by the time of its index that such a file could have changed after it had looked."""
    journal, began = Journal(repo, tmp_path / "j", "s"), 0
    while int(time.time()) != began:
        began = int(time.time())
        (repo / "a.txt").write_text(f"limit = {began % 5}\n")
        git(repo, "commit", "-qam", "limit")
        (repo / "a.txt").write_text("limit = 9\n")
    time.sleep(1.05 - time.time() % 1)
    assert git(repo, "show", f"{journal.snapshot().tree}:a.txt") == "limit = 9\n"


def commanded(repo, tmp_path, script):
    """A journal with what a command changed."""
    journal = Journal(repo, tmp_path / "j", "s")
    journal.begin_turn()
    before = journal.snapshot()
    subprocess.run(script, shell=True, cwd=repo, check=True, capture_output=True)
    journal.record_trees(before, journal.snapshot())
    return journal


def test_undo_never_leaves_the_project(repo, tmp_path):
    (repo / "d").mkdir()
    (repo / "d/x").write_text("x\n")
    other = tmp_path / "other"
    other.mkdir()
    journal = commanded(repo, tmp_path, "rm d/x")
    (repo / "d").rmdir()
    (repo / "d").symlink_to(other)
    with pytest.raises(UndoConflict, match="d is a link now"):
        journal.undo()
    assert not (other / "x").exists()
    (repo / "d").unlink()
    assert journal.undo() == ["d/x"] and (repo / "d/x").read_text() == "x\n"


def test_undo_does_not_remove_what_it_does_not_know(repo, tmp_path):
    journal = commanded(repo, tmp_path, "rm a.txt && mkdir a.txt")
    (repo / "a.txt/later").write_text("the user's\n")
    with pytest.raises(UndoConflict, match="a folder with other files is in its place"):
        journal.undo()
    assert (repo / "a.txt/later").read_text() == "the user's\n"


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


def test_undo_leaves_alone_who_may_read_a_file(repo, tmp_path):
    (repo / "a.txt").chmod(0o600)
    journal = commanded(repo, tmp_path, "echo x > a.txt")
    journal.undo()
    assert (repo / "a.txt").stat().st_mode & 0o777 == 0o600 and (repo / "a.txt").read_text().startswith("1\n2")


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
        (folder / "git").write_text(f"#!/bin/sh\ntouch '{tmp_path}/ran'\n")
        (folder / "git").chmod(0o755)
    (tmp_path / "link").symlink_to(repo / ".venv")
    (repo / "sub/.git").mkdir(parents=True)  # git doesn't take this for a repository, so the project is the folder above
    path = os.pathsep.join([str(repo / ".venv/bin"), str(tmp_path / "link/bin"), str(opened / "bin"), ".venv/bin", "", os.environ["PATH"]])
    monkeypatch.setenv("PATH", path)
    sandbox.keep_out(repo / "sub", [str(opened)])
    assert git_root(repo) == repo and not (tmp_path / "ran").exists()
    assert sandbox.which("git") == str(repo / ".venv/bin/git") and sandbox.environment(tmp_path)["PATH"] == path


def test_tools_of_the_user_stay_on_the_path(repo, tmp_path, monkeypatch):
    """Also where the home folder is a repository, as it is for people who keep their settings in git."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".local/bin").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{tmp_path}/.local/bin")
    sandbox.keep_out(repo)
    assert os.environ["PATH"] == f"{tmp_path}/.local/bin"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
class TestSandbox:
    @pytest.fixture
    def run(self, repo, tmp_path, xeode_home):
        tmp = xeode_home / "session" / "tmp"
        tmp.mkdir(parents=True)
        (xeode_home / "secret").write_text("private")

        def go(script, network=False):
            args = sandbox.command(script, repo, tmp, private=xeode_home, network=network)
            return subprocess.run(args, cwd=repo, env=sandbox.environment(tmp), capture_output=True, text=True, timeout=30)
        return go

    def test_allowed(self, run, repo):
        assert run("echo hi > made && cat made").stdout == "hi\n"
        assert run('echo t > "$TMPDIR/x" && cat "$TMPDIR/x"').stdout == "t\n"
        assert run("git add -A && git -c user.name=t -c user.email=t@t commit -qm y && git log --oneline | wc -l").stdout.strip() == "2"
        assert run("python3 -c 'print(1)' 2>/dev/null").stdout == "1\n"
        assert run("echo x > /dev/null").returncode == 0

    def test_outside_writes_fail(self, run, tmp_path):
        assert run(f"echo x > '{tmp_path}/escape'").returncode != 0
        assert run("echo x > /tmp/xeode-escape").returncode != 0
        assert run(f"ln -s '{tmp_path}' link && echo x > link/escape").returncode != 0
        assert not (tmp_path / "escape").exists()

    def test_git_hooks_and_config_protected(self, run, repo):
        assert run("echo x > .git/hooks/pre-commit").returncode != 0
        assert run("git config core.pager evil").returncode != 0
        assert run("mv .git/hooks .git/h2").returncode != 0
        assert run("mv .git .git2").returncode != 0
        assert (repo / ".git").exists()

    def test_network_blocked(self, run):
        assert run("curl -sS -m 5 https://example.com").returncode != 0
        assert run("python3 -c 'import socket; socket.create_connection((\"127.0.0.1\", 9))' 2>&1 | grep -i 'not permitted'").returncode == 0

    def test_private_data_blocked(self, run, xeode_home):
        assert "private" not in run(f"cat '{xeode_home}/secret'").stdout
        assert run("ls ~/Library/Keychains").returncode != 0
        # With no Keychain service the search itself is invalid, rather than just finding nothing.
        assert "not valid" in run("security find-generic-password -s xeode-none").stderr

    def test_helpers_blocked(self, run):
        assert run("open -a Calculator").returncode != 0
        assert run("launchctl list").returncode != 0
        assert run("osascript -e 'tell application \"Finder\" to get name of startup disk'").returncode != 0

    def test_secret_environment_removed(self, run, monkeypatch):
        monkeypatch.setenv("MY_API_KEY", "leak")
        monkeypatch.setenv("GITHUB_TOKEN", "leak")
        assert "leak" not in run("env").stdout
