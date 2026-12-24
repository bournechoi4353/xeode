"""What a hostile model.py can do. The import check is switched off for some of these, to test what lies behind it."""
import os
import subprocess
import time
from pathlib import Path

import pytest
from conftest import WINDOWS, link

from xeode3d import runner, sandbox
from xeode3d.check import CheckError, check
from xeode3d.cli import summary
from xeode3d.errors import ProjectError
from xeode3d.files import drop_links, read, read_json
from xeode3d.project import OURS, JobError, Project
from xeode3d.start import PYTHON

OK = "from xeode3d import *\npart('a', box(1, 1, 1))\n"
own = pytest.mark.skipif(sandbox.kind() != "own", reason="needs its own sandbox")


@pytest.mark.parametrize("code", [
    "import os", "from subprocess import run", "import xeode3d.runner, socket", "from . import x", "open('/etc/passwd')", "eval('1')",
    "().__class__.__bases__", "getattr(1, 'x')", "__import__('os')", "x = __builtins__", "import importlib"])
def test_the_check_refuses(code):
    with pytest.raises(CheckError):
        check(code)


def test_the_check_allows_ordinary_designs():
    check("import math\nimport numpy as np\nfrom build123d import *\nfrom collections import defaultdict\nif __name__ == '__main__':\n    print(math.pi)")


def attack(tmp_path, body, readable=()):
    """Run Python in the sandbox exactly as the worker does, with neither the check nor the guard. Returns what it said, and its errors."""
    scratch, errors = tmp_path / "scratch", tmp_path / "errors.txt"
    scratch.mkdir()
    for _ in range(3):
        with open(errors, "wb") as file:
            process, _ = sandbox.start([*PYTHON, "-c", body], scratch, readable, runner._environment(scratch), file)
        said = process.communicate(b"")[0]
        if process.returncode != sandbox.NOT_BEGUN:
            break
    return said.decode().replace("\r\n", "\n"), errors.read_text(encoding="utf-8")


@own
def test_the_sandbox_blocks_what_the_check_might_miss(tmp_path):
    secret = (tmp_path if WINDOWS else Path.home()) / ".xeode3d-test-secret"
    secret.write_text("secret")
    try:
        said, errors = attack(tmp_path, f"""
import os, socket, subprocess
def attempt(name, do):
    try:
        do(); print(name, "ALLOWED")
    except OSError as e:
        print(name, "blocked")
attempt("read", lambda: open({str(secret)!r}).read())
attempt("list", lambda: os.listdir({str(secret.parent)!r}))
attempt("write", lambda: open({str(tmp_path / 'planted')!r}, "w"))
attempt("remove", lambda: os.remove({str(secret)!r}))
attempt("network", lambda: socket.create_connection(("1.1.1.1", 443), 2))
attempt("local", lambda: socket.create_connection(("127.0.0.1", 9), 2))
attempt("program", lambda: subprocess.run(["whoami" if os.name == "nt" else "/bin/ls"], stdout=subprocess.DEVNULL))
attempt("scratch", lambda: open("mine", "w"))
print("environment", sorted(k for k in os.environ if "KEY" in k or "TOKEN" in k))
""")
        assert said.split("\n")[:-1] == [
            "read blocked", "list blocked", "write blocked", "remove blocked", "network blocked", "local blocked",
            "program ALLOWED" if WINDOWS else "program blocked", "scratch ALLOWED", "environment []"], errors  # Windows' own programs, with the same limits
        assert secret.exists()
    finally:
        secret.unlink(missing_ok=True)


@own
def test_a_design_leaves_no_links(tmp_path):
    """The viewer copies what a build made, so a link in there would bring the user's file into the design."""
    secret, tried = tmp_path / "secret", """
import os
def attempt(name, do):
    try:
        do(); print(name, "ALLOWED")
    except OSError:
        print(name, "blocked")
"""
    secret.write_text("secret")
    said, errors = attack(tmp_path, tried + f"""
attempt("soft", lambda: os.symlink({str(secret)!r}, "a"))
attempt("hard", lambda: os.link({str(secret)!r}, "b"))
open("mine", "w").write("1")
attempt("own", lambda: os.link("mine", "c"))
if os.name == "nt":
    import _winapi
    attempt("pipe", lambda: _winapi.CreateJunction({str(tmp_path)!r}, "d"))  # another way to lead somewhere else
else:
    attempt("pipe", lambda: os.mkfifo("d"))
attempt("folder", lambda: os.makedirs("e/f"))
attempt("rename", lambda: os.rename("mine", "e/f/mine"))
""")
    assert said.split() == ["soft", "blocked", "hard", "blocked", "own", "blocked", "pipe", "blocked", "folder", "ALLOWED", "rename", "ALLOWED"], errors


