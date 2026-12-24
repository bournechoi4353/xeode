"""One install brings xeode and its 3D mode, xeode3d."""
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from xeode import __version__

ROOT = Path(__file__).parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
LOCKED = {p["name"]: p for p in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]}


def brought(names):
    """These packages, and all that they need."""
    found, left = set(), list(names)
    while left:
        name = left.pop()
        if name not in found:
            found.add(name)
            package = LOCKED[name]
            left += [d["name"] for group in (package.get("dependencies", []), *package.get("optional-dependencies", {}).values()) for d in group]
    return found


def test_an_install_gets_the_versions_that_were_tested():
    """`uv tool install` doesn't read uv.lock, so pyproject.toml has to name the version of all that only the 3D mode uses."""
    asked = [re.match(r"([\w.-]+)(?:\[\w+\])?(==|>=)([\w.]+)", line).groups() for line in PROJECT["project"]["dependencies"]]
    fixed = {name.lower(): version for name, how, version in asked if how == "=="}
    assert fixed == {name: LOCKED[name]["version"] for name in fixed}
    ours = brought(name.lower().replace("_", "-") for name, how, _ in asked if how == ">=")
    tests = brought(d["name"] for d in LOCKED["xeode"]["dev-dependencies"]["dev"])
    assert set(LOCKED) - set(fixed) - ours - tests == {"xeode", "py-lib3mf"}  # the last one isn't for a Mac


def test_both_have_one_version():
    theirs = re.search(r'__version__ = "(.+)"', (ROOT / "xeode3d/xeode3d/__init__.py").read_text())[1]
    assert __version__ == theirs == PROJECT["project"]["version"] == LOCKED["xeode"]["version"]


def test_xeode_never_loads_the_3d_mode():
    """It only runs it as a command. Its libraries take seconds to load, and its design code belongs in a sandbox."""
    assert not [f.name for f in (ROOT / "xeode").glob("*.py") if re.search(r"^\s*(?:import|from) xeode3d\b", f.read_text(encoding="utf-8"), re.M)]


def test_a_start_loads_only_what_it_needs():
    """Windows opens files slowly, and what checks a new sign-in has many of them."""
    loads = "import sys; from xeode import cli, screen; print(sorted({'jwt', 'cryptography', 'PIL', 'numpy'} & set(sys.modules)))"
    assert subprocess.run([sys.executable, "-c", loads], cwd=ROOT, capture_output=True, text=True).stdout.strip() == "[]"
