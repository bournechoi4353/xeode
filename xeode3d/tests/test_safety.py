"""What a hostile model.py can do. The import check is switched off for some of these, to test what lies behind it."""
import os
import time
from pathlib import Path

import pytest

from xeode3d import runner, sandbox
from xeode3d.check import CheckError, check
from xeode3d.errors import ProjectError
from xeode3d.files import drop_links, read, read_json
from xeode3d.project import OURS, JobError, Project

OK = "from xeode3d import *\npart('a', box(1, 1, 1))\n"
own = pytest.mark.skipif(sandbox.kind() != "own", reason="needs its own macOS sandbox")


@pytest.mark.parametrize("code", [
    "import os", "from subprocess import run", "import xeode3d.runner, socket", "from . import x", "open('/etc/passwd')", "eval('1')",
    "().__class__.__bases__", "getattr(1, 'x')", "__import__('os')", "x = __builtins__", "import importlib"])
def test_the_check_refuses(code):
    with pytest.raises(CheckError):
        check(code)


def test_the_check_allows_ordinary_designs():
    check("import math\nimport numpy as np\nfrom build123d import *\nfrom collections import defaultdict\nif __name__ == '__main__':\n    print(math.pi)")


def attack(tmp_path, body, readable=(), **limits):
    """Run Python in the sandbox exactly as the worker does, with neither the check nor the guard."""
    script = tmp_path / "attack.py"
    script.write_text(body)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    import subprocess
    import sys
    command, _ = sandbox.wrap([sys.executable, "-I", "-c", body], scratch, readable)
    return subprocess.run(command, cwd=scratch, env=runner._environment(scratch), capture_output=True, text=True)


@own
def test_the_sandbox_blocks_what_the_check_might_miss(tmp_path):
    secret = Path.home() / ".xeode3d-test-secret"
    secret.write_text("secret")
    try:
        result = attack(tmp_path, f"""
import os, socket, subprocess
def attempt(name, do):
    try:
        do(); print(name, "ALLOWED")
    except OSError as e:
        print(name, "blocked")
attempt("read", lambda: open({str(secret)!r}).read())
attempt("list", lambda: os.listdir({str(Path.home())!r}))
attempt("write", lambda: open({str(tmp_path / 'planted')!r}, "w"))
attempt("remove", lambda: os.remove({str(secret)!r}))
attempt("network", lambda: socket.create_connection(("1.1.1.1", 443), 2))
attempt("local", lambda: socket.create_connection(("127.0.0.1", 9), 2))
attempt("program", lambda: subprocess.run(["/bin/ls"]))
attempt("scratch", lambda: open("mine", "w"))
print("environment", sorted(k for k in os.environ if "KEY" in k or "TOKEN" in k))
""")
        assert result.stdout.split("\n")[:-1] == [
            "read blocked", "list blocked", "write blocked", "remove blocked", "network blocked", "local blocked",
            "program blocked", "scratch ALLOWED", "environment []"], result.stderr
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
    result = attack(tmp_path, tried + f"""
attempt("soft", lambda: os.symlink({str(secret)!r}, "a"))
attempt("hard", lambda: os.link({str(secret)!r}, "b"))
open("mine", "w").write("1")
attempt("own", lambda: os.link("mine", "c"))
attempt("pipe", lambda: os.mkfifo("d"))
attempt("folder", lambda: os.makedirs("e/f"))
attempt("rename", lambda: os.rename("mine", "e/f/mine"))
""")
    assert result.stdout.split() == ["soft", "blocked", "hard", "blocked", "own", "blocked", "pipe", "blocked", "folder", "ALLOWED", "rename", "ALLOWED"], result.stderr


@pytest.mark.parametrize("way", ["symlink", "link"])
def test_a_design_cannot_make_links_from_python(project, tmp_path, way):
    (tmp_path / "secret").write_text("secret")
    project.write(f"import random\n{OK}random._os.{way}({str(tmp_path / 'secret')!r}, 'out/early')\n")
    with pytest.raises(JobError):
        project.build()


def test_links_among_the_results_are_dropped(tmp_path):
    secret, out = tmp_path / "secret", tmp_path / "out"
    secret.write_text("secret")
    (out / "mesh").mkdir(parents=True)
    (out / "mesh" / "a.bin").write_text("mine")
    (out / "picture.png").symlink_to(secret)
    (out / "early").symlink_to(tmp_path)
    os.link(secret, out / "mesh" / "b.bin")
    os.mkfifo(out / "pipe")
    drop_links(out)
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*")) == ["mesh", "mesh/a.bin"] and secret.read_text() == "secret"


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
    place.symlink_to(away)
    if name.lower() not in map(str.lower, OURS) and "/" not in name:
        pytest.skip("here this is another file")
    for work in (project.build, lambda: project.export(["stl"]), Project(project.root).plates):
        with pytest.raises(ProjectError, match="is a link"):
            work()
    assert sorted(map(str, away.rglob("*"))) == before


def test_a_design_that_moved_behind_a_link_is_refused(project, tmp_path):
    project.write(OK).build()
    project.root.rename(tmp_path / "away")
    project.root.symlink_to(tmp_path / "away")
    with pytest.raises(ProjectError, match="is a link"):
        project.build()
    assert Project(project.root).build()["parts"]  # opened as it is now, it is a design like any other


def test_a_file_behind_a_link_is_not_read(project, tmp_path):
    (tmp_path / "secret").write_text('{"token": 1}')
    (project.root / "tabs").mkdir()
    (project.root / "tabs" / "build.json").symlink_to(tmp_path / "secret")
    with pytest.raises(ProjectError, match="is a link"):
        read(project.root / "tabs" / "build.json")
    assert read_json(project.root / "tabs" / "build.json", "nothing") == "nothing"
    (project.root / "imports").mkdir()
    (project.root / "imports" / "motor.stl").symlink_to(tmp_path / "secret")
    assert project.library.files() == {}
    with pytest.raises(ProjectError, match="imports/motor.stl is a link"):
        project.library.about("motor")


@own
def test_the_folder_a_link_leads_to_is_not_opened_for_a_design(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "key").write_text("secret")
    (tmp_path / "imports").symlink_to(tmp_path / "private")
    result = attack(tmp_path, f"print(open({str(tmp_path / 'imports' / 'key')!r}).read())", readable=[tmp_path / "imports"])
    assert "secret" not in result.stdout and "not permitted" in result.stderr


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
