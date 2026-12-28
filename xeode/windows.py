"""Windows: commands in the system's own containment, and what else works differently there.

Windows 11 can start a program in a "process security environment", which needs no administrator: it sees only the folders it is told
about, and it has a network only if it is told so. What it starts stays in there with it, and in one job, which ends as a whole.
Commands run in Git's bash. That starts in there from Git 2.98 on."""
from __future__ import annotations

import codecs
import contextlib
import ctypes
import functools
import importlib.util
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from ctypes import wintypes as w
from pathlib import Path
from typing import IO

if sys.platform == "win32":
    import msvcrt

NOT_BEGUN = 0xC0000142  # how the first program in a containment sometimes ends on a busy PC, before it has done anything: start it again
UI = 0x3FF  # the clipboard, other programs' windows, sending keys, logging off: nothing of it
OPEN_NETWORK = "internetClient,privateNetworkClientServer,networkLoopback"


# -- what a contained program may do ------------------------------------------------

def _put(out: bytearray, node: str | list | dict) -> int:
    """Append a text, a list, or a table {slot: text, list, table, or the bytes of a number} in the FlatBuffers format, and after it
    what it refers to. Returns where it starts."""
    if isinstance(node, str):
        data = node.encode()
        out += bytes(-len(out) % 4)
        at = len(out)
        out += struct.pack("<I", len(data)) + data + b"\0"
        return at
    if isinstance(node, list):
        out += bytes(-len(out) % 4)
        at = len(out)
        out += struct.pack("<I", len(node)) + bytes(4 * len(node))
        refers = [(at + 4 + 4 * i, item) for i, item in enumerate(node)]
    else:
        where, body = [0] * (max(node) + 1), bytearray(4)
        for slot, value in node.items():
            value = value if isinstance(value, bytes) else bytes(4)
            body += bytes(-len(body) % len(value))
            where[slot] = len(body)
            body += value
        head = struct.pack(f"<{len(where) + 2}H", 2 * len(where) + 4, len(body), *where)
        out += bytes(-(len(out) + len(head)) % 8) + head
        at = len(out)
        body[:4] = struct.pack("<i", len(head))
        out += body
        refers = [(at + where[slot], value) for slot, value in node.items() if not isinstance(value, bytes)]
    for place, item in refers:
        found = _put(out, item)
        struct.pack_into("<I", out, place, found - place)
    return at


def spec(*, writable: list[str], readable: list[str], denied: list[str] = [], listed: list[str] = [], network: bool = False) -> bytes:
    """What Windows wants to know of a contained program. Programs and Windows itself can be read anyway, everything else can't.
    denied wins over the others, readable over writable. listed: folders whose names may be seen, but nothing in them.
    The layout is Microsoft's, from ProcessSecurityEnvironment.fbs in github.com/microsoft/mxc."""
    table = {0: struct.pack("<HH", 1, 1), 1: OPEN_NETWORK, 3: struct.pack("<Q", UI), 4: writable, 5: readable, 6: denied,
             7: {1: {0: bytes([network])}, 2: "MXC-Loopback"}, 8: listed}
    if not network:
        del table[1], table[7][2]
    out = bytearray(b"\0\0\0\0PSEC")
    struct.pack_into("<I", out, 0, _put(out, {slot: value for slot, value in table.items() if value}))
    return bytes(out)


# -- starting programs --------------------------------------------------------------

class _Startup(ctypes.Structure):  # STARTUPINFOEXW
    _fields_ = [("size", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                *((name, w.DWORD) for name in ("x", "y", "width", "height", "columns", "rows", "fill", "flags")),
                ("show", w.WORD), ("more", w.WORD), ("rest", ctypes.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE), ("attributes", ctypes.c_void_p)]


class _Started(ctypes.Structure):  # PROCESS_INFORMATION
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class _Security(ctypes.Structure):  # SECURITY_ATTRIBUTES
    _fields_ = [("size", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]


class _Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD), ("sets", ctypes.c_size_t * 2), ("processes", w.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD), ("io", ctypes.c_uint64 * 6),
                ("memory", ctypes.c_size_t * 4)]


