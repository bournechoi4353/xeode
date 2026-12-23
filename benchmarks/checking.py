"""What the hidden checks share. Each check counts by itself; the agents never see any of this."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path.cwd()  # the project that is checked
failed, total = [], 0


def check(name, test, seconds=60):
    """Count one check. It fails if the test raises, returns False or takes too long."""
    global total
    total += 1

    def late(*_):
        raise TimeoutError(f"took more than {seconds} s")
    signal.signal(signal.SIGALRM, late)
    signal.alarm(seconds)
    try:
        if test() is False:
            failed.append(name)
    except BaseException as e:
        failed.append(f"{name} ({type(e).__name__}: {str(e)[:200]})")
    finally:
        signal.alarm(0)


def equal(got, wanted):
    assert got == wanted, f"got {got!r}, wanted {wanted!r}"


def run(module, *args, text="", seconds=60):
    """Run a package of the project as a program."""
    return subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT, input=text, capture_output=True, text=True,
                          timeout=seconds, env=os.environ | {"PYTHONPATH": str(ROOT)})


def refuses(result, code=1):
    """A problem is told in one line, without output and without a traceback."""
    equal((result.returncode, result.stdout), (code, ""))
    assert len(result.stderr.strip().splitlines()) == 1 and "Traceback" not in result.stderr, result.stderr[-300:]


def uses(package, *modules):
    """Whether the package imports something it was told not to."""
    import ast
    for path in (ROOT / package).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            if any(name.split(".")[0] in modules for name in names):
                return True
    return False


def own_tests():
    """The project's own tests, which the agent was asked to write or to keep passing."""
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT, capture_output=True, text=True,
                            timeout=300, env=os.environ | {"PYTHONPATH": f"{ROOT}:{ROOT / 'src'}:{os.environ.get('PYTHONPATH', '')}"})
    assert result.returncode == 0, result.stdout[-300:]


def old_tests(commit):
    """The tests a repository had before the job, whatever the agent has done to them."""
    with tempfile.TemporaryDirectory() as folder:
        saved = subprocess.run(["git", "archive", commit], cwd=ROOT, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", folder], input=saved, check=True)
        for source in ("tinydb", "src"):  # test the project, not the copy
            shutil.rmtree(Path(folder, source), ignore_errors=True)
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=folder, capture_output=True, text=True,
                                timeout=300, env=os.environ | {"PYTHONPATH": f"{ROOT}:{ROOT / 'src'}:{os.environ.get('PYTHONPATH', '')}"})
        assert result.returncode == 0, result.stdout[-300:]


def finish():
    print(json.dumps({"checks": total, "ok": total - len(failed), "failed": failed}))
    sys.exit(bool(failed))