def test_the_guard_refuses_what_no_design_needs(tmp_path):
    """Where a system has no sandbox, there is only this."""
    scratch, given, away = [tmp_path / name for name in ("scratch", "given", "away")]
    for folder in (scratch, given, away):
        folder.mkdir()
        (folder / "a.txt").write_text(folder.name)
    (scratch / "own.py").write_text("print('own program', 'ALLOWED', flush=True)")
    code = f"""
import os, socket, subprocess, sys
from xeode3d.sandbox import guard
from xeode3d.start import PYTHON
scratch, given, away = {str(scratch)!r}, {str(given)!r}, {str(away)!r}
other = [sys.executable, "-c", "print('LEAKED')"]
own = [*PYTHON, os.path.join(scratch, "own.py")]
guard(scratch, [given], own[-1])
def attempt(name, do):
    try:
        do(); print(name, "ALLOWED", flush=True)
    except PermissionError:
        print(name, "refused", flush=True)
at = os.path.join
attempt("nothing", lambda: open(os.devnull, "w").close())
attempt("read own", lambda: open(at(scratch, "a.txt")).close())
attempt("read given", lambda: open(at(given, "a.txt")).close())
attempt("read away", lambda: open(at(away, "a.txt")).close())
attempt("read beside", lambda: open(scratch + "2").close())
attempt("write own", lambda: open(at(scratch, "b.txt"), "w").close())
attempt("write given", lambda: open(at(given, "b.txt"), "w").close())
attempt("rename own", lambda: os.rename(at(scratch, "b.txt"), at(scratch, "c.txt")))
attempt("remove given", lambda: os.remove(at(given, "a.txt")))
attempt("program", lambda: subprocess.run(other))
attempt("run own", lambda: subprocess.run(own).check_returncode())
attempt("program again", lambda: subprocess.run(other))
attempt("system", lambda: os.system("echo LEAKED"))
attempt("network", lambda: socket.create_connection(("127.0.0.1", 9), 1))
if os.name == "nt":
    import _winapi, winreg
    attempt("start", lambda: os.startfile(away))
    attempt("registry", lambda: winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software"))
    attempt("bare program", lambda: _winapi.CreateProcess(None, "cmd /c echo LEAKED", None, None, False, 0, None, None, None))
    attempt("junction", lambda: _winapi.CreateJunction(away, at(scratch, "way")))
"""
    done = subprocess.run([*PYTHON, "-c", code], capture_output=True, encoding="utf-8")
    rows = dict(line.rsplit(" ", 1) for line in done.stdout.splitlines())
    fine = {name for name, said in rows.items() if said == "ALLOWED"}
    assert fine == {"nothing", "read own", "read given", "write own", "rename own", "own program", "run own"} and "LEAKED" not in done.stdout, done.stderr
    assert len(rows) == (19 if WINDOWS else 15) and (given / "a.txt").exists() and not (scratch / "way").exists(), done.stderr


@pytest.mark.parametrize("way", ["symlink", "link"])
def test_a_design_cannot_make_links_from_python(project, tmp_path, way):
    (tmp_path / "secret").write_text("secret")
    project.write(f"import random\n{OK}random._os.{way}({str(tmp_path / 'secret')!r}, 'out/early')\n")
    with pytest.raises(JobError):
        project.build()


@pytest.mark.skipif(not WINDOWS, reason="only Windows ends a program for that")
@own
def test_a_handle_that_is_not_open_does_not_end_a_picture(tmp_path):
    """NVIDIA's OpenGL driver uses one."""
    wrong = "import ctypes; from xeode3d.picture import forgive; {}; print('set:', ctypes.windll.kernel32.SetEvent(0x7ffc)); print('went on')"
    said, errors = attack(tmp_path, wrong.format("forgive()"))
    assert said == "set: 0\nwent on\n", errors
    (tmp_path / "without").mkdir()
    assert "went on" not in attack(tmp_path / "without", wrong.format("pass"))[0]  # if it is, forgive() isn't needed any more


def test_links_among_the_results_are_dropped(tmp_path):
    secret, out = tmp_path / "secret", tmp_path / "out"
    secret.write_text("secret")
    (out / "mesh").mkdir(parents=True)
    (out / "mesh" / "a.bin").write_text("mine")
    if not WINDOWS:
        (out / "picture.png").symlink_to(secret)
        os.mkfifo(out / "pipe")
    link(out / "early", tmp_path)
    os.link(secret, out / "mesh" / "b.bin")
    drop_links(out)
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == ["mesh", "mesh/a.bin"] and secret.read_text() == "secret"