class _Counts(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    _fields_ = [("times", ctypes.c_int64 * 4), ("faults", w.DWORD), ("total", w.DWORD), ("active", w.DWORD), ("ended", w.DWORD)]


_kernel = _model = None
if sys.platform == "win32":
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for _name, _takes, _gives in (
            ("CreatePipe", [ctypes.POINTER(w.HANDLE), ctypes.POINTER(w.HANDLE), ctypes.POINTER(_Security), w.DWORD], w.BOOL),
            ("CreateFileW", [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(_Security), w.DWORD, w.DWORD, w.HANDLE], w.HANDLE),
            ("SetHandleInformation", [w.HANDLE, w.DWORD, w.DWORD], w.BOOL),
            ("InitializeProcThreadAttributeList", [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)], w.BOOL),
            ("UpdateProcThreadAttribute", [ctypes.c_void_p, w.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p], w.BOOL),
            ("DeleteProcThreadAttributeList", [ctypes.c_void_p], None),
            ("CreateProcessW", [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, w.BOOL, w.DWORD, ctypes.c_void_p, w.LPCWSTR,
                                ctypes.POINTER(_Startup), ctypes.POINTER(_Started)], w.BOOL),
            ("CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
            ("SetInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            ("QueryInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p], w.BOOL),
            ("AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL),
            ("TerminateJobObject", [w.HANDLE, w.UINT], w.BOOL),
            ("TerminateProcess", [w.HANDLE, w.UINT], w.BOOL),
            ("ResumeThread", [w.HANDLE], w.DWORD),
            ("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD),
            ("GetExitCodeProcess", [w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
            ("ProcessIdToSessionId", [w.DWORD, ctypes.POINTER(w.DWORD)], w.BOOL),
            ("GetStdHandle", [w.DWORD], w.HANDLE),
            ("GetConsoleMode", [w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
            ("SetConsoleMode", [w.HANDLE, w.DWORD], w.BOOL),
            ("CloseHandle", [w.HANDLE], w.BOOL)):
        _function = getattr(_kernel, _name)
        _function.argtypes, _function.restype = _takes, _gives
    try:
        _model = ctypes.WinDLL("processmodel.dll", winmode=0x800)  # from System32 only
        _model.CreateProcessSecurityEnvironment.argtypes = [ctypes.c_char_p, w.DWORD, w.DWORD, ctypes.POINTER(w.HANDLE)]
        _model.IsProcessSecurityEnvironmentVersionSupported.argtypes = [w.DWORD, ctypes.POINTER(w.BOOLEAN), ctypes.POINTER(w.DWORD)]
        _model.QueryProcessSecurityEnvironmentSupport.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
        _model.CloseProcessSecurityEnvironment.argtypes, _model.CloseProcessSecurityEnvironment.restype = [w.HANDLE], None
    except (OSError, AttributeError):  # an older Windows
        _model = None


def _worked(result: int) -> int:
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


def supported() -> bool:
    """Whether this Windows can contain a program the way it is needed here: with denied folders, and with folders that only show names."""
    if not _model:
        return False
    there, minor, can = w.BOOLEAN(), w.DWORD(), ctypes.c_uint64()
    return (_model.IsProcessSecurityEnvironmentVersionSupported(1, there, minor) == 0 and bool(there) and minor.value >= 1
            and _model.QueryProcessSecurityEnvironmentSupport(can) == 0 and can.value & 5 == 5)


def desktop() -> bool:
    """Whether there is a desktop here. A contained program doesn't start without one, and over SSH there is none."""
    session = w.DWORD()
    return bool(_kernel.ProcessIdToSessionId(os.getpid(), session)) and session.value != 0


def contained() -> bool:
    """Whether this program runs in a containment itself. From there, Windows doesn't set up another."""
    inside, size = w.DWORD(), w.DWORD()  # -4 stands for our own token
    return bool(ctypes.WinDLL("advapi32").GetTokenInformation(w.HANDLE(-4), 29, ctypes.byref(inside), 4, ctypes.byref(size))) and inside.value != 0


def _block(env: dict[str, str]) -> ctypes.Array:
    """The variables the way CreateProcess takes them: sorted, each with a zero at its end, and one more after the last. Path and PATH are one."""
    named = {k.upper(): f"{k}={v}" for k, v in env.items()}
    rows = [named[k] for k in sorted(named)]
    return ctypes.create_unicode_buffer("\0".join(rows) + "\0")


class Containment:
    """What a contained program runs in. It holds as long as it is open, and Windows needs some time to set it up: about 1 ms for each path in the spec."""

    def __init__(self, spec: bytes):
        self.spec, self.handle = spec, w.HANDLE()
        self.open()

    def open(self) -> None:
        if not self.handle and (failed := _model.CreateProcessSecurityEnvironment(self.spec, len(self.spec), 0, self.handle) & 0xFFFFFFFF):
            raise OSError(f"Windows refused to set up the containment (0x{failed:08x})")

    def close(self) -> None:
        if self.handle:
            _model.CloseProcessSecurityEnvironment(self.handle)
        self.handle = w.HANDLE()

    __del__ = close


class Process:
    """A program in a job of its own, which holds everything that it starts, and in a containment, if there is one. That is closed with it.

    It has what is used of subprocess.Popen here, which can do neither. Its input is empty, and its output has the errors too.
    held: folders that can't be renamed or deleted while it runs. talks: it has an input. errors: an open file for them."""

    def __init__(self, args: list[str] | str, cwd: str | Path, env: dict[str, str], place: Containment | None = None, held: Iterable[Path] = (),
                 talks: bool = False, errors: IO | None = None):
        self.returncode: int | None = None
        self._place, self._job, self._process = place, None, None
        found = [_kernel.CreateFileW(str(folder), 0x1, 3, None, 3, 0x02000000, None) for folder in held]  # nobody may delete it as long as this is open
        self._held = [handle for handle in found if handle != w.HANDLE(-1).value]
        read, write, given, say, began = w.HANDLE(), w.HANDLE(), w.HANDLE(), w.HANDLE(), _Started()  # its output and its input, each with both ends
        shared, attributes = _Security(ctypes.sizeof(_Security), None, True), None
        try:
            _worked(_kernel.CreatePipe(read, write, shared, 0))
            _worked(_kernel.SetHandleInformation(read, 1, 0))
            if talks:
                _worked(_kernel.CreatePipe(given, say, shared, 0))
                _worked(_kernel.SetHandleInformation(say, 1, 0))
            else:
                given = w.HANDLE(_kernel.CreateFileW("NUL", 0x80000000, 3, shared, 3, 0, None))
                if given.value == w.HANDLE(-1).value:
                    raise ctypes.WinError(ctypes.get_last_error())
            wrong = w.HANDLE(msvcrt.get_osfhandle(errors.fileno())) if errors else write
            _worked(_kernel.SetHandleInformation(wrong, 1, 1))
            size, wanted = ctypes.c_size_t(), 1 + bool(place)
            _kernel.InitializeProcThreadAttributeList(None, wanted, 0, size)
            attributes = ctypes.create_string_buffer(size.value)
            _worked(_kernel.InitializeProcThreadAttributeList(attributes, wanted, 0, size))
            handles = (w.HANDLE * (2 + bool(errors)))(*dict.fromkeys((given.value, write.value, wrong.value)))
            _worked(_kernel.UpdateProcThreadAttribute(attributes, 0, 0x20002, handles, ctypes.sizeof(handles), None, None))
            if place:
                place.open()
                _worked(_kernel.UpdateProcThreadAttribute(attributes, 0, 0x20000 | 35, ctypes.byref(place.handle), ctypes.sizeof(w.HANDLE), None, None))
            start = _Startup(size=ctypes.sizeof(_Startup), flags=0x100, stdin=given, stdout=write, stderr=wrong,
                             attributes=ctypes.cast(attributes, ctypes.c_void_p))
            line = ctypes.create_unicode_buffer(args if isinstance(args, str) else subprocess.list2cmdline(args))
            # Suspended, so that nothing it starts can be outside the job. Without a window, with these variables and attributes.
            _worked(_kernel.CreateProcessW(None, line, None, None, True, 0x4 | 0x08000000 | 0x400 | 0x80000, _block(env), str(cwd), start, began))
            self._process, self.pid = w.HANDLE(began.process), began.pid
            try:
                self._job = w.HANDLE(_worked(_kernel.CreateJobObjectW(None, None)))
                limits = _Limits(flags=0x2000)  # all of it ends when this handle is closed, also when xeode crashes
                _worked(_kernel.SetInformationJobObject(self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
                _worked(_kernel.AssignProcessToJobObject(self._job, self._process))
                if _kernel.ResumeThread(began.thread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
            except OSError:
                _kernel.TerminateProcess(self._process, 1)
                raise
            finally:
                _kernel.CloseHandle(began.thread)
            self.stdout = os.fdopen(msvcrt.open_osfhandle(read.value, os.O_RDONLY), "rb")
            read = w.HANDLE()
            if talks:
                self.stdin = os.fdopen(msvcrt.open_osfhandle(say.value, 0), "wb")
                say = w.HANDLE()
        except BaseException:
            self.close()
            raise
        finally:
            if attributes:
                _kernel.DeleteProcThreadAttributeList(attributes)
            for handle in (read, write, given, say):
                if handle:
                    _kernel.CloseHandle(handle)

    def poll(self) -> int | None:
        if self.returncode is None and self._process and _kernel.WaitForSingleObject(self._process, 0) == 0:
            code = w.DWORD()
            _worked(_kernel.GetExitCodeProcess(self._process, code))
            self.returncode = code.value
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.poll() is None:
            _kernel.WaitForSingleObject(self._process, 0xFFFFFFFF if timeout is None else int(timeout * 1000))
            if self.poll() is None:
                raise subprocess.TimeoutExpired("", timeout)
        return self.returncode

    def communicate(self, data: bytes) -> tuple[bytes, None]:
        """Give it all of its input, wait until it ends, and return its output."""
        for step in (lambda: self.stdin.write(data), self.stdin.close):
            with contextlib.suppress(OSError):  # it may have ended without reading it
                step()
        said = self.stdout.read()
        self.wait()
        return said, None

    def end(self) -> bool:
        """End it and everything it started. Returns whether all of it is gone."""
        if not self._job:
            return True
        _kernel.TerminateJobObject(self._job, 1)
        counts, last = _Counts(), time.monotonic() + 5
        while _kernel.QueryInformationJobObject(self._job, 1, ctypes.byref(counts), ctypes.sizeof(counts), None) and counts.active:
            if time.monotonic() > last:
                return False
            time.sleep(0.01)
        self.wait(5)
        return True

    kill = end

    def close(self) -> None:
        """Call this once it has ended: the containment holds as long as it is open."""
        for handle in (self._job, self._process, *self._held):
            if handle:
                _kernel.CloseHandle(handle)
        if self._place:
            self._place.close()
        self._job, self._process, self._held, self._place = None, None, [], None


def line(args: list[str]) -> str:
    """The arguments as one text, which is how Windows starts a program. A script, as npx is one, goes through cmd.exe, which takes some marks for its
    own: quotes are doubled for it, and a % gets something in front that stands for nothing, so that it can't begin the name of a variable."""
    if not args[0].lower().endswith((".cmd", ".bat")):
        return subprocess.list2cmdline(args)
    if any(set(arg) & {"\n", "\r", "\0"} for arg in args):
        raise ValueError("a script on Windows can't take line breaks in its arguments")

    def quoted(arg: str) -> str:
        return '"' + re.sub(r'(\\*)(?="|\Z)', r"\1\1", arg).replace('"', '""').replace("%", "%%cd:~,%") + '"'
    system = os.environ.get("SystemRoot", r"C:\Windows")
    return rf'"{system}\System32\cmd.exe" /e:ON /v:OFF /d /c "{" ".join([f'"{args[0]}"', *map(quoted, args[1:])])}"'


# -- Git's bash ---------------------------------------------------------------------

@functools.cache
def git_programs() -> Path | None:
    """The folder with git's own programs, such as C:/Program Files/Git/mingw64. Git's bash is beside it. A bash on the PATH is most often the one of
    WSL, which is another system."""
    places = []
    if git := shutil.which("git"):
        places.append(Path(subprocess.run([git, "--exec-path"], capture_output=True).stdout.decode("utf-8", "replace").strip()).parent.parent)
    tops = [os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "") + r"\Programs"]
    places += [Path(top, "Git", name) for top in tops for name in ("ucrt64", "mingw64", "clangarm64")]  # by version and processor
    return next((p for p in places if p.is_absolute() and (p.parent / "usr/bin/bash.exe").is_file()), None)


def bash(script: str, *, unrestricted: bool = False) -> tuple[list[str], dict[str, str]]:
    """How to run a script in Git's bash: the arguments, and variables that hold it. As an argument, quotes and wildcards in it would be read twice.
    Inside the containment, Windows puts its own folders in place of the usual temporary ones. They are gone after the command."""
    setup = "" if unrestricted else '; export TMP="$TMPDIR" TEMP="$TMPDIR" LOCALAPPDATA="$XDG_CACHE_HOME"'
    whole = 'unset "${!XEODE_RUN@}"' + setup + "\n" + script
    parts = {f"XEODE_RUN{i}": whole[i:i + 30_000] for i in range(0, len(whole), 30_000)}  # a variable has room for 32,767
    return [str(git_programs().parent / "usr/bin/bash.exe"), "-c", f'eval "{"".join(f"${name}" for name in parts)}"'], parts


def shell(command: str) -> tuple[list[str] | str, dict[str, str]]:
    """How to run a command of the user's own in the shell that xeode was started from: the arguments, and more variables."""
    import psutil
    program = rf"{os.environ.get('SystemRoot', r'C:\Windows')}\System32\WindowsPowerShell\v1.0\powershell.exe"
    with contextlib.suppress(psutil.Error):
        program = next((p.exe() for p in psutil.Process().parents() if p.name().lower() in ("powershell.exe", "pwsh.exe", "cmd.exe", "bash.exe")), program)
    name = Path(program).name.lower()
    if name == "cmd.exe":
        return f'"{program}" /d /s /c "{command}"', {}
    if name == "bash.exe":
        return [program, "-c", 'eval "$XEODE_RUN"'], {"XEODE_RUN": command}
    whole = f"[Console]::OutputEncoding = [Text.UTF8Encoding]::new()\n{command}\nif (-not $?) {{ exit $(if ($LASTEXITCODE) {{ $LASTEXITCODE }} else {{ 1 }}) }}"
    return [program, "-NoLogo", "-NoProfile", "-Command", whole], {}


def environment(tmp: Path, path: str) -> dict[str, str]:
    """Variables that Git's bash and the programs in it need."""
    own = git_programs()
    return {"PATH": f"{own}\\bin;{own.parent}\\usr\\bin;{path}", "MSYSTEM": own.name.upper(), "HOME": Path.home().as_posix(), "TMPDIR": tmp.as_posix(),
            "PYTHONIOENCODING": "utf-8", "PIP_CACHE_DIR": f"{tmp}\\pip", "UV_CACHE_DIR": f"{tmp}\\uv", "UV_LINK_MODE": "copy"}  # it can't make links


@functools.cache
def trouble() -> str:
    """Why commands can't be contained on this PC, or nothing if they can."""
    if not supported():
        return "this version of Windows can't do that. Windows 11 can, with all its updates"
    if not desktop():
        return "that doesn't work when you are signed in over SSH"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        args, env = bash("echo fine")
        place = Containment(spec(writable=[folder], readable=[str(git_programs().parent)]))
        for _ in range(3):
            process = Process(args, folder, os.environ | environment(Path(folder), "") | env, place)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(20)
            process.end()
            said = process.stdout.read()
            process.close()
            if said.strip() == b"fine":
                return ""
            if process.returncode != NOT_BEGUN:
                break
    version = subprocess.run([str(git_programs() / "bin/git.exe"), "--version"], capture_output=True, text=True).stdout.removeprefix("git version ").strip()
    if re.match(r"(\d+)\.(\d+)", version) and tuple(map(int, re.match(r"(\d+)\.(\d+)", version).groups())) < (2, 98):
        return f"that needs Git 2.98 or later, and this is {version}"
    return "Git's bash doesn't start in there"


# -- what commands may see ----------------------------------------------------------

# Nothing in the user's folder can be read unless it is listed below. These aren't even shown by name.
PRIVATE = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".codex", ".claude", ".claude.json", ".config/gh", ".config/gcloud", ".config/git/credentials",
    ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials", ".cargo/credentials", ".cargo/credentials.toml", ".m2/settings.xml", ".gradle/gradle.properties",
    "AppData/Roaming/gcloud", "AppData/Roaming/GitHub CLI", "AppData/Roaming/gnupg", "AppData/Roaming/Mozilla", "AppData/Roaming/Microsoft/Credentials",
    "AppData/Roaming/Microsoft/Protect", "AppData/Roaming/uv/credentials", "AppData/Local/Microsoft/Credentials", "AppData/Local/Microsoft/Vault",
    "AppData/Local/Microsoft/Edge/User Data", "AppData/Local/Google/Chrome/User Data", "AppData/Local/BraveSoftware",
)
# Where tools for programming keep what they need, besides the folders on the PATH.
TOOLS = (
    ".gitconfig", ".config/git", "AppData/Local/Programs", "AppData/Local/uv", "AppData/Local/pnpm", "AppData/Local/Yarn", "AppData/Local/fnm",
    "AppData/Roaming/npm", "AppData/Roaming/nvm", "AppData/Roaming/Python", "AppData/Roaming/uv", ".cargo", ".rustup", "go", ".nuget/packages", ".dotnet",
    ".m2", ".gradle", ".jdks", ".pyenv", ".nvm", ".volta", "scoop", "pipx", ".local/pipx", ".bun", ".deno", ".local/bin", "miniconda3", "anaconda3", "miniforge3",
    "AppData/Local/Microsoft/WinGet", "AppData/Local/Android/Sdk", "AppData/Local/ms-playwright", "AppData/Local/Cypress", ".cache/puppeteer",
)
OWN_FILES = re.compile(r"documents|desktop|downloads|pictures|videos|music|onedrive.*", re.I)  # folders of the user's, which a bin folder in them doesn't open


def is_offer(program: str) -> bool:
    """Whether this is Windows' own python.exe, which only opens its shop."""
    return sys.platform == "win32" and Path(program).parent.name.lower() == "windowsapps" and not os.path.getsize(program)


def within(path: str | Path, folder: str | Path) -> bool:
    path, folder = (os.path.normcase(os.path.abspath(p)).rstrip("\\") + "\\" for p in (path, folder))
    return path.startswith(folder)


def _around(folder: str, open_ones: list[str]) -> list[str]:
    """A folder to read, without those in it that can be written to: reading only would win over that."""
    if any(within(folder, one) for one in open_ones):
        return []
    if not any(within(one, folder) for one in open_ones):
        return [folder]
    try:
        return [found for inner in os.scandir(folder) for found in _around(inner.path, open_ones)]
    except OSError:
        return []


def _python_of(folder: Path) -> list[Path]:
    """The Python that a virtual environment is based on, which can be anywhere. A command can write such a file, so the place it names has to hold one."""
    try:
        named = re.search(r"^home\s*=\s*(.+?)\s*$", (folder / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace"), re.M)
    except OSError:
        return []
    place = Path(named[1] if named else "")
    return [place] if place.is_absolute() and (place / "python.exe").is_file() and (place / "Lib/os.py").is_file() else []


def programs(path: str, open_ones: list[str], root: Path) -> list[str]:
    """What commands may read: xeode's own Python, which runs xeode3d too, with both packages, which are elsewhere for who works on them; the
    programs on the PATH with what is beside them; and where tools for programming keep theirs."""
    users, threed = Path.home(), importlib.util.find_spec("xeode3d")  # this only looks where it is
    found = [Path(sys.prefix), Path(sys.base_prefix), Path(__file__).parent, *([Path(threed.origin).parent] if threed and threed.origin else [])]
    for entry in path.split(";"):
        if not os.path.isabs(entry) or not os.path.isdir(entry):
            continue
        for place in (Path(entry), Path(os.path.realpath(entry))):  # it can be a link
            beside = place.name.lower() in ("bin", "scripts", "cmd", "shims", "condabin") and place.parent.name != ".local" and not OWN_FILES.fullmatch(place.parent.name)
            found += [p for p in (place.parent if beside else place, place) if p.name and not within(users, p)][:1]  # not a whole drive, nor the user's folder
    found += [base for place in (*found, *(root / name for name in (".venv", "venv", "env"))) for base in _python_of(place)]
    found += [place for name in TOOLS if (place := users / name).exists()]
    system, chosen = os.environ.get("SystemRoot", r"C:\Windows"), []
    for place in sorted({str(p) for p in found}, key=len):
        if not any(within(place, one) for one in (system, *chosen)):
            chosen.append(place)
    return [found for place in chosen for found in _around(place, open_ones)]


def private(own: Path) -> list[str]:
    """What commands can't see: xeode's own folder, and logins."""
    return [str(p) for p in (own, *(Path.home() / name for name in PRIVATE)) if p.exists()]


def look_for(name: str, top: Path) -> list[Path]:
    """Where a name is in a folder and those below it, whatever its case. Not in what it finds, nor behind links."""
    todo, found, left, one_by_one = queue.SimpleQueue(), [], 1, threading.Lock()
    todo.put(rf"\\?\{os.path.abspath(top)}" if not str(top).startswith("\\\\") else str(top))  # so that a path can be longer than 260 characters

    def work():
        nonlocal left
        while folder := todo.get():
            inner = []
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if entry.name.lower() == name:
                            found.append(Path(entry.path.removeprefix("\\\\?\\")))
                        elif entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                            inner.append(entry.path)
            except OSError:  # not for this user, so not for a command either
                pass
            with one_by_one:
                left += len(inner) - 1
                done = not left
            for path in inner:
                todo.put(path)
            if done:
                for _ in threads:
                    todo.put("")
    threads = [threading.Thread(target=work, daemon=True) for _ in range(4)]  # most of the time goes into opening folders, which can be done side by side
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return sorted(found)


# -- names and text -----------------------------------------------------------------

DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[\d¹²³])\s*(?:\..*)?", re.I)


def path_of(name: str) -> str:
    """A path from the model for Windows: in Git's bash C:/work is also called /c/work. Raises ValueError if it would lead to something other than it
    says: another computer, which would be sent the user's login, a device, or a second stream of a file."""
    name = re.sub(r"^/([a-zA-Z])(/|$)", r"\1:/", name)
    if re.match(r"[\\/]{2}", name):
        raise ValueError(f"{name} is on another computer or a device")
    if re.match(r"[a-zA-Z]:(?![\\/])", name):
        raise ValueError(f"{name}: write a path on another drive like D:/folder")
    for part in re.split(r"[\\/]", re.sub("^[a-zA-Z]:", "", name)):
        if part not in (".", "..") and (re.search(r'[:*?"<>|\0-\x1f]|[. ]$', part) or DEVICE.fullmatch(part)):
            raise ValueError(f"{name}: Windows can't have a file or folder called {part}")
    return name


def text(data: bytes) -> str:
    """What a program printed, with plain line ends. Most use UTF-8, Windows' own ones the character set of its console."""
    def line(row: bytes) -> str:
        try:
            return row.decode("utf-8")
        except UnicodeDecodeError:
            return row.decode("oem" if sys.platform == "win32" else "cp437", "replace")
    if b"\0" in data[:200] and not len(data) % 2:  # as from wsl.exe
        return data.decode("utf-16-le", "replace").replace("\r\n", "\n")
    return "".join(map(line, data.splitlines(keepends=True))).replace("\r\n", "\n")


def reader() -> Callable[[bytes], str]:
    """The same for what comes in pieces, which can end in the middle of a character."""
    utf8 = codecs.getincrementaldecoder("utf-8")()

    def read(data: bytes) -> str:
        held = utf8.getstate()[0]
        with contextlib.suppress(UnicodeDecodeError):
            if b"\0" not in data:
                return utf8.decode(data)
        utf8.reset()
        return text(held + data)
    return read


def waiting(items: Iterable, stop: Callable[[], None] = lambda: None) -> Iterator:
    """Items that take time to come, such as from the network. On Windows the main thread can't be stopped while it waits for them, so another one does.
    stop: called if nobody wants the rest."""
    came, end = queue.SimpleQueue(), object()

    def take():
        try:
            for item in items:
                came.put((item, None))
            came.put((end, None))
        except BaseException as e:  # for the main thread to deal with
            came.put((end, e))
    threading.Thread(target=take, daemon=True).start()
    finished = False
    try:
        while True:
            try:
                item, error = came.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is end:
                finished = True
                if error:
                    raise error
                return
            yield item
    finally:
        if not finished:
            stop()


def colours() -> None:
    """Make the console understand colour codes, which older ones do only when they are asked to."""
    for number in (-11, -12):
        handle, mode = _kernel.GetStdHandle(number), w.DWORD()
        if _kernel.GetConsoleMode(handle, mode):
            _kernel.SetConsoleMode(handle, mode.value | 4)
