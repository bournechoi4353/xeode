"""Isolation for commands: sandbox-exec on macOS, and on Windows what windows.py does."""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import windows
from .config import WINDOWS

SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|AUTH_SOCK", re.I)

PRIVATE_DIRS = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".codex", ".claude", ".config/gh",
    ".config/gcloud", "Library/Keychains", "Library/Cookies", "Library/Mail", "Library/Messages",
    "Library/Safari", "Library/Application Support/Google", "Library/Application Support/Firefox",
    "Library/Application Support/com.apple.TCC",
)
PRIVATE_FILES = (".netrc", ".npmrc", ".pypirc", ".git-credentials", ".claude.json")

# macOS's mktemp ignores TMPDIR when it isn't given a template, and would fail in the sandbox.
MKTEMP = """() { local a; for a in "$@"; do case "$a" in -d|-q|-u|-dq|-qd|-du|-ud) ;; *) command mktemp "$@"; return;; esac; done
command mktemp "$@" "${TMPDIR}tmp.XXXXXXXXXX"; }"""

# What a shell doesn't read as its own text: quotes, escapes, and here-documents, which begin after the line that names their end.
_ASIDE = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?<!<)<<(-?)[ \t]*(['"]?)([\w.-]+)\2|\n""", re.S)
_IN_TMP = re.compile(r"""(?:(>>?[ \t]*)|(?<![^\s<>|&;(=]))(['"]?)/(?:private/)?tmp/((?:[\w.-]|\$\$)+)\2(?![^\s<>|&;)])""")


_user_path = ""  # the PATH as the user has it, once keep_out() has changed xeode's own
# Windows looks for a program in the current folder first, unless this variable is there.
_NOT_HERE, _OURS = "NoDefaultCurrentDirectoryInExePath", "set by xeode"


class SandboxUnavailable(Exception):
    pass


def keep_out(here: Path, writable=()) -> None:
    """Take the folders that commands can write to off xeode's own PATH: the project's, where a virtual environment that is on has one, and those that
    the user opened. What xeode runs itself, such as git, isn't in the sandbox, and a command could put a program with that name there."""
    global _user_path
    _user_path, users = os.environ.get("PATH", ""), Path.home().resolve()
    projects = [p for p in here.parents if (p / ".git").exists() and not users.is_relative_to(p)]  # a .git that git doesn't take for one counts too
    places = [here, *projects, *map(_real, writable)]
    os.environ["PATH"] = os.pathsep.join(p for p in _user_path.split(os.pathsep) if os.path.isabs(p) and not any(holds(place, p) for place in places))
    if WINDOWS:
        os.environ.setdefault(_NOT_HERE, _OURS)
        if own := windows.git_programs():  # the git on the PATH only starts the one in there, which takes a third longer
            os.environ["PATH"] = rf"{own}\bin;{own.parent}\usr\bin;{os.environ['PATH']}"


def holds(place: str | Path, path: str) -> bool:
    """Whether a path is in a folder, whatever the two are called: a name can differ in case or lead through a link."""
    for name in (Path(path), Path(_real(path))):
        for above in (name, *name.parents):
            try:
                if os.path.samefile(above, place):
                    return True
            except OSError:
                pass
    return False


def user_path() -> str:
    """The PATH for commands, which is as the user has it."""
    return _user_path or os.environ.get("PATH", "")


def user_environment() -> dict[str, str]:
    """The variables as the user has them, without what keep_out() changed."""
    return {k: v for k, v in os.environ.items() if v != _OURS} | {"PATH": user_path()}


def which(name: str) -> str | None:
    """Where commands find a program."""
    return shutil.which(name, path=user_path())


class Process(subprocess.Popen):
    """A program in a process group of its own. windows.Process is the same for Windows."""

    def __init__(self, args: list[str], cwd: Path, env: dict[str, str], mark: str = ""):
        super().__init__(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        self.mark = mark

    def end(self) -> bool:
        """End it and everything it started. Returns whether all of it is gone."""
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.wait()
        return not self.mark or end_all(self.mark)

    def close(self) -> None:
        """Only Windows has something to close."""


@dataclass
class Command:
    """A command that is ready to start."""
    args: list[str]
    mark: str = ""  # on macOS: the name of its sandbox, if all that is in there has to be ended
    env: dict[str, str] = field(default_factory=dict)  # more variables
    place: windows.Containment | None = None  # on Windows: what it runs in
    held: list[Path] = field(default_factory=list)  # and folders that nobody can rename in the meantime

    def start(self, cwd: Path, env: dict[str, str]) -> "Process | windows.Process":
        env = env | self.env
        return windows.Process(self.args, cwd, env, self.place, self.held) if WINDOWS else Process(self.args, cwd, env, self.mark)


def missing() -> str:
    """Why commands can't be contained here, or nothing if they can. Then each one needs the user's yes."""
    return windows.trouble() if WINDOWS and windows.git_programs() else ""


def text(data: bytes) -> str:
    """What a program printed."""
    return windows.text(data) if WINDOWS else data.decode("utf-8", "replace")


def _quote(path: str | Path) -> str:
    return json.dumps(str(path), ensure_ascii=False)


def _real(path: str | Path) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _steps(path: str | Path) -> list[str]:
    """Each folder and link that a path leads through, with itself. Who can replace one of them decides where the path leads."""
    at, parts, steps = "/", os.path.join(os.getcwd(), os.path.expanduser(path)).split("/")[::-1], []
    while parts and len(steps) < 200:  # links can go round in a circle
        part = parts.pop()
        if part == "..":
            at = os.path.dirname(at)
        elif part not in ("", "."):
            steps.append(os.path.join(at, part))
            if os.path.islink(steps[-1]):
                to = os.readlink(steps[-1])
                at, parts = "/" if to.startswith("/") else at, parts + to.split("/")[::-1]
            else:
                at = steps[-1]
    return steps


def _opened(folders: Iterable[str], places: Iterable[str | Path]) -> list[str]:
    """Where the folders lead that the user opened. In a place where commands can write, one could have become a link to anywhere, so there it doesn't count."""
    real = {os.path.abspath(os.path.expanduser(p)): _real(p) for p in folders}
    around, same = [*map(str, places), *real.values()], os.path.normcase  # Windows doesn't mind the case of a name
    return [to for p, to in real.items() if same(p) == same(to) or not any(same(p) != same(place) and Path(p).is_relative_to(place) for place in around)]


def _pattern(path: str | Path) -> str:
    """A path in a pattern of the profile, where nothing makes a quote part of the text."""
    return re.escape(_real(path)).replace('"', ".")


def profile(root: Path, tmp: Path, *, private: Path, network: bool, writable=(), readonly: bool = False,
            data: Path | None = None, making: bool = False, ssh: bool = False, mark: str = "") -> str:
    """Later rules win, so exceptions come last. data: the folder with the project's git data. mark: the command may change git's
    settings, and with making also make repositories; end_all(mark) and git.Settings.check() have to follow."""
    outside = [data] if data and not Path(_real(data)).is_relative_to(_real(root)) else []  # of a worktree or a submodule
    places = (tmp,) if readonly else (root, tmp, *outside, *writable)
    writes = [f"(subpath {_quote(_real(p))})" for p in places]
    steps = " ".join(f"(literal {_quote(step)})" for step in sorted({step for p in places for step in _steps(p)}))
    secrets = [f"(subpath {_quote(_real(Path.home() / p))})" for p in PRIVATE_DIRS]
    secrets += [f"(literal {_quote(_real(Path.home() / p))})" for p in PRIVATE_FILES]
    secrets.append(f"(subpath {_quote(_real(private))})")
    ssh_dir = _pattern(Path.home() / ".ssh")
    # A changed hook or setting would run later, outside the sandbox.
    git = [_pattern(root) + r"/(.*/)?\.git", *map(_pattern, outside)]
    kept = [f'(regex #"^{g}/((modules|worktrees)/.*/)?(hooks|config|config\\.worktree|commondir)(/|$)")' for g in git]
    kept += [f'(regex #"^{git[0]}$")']
    if making:  # what is there already
        kept = [f'(literal {_quote(_real(root) + "/.git")})', f'(regex #"^{_pattern(data)}/(hooks|commondir)(/|$)")'] if data else []
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "" if network else "(deny network*)",
        # Keychain, and ways to have another process do the work outside the sandbox.
        '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd")'
        ' (global-name "com.apple.securityd.xpc") (global-name "com.apple.secd")'
        ' (global-name "com.apple.pasteboard.1"))',
        f'(deny mach-lookup (global-name "{mark}.out"))' if mark else "",  # tells this sandbox from others
        "(deny signal)",  # xeode itself, or an editor with unsaved work
        "(allow signal (target same-sandbox))",
        "(deny appleevent-send)",
        "(deny lsopen)",
        "(deny process-exec (literal \"/bin/launchctl\") (literal \"/usr/bin/open\")"
        " (literal \"/usr/bin/crontab\") (literal \"/usr/bin/at\"))",
        "(deny file-write*)",
        f"(allow file-write* {' '.join(writes)})",
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")'
        ' (literal "/dev/stdout") (literal "/dev/stderr") (subpath "/dev/fd"))',
        f"(deny file-write* {' '.join(kept)})" if kept else "",
        "" if readonly else f'(allow file-write-unlink (regex #"^{_pattern(root)}/.+/\\.git(/|$)"))',  # a cloned folder can go
        f'(allow file-write* (regex #"^{_pattern(data)}/config(\\.worktree)?$"))' if data and mark and not readonly else "",
        f"(deny file-read* file-write* {' '.join(secrets)})",  # also in a folder that the user opened: xeode's own says which MCP servers to start
        # What ssh needs beside the user's agent. The keys themselves stay out of reach.
        f'(allow file-read* (literal {_quote(_real(Path.home() / ".ssh"))}) (regex #"^{ssh_dir}/(known_hosts2?|config|[^/]+\\.pub)$") (regex #"^{ssh_dir}/config\\.d(/|$)"))' if ssh else "",
        f"(allow file-read* file-write* (subpath {_quote(_real(tmp))}))",
        # These folders stay where they are. With a link in place of one, the next command could write wherever that leads.
        f"(deny file-write-unlink {steps})",
        f"(deny file-write-create (require-all (vnode-type SYMLINK) (require-any {steps})))",
    ])


def command(script: str, root: Path, tmp: Path, *, private: Path, network=False, readable: Iterable[str] = (), closed: Iterable[Path] = (),
            held: Iterable[Path] = (), unrestricted: bool = False, **rules) -> Command:
    """Only Windows needs these. readable: folders the user opened, where commands don't see much. closed: files and folders of git that the command
    can't change, and held: folders it can't rename, where rules have no patterns."""
    for place in (root, tmp):
        if os.path.normcase(_real(place)) != os.path.normcase(place):
            raise SandboxUnavailable(f"{place} leads to {_real(place)} now. The user has to start xeode again.")
    if unrestricted and not rules.get("readonly"):
        if not WINDOWS:
            return Command(["/bin/bash", "-c", script])
        if not windows.git_programs():
            raise SandboxUnavailable("Commands require Git for Windows.")
        args, env = windows.bash(script, unrestricted=True)
        return Command(args, env=env)
    if WINDOWS:
        return _on_windows(script, root, tmp, private, network, [*map(_real, readable), *map(str, closed)], [*held], **rules)
    if sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"):
        raise SandboxUnavailable("Commands need the macOS sandbox, which isn't available here.")
    return Command(["/usr/bin/sandbox-exec", "-p", profile(root, tmp, private=private, network=network, **rules), "/bin/bash", "-c", script], rules.get("mark", ""))


def _on_windows(script: str, root: Path, tmp: Path, private: Path, network: bool, readable: list[str], held: list[Path], *,
                writable=(), readonly: bool = False, data: Path | None = None, **_) -> Command:
    if not windows.git_programs():
        raise SandboxUnavailable("Commands run in the shell of Git for Windows, which isn't installed. The user can get it with: winget install Git.Git")
    (tmp / "cache").mkdir(parents=True, exist_ok=True)
    args, env = windows.bash(script)
    if missing():
        return Command(args, env=env)
    project = [root, *([data] if data and not data.is_relative_to(root) else [])]
    can_write = [str(p) for p in ([tmp] if readonly else [*project, tmp, *_opened(writable, [*project, tmp])])]
    can_read = [str(windows.git_programs().parent), *windows.programs(user_path(), can_write, root), *readable, *map(str, project if readonly else [])]
    above = {str(p) for p in (*root.parents, *tmp.parents)}  # tools look for their settings in there, and some fail where they may not even look
    listed = sorted(p for p in above if not any(windows.within(p, place) for place in (*can_read, *can_write)))  # in both lists, it would be closed
    may = windows.spec(writable=can_write, readable=can_read, denied=windows.private(private), listed=listed, network=network)
    return Command(args, env=env, held=held, place=windows.Containment(may))


def scratch(script: str, tmp: Path, writable=()) -> str:
    """A script that keeps its own files in tmp instead of /tmp, which is closed: those it writes there with > or >>, and those an earlier one did.

    Only the shell's own words change, so a /tmp in code that the script writes stays as it is."""
    if "/tmp/" not in script or any(Path(_real("/tmp")).is_relative_to(_real(p)) for p in writable):
        return script
    own, at, ends = "", 0, []  # as long as the script
    while found := _ASIDE.search(script, at):
        own, at = own + script[at:found.start()], found.end()
        if found[3]:
            ends.append((r"\t*" if found[1] else "") + re.escape(found[3]))
        elif found[0] == "\n":
            for end in ends:
                last = re.compile(rf"^{end}$", re.M).search(script, at)
                at = last.end() if last else len(script)
            ends = []
        plain = found[3] or found[0] == "\n" or _IN_TMP.fullmatch(found[0])
        own += (found[0] if plain else "").ljust(at - found.start(), "_")
    own += script[at:]
    uses = list(_IN_TMP.finditer(own))
    names = {use[3] for use in uses if use[1] or (tmp / use[3]).exists()}
    for use in reversed(uses):
        if use[3] in names and not os.path.lexists(f"/tmp/{use[3]}"):
            script = f'{script[:use.start()]}{use[1] or ""}"$TMPDIR"/{use[3]}{script[use.end():]}'
    return script


def wants_tmp(text: str) -> bool:
    """Whether a text speaks of /tmp itself or of something that isn't there yet, such as a file to write to it."""
    names = re.findall(r"(?<![\w.-])(?:/private)?/tmp\b/?([\w.-]*)", text)
    return any(not name.strip(".") or not os.path.lexists(f"/tmp/{name}") for name in names)


def new_mark() -> str:
    """A name for one sandbox, or nothing where its processes can't be told from others. On Windows they are always in one job."""
    return f"xeode.{uuid.uuid4().hex}" if WINDOWS or _within(os.getpid(), "xeode") is False else ""


def _within(pid: int, mark: str) -> bool | None:
    """Whether a process is in the sandbox with this mark: that one denies {mark}.out, others allow or deny both names."""
    try:
        check = ctypes.CDLL(None).sandbox_check
    except (AttributeError, OSError):
        return None
    check.argtypes, check.restype = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int], ctypes.c_int
    denied = [check(pid, b"mach-lookup", 0x40000002, ctypes.c_char_p(f"{mark}.{way}".encode())) for way in ("in", "out")]  # by name, unlogged
    return denied == [0, 1]


