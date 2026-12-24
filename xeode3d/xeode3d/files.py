"""Reading and writing the files of a design, safely when several programs use the same folder.

The viewer runs outside the sandbox of the CLI that works on a design, so it can open files that the CLI's commands can't.
A link in the design could lead it to them. That is why nothing here follows one; Project.own() sees to the folders."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import InUse, Linked


def here(path, flags: int) -> int:
    """Lets open() refuse a link."""
    for wait in (*[.02] * 50, 0):
        if os.path.islink(path):
            raise Linked(f"{os.path.basename(path)} is a link. xeode3d only works with what is in the design's own folder, so put the file itself there")
        try:
            return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o644)
        except PermissionError:  # on Windows, this also comes in the moment when another program replaces the file
            if os.name != "nt" or not wait or os.path.isdir(path):
                raise
            time.sleep(wait)


def read(path: Path) -> bytes:
    with open(path, "rb", opener=here) as file:
        return file.read()


def read_text(path: Path, errors: str = "strict") -> str:
    with open(path, encoding="utf-8", errors=errors, opener=here) as file:
        return file.read()


def own_input():
    """Take what is said to this program for ourselves, and leave an empty input to all else. On Windows, while a thread waits for input, nobody
    else can even look at it: loading numpy, for example, would wait until the next line comes."""
    ours, empty = os.dup(0), os.open(os.devnull, os.O_RDONLY)
    os.dup2(empty, 0)
    os.close(empty)
    return open(ours, encoding="utf-8", errors="replace")


def drop_links(folder: Path) -> None:
    """Remove everything that isn't a folder or a file of its own, such as a link to somewhere else."""
    for at, folders, files in os.walk(folder):
        for name in (*folders, *files):
            found = os.lstat(path := os.path.join(at, name))
            if os.path.isjunction(path) or not (stat.S_ISDIR(found.st_mode) or stat.S_ISREG(found.st_mode) and found.st_nlink == 1):
                os.unlink(path)


def _when_free(do, *paths) -> None:
    """Windows refuses to rename or delete what a program has open, and a virus scanner opens every new file. So this tries again for two seconds."""
    for wait in (*[.05] * 40, 0):
        try:
            return do(*paths)
        except PermissionError:
            if os.name != "nt":
                raise
            if not wait:
                name = next((os.path.basename(p) for p in reversed(paths) if os.path.exists(p)), "a file")
                raise InUse(f"{name} can't be changed now: another program has it open, or it is read-only. Close it there and try again") from None
            time.sleep(wait)


def move(old, new) -> None:
    """Rename a file or a folder. A file that is already there is replaced."""
    _when_free(os.replace, old, new)


def remove(path) -> None:
    """Delete a file, if it is there."""
    _when_free(lambda path: Path(path).unlink(missing_ok=True), path)


def clear(folder: Path) -> None:
    """Delete a folder with all that is in it, as far as that works."""
    for wait in (*[.05] * 10, 0):
        shutil.rmtree(folder, ignore_errors=True)
        if os.name != "nt" or not folder.exists():
            return
        time.sleep(wait)


def write(path: Path, data: bytes, private: bool = False) -> None:
    """Replace a file in one step, so a reader never sees half of it. private: other users of this computer can't read it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600 if private else 0o644)
        move(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, value, private: bool = False) -> None:
    write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode(), private)


def read_json(path: Path, default=None):
    """What a file of ours holds, or `default` if it is missing or damaged."""
    try:
        return json.loads(read(path))
    except (OSError, ValueError):
        return default


def _hold(file, wait: bool) -> bool:
    """Lock an open file. The system lets go when it closes, even after a crash."""
    try:
        import fcntl
    except ImportError:
        import msvcrt
        while True:
            try:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if not wait:
                    return False
                time.sleep(.05)
    try:
        fcntl.flock(file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        return True
    except BlockingIOError:
        return False


@contextmanager
def locked(path: Path):
    """Wait until no other program holds this lock, then hold it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", opener=here) as file:
        _hold(file, wait=True)
        yield


@contextmanager
def hold_open(path: Path):
    """Hold this lock if it is free, and carry on either way. busy() then tells others that we run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", opener=here) as file:
        _hold(file, wait=False)
        yield


def busy(path: Path) -> bool:
    """Whether another program holds this lock now."""
    try:
        with open(path, "a", opener=here) as file:
            return not _hold(file, wait=False)
    except OSError:
        return False
