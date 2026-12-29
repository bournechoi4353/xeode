"""Git for commands in the sandbox, which makes two things hard.

A login for GitHub is in the Keychain, where commands can't reach. An approved command is lent it for as long as it runs.
Git's settings and hooks can name programs, and those would run later, outside the sandbox. So the settings are checked
after each command: what can't run anything may change, the rest is put back."""
from __future__ import annotations

import base64
import hmac
import os
import queue
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import windows
from .config import APART, WINDOWS, is_link, remove, write_atomic
from .journal import GIT

GITHUB = "github.com"
NAMES = {GITHUB: "GitHub", "gitlab.com": "GitLab", "bitbucket.org": "Bitbucket"}
START = r"""(?:^|[\s;&|(`{!])(?:(?:[a-zA-Z]:)?/\S*/|["'](?:[a-zA-Z]:)?/[^"'\n]*/)?"""  # where a command can begin, with the folder it is in
CALL = re.compile(START + r"""(git|gh)(?:\.exe)?["']?(?=\s)([^;&|\n]*)""")
REACHES = re.compile(r"\b(?:push|pull|fetch|clone|ls-remote|submodule|lfs|remote\s+(?:update|show|prune|set-head|add\s+-f))\b")
MESSAGE = re.compile(r"""\s(?:-[a-zA-Z]*m|--message)(?:\s*|=)(?:'[^']*'|"(?:\\.|[^"\\])*")""")
# These make repositories, whose settings and hooks have to be written for that.
MAKES = re.compile(
    START + r"""(?:git(?:\.exe)?["']?\s[^;&|\n]*\b(?:init|clone|submodule|worktree|subtree)\b|gh(?:\.exe)?["']?\s+repo\s+(?:create|clone|fork)\b"""
    r"|(?:cargo|uv|poetry|hatch|pdm|rails|ng|flutter|mix|bundle|composer|swift|dotnet|npm|pnpm|yarn|bun)\s[^;&|\n]*\b(?:new|init|create|create-project|gem|generate)\b"
    r"|(?:npx|bunx|pnpx|uvx|pnpm\s+dlx|yarn\s+dlx)\s[^;&|\n]*\b(?:create|init|new|degit|cookiecutter|copier)|(?:cookiecutter|copier|degit)\s)")
SCHEMES = ("https", "http", "ssh", "git", "file")  # what git reaches without a helper program
HARMLESS = re.compile(r"""
    core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks|autocrlf|safecrlf|eol|quotepath|longpaths|abbrev
      |compression|sparsecheckout|sparsecheckoutcone) | index\.sparse
  | branch\..+\.(remote|pushremote|merge|rebase|description|gh-merge-base|vscode-merge-base|github-pr-owner-number)
  | branch\.(sort|autosetupmerge|autosetuprebase)
  | remote\..+\.(fetch|push|tagopt|prune|prunetags|mirror|promisor|partialclonefilter|skipdefaultupdate|gh-resolved) | remote\.pushdefault
  | submodule\..+\.(active|branch|ignore|shallow|fetchrecursesubmodules) | submodule\.(recurse|active)
  | extensions\.(objectformat|compatobjectformat|refstorage|partialclone|worktreeconfig)
  | user\.(name|email|useconfigonly) | init\.defaultbranch | pull\.(rebase|ff) | push\.(default|autosetupremote|followtags) | fetch\.(prune|prunetags|parallel)
  | rebase\.(autostash|autosquash|updaterefs) | merge\.(ff|conflictstyle|renames|stat|log) | rerere\.(enabled|autoupdate)
  | diff\.(renames|algorithm|colormoved|noprefix|mnemonicprefix|context) | log\.(date|decorate|follow) | commit\.verbose | tag\.sort
  | (color|column|advice|status)\..+ | http\.(postbuffer|version|lowspeedlimit|lowspeedtime) | lfs\.repositoryformatversion | lfs\..+\.(access|locksverify)
""", re.X | re.I)
URLS = re.compile(r"(remote|submodule)\..+\.(url|pushurl)", re.I)