def end_all(mark: str) -> bool:
    """End everything that is still running in a sandbox, also what left the command's process group. Returns whether it worked."""
    system, last, asked = ctypes.CDLL(None), time.monotonic() + 5, set()
    while True:
        pids = (ctypes.c_int * (system.proc_listallpids(None, 0) + 500))()
        count = system.proc_listallpids(pids, ctypes.sizeof(pids))
        left = [pid for pid in pids[:max(count, 0)] if pid > 0 and _within(pid, mark)]
        if not left or time.monotonic() > last:
            return not left and count > 0
        for pid in left:  # asked first, so that git can take its lock files away
            try:
                os.kill(pid, signal.SIGKILL if pid in asked else signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            asked.add(pid)
        time.sleep(0.2 if len(asked) == len(left) else 0.02)


def environment(tmp: Path, network: bool = False) -> dict[str, str]:
    env = {k: v for k, v in user_environment().items() if not SECRET_NAME.search(k)}
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    env |= {f"GIT_CONFIG_KEY_{n}": "gc.autoDetach", f"GIT_CONFIG_VALUE_{n}": "false",  # it would be ended halfway
            f"GIT_CONFIG_KEY_{n + 1}": "core.safecrlf", f"GIT_CONFIG_VALUE_{n + 1}": "false",  # no word about each file with other line endings
            "GIT_CONFIG_COUNT": str(n + 2)}
    env |= windows.environment(tmp, user_path()) if WINDOWS else {"TMPDIR": f"{tmp}/", "BASH_FUNC_mktemp%%": MKTEMP}
    if network:
        # Public network access must not invoke a host credential helper. An
        # explicitly approved Lender can still append its own temporary helper.
        env |= {"GIT_CONFIG_COUNT": str(n + 3), f"GIT_CONFIG_KEY_{n + 2}": "credential.helper",
                f"GIT_CONFIG_VALUE_{n + 2}": "", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GH_PROMPT_DISABLED": "1"}
    if not network:  # trying again only takes time
        env |= {"npm_config_fetch_retries": "0", "PIP_RETRIES": "0"}
    return env | {
        "XDG_CACHE_HOME": str(tmp / "cache"), "npm_config_cache": str(tmp / "npm"), "GOCACHE": str(tmp / "go"),
        # Plain, quiet output costs fewer tokens.
        "XEODE": "1", "NO_COLOR": "1", "TERM": "dumb", "CI": "1", "PAGER": "cat", "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "npm_config_fund": "false",
        "npm_config_audit": "false",
    }
