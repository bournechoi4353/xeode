"""Isolation for commands. macOS uses sandbox-exec; other systems need their own version."""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import signal
import sys
import time
import uuid
from pathlib import Path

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


class SandboxUnavailable(Exception):
    pass


def keep_out(here: Path, writable=()) -> None:
    """Take the folders that commands can write to off xeode's own PATH: the project's, where a virtual environment that is on has one, and those that
    the user opened. What xeode runs itself, such as git, isn't in the sandbox, and a command could put a program with that name there."""
    global _user_path
    _user_path, users = os.environ.get("PATH", ""), Path.home().resolve()
    projects = [p for p in here.parents if (p / ".git").exists() and not users.is_relative_to(p)]  # a .git that git doesn't take for one counts too
    places = [here, *projects, *map(_real, writable)]
    os.environ["PATH"] = os.pathsep.join(p for p in _user_path.split(os.pathsep) if os.path.isabs(p) and not any(_holds(place, p) for place in places))


def _holds(place: str | Path, path: str) -> bool:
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


def which(name: str) -> str | None:
    """Where commands find a program."""
    return shutil.which(name, path=user_path())


def _quote(path: str | Path) -> str:
    return json.dumps(str(path), ensure_ascii=False)


def _real(path: str | Path) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _pattern(path: str | Path) -> str:
    """A path in a pattern of the profile, where nothing makes a quote part of the text."""
    return re.escape(_real(path)).replace('"', ".")


def profile(root: Path, tmp: Path, *, private: Path, network: bool, writable=(), readonly: bool = False,
            data: Path | None = None, making: bool = False, ssh: bool = False, mark: str = "") -> str:
    """Later rules win, so exceptions come last. data: the folder with the project's git data. mark: the command may change git's
    settings, and with making also make repositories; end_all(mark) and git.Settings.check() have to follow."""
    outside = [data] if data and not Path(_real(data)).is_relative_to(_real(root)) else []  # of a worktree or a submodule
    writes = [f"(subpath {_quote(_real(p))})" for p in ((tmp,) if readonly else (root, tmp, *outside, *writable))]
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
        f"(deny file-read* {' '.join(secrets)})",
        # What ssh needs beside the user's agent. The keys themselves stay out of reach.
        f'(allow file-read* (literal {_quote(_real(Path.home() / ".ssh"))}) (regex #"^{ssh_dir}/(known_hosts2?|config|[^/]+\\.pub)$") (regex #"^{ssh_dir}/config\\.d(/|$)"))' if ssh else "",
        f"(allow file-read* file-write* (subpath {_quote(_real(tmp))}))",
    ])


def command(script: str, root: Path, tmp: Path, *, private: Path, network=False, **rules) -> list[str]:
    if sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"):
        raise SandboxUnavailable("Commands need the macOS sandbox, which isn't available here.")
    return ["/usr/bin/sandbox-exec", "-p", profile(root, tmp, private=private, network=network, **rules), "/bin/bash", "-c", script]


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
    """A name for one sandbox, or nothing where its processes can't be told from others."""
    return f"xeode.{uuid.uuid4().hex}" if _within(os.getpid(), "xeode") is False else ""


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


def environment(tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    return env | {
        f"GIT_CONFIG_KEY_{n}": "gc.autoDetach", f"GIT_CONFIG_VALUE_{n}": "false", "GIT_CONFIG_COUNT": str(n + 1),  # it would be ended halfway
        "PATH": user_path(), "TMPDIR": f"{tmp}/", "BASH_FUNC_mktemp%%": MKTEMP, "XDG_CACHE_HOME": f"{tmp}/cache", "npm_config_cache": f"{tmp}/npm",
        # Plain, quiet output costs fewer tokens.
        "XEODE": "1", "NO_COLOR": "1", "TERM": "dumb", "CI": "1", "PAGER": "cat", "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "npm_config_fund": "false",
        "npm_config_audit": "false",
    }