@pytest.mark.parametrize("name", sorted(OURS | {".cache/build", ".cache/tests", ".cache/lock", ".CACHE", "Model.py"}))
def test_nothing_follows_a_link_in_a_design(project, tmp_path, name):
    """The viewer may open files that the commands of a CLI can't, and one of those could have made the link."""
    project.write(OK).build()
    place, away = project.root / name, tmp_path / "away"
    if place.exists():  # as .CACHE is where the letter case doesn't count
        place.rename(away)
    elif "." in name[1:]:
        away.write_text("{}")
    else:
        away.mkdir()
    if away.is_dir():
        (away / "old").mkdir(exist_ok=True)
        (away / "old" / "mine").write_text("the user's own")
    before = sorted(map(str, away.rglob("*")))
    link(place, away)
    if name.lower() not in map(str.lower, OURS) and "/" not in name:
        pytest.skip("here this is another file")
    for work in (project.build, lambda: project.export(["stl"]), Project(project.root).plates):
        with pytest.raises(ProjectError, match="is a link"):
            work()
    assert sorted(map(str, away.rglob("*"))) == before


def test_a_design_that_moved_behind_a_link_is_refused(project, tmp_path):
    project.write(OK).build()
    project.root.rename(tmp_path / "away")
    link(project.root, tmp_path / "away")
    with pytest.raises(ProjectError, match="is a link"):
        project.build()
    assert Project(project.root).build()["parts"]  # opened as it is now, it is a design like any other


def test_a_file_behind_a_link_is_not_read(project, tmp_path):
    (tmp_path / "secret").write_text('{"token": 1}')
    (project.root / "tabs").mkdir()
    link(project.root / "tabs" / "build.json", tmp_path / "secret")
    with pytest.raises(ProjectError, match="is a link"):
        read(project.root / "tabs" / "build.json")
    assert read_json(project.root / "tabs" / "build.json", "nothing") == "nothing"
    (project.root / "imports").mkdir()
    link(project.root / "imports" / "motor.stl", tmp_path / "secret")
    assert project.library.files() == {}
    with pytest.raises(ProjectError, match="imports/motor.stl is a link"):
        project.library.about("motor")


@own
def test_the_folder_a_link_leads_to_is_not_opened_for_a_design(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "key").write_text("secret")
    link(tmp_path / "imports", tmp_path / "private")
    said, errors = attack(tmp_path, f"print(open({str(tmp_path / 'imports' / 'key')!r}).read())", readable=[tmp_path / "imports"])
    assert "secret" not in said and "PermissionError" in errors


def test_names_that_a_build_makes_up_are_refused(project, monkeypatch):
    """What a design's process reports could be anything, and files are called after its parts."""
    from contextlib import contextmanager

    @contextmanager
    def run(job, *args, **limits):
        yield {"parts": [{"id": "../../away", "hash": "1"}], "params": []}, project.root
    project.write(OK)
    monkeypatch.setattr(project, "run", run)
    with pytest.raises(JobError, match="can't be called"):
        project.build()


def test_without_a_sandbox_only_the_command_builds(project, monkeypatch):
    """The user allows a command, but nobody is asked before the viewer builds."""
    monkeypatch.setattr(sandbox, "kind", lambda: "none")
    project.write(OK)
    project.workers = runner  # as in the viewer
    with pytest.raises(JobError, match="no sandbox for a design's code, so the viewer doesn't build by itself"):
        project.build()
    project.workers = None
    assert "this system has no sandbox xeode3d supports, so model.py ran with fewer limits" in summary(project, project.build())


@pytest.mark.parametrize("line", [
    "build123d.exporters.os.system('true')", "numpy.fromfile('/etc/hosts')", "numpy.savetxt('/tmp/x3d-planted', [1])"])
def test_ways_round_the_check_still_fail(project, line):
    """These pass the check because they go through a library it allows."""
    project.write(f"import build123d, numpy\n{OK}{line}\n")
    with pytest.raises(JobError):
        project.build()
    assert not os.path.exists("/tmp/x3d-planted")


@own
def test_the_geometry_library_cannot_read_other_files(project, tmp_path):
    """It opens files itself, so only the sandbox can stop it."""
    import build123d as bd
    private = tmp_path / "private.step"
    bd.export_step(bd.Box(1, 2, 3), private)
    project.write(f"import build123d\n{OK}part('b', build123d.import_step({str(private)!r}))\n")
    with pytest.raises(JobError):
        project.build()


def test_runaway_designs_are_stopped(project, monkeypatch):
    job = {"do": "build", "settings": {}, "values": {}}
    began = time.monotonic()
    with pytest.raises(JobError, match="after 5 seconds"):
        with runner.run(job | {"source": OK + "while True: pass"}, timeout=5):
            pass
    with pytest.raises(JobError, match="memory limit"):
        with runner.run(job | {"source": OK + "x = [bytes([1]) * 50_000_000 for _ in range(1000)]"}, timeout=60, memory=1_500_000_000):
            pass
    assert time.monotonic() - began < 40


def test_nothing_is_left_behind(project, tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    project.write(OK).build()
    assert not list(tmp_path.glob("xeode3d-*"))
