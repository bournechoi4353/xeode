"""Isolation for code the model wrote.

macOS: sandbox-exec blocks the network, other programs, writing anywhere but a scratch folder, reading the user's
files, and leaving links, which could lead the program that takes over the results to such a file. A sandbox can't start inside another one, so when a CLI such as xeode already runs commands in a
sandbox, that outer one applies instead. Everywhere, guard() adds checks inside Python; those stop mistakes, not
an attacker."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

TOOL = "/usr/bin/sandbox-exec"


def kind() -> str:
    """own: we can start one. outer: we are already in one. none: this system has none we support."""
    if sys.platform != "darwin" or not os.path.exists(TOOL):
        return "none"
    probe = subprocess.run([TOOL, "-p", "(version 1)(allow default)", "/usr/bin/true"], capture_output=True)
    return "own" if probe.returncode == 0 else "outer"


def _paths(verb: str, paths) -> str:
    return " ".join(f"({verb} {json.dumps(p, ensure_ascii=False)})" for p in paths)


def _real(*paths) -> list[str]:
    return [os.path.realpath(p) for p in paths]


def python_dirs() -> list[str]:
    return [sys.prefix, sys.base_prefix, sys.exec_prefix, str(Path(__file__).parent)]


def profile(scratch: Path, readable) -> str:
    """Later rules win. readable: real paths. They aren't looked up here, since a link in a design could lead to anything."""
    return "\n".join([
        "(version 1)", "(allow default)", "(deny network*)",
        '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd")'
        ' (global-name "com.apple.securityd.xpc") (global-name "com.apple.secd") (global-name "com.apple.pasteboard.1"))',
        "(deny appleevent-send)", "(deny lsopen)",
        f"(deny process-exec*) (allow process-exec* {_paths('subpath', _real(*python_dirs()))})",
        "(deny file-write*)",
        f"(allow file-write* {_paths('subpath', _real(scratch))})",
        "(deny file-write-create (require-not (require-any (vnode-type REGULAR-FILE) (vnode-type DIRECTORY)))) (deny file-link)",
        '(allow file-write-data (literal "/dev/null") (literal "/dev/stdout") (literal "/dev/stderr") (subpath "/dev/fd"))',
        f"(deny file-read-data {_paths('subpath', _real(Path.home(), '/Users', '/Volumes', '/private/tmp', '/private/var/folders'))})",
        f"(allow file-read-data {_paths('subpath', [*_real(*python_dirs(), scratch), *map(str, readable)])})",
    ])


def wrap(command: list[str], scratch: Path, readable) -> tuple[list[str], str]:
    which = kind()
    return ([TOOL, "-p", profile(scratch, readable), *command] if which == "own" else command), which


def guard(scratch: str, readable: list[str], program: str = "") -> None:
    """Refuse files, network and programs from inside Python. Can't be undone in this process.

    program: a script that this Python may still run, in a process of its own, and stop."""
    allowed = [p + os.sep for p in (*_real(scratch, *python_dirs()), *readable, "/System", "/Library/Fonts", "/usr/share")]
    writable = os.path.realpath(scratch) + os.sep

    def hook(event: str, args: tuple) -> None:
        if event == "open" and isinstance(args[0], (str, bytes)):
            path = os.path.realpath(os.fsdecode(args[0]))
            writing = bool((args[2] or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)) if len(args) > 2 else False
            if path.startswith("/dev/"):
                return
            if (writing and not path.startswith(writable)) or not any((path + os.sep).startswith(a) for a in allowed):
                raise PermissionError(f"model.py can't open {path}")
        elif program and (event == "os.kill" or event == "subprocess.Popen" and list(args[1][:3]) == [sys.executable, "-I", program]):
            return
        elif event.split(".")[0] in ("socket", "subprocess", "webbrowser") or event in (
                "os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "os.remove", "os.rename", "os.rmdir", "os.kill", "os.symlink", "os.link"):
            if event in ("os.remove", "os.rename", "os.rmdir") and os.path.realpath(os.fsdecode(args[0])).startswith(writable):
                return
            raise PermissionError(f"model.py can't use {event}")
    sys.addaudithook(hook)
