import os
import shutil
import subprocess
import sys

import pytest

from xeode import sandbox
from xeode.journal import Journal, State, UndoConflict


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
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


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
