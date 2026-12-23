"""The xeode3d command."""
import os
import sys


def main() -> None:
    """Start again with -I. It keeps PYTHONPATH and the user's own packages out, since those belong to another Python and can break ours."""
    os.execv(sys.executable, [sys.executable, "-I", "-m", "xeode3d.cli", *sys.argv[1:]])
