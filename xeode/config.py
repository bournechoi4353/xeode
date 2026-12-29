"""Paths and settings. Nothing secret is stored here."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import traceback
from dataclasses import dataclass, field, fields
from pathlib import Path

WINDOWS = sys.platform == "win32"
APART = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {"start_new_session": True}  # for a program that Ctrl-C here mustn't end


def home() -> Path:
    path = Path(os.environ.get("XEODE_HOME") or Path.home() / ".xeode")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def log_error(error: BaseException) -> str:
    """Keep what a report about a bug in xeode needs. Returns what to tell the user."""
    said = re.sub(r"[\w.~+/=-]{40,}", "[hidden]", f"{type(error).__name__}: {error}")[:500]  # it could be a login
    path = home() / "errors.log"
    with open(path, "a", encoding="utf-8", errors="backslashreplace", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {said}\n{''.join(traceback.format_tb(error.__traceback__))}\n")
    return f"That was a bug in xeode, not in your project ({said}). Details for a report are in {path}."


def read(path: Path) -> bytes:
    """Read a file that another window of xeode may just be replacing. For that moment, Windows lets nobody read it."""
    for wait in (*[0.02] * 50, 0):
        try:
            return path.read_bytes()
        except PermissionError:
            if not WINDOWS or not wait or path.is_dir():
                raise
            time.sleep(wait)


def write_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".xeode-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        _replace(tmp, path)
    except BaseException:
        remove(Path(tmp))
        raise


def _replace(new: str, path: Path) -> None:
    """os.replace, which Windows refuses for a file that is read-only, and while another program has it open, such as a virus scanner."""
    for wait in (*[0.05] * 40, 0):
        try:
            return os.replace(new, path)
        except PermissionError:
            if not WINDOWS or not wait or path.is_dir():
                raise
            if path.exists():
                path.chmod(stat.S_IWRITE)
            time.sleep(wait)


def remove(path: Path) -> None:
    """Delete a file, a link, or a folder with all that is in it, if it is there. Windows doesn't delete what is read-only, as most of git's files are."""
    def again(function, name, error):
        if not WINDOWS:
            raise error
        os.chmod(name, stat.S_IWRITE)
        function(name)

    if is_link(path) or not path.is_dir():
        if WINDOWS and path.is_file() and not is_link(path):
            path.chmod(stat.S_IWRITE)
        os.rmdir(path) if path.is_junction() else path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, onexc=again)


def is_link(path: Path) -> bool:
    """Whether a path leads to another place. On Windows, folders have a second kind of link."""
    return path.is_symlink() or path.is_junction()


def lock(file, wait: bool = False) -> bool:
    """Lock an open file until it is closed. Returns whether this program has it now. If not, another one does."""
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt
        while True:
            try:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if not wait:
                    return False
                time.sleep(0.05)
    try:
        fcntl.flock(file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        return True
    except BlockingIOError:
        return False


@dataclass
class Config:
    model: str = ""  # chosen at first sign-in from the account's own list
    effort: str = "medium"
    optimistic: bool = True  # batch work first; reserve detailed review for weak evidence
    small_models: list[str] = field(default_factory=lambda: ["terra", "luna"])  # parts of names; these get rules of their own
    mode: str = "ask"  # or "auto": start without asking before edits and sandboxed commands
    verbosity: str = "low"
    compact_at: int = 60_000  # tokens in context before summarizing
    cold_saves: int = 4_000  # after a break, shorten the history if that sends at least this much less
    record_tokens: int = 4_000  # most tokens of the shortened history
    read_tokens: int = 4_000  # most tokens one read may return
    output_ok_tokens: int = 1_000  # preview size for commands that succeed
    output_fail_tokens: int = 2_500  # preview size for commands that fail
    output_show_tokens: int = 10_000  # preview size for commands that only show files
    agents_tokens: int = 0  # load the full project instructions by default
    plan_tokens: int = 0  # load the full project plan by default
    failures_tokens: int = 500
    max_steps: int = 50  # model calls per user message
    budget: int = 0  # fresh tokens per session; 0 means no limit
    command_timeout: int = 120
    check_retries: int = 2  # times a failing /check is sent back to be fixed
    warn_tokens: int = 20_000  # ask before sending this many uncached tokens; 0 never asks
    map_tokens: int = 0  # size of the code map in each session's start; 0 leaves it out
    image_pixels: int = 1024  # images are shrunk to fit this square
    pieces: bool = True  # once a 3D design stands, each piece of it gets a round of its own
    theme: str = "default"
    vim: bool = False
    alerts: str = "bell"  # or "desktop" or "off"
    alert_after: int = 15  # seconds of work before an alert is worth it
    writable_paths: list[str] = field(default_factory=list)  # extra, for commands
    full_access_projects: list[str] = field(default_factory=list)  # exact roots approved through /access
    readable_paths: list[str] = field(default_factory=list)  # the same on Windows, where they can read only the project and installed programs
    input_cents_per_million: int = 500  # illustrative USD rates for usage and savings
    cached_cents_per_million: int = 25
    output_cents_per_million: int = 2500

    @staticmethod
    def path() -> Path:
        return home() / "config.toml"

    @classmethod
    def load(cls) -> "Config":
        try:
            raw = tomllib.loads(read(cls.path()).decode("utf-8-sig"))
        except FileNotFoundError:
            return cls()
        except tomllib.TOMLDecodeError as e:
            raise SystemExit(f"{cls.path()} is not valid TOML: {e}")
        config = cls()
        for f in fields(cls):
            if f.name in raw:
                value, default = raw[f.name], getattr(config, f.name)
                if type(value) is not type(default):
                    raise SystemExit(f"{cls.path()}: {f.name} should be {type(default).__name__}")
                if f.name.endswith("_cents_per_million") and value < 0:
                    raise SystemExit(f"{cls.path()}: {f.name} cannot be negative")
                setattr(config, f.name, value)
        return config

    def save(self, key: str) -> None:
        """Write one setting, leaving the rest of the file (and comments) alone."""
        line = f"{key} = {json.dumps(getattr(self, key))}"
        path = self.path()
        text = read(path).decode("utf-8-sig").replace("\r\n", "\n") if path.exists() else ""
        pattern = re.compile(rf"^{re.escape(key)}\s*=.*$", re.M)
        if pattern.search(text):
            text = pattern.sub(lambda _: line, text, count=1)
        else:
            text = line + "\n" + text
        write_atomic(path, text.encode())


def load_state() -> dict:
    """Small non-secret facts: the host ID and which options the API refused."""
    try:
        return json.loads(read(home() / "state.json"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(**changes) -> None:
    write_atomic(home() / "state.json", json.dumps(load_state() | changes).encode())
