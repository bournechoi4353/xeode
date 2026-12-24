"""Isolation for code the model wrote.

macOS: sandbox-exec blocks the network, other programs, writing anywhere but a scratch folder, reading the user's
files, and leaving links, which could lead the program that takes over the results to such a file. Windows 11: its process
security environments do the same, except that Windows' own programs can run, with the same limits; see windows.py in xeode.
A sandbox can't start inside another one, so when a CLI such as xeode already runs commands in a sandbox, that outer one
applies instead. Everywhere, guard() adds checks inside Python; those stop mistakes, not an attacker."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import IO

from .start import PYTHON

TOOL = "/usr/bin/sandbox-exec"
NOT_BEGUN = 0xC0000142  # how a sandboxed program on a busy Windows PC may end before it has done anything; start it again


def kind() -> str:
    """own: we can start one. outer: we are already in one. none: this system has none we support."""
    if sys.platform == "win32":
        from xeode import windows
        return "outer" if windows.contained() else "own" if windows.supported() and windows.desktop() else "none"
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


def start(command: list[str], scratch: Path, readable, env: dict[str, str], errors: IO):
    """Start a program in our sandbox, if we can have one. errors: an open file for what it says there. Returns the process, and kind()."""
    which, apart = kind(), {"start_new_session": True}
    if sys.platform == "win32":
        if command[0] == sys.executable:  # it only starts the real one, which takes this from it; multiprocessing does the same
            command, env = [sys._base_executable, *command[1:]], env | {"__PYVENV_LAUNCHER__": sys.executable}
        if which == "own":
            from xeode import windows
            # Unlike macOS, Windows would open the folder that a link among these leads to.
            own = [str(p) for p in readable if os.path.normcase(os.path.realpath(p)) == os.path.normcase(p)]
            place = windows.Containment(windows.spec(writable=[str(scratch)], readable=[*_real(*python_dirs()), *own]))
            return windows.Process(command, scratch, env, place, talks=True, errors=errors), which
        apart = {"creationflags": subprocess.CREATE_NO_WINDOW}
    elif which == "own":
        command = [TOOL, "-p", profile(scratch, readable), *command]
    return subprocess.Popen(command, cwd=scratch, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, **apart), which


def _runs(command, program: str) -> bool:
    """Whether a command runs a script with our Python. Windows has commands as one text."""
    begins = [*PYTHON, program]
    return f"{command} ".startswith(subprocess.list2cmdline(begins) + " ") if isinstance(command, str) else list(command[:len(begins)]) == begins


def guard(scratch: str, readable: list[str], program: str = "") -> None:
    """Refuse files, network and programs from inside Python. Can't be undone in this process.

    program: a script that this Python may still run, in a process of its own, and stop."""
    system = [os.environ.get("SYSTEMROOT", r"C:\Windows")] if os.name == "nt" else ["/System", "/Library/Fonts", "/usr/share"]
    allowed = [os.path.normcase(p) + os.sep for p in (*_real(scratch, *python_dirs()), *readable, *system)]
    writable, devices = allowed[0], "\\\\.\\nul" if os.name == "nt" else "/dev/"
    begun = []  # Windows asks a second time for each program, and then without a command that can be read

    def real(path) -> str:
        return os.path.normcase(os.path.realpath(os.fsdecode(path)))  # on Windows, letter case doesn't count

    def hook(event: str, args: tuple) -> None:
        if event == "open" and isinstance(args[0], (str, bytes)):
            path = real(args[0])
            writing = bool((args[2] or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)) if len(args) > 2 else False
            if path.startswith(devices):
                return
            if (writing and not path.startswith(writable)) or not any((path + os.sep).startswith(a) for a in allowed):
                raise PermissionError(f"model.py can't open {path}")
        elif program and event == "subprocess.Popen" and _runs(args[1], program):
            begun.append(program)
        elif event == "_winapi.CreateProcess" and begun:
            begun.clear()
        elif program and event == "os.kill":
            return
        elif event.split(".")[0] in ("socket", "subprocess", "webbrowser", "winreg") or event in (
                "os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "os.remove", "os.rename", "os.rmdir", "os.kill", "os.symlink", "os.link",
                "os.startfile", "_winapi.CreateProcess", "_winapi.CreateJunction"):
            if event in ("os.remove", "os.rename", "os.rmdir") and real(args[0]).startswith(writable):
                return
            raise PermissionError(f"model.py can't use {event}")
    sys.addaudithook(hook)
