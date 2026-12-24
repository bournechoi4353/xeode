"""The xeode3d command."""
import os
import subprocess
import sys

PYTHON = [sys.executable, "-I", "-X", "utf8"]  # how every Python here starts: with nothing of the user's own Python, and with UTF-8 on Windows too


def main() -> None:
    """Start again with -I. It keeps PYTHONPATH and the user's own packages out, since those belong to another Python and can break ours."""
    command = [*PYTHON, "-m", "xeode3d.cli", *sys.argv[1:]]
    if os.name != "nt":
        os.execv(sys.executable, command)
    process = subprocess.Popen(command)  # on Windows, os.exec would let the terminal go on before we are done
    while True:
        try:
            sys.exit(process.wait())
        except KeyboardInterrupt:  # it gets that too, and ends by itself
            pass