def _ask(*args: str, data: bytes = b"") -> str | None:
    """What git says, or None when it fails. Nothing that a project's settings name is run."""
    try:
        out = subprocess.run([*GIT, *args], input=data, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.decode("utf-8", "replace") if out.returncode == 0 else None


def _outside(args: list[str], data: str = "") -> str:
    """Run a tool with the user's own settings, from a folder without a project whose settings would count too."""
    drop = ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_COUNT")
    env = {k: v for k, v in os.environ.items() if k not in drop} | {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GH_PROMPT_DISABLED": "1"}
    try:
        out = subprocess.run(args, input=data, env=env, cwd="/", capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout if out.returncode == 0 else ""


# -- logins ------------------------------------------------------------------------

def called(host: str) -> str:
    return NAMES.get(host, host)


def hosts(command: str, root: Path) -> tuple[set[str], set[str]]:
    """Which git hosts a command itself says it talks to, and which of them over SSH."""
    calls = CALL.findall(command)
    found, over = {GITHUB} if any(tool == "gh" for tool, _ in calls) else set(), set()
    if any(tool == "git" and REACHES.search(rest) for tool, rest in calls):
        command = MESSAGE.sub(" ", command)
        remotes = (_ask("-C", str(root), "remote", "-v") or "").splitlines()
        named = [row for row in remotes if row.split("\t")[0] in re.split(r"[\s/:'\"]+", command)]
        urls = "\n".join([command, *(named or ([] if re.search(r"://|\w@[\w.-]+:", command) else remotes))])  # any could be meant
        found |= set(re.findall(r"https://(?:[^\s/@'\"]+@)?([\w.-]+(?::\d+)?)", urls))
        over = set(re.findall(r"(?:ssh://(?:[\w.-]+@)?|(?<![\w/.-])[\w.-]+@)([\w.-]+)[:/]", re.sub(r"https?://\S+", "", urls)))
    return found | over, over


def token() -> str:
    """What GitHub's own command line tool is signed in with."""
    return _outside(["gh", "auth", "token", "--hostname", GITHUB]).strip()


def login(host: str, path: str = "") -> tuple[str, str] | None:
    """The name and the password that git would use for a host outside the sandbox."""
    said = _outside(["git", "credential", "fill"], f"protocol=https\nhost={host}\n" + (f"path={path}\n" if path else "") + "\n")
    got = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
    if got.get("password"):
        return got.get("username", ""), got["password"]
    return ("x-access-token", found) if host == GITHUB and (found := token()) else None


def github_push(command: str, root: Path) -> tuple[str, str] | None:
    """Only a standalone push to one configured GitHub destination. Never lend to a shell pipeline."""
    match = re.fullmatch(
        r"git[ \t]+push(?:[ \t]+(?:-u|--set-upstream|--dry-run|-q|--quiet|--porcelain))*"
        r"(?:[ \t]+([A-Za-z0-9_][\w.-]*)(?:[ \t]+[A-Za-z0-9_][\w./-]*(?::[A-Za-z0-9_][\w./-]*)?)?)?",
        command.strip(), re.ASCII)
    if not match:
        return None
    remote = match[1]
    if not remote:
        if (_ask("-C", str(root), "remote") or "").splitlines() != ["origin"]:
            return None
        remote = "origin"
    urls = (_ask("-C", str(root), "remote", "get-url", "--push", "--all", remote) or "").splitlines()
    if len(urls) != 1:
        return None
    url = urls[0]
    prefixes = (f"https://{GITHUB}/", f"git@{GITHUB}:", f"ssh://git@{GITHUB}/")
    prefix = next((p for p in prefixes if url.startswith(p)), None)
    if not prefix:
        return None
    path = url[len(prefix):].removesuffix("/")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_][\w.-]*", path, re.ASCII):
        return None
    # Do not expose the helper to a project's hooks or silently skip a required check.
    # _ask itself sets core.hooksPath=/dev/null, so inspect configured paths separately.
    hooks = _ask("-C", str(root), "config", "--get-all", "core.hooksPath")
    data = data_of(root)
    if not data or hooks != "/dev/null\n" or os.access(data / "hooks" / "pre-push", os.X_OK):
        return None
    return url, path


@dataclass
class Wish:
    """A login that a running command asks for."""
    host: str
    path: str
    answer: tuple[str, str] | None = None
    done: threading.Event = field(default_factory=threading.Event)


class Lender:
    """Lends logins to one approved command, through a socket that ends with it. They are never written down, and what the
    command prints is cleared of them. On Windows the socket is a port of this computer, so whoever asks there has to know a key."""

    def __init__(self, command: str, root: Path, *, push: tuple[str, str] | None = None):
        self.command, self.key = command, secrets.token_hex(16) if WINDOWS else ""
        self.push = push
        self.named, self.ssh = ({GITHUB}, set()) if push else hosts(command, root)
        self.shut = self.ssh if WINDOWS else set()  # there, a command reaches neither the user's keys nor what holds them
        self.ssh = self.ssh - self.shut
        self.logins = {host: found for host in self.named - self.ssh - self.shut if (found := (login(host, push[1]) if push else login(host)))}
        self.token = ""
        if not push and any(tool == "gh" for tool, _ in CALL.findall(command)):
            self.token = token() or self.logins.get(GITHUB, ("", ""))[1]
        self.missing: set[str] = set()  # hosts that wanted a login where there is none
        if push and not self.logins:
            self.missing.add(GITHUB)
        self.wishes: queue.Queue[Wish] = queue.Queue()
        self._over = threading.Event()

    @property
    def said(self) -> str:
        """For the question to the user: which git hosts the command talks to, and whose logins it gets."""
        lent = {host for host in self.named if host in self.logins or host in self.ssh or host == GITHUB and self.token}
        bare, names = sorted(self.named - lent), sorted(map(called, lent))
        return (f" to {' and '.join(bare)}" if bare else "") + (f" and your {' and '.join(names)} login{'s' * (len(names) > 1)}" if names else "")

    def __enter__(self) -> "Lender":
        self.folder = Path(tempfile.mkdtemp(prefix="xeode-", dir=None if WINDOWS else "/tmp"))  # a socket's path has to be short
        if WINDOWS:
            self.server = socket.socket()
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.server.bind(("127.0.0.1", 0))
        else:
            self.server = socket.socket(socket.AF_UNIX)
            self.server.bind(str(self.folder / "s"))
        self.server.listen(8)
        self.server.settimeout(0.2)
        threading.Thread(target=self._serve, daemon=True).start()
        return self

    def __exit__(self, *_) -> None:
        self._over.set()
        while not self.wishes.empty():
            self.wishes.get().done.set()
        self.server.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def environment(self, env: dict[str, str], tmp: Path) -> dict[str, str]:
        """What the command needs to ask here. An empty helper first, which takes the user's own out of the list: they can't work
        in the sandbox."""
        n, folder = int(env.get("GIT_CONFIG_COUNT") or 0), self.folder
        ask = f"/usr/bin/nc -U '{folder}/s'"
        if WINDOWS:  # a command can read only its own temporary folder
            folder = Path(tempfile.mkdtemp(dir=tmp))
            ask = f"{{ exec 3<>/dev/tcp/127.0.0.1/{self.server.getsockname()[1]} && {{ echo {self.key}; cat; echo; }} >&3 && cat <&3; }}"
        env = env | {"GIT_CONFIG_COUNT": str(n + 2), "GIT_ASKPASS": "", "SSH_ASKPASS": "",
                     f"GIT_CONFIG_KEY_{n}": "credential.helper", f"GIT_CONFIG_VALUE_{n}": "",
                     f"GIT_CONFIG_KEY_{n + 1}": "credential.helper",
                     f"GIT_CONFIG_VALUE_{n + 1}": f"!f() {{ test \"$1\" = get && {ask}; }}; f"}
        if self.token:
            env |= {"GH_CONFIG_DIR": f"{tmp}/gh", "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
            if re.search(r"""/gh(?:\.exe)?["']?\s""", self.command) or not (tool := shutil.which("gh")):
                env["GH_TOKEN"] = self.token
            else:  # for gh alone, so that a command which saves its environment to a file doesn't give it away
                own = folder / "gh"
                own.write_text(f"#!/bin/bash\nGH_TOKEN=$(echo protocol=gh | {ask}) exec {shlex.quote(Path(tool).as_posix())} \"$@\"\n", encoding="utf-8", newline="\n")
                own.chmod(0o700)
                env["PATH"] = f"{folder}{os.pathsep}{env.get('PATH', '')}"
        if self.ssh and "SSH_AUTH_SOCK" in os.environ:
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        if self.push:
            url, path = self.push
            https = f"https://{GITHUB}/{path}"
            settings = {"credential.useHttpPath": "true", "http.followRedirects": "false",
                        "core.fsmonitor": "false", "push.recurseSubmodules": "no",
                        "protocol.allow": "never", "protocol.https.allow": "always"}
            if url != https:
                settings[f"url.{https}.insteadOf"] = url
            for key, value in settings.items():
                index = int(env["GIT_CONFIG_COUNT"])
                env |= {f"GIT_CONFIG_KEY_{index}": key, f"GIT_CONFIG_VALUE_{index}": value,
                        "GIT_CONFIG_COUNT": str(index + 1)}
        return env

    def _serve(self) -> None:
        while not self._over.is_set():
            try:
                line, _ = self.server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._answer, args=(line,), daemon=True).start()

    def _answer(self, line: socket.socket) -> None:
        with line:
            try:
                line.settimeout(10)
                asked = b""
                while len(asked) < 10_000 and not asked.endswith(b"\n\n") and (some := line.recv(4096)):
                    asked += some
                if self.key and not hmac.compare_digest(asked.split(b"\n")[0].strip(), self.key.encode()):
                    return
                want = dict(row.split("=", 1) for row in asked.decode("utf-8", "replace").splitlines() if "=" in row)
                host = want.get("host", "")
                if self.push and (host != GITHUB or want.get("path") != self.push[1]):
                    return
                if want.get("protocol") == "gh":
                    line.sendall(self.token.encode())
                if want.get("protocol") != "https" or not host:
                    return
                if host not in self.logins and host not in self.missing:
                    wish = Wish(host, want.get("path", ""))
                    self.wishes.put(wish)
                    while not wish.done.wait(0.2) and not self._over.is_set():
                        pass
                if found := self.logins.get(host):
                    line.sendall(f"username={found[0]}\npassword={found[1]}\n".encode())
            except OSError:
                pass

    def wish(self) -> Wish | None:
        try:
            return self.wishes.get_nowait()
        except queue.Empty:
            return None

    def grant(self, wish: Wish, found: tuple[str, str] | None) -> None:
        if found:
            self.logins[wish.host] = found
        else:
            self.missing.add(wish.host)
        wish.done.set()

    def hide(self, text: str) -> str:
        """Take the logins out of what a command printed."""
        pairs = list(self.logins.values())
        secrets = [self.token, *(secret for _, secret in pairs), *(base64.b64encode(f"{a}:{b}".encode()).decode() for a, b in pairs)]
        for secret in secrets:
            if len(secret) > 3:
                text = text.replace(secret, "[hidden]")
        return text

    def advice(self, text: str) -> list[str]:
        """What the model should tell the user when a login was the trouble."""
        told = []
        for host in sorted(self.missing):
            told.append(f"no login for {called(host)} is saved on this computer. " + ("Tell the user to type /github, which connects it."
                        if host == GITHUB else f"The user can sign in once by using git with {host} in a terminal."))
        if self.logins and re.search(r"Authentication failed|Invalid username or|Bad credentials|HTTP 401", text):
            told.append("the saved login was refused; it may have expired. " + ("Tell the user to type /github login, which renews it."
                        if GITHUB in self.logins else "The user has to sign in again with git in a terminal."))
        if self.shut:
            told.append("commands can't use SSH on Windows. The user can run this one with a ! in front, such as !git push, or give the remote an https address.")
        if self.ssh and "Permission denied (publickey" in text:
            told.append("commands can only use SSH keys that are loaded. Tell the user to run `ssh-add` in a terminal once.")
        elif self.ssh and "Host key verification failed" in text:
            told.append("this host isn't known here yet. The user can connect to it once in a terminal.")
        return told


# -- settings ----------------------------------------------------------------------

def data_of(root: Path) -> Path | None:
    """The folder with a project's git data. For a worktree or a submodule it is outside the project."""
    place = root / ".git"
    if place.is_dir():
        return place
    out = _ask("-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir") if place.is_file() else None
    return Path(out.strip()) if out and out.strip() else None


def _listed(content: bytes) -> list[tuple[str, str]] | None:
    """The settings in a file, or None if git can't read it."""
    out = _ask("config", "--file", "-", "--no-includes", "--null", "--list", data=content)
    return None if out is None else [tuple((row.split("\n", 1) + [""])[:2]) for row in out.split("\0") if row]


@dataclass(frozen=True)
class File:
    content: bytes | None = None
    mode: int = 0
    link: str = ""  # where it leads, if it is a link

    @classmethod
    def of(cls, path: Path) -> "File":
        try:
            link = os.readlink(path) if is_link(path) else ""
            return cls(path.read_bytes() if path.is_file() else None, path.lstat().st_mode & 0o777, link)
        except OSError:
            return cls()

    def put(self, path: Path) -> None:
        """Make the path what this says."""
        remove(path)
        if self.link:
            self._lead(path)
        elif self.content is not None:
            path.parent.mkdir(exist_ok=True)
            write_atomic(path, self.content, self.mode)

    def _lead(self, path: Path) -> None:
        to = path.parent / self.link
        try:
            os.symlink(self.link, path, target_is_directory=to.is_dir())
        except OSError:  # Windows lets everyone make only the other kind, for folders
            if not WINDOWS or not to.is_dir():
                raise
            import _winapi
            _winapi.CreateJunction(str(to).removeprefix("\\\\?\\"), str(path))


class Settings:
    """The git settings and hooks of a project before a command, to check them afterwards. own: the folder with its git data.
    deep: whether to look at those of every repository in it, because the command makes some, or because the sandbox can't keep it from
    changing them. Otherwise it can change the project's own settings only."""
    FILES = ("config", "config.worktree")

    def __init__(self, root: Path, own: Path | None, deep: bool):
        self.root, self.own, self.deep = root, own or root / ".git", deep
        places, links = self._look()
        self.before = {place: self._state(place) for place in places}
        self.links = {path: File.of(path) for path in links}

    def closed(self, changing: bool, making: bool) -> tuple[list[Path], list[Path]]:
        """For the sandbox of Windows, whose rules have no patterns: what a command can't write to, and the folders that nobody may rename.
        changing: it uses git, which may change the project's own settings. making: it makes repositories."""
        top, closed = self.root / ".git", []
        for place in [self.own] if making else [*self.before][:50]:  # check() sees to the rest
            closed += [place / name for name in ("hooks", "commondir", *(() if changing and place == self.own else self.FILES))] if place in self.before else []
        closed += [] if making else [*self.links][:50]
        if not top.is_dir() and (top.exists() or not making):
            closed.append(top)
        return closed, [place for place in {top, self.own} if place.is_dir()]

    def check(self) -> list[str]:
        """Put back what a command may not change. Returns what to say about it. Call this before anything uses git."""
        told, (places, links) = [], self._look()
        checked = {place.resolve() for place in places}
        for place in places:
            old, new = self.before.get(place, {}), self._state(place)
            for name in self.FILES:
                told += self._setting(place, name, old.get(name, File()), new[name])
            told += self._others(place, old, new, checked) if self.deep else []
        for link in links:
            old, new = self.links.get(link, File()), File.of(link)
            to = re.fullmatch(rb"gitdir: (.+?)\s*", new.content or b"")
            if new != old and not (to and not new.link and self._leads(link.parent, os.fsdecode(to[1])) in checked):
                old.put(link)
                told.append(f"{self._name(link)} was put back or removed: it led git to settings that weren't checked")
        return told

    # -- finding them --

    def _look(self) -> tuple[list[Path], list[Path]]:
        """Folders with git data, and files that say where such a folder is: the project's own, or all of them."""
        places = [p for p in [self.own] if p.is_dir()]
        if not self.deep:
            return places, []
        found = self._having(".git", self.root, "-iname", ".git", "-prune", "-o")
        links = [p for p in found if is_link(p) or not p.is_dir()]
        places += [p for p in found if p not in links and p not in places]
        inner = [p / name for p in places for name in ("modules", "worktrees")]
        return places + [head.parent for top in inner if top.is_dir() for head in self._having("HEAD", top)], links

    @staticmethod
    def _having(name: str, top: Path, *but: str) -> list[Path]:
        """Where git would find this name in a folder and those below it. The file system is asked, because most take .GIT for it too."""
        if WINDOWS:
            return windows.look_for(name.lower(), top)
        find = lambda place: [Path(os.fsdecode(p)) for p in subprocess.run(["/usr/bin/find", place, "-mindepth", "1", *but, "-type", "d", "-print0"],
                                                                         capture_output=True).stdout.split(b"\0") if p]
        folders = [top, *find(top)]
        for folder in folders:
            if not os.access(folder, os.R_OK | os.X_OK):  # it hides what is in it from this, but not from git
                try:
                    folder.chmod(folder.stat().st_mode | 0o500)
                except OSError:  # someone else's, so no command could write to it
                    continue
                folders += find(folder)
        return [p / name for p in folders if os.path.lexists(p / name)]

    def _state(self, place: Path) -> dict[str, File]:
        paths = [place / name for name in self.FILES]
        if self.deep:
            paths += [place / "commondir", place / "hooks"] + [p for p in (place / "hooks").rglob("*") if is_link(p) or not p.is_dir()]
        return {p.relative_to(place).as_posix(): File.of(p) for p in paths}

    def _name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else str(path)

    # -- checking them --

    @staticmethod
    def _leads(place: Path, to: str) -> Path | None:
        """Where a path in git's data leads. Windows would send the user's login to another computer just to look."""
        return None if WINDOWS and re.match(r"[\\/]{2}", to) else (place / to).resolve()

    def _fine(self, key: str, value: str, place: Path) -> bool:
        if URLS.fullmatch(key):
            scheme = re.match(r"([\w+.-]+):(:|//)", value)  # another one makes git run a program with that name
            return not value.startswith(("-", "//", "\\\\")) and (not scheme or scheme[2] == "//" and scheme[1].lower() in SCHEMES)
        if key == "core.worktree":  # of a submodule
            return bool(to := self._leads(place, value)) and to.is_relative_to(self.root.resolve())
        return bool(HARMLESS.fullmatch(key))

    @staticmethod
    def _separate(path: Path, file: File) -> None:
        """A second name for the same file could be written to later, when nothing looks."""
        if file.content is not None and not file.link and path.stat().st_nlink > 1:
            write_atomic(path, file.content, file.mode)

    def _setting(self, place: Path, name: str, old: File, new: File) -> list[str]:
        path = place / name
        self._separate(path, new)
        if new == old:
            return []
        now = _listed(new.content or b"")
        added = Counter(now or []) - Counter(_listed(old.content or b"") or [])
        wrong = sorted({key for key, value in added if not self._fine(key, value, place)})
        if new.content is not None and now is not None and not wrong and new.link == old.link:
            return []
        old.put(path)
        if old.content is None and not old.link:  # a new repository keeps the rest
            for key, value in now or []:
                if self._fine(key, value, place):
                    _ask("config", "--file", str(path), "--add", key, value)
            if not wrong:
                return []
            return [f"{', '.join(wrong)} was left out of {self._name(path)}, because it can make git run a program outside the sandbox"]
        return [f"{self._name(path)} was put back as it was, because " + (f"{', '.join(wrong)} can make git run a program outside the sandbox. "
                "Only the user can set that, with git config in a terminal or after a ! here" if wrong else "it was gone, a link or not readable")]

    def _others(self, place: Path, old: dict[str, File], new: dict[str, File], checked: set[Path]) -> list[str]:
        """Hooks, and the file that says which repository a worktree belongs to."""
        told, wrong = [], []
        was, now = old.get("commondir", File()), new["commondir"]
        home = self._leads(place, os.fsdecode((now.content or b"").strip()))
        if now != was and (now.link or now.content is not None) and not (home in checked and home == place.parent.parent.resolve()):
            was.put(place / "commondir")
            told.append(f"{self._name(place / 'commondir')} was put back or removed: it led git to settings that weren't checked")
        if (now := new["hooks"]).link != (was := old.get("hooks", File())).link:
            was.put(place / "hooks")
            wrong, new = ["hooks"], self._state(place)
        for name in sorted({n for n in [*old, *new] if n.startswith("hooks/")}):
            was, now = old.get(name, File()), new.get(name, File())
            if now == was or name not in old and name.endswith(".sample") and not now.link:
                self._separate(place / name, now)
                continue
            was.put(place / name)
            wrong.append(name.removeprefix("hooks/"))
        if wrong:
            told.append(f"git hooks in {self._name(place / 'hooks')} were put back as they were, because they run outside the sandbox: {', '.join(wrong)}")
        return told


# -- connecting to GitHub --------------------------------------------------------------

def account() -> str:
    """Who is signed in to GitHub on this computer, if anyone."""
    said = _outside(["gh", "auth", "status", "--hostname", GITHUB])
    if found := re.search(r"Logged in to \S+ (?:account|as) (\S+)", said):
        return found[1]
    found = login(GITHUB)
    return (found[0] or "the login that git has saved") if found else ""


def sign_in(tell: Callable[[str, str], None]) -> str:
    """Sign in through the browser with GitHub's own tool. tell: called with the code to type there, and the address.
    Returns what went wrong."""
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    process = subprocess.Popen(["gh", "auth", "login", "--hostname", GITHUB, "--git-protocol", "https", "--web", "--skip-ssh-key"], env=env, cwd="/",
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", **APART)
    code, last = "", ""
    try:
        for line in process.stdout:
            last = line.strip() or last
            code = found[0] if (found := re.search(r"\b[0-9A-Z]{4}-[0-9A-Z]{4}\b", line)) else code
            if code and (found := re.search(r"https://\S+", line)):
                tell(code, found[0])
        return "" if process.wait() == 0 else last or "GitHub's tool stopped"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def about(root: Path) -> str:
    """Whether this project can be pushed, asked from its host without changing anything there."""
    if not data_of(root):
        return "This folder isn't in git yet. Ask xeode to put it on GitHub, and it sets up both."
    remotes = (_ask("-C", str(root), "remote") or "").split()
    if not remotes:
        return "This project isn't on GitHub yet. Ask xeode to put it there."
    remote = "origin" if "origin" in remotes else remotes[0]
    url = (_ask("-C", str(root), "remote", "get-url", "--push", remote) or "").strip()
    place = re.sub(r"^(?:\w+://)?(?:[^@/]+@)?|\.git$", "", url).replace(":", "/", 1)
    if _ask("-C", str(root), "rev-parse", "HEAD") is None:
        return f"This project goes to {place}. It has no commit to push yet."
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        out = subprocess.run([*GIT, "-C", str(root), "push", "--dry-run", "--no-verify", "--recurse-submodules=no", remote, "HEAD"], env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    except subprocess.TimeoutExpired:
        return f"This project goes to {place}, which didn't answer."
    said = out.stderr + out.stdout
    if out.returncode == 0:
        return f"This project goes to {place}, and you can push to it."
    if "rejected" in said:
        return f"This project goes to {place}, and you can push to it once you have pulled what is new there."
    if re.search(r"denied|403", said):
        return f"This project goes to {place}, but this account isn't allowed to push there."
    if "not found" in said.lower():
        return f"This project goes to {place}, but GitHub doesn't show that repository to this account."
    return f"This project goes to {place}, but that didn't work: {said.strip().splitlines()[-1] if said.strip() else 'no answer'}"
