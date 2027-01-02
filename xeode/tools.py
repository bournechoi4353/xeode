"""The tools the model can call. Each returns a short string; errors are strings too."""
from __future__ import annotations

import base64
import contextlib
import difflib
import fnmatch
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ContextManager, Protocol

from . import git, images, sandbox, signatures, viewer, windows
from . import patch as patches
from .config import WINDOWS, Config, home, is_link, log_error, write_atomic
from .context import arguments, text_of, typed
from .journal import GIT, Journal, Snapshot, State, git_root
from .mcp import McpError, Refused
from .output import MAX_LINE, clean, clip_line, estimate, fold_blocks, preview, quiet_tests, safe, shows_files, shows_failures
from .servers import Server, Servers
from .session import Failures, Session

SENSITIVE = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".npmrc",
             ".pypirc", "credentials", "credentials.json", ".git-credentials", "*.keychain*", ".env", ".env.*")
NOT_SENSITIVE = (".env.example", ".env.sample", ".env.template", "*.pub")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build",
             "target", ".next", ".tox"}
MODELS = (".step", ".stp", ".stl", ".obj", ".3mf", ".dxf")  # pages of coordinates that mean nothing to the model
MAX_FILE = 5_000_000
MAX_OUTPUT = 20_000_000
SAVED_CAP = 10_000  # credit at most this per result; nobody would send megabytes
PICTURE = re.compile(r"^picture: (.+\.png)$", re.M)  # how xeode3d says it drew something
VIEWER = re.compile(r"^viewer wanted: (.+)$", re.M)  # and that the user should see a design
# A write that the sandbox refused. Models are used to /tmp from other tools, and a small one took this for the user's no.
TMP_REFUSED = re.compile(r"^(?=.*operation not permitted).*(?<![\w./-])/(?:private/)?tmp/", re.I | re.M)
MAX_MATCHES, MAX_PER_FILE, MAX_FILES = 60, 12, 150
BOM = "\ufeff"  # an invisible mark that some programs on Windows put at the start of a text

# Work on a 3D design isn't held back to save tokens. These sizes only keep a slip, such as printing a whole mesh, from filling the context.
DESIGN = re.compile(r"\bxeode3d\b")
DESIGN_TOKENS, DESIGN_LINE = 60_000, 4_000
DESIGN_PIXELS, DESIGN_PHOTO = 4_096, 2_048  # a picture the model asks for, and one sent again without asking
DESIGN_TIMEOUT = 600
SETUP_TIMEOUT = 1800

MCP_LIST, MCP_FULL = 3_000, 1_500  # tokens for the tools of a server: in short, and with all that is known about them
MCP_PICTURES = 4  # in one answer

ABSENT = " (nobody is available to approve it)"


class ToolError(Exception):
    pass


class UI(Protocol):
    def show_diff(self, diff: str) -> None: ...
    def activity(self, text: str) -> None: ...
    def warn(self, text: str) -> None: ...
    def busy(self, label: str) -> ContextManager: ...
    auto: bool  # what stays in the project and the sandbox needs no approval
    no_sandbox: bool
    allowed: set[str]
    def confirm(self, question: str, *, key: str | None, auto: bool) -> tuple[bool, str]: ...
    def show_design(self, root: Path, folder: Path) -> str: ...


def _told(text: str, notes: list[str]) -> str:
    """A command's output with what xeode has to say about it."""
    return "\n".join([text.rstrip("\n"), *(f"xeode: {note}" for note in notes)]).lstrip("\n") if notes else text


def _only_reads(tool: dict) -> bool:
    """Whether the server says that a tool of its changes nothing."""
    return (tool.get("annotations") or {}).get("readOnlyHint") is True


def is_sensitive(path: Path) -> bool:
    name = path.name.lower()
    match = lambda patterns: any(fnmatch.fnmatch(name, p) for p in patterns)
    return match(SENSITIVE) and not match(NOT_SENSITIVE)


class Toolbox:
    def __init__(self, session: Session, config: Config, ui: UI, journal: Journal, servers: Servers | None = None):
        self.session, self.config, self.ui, self.journal = session, config, ui, journal
        self.root = session.root
        self.deadline = None
        self.long_work = None
        self.first_chat_call = False
        self.workspace = getattr(ui, "workspace", contextlib.nullcontext())
        self.delegated_edits = False
        self.servers = servers or Servers(self.root, config.writable_paths)
        self.failures = Failures(self.root)
        self.seen: dict[Path, tuple[str, list[tuple[int, int]]]] = {}  # what's still in context
        self._outputs: set[bytes] = set()
        self._listings: dict[bytes, tuple[bytes, ...]] = {}
        self._searches: set[bytes] = set()
        self.debt = {}
        self.overlap = 0
        self.pending = None
        self.failure_detail = ""
        self.failed = self.patch_checked = False
        self.test_result = ""
        self._checkpointed = 0
        self.closing = ""  # what the model wrote for the user in advance, once its check has passed
        self.shown: list[dict] = []  # pictures that go with the latest result
        self.refused = False  # whether something wasn't allowed in this turn
        self.shrunk: list[str] = []  # pictures the user sent that the model hasn't seen at full size
        self._said = False  # whether the user knows that commands can't be contained here

    @property
    def planning(self) -> bool:
        return bool(self.session.settings.get("plan"))

    @property
    def unrestricted(self) -> bool:
        return self.ui.no_sandbox and self.ui.auto and not self.planning

    @property
    def sandbox_auto(self) -> bool:
        return self.ui.auto and not self.ui.no_sandbox and not self.planning

    def _protected(self, question: str, key: str, hint: str) -> tuple[bool, str]:
        """Auto skips protected actions rather than waiting for someone to approve them."""
        if self.sandbox_auto:
            if key in self.ui.allowed:
                return True, ""
            raise self._refused(f"Blocked in Auto: {hint}. Continue with other work; don't bypass the restriction.")
        return self.ui.confirm(question, key=key, auto=False)

    @property
    def designing(self) -> bool:
        """Whether this is work on a 3D design: xeode3d ran in this turn, or in the one before it."""
        last = self.session.settings.get("designed")
        return last is not None and self.journal.turn - last <= 1

    def forget(self) -> None:
        """Call when earlier results leave the context."""
        self.seen.clear()
        self.debt.clear()
        self.pending = None
        self._outputs.clear()
        self._listings.clear()
        self._searches.clear()
        self.shrunk.clear()

    @contextlib.contextmanager
    def writing(self):
        with self.workspace:
            if hasattr(self.ui, "check"):
                self.ui.check()  # a worker may have been stopped while queued
            yield

    def call(self, item: dict) -> str:
        # A command can change any file. Keep the before/after journal snapshots,
        # approval and writes together, but never hold this lock while delegating.
        if item["name"].rsplit(".", 1)[-1] in ("patch", "run", "mcp"):
            with self.writing():
                return self._call(item)
        return self._call(item)

    def _call(self, item: dict) -> str:
        self.overlap = 0
        self.journal.batch = secrets.token_hex(8)
        self.failure_detail = ""
        self.failed = self.patch_checked = False
        self.test_result = ""
        name, self.shown = item["name"].rsplit(".", 1)[-1], []
        try:
            plain = item["type"] == "custom_tool_call"
            if plain and name == "patch":
                return self._patch_and_check(item.get("input") or "")
            method = {"run": self.run} if plain else {"read": self.read, "search": self.search, "run": self.run, "note_failure": self.note_failure, "mcp": self.mcp}
            if not plain and self.long_work and self.first_chat_call and not self.planning:
                method["long_work"] = self.long_work
            if not plain and hasattr(self.ui, "spawn_agents"):
                method["spawn_agents"] = self.ui.spawn_agents
            if not plain and hasattr(self.ui, "send_message"):
                method["send_message"] = self.ui.send_message
            if name not in method:
                raise ToolError(f"unknown tool {name}")
            args = arguments(item)
            if not isinstance(args, dict):
                raise ToolError("arguments must be an object")
            return method[name](**{k: v for k, v in args.items() if v is not None})
        except (ToolError, McpError, patches.PatchError) as e:
            return f"error: {e}"
        except (TypeError, ValueError) as e:
            return f"error: bad arguments: {e}"
        except OSError as e:
            return f"error: {e.strerror or e}"
        except subprocess.SubprocessError:
            return "error: git couldn't save a checkpoint, so nothing was changed"
        except Exception as e:  # the work can often go on without this one call
            if hasattr(self.ui, "check"):
                self.ui.check()
            self.ui.warn(log_error(e))
            return f"error: {name} failed because of a bug in xeode ({type(e).__name__}); try it another way"

    # -- paths ------------------------------------------------------------

    def _inside(self, path: Path) -> bool:
        return path == self.root or self.root in path.parents

    def _refused(self, text: str) -> ToolError:
        self.refused = True
        return ToolError(text)

    def _declined(self, what: str, why: str) -> ToolError:
        # Without the second sentence, a small model wouldn't do it either when the user asked for it again.
        return self._refused(f"the user declined {what}{why}" + (". If they ask for it again later, do it" if why != ABSENT else ""))

    @staticmethod
    def _keep_out(path: Path) -> None:
        if sandbox.holds(home(), str(path)):  # they say, for example, which MCP servers to start
            raise ToolError("xeode's own files are off limits")

    def _path(self, name: str) -> Path:
        """What a name in the project or a full path stands for."""
        name = os.path.expanduser(name)
        return self.root / (windows.path_of(name) if WINDOWS else name)

    def _readable(self, name: str) -> Path:
        if saved := self.session.resolve(name):
            if not saved.exists():
                raise ToolError(f"{name} doesn't exist")
            return saved
        path = Path(os.path.realpath(self._path(name)))
        if (home() / "mcp").resolve() not in path.parents:  # that one has what MCP servers wrote
            self._keep_out(path)
        shared = self.sandbox_auto and any(sandbox.holds(os.path.expanduser(p), str(path))
                                           for p in (*self.config.readable_paths, *self.config.writable_paths) if p)
        reason = None if self._inside(path) or shared else "outside the project"
        if is_sensitive(path):
            reason = "a file that may hold secrets"
        if reason and not self.unrestricted and path.exists():
            ok, why = self._protected(f"Read {path} ({reason})?", f"read:{path}", reason)
            if not ok:
                raise self._declined(f"reading {name}", why)
        return path

    def _writable(self, name: str) -> Path:
        path = self._path(name)
        real = Path(os.path.realpath(path.parent)) / path.name
        if WINDOWS and real.exists() and not is_link(real):
            real = Path(os.path.realpath(real))  # a name can also be written in short, as in GIT~1
        if not self._inside(real) or real == self.root:
            raise ToolError(f"{name} is outside the project")
        self._keep_out(real)
        if any(part.lower() == ".git" for part in real.relative_to(self.root).parts):
            raise ToolError(f"{name}: git's own files can't be edited")
        if is_link(real):
            raise ToolError(f"{name} is a symlink; edit its target instead")
        if real.is_dir():
            raise ToolError(f"{name} is a directory")
        return real

    def _name(self, path: Path) -> str:
        return (path.relative_to(self.root) if self._inside(path) else path).as_posix()

    @staticmethod
    def _text(path: Path, *, exact: bool = False) -> str:
        if path.stat().st_size > MAX_FILE:
            raise ToolError("file is too large to read; use run with a filter")
        data = path.read_bytes()
        if data[:2] in (b"\xff\xfe", b"\xfe\xff") and not exact:  # as PowerShell writes it
            return data.decode("utf-16", "replace")
        if b"\0" in data[:8000]:
            raise ToolError("binary file")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            if exact:  # writing back a lossy copy would corrupt it
                raise ToolError(f"{path.name} isn't UTF-8 text, so it can't be patched") from None
            return data.decode("utf-8", "replace")

    @staticmethod
    def _lines(text: str) -> list[str]:
        """The lines of a text without what the model doesn't need to see: how they end, and a mark at the start."""
        return [line.removesuffix("\r") for line in text.removeprefix(BOM).split("\n")]

    # -- read -------------------------------------------------------------

    def read(self, path: str, start: int = 1, end: int | None = None, symbol: str = "") -> str:
        target = self._readable(path)
        if target.is_dir():
            return self.search(path=path)
        if not target.exists():
            raise ToolError(f"{path} doesn't exist")
        if images.is_image(target):
            return self._look(path, target)
        if target.suffix.lower() in MODELS and start <= 1 and end is None:
            self.ui.activity(f"found {path}")
            how = f"`xeode3d -C DIR import {shlex.quote(path)}` brings it into the design in DIR and tells what is in it" if sandbox.which("xeode3d") else "give line numbers to see its text"
            return f"{path} is a 3D model or a drawing, {target.stat().st_size / 1000:,.0f} kB; {how}"
        text = self._text(target)
        lines = self._lines(text)
        if lines[-1] == "":
            lines.pop()
        total = len(lines)
        if symbol:
            if target.suffix.lower() in (".ts", ".tsx", ".mts", ".cts") and symbol != "*":
                from .typescript import navigate
                self.ui.activity(f"references {path}: {symbol}")
                return navigate(self, target, text, symbol)
            from .codemap import outline
            definitions = list(outline(target, text))
            matches = [(a, b) for name, a, b, _ in definitions if name == symbol or name.endswith("." + symbol)]
            if symbol != "*" and len(matches) == 1 and matches[0][1]:
                start, end = matches[0]
            else:
                self.ui.activity(f"outline {path}")
                rows = [f"{a}{'-' + str(b) if b else ''} {name}" + (f": {clip_line(edges, 85)}" if edges else "")
                        for name, a, b, edges in definitions if start <= a <= (end or total)]
                if not rows:
                    return f"{path}: no indexed definitions here; use search or a line range"
                note = "" if symbol == "*" else "No unique span; read by line. "
                body, cut = preview("\n".join(rows), min(self.config.read_tokens, 1200))
                return f"{note}{path} ({total} lines)\n{body}" + ("\n[narrow the outline by line range]" if cut else "")
        start = max(1, start)
        end = min(total, end or total)
        self.ui.activity(f"read {path}:{start}-{end}")
        if not total:
            return f"{path} is empty"
        if start > end:
            raise ToolError(f"{path} has {total} lines")
        digest = hashlib.sha256(text.encode()).hexdigest()
        known, ranges = self.seen.get(target, ("", []))
        ranges = ranges if known == digest else []
        self.overlap += sum(max(0, min(end, b) - max(start, a) + 1) for a, b in ranges)
        if any(a <= start and end <= b for a, b in ranges):
            self.session.saved("not repeated", min(estimate("\n".join(lines[start - 1:end])), self.config.read_tokens))
            return f"{path}:{start}-{end} is unchanged since you read it above"
        shown, budget, width = [], *((DESIGN_TOKENS, DESIGN_LINE) if self.designing else (self.config.read_tokens, MAX_LINE))
        skip = {}
        if not self.designing:
            for a, b in ranges:
                a, b = max(start, a), min(end, b)
                if b >= a and b - a >= 2:
                    saved = estimate("\n".join(lines[a - 1:b])) - 16
                    if saved > 0:
                        skip[a] = b, saved
        last = start - 1
        while last < end:
            stop, saved = skip.get(last + 1, (last + 1, 0))
            line = f"[lines {last + 1}-{stop} unchanged; see above]" if saved else clip_line(lines[last], width)
            budget -= estimate(line)
            if budget < 0 and shown:
                break
            shown.append(line)
            last = stop
            if saved:
                self.session.saved("not repeated", saved)
        self.seen[target] = (digest, self._merge([*ranges, *((i, i) for i in range(start, last + 1) if len(lines[i-1]) <= width)]))
        note = "" if last == end else f"\n[stopped at line {last} of {total}; read from {last + 1} for more]"
        where = f"{path}:{start}-{last}" + (f" of {total}" if last < total or start > 1 else "")
        return f"{where}\n" + "\n".join(shown) + note

    def picture(self, name: str, limit: int = 0) -> dict:
        path, limit = self._readable(name), limit or (DESIGN_PIXELS if self.designing else self.config.image_pixels)
        part = images.load(path, limit)
        if limit < DESIGN_PHOTO and images.size(path) > limit:
            self.shrunk.append(name)
        self.ui.activity(f"attached {name}")
        return part

    def _look(self, name: str, path: Path) -> str:
        """Show the model a picture, unless the same one is still in its context."""
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if self.seen.get(path, ("", []))[0] == digest:
            return f"{name} is the picture you already saw above"
        self.shown.append(self.picture(name))
        self.seen[path] = (digest, [])
        return f"{name} is attached"

    def _drawn(self, command: str, output: str) -> str:
        """Do what xeode3d's output asks for: open its viewer, and attach the pictures it has just drawn, which saves the model a request."""
        if not DESIGN.search(command):
            return output

        def attach(match: re.Match) -> str:
            try:
                path = Path(os.path.realpath(self._path(match[1])))
                if not self._inside(path) or not path.is_file():
                    return match[0]
                return self._look(self._name(path), path)
            except (ToolError, OSError, ValueError):
                return match[0]

        output = PICTURE.sub(attach, VIEWER.sub(lambda m: self._design(m[1]), output, count=1))
        shrunk, self.shrunk = self.shrunk, []
        for name in shrunk:  # it was sent before this turned out to be a design, where small writing in a sketch matters
            try:
                self.shown.append(self.picture(name, DESIGN_PHOTO))
                output += f"\n{name} is attached again, larger"
            except (ToolError, OSError, ValueError):
                pass
        return output

    def prepare_design(self) -> None:
        """Get a new install of the 3D mode ready. macOS checks its large libraries when they are first loaded, which takes about a minute.
        A build or the viewer isn't given that long, and in the sandbox nothing that speeds up the next start could be kept."""
        program, _ = viewer.installed(self.root)
        if not program:
            return
        note, this = home() / "3d-ready", f"{program} {os.stat(program).st_mtime_ns}".encode()  # an update writes the program again
        if note.is_file() and note.read_bytes() == this:
            return
        began = time.monotonic()
        with self.ui.busy("Getting 3D ready, about a minute, just once"):
            text, status = self._watch(sandbox.Command([program, "setup"]), SETUP_TIMEOUT, viewer.environment(), None, home())
        if status == "exit 0":
            self.ui.activity(f"the 3D mode is ready, {time.monotonic() - began:.0f}s")
        else:
            self.ui.warn(f"Getting the 3D mode ready failed, so a design may too: {(clean(text).strip() or status).splitlines()[-1]}")
        write_atomic(note, this)

    def _design(self, name: str) -> str:
        """Show the user a design. Returns what to tell the model."""
        try:
            path = Path(os.path.realpath(self._path(name)))
        except ValueError:
            path = Path(name)
        if not self._inside(path) or not path.is_dir():
            return "the viewer only shows designs inside the project"
        if self.planning:
            return "the viewer wasn't opened: it builds and saves files, and plan mode is on"
        return self.ui.show_design(self.root, path)

    @staticmethod
    def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
        merged: list[tuple[int, int]] = []
        for a, b in sorted(ranges):
            if merged and a <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        return merged

    # -- search -----------------------------------------------------------

    def files(self, base: Path) -> list[Path]:
        if base.is_file():
            return [base]
        if git_root(base):
            out = subprocess.run([*GIT, "-C", str(base), "ls-files", "-z", "-co", "--exclude-standard"],
                                 capture_output=True)
            if out.returncode == 0:
                names = out.stdout.decode("utf-8", "surrogateescape").split("\0")
                return sorted({base / n for n in names if n and (base / n).is_file()})
        found = []
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            found += [Path(folder) / n for n in sorted(names)]
        return found

    def search(self, pattern: str = "", path: str = ".", glob: str = "", context: int = 0) -> str:
        base = self._readable(path)
        if not base.exists():
            raise ToolError(f"{path} doesn't exist")
        self.ui.activity(f"search {pattern!r} in {path}" + (f" ({glob})" if glob else "") if pattern
                         else f"list {path}" + (f" ({glob})" if glob else ""))
        name = (lambda f: path) if base.is_file() else self._name
        files = [f for f in self.files(base) if not glob or fnmatch.fnmatch(name(f), glob)
                 or fnmatch.fnmatch(f.name, glob) or fnmatch.fnmatch(name(f), glob.replace("**/", ""))]
        if not pattern:
            if not files:
                return "no files"
            more = f"\n[{len(files) - MAX_FILES} more; narrow with path or glob]" if len(files) > MAX_FILES else ""
            return self._search_preview("\n".join(name(f) for f in files[:MAX_FILES]) + more)
        try:
            regex = re.compile(pattern)
        except re.error as e:
            raise ToolError(f"invalid regex: {e}")
        out, matches, extra_files, budget = [], 0, 0, DESIGN_TOKENS if self.designing else self.config.read_tokens
        deadline = time.monotonic() + 20
        for file in files:
            if time.monotonic() > deadline:
                out.append("[stopped after 20 seconds; narrow the search]")
                break
            if base != file and is_sensitive(file):
                continue
            try:
                text = self._text(file)
                lines = self._lines(text)
            except (ToolError, OSError):
                continue
            hits = [i for i, line in enumerate(lines) if regex.search(line)]
            if not hits:
                continue
            if matches >= MAX_MATCHES or budget <= 0:
                extra_files += 1
                continue
            keep = hits[:min(MAX_PER_FILE, MAX_MATCHES - matches)]
            matches += len(keep)
            context = max(0, min(int(context), 10))
            wanted = sorted({j for i in keep for j in range(max(0, i - context), min(len(lines), i + context + 1))})
            block = [name(file)]
            # A search result is also a read, but only for lines shown in full.
            if not self.designing and not is_sensitive(file) and not images.is_image(file):
                digest = hashlib.sha256(text.encode()).hexdigest()
                known, ranges = self.seen.get(file, ("", []))
                seen = list(ranges) if known == digest else []
                from .observations import search_rows
                block.extend(search_rows(lines, wanted, keep, seen))
                seen.extend((j + 1, j + 1) for j in wanted if len(lines[j]) <= 200)
                self.seen[file] = digest, self._merge(seen)
            else:
                block.extend(f"{j + 1}: {clip_line(lines[j], 200)}" for j in wanted)
            if len(hits) > len(keep):
                block.append(f"[{len(hits) - len(keep)} more in this file]")
            budget -= estimate("\n".join(block))
            out.append("\n".join(block))
        if extra_files:
            out.append(f"[matches in {extra_files} more files; narrow the search]")
        return self._search_preview("\n".join(out) or "no matches")

    def _search_preview(self, result: str) -> str:
        if self.designing or len(result) < 600:
            return result
        key = hashlib.sha256(result.encode("utf-8", "surrogatepass")).digest()
        if key not in self._searches:
            self._searches.add(key)
            return result
        note = f"[identical search output above; read {self.session.save_output(result)} for full results]"
        self.session.saved("not repeated", estimate(result) - estimate(note))
        return note

    # -- patch ------------------------------------------------------------

    def _checkpoint(self, made: Snapshot | None = None) -> None:
        """One git checkpoint per turn, before the first change. made: a snapshot from just now."""
        if self._checkpointed != self.journal.turn:
            self.journal.checkpoint("start", made)
            self._checkpointed = self.journal.turn

    def _patch_and_check(self, text: str) -> str:
        """Apply a patch, then run the check it ends with. If that passes, its closing message can end the turn."""
        self.closing = ""
        choices, expected = {}, None
        pending, self.pending = self.pending, None
        if pick := re.fullmatch(r"(?:\*\*\* Begin Patch\s+)?\*\*\* Choose: (\d+)(?:\s+\*\*\* End Patch)?", text.strip()):
            if not pending or pending[0] != self.journal.turn or self.refused:
                raise ToolError("no pending patch this turn")
            _, text, choices, expected, key, candidates = pending
            if int(pick[1]) not in candidates:
                self.pending = pending
                raise ToolError("choose a listed candidate line")
            choices[key] = int(pick[1])
        original = text
        text, command, message = patches.split_ending(text)
        try:
            done = self.patch(text, choices, expected)
        except patches.Ambiguous as e:
            if e.snapshot and not self.designing:
                self.pending = self.journal.turn, original, choices, e.snapshot, e.key, e.candidates
                raise ToolError(f"{e}. Retry the entire patch including Run/Done with just *** Choose: LINE\n{e.context}") from None
            raise
        if not command:
            return done
        try:
            status, output = self._run(command, whole=True)
        except ToolError as e:
            return f"{done}\n$ {command}\nerror: {e}"
        if status == "exit 0" and shows_failures(output):
            status = "exit 0, but tests failed"
        passed = status == "exit 0"
        self.patch_checked = passed
        if passed and message:
            last = clip_line(clean(output).split("\n")[-1], 120)
            self.closing = f"{message}\n\nChecked: `{command}` passed" + (f" ({last})" if last else "")
        text = self._drawn(command, self.trim(status, output, command))
        if self.closing and DESIGN.search(command):  # a design can build and still be wrong, and nobody has looked at it yet
            self.closing = ""
            text += "\nDone was not sent: check this against the request first."
        return f"{done}\n$ {command}\n" + ("exit 0\n" if passed else "") + text

    def _source(self, name: str) -> str:
        path = self._readable(name)
        if not path.is_file():
            raise ToolError(f"{name} doesn't exist")
        return self._text(path)

    def _matching(self, glob: str, new: list[Path]) -> list[Path]:
        """Files a Replace In section covers: the project's own text files, never secrets or links. `new` ones aren't on disk yet."""
        fits = lambda name: any(fnmatch.fnmatch(name, g) or fnmatch.fnmatch(name, g.replace("**/", ""))
                                for g in glob.replace(" ", "").split(","))
        return [f for f in [*self.files(self.root), *new] if fits(self._name(f)) and not is_sensitive(f) and not is_link(f)]

    def patch(self, text: str, choices=None, expected=None) -> str:
        if self.planning:
            raise ToolError("plan mode is on, so files can't be changed; describe the change instead")
        plan: dict[Path, tuple[State, str | None]] = {}  # path -> (state before, new text or None to delete)
        texts: dict[Path, str | None] = {}

        def current(path: Path) -> str | None:
            if path not in texts:
                texts[path] = self._text(path, exact=True) if path.exists() else None
                plan[path] = (self.journal.state(path), texts[path])
            return texts[path]

        def put(path: Path, new: str | None) -> None:
            texts[path] = new
            plan[path] = (plan[path][0], new)

        expanded = patches.expand(text, self._source)
        changes = patches.parse(expanded)
        snapshot = None
        if not any(c.kind == "replace" for c in changes) and any(c.kind == "update" for c in changes):
            for change in changes:
                for name in filter(None, (change.path, change.move_to)):
                    current(self._writable(name))
            snapshot = hashlib.sha256(expanded.encode()).digest(), {p: state for p, (state, _) in plan.items()}
            if expected and expected != snapshot:
                raise ToolError("pending patch inputs changed; read them again")
        for section, change in enumerate(changes):
            if change.kind == "replace":
                found = False
                for path in self._matching(change.path, [p for p in texts if not p.exists()]):
                    if path in texts and texts[path] is None:  # deleted or moved by this patch
                        continue
                    try:
                        old = texts[path] if path in texts else self._text(path, exact=True)
                    except ToolError:  # not text
                        continue
                    new = patches.replace(old or "", change.hunks)
                    if new != (old or ""):
                        found = True
                        current(self._writable(self._name(path)))
                        put(path, new)
                if not found:
                    raise ToolError(f"Replace In {change.path}: nothing matches")
                continue
            path = self._writable(change.path)
            old = current(path)
            if change.kind == "add":
                if old is not None:
                    raise ToolError(f"{change.path} already exists; use Update File")
                put(path, change.content.replace("\n", "\r\n") if path.suffix.lower() in (".bat", ".cmd") else change.content)  # Windows misreads others
                continue
            if old is None:
                raise ToolError(f"{change.path} doesn't exist")
            if change.kind == "delete":
                put(path, None)
                continue
            try:
                new = patches.apply_hunks(change.path, old, change.hunks, section, choices or {})
            except patches.Ambiguous as e:
                e.snapshot = snapshot
                raise
            if change.move_to:
                target = self._writable(change.move_to)
                if current(target) is not None:
                    raise ToolError(f"{change.move_to} already exists")
                put(target, new)
                plan[target] = (State(mode=plan[path][0].mode), new)
                put(path, None)
            else:
                put(path, new)

        originals = {p: (self.journal.blobs / b.blob).read_bytes().decode("utf-8", "replace") if b.blob else ""
                     for p, (b, _) in plan.items()}
        plan = {p: (before, new) for p, (before, new) in plan.items()
                if new != (originals[p] if before.blob else None)}
        if not plan:
            raise ToolError("patch makes no changes; check the current files and correct the patch before finishing")
        if hasattr(self.ui, "patch_conflict") and (conflict := self.ui.patch_conflict(plan)):
            path, owner = conflict
            raise ToolError(f"{self._name(path)} belongs to agent {owner}; coordinate instead of overwriting it")
        diff, counts = [], []
        for path, (_, new) in plan.items():
            lines = list(difflib.unified_diff(
                originals[path].splitlines(), (new or "").splitlines(), self._name(path),
                self._name(path) if new is not None else "(deleted)", lineterm="", n=3))
            diff += lines
            added = sum(1 for line in lines[2:] if line.startswith("+"))
            removed = sum(1 for line in lines[2:] if line.startswith("-"))
            counts.append(f"{self._name(path)} +{added} -{removed}" + (" (deleted)" if new is None else ""))
        summary = ", ".join(counts[:30]) + (f" and {len(counts) - 30} more files" if len(counts) > 30 else "")
        self.ui.show_diff("\n".join(diff))
        ok, why = self.ui.confirm(f"Apply {summary}?", key="edits", auto=True)
        if not ok and why == ABSENT:
            raise self._refused("not changed: nobody is here to approve changes. Show the change you would make in your answer")
        if not ok:
            raise self._declined("this change", why)
        for path, (before, _) in plan.items():
            if self.journal.state(path).blob != before.blob:
                raise ToolError(f"{self._name(path)} changed while waiting for approval; read it again")
        self._checkpoint()
        if hasattr(self.ui, "claimed_paths"):
            self.ui.claimed_paths.update(plan)
        for path, (before, new) in plan.items():
            data = None if new is None else new.encode("utf-8", "surrogateescape")
            after = State() if data is None else State(self.journal.put(data), before.mode)
            # Journal first: undo can then handle a crash between the two steps.
            self.journal.record(self._name(path), before if before.blob else State(), after)
            if data is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(path, data, before.mode)
            known, ranges = self.seen.pop(path, ("", []))
            if new and not self.designing and not is_sensitive(path):
                # Only literal lines supplied by the model, never copy expansions or regex results.
                written = patches.generated(text, self._name(path), new)
                if ranges and known == before.blob:
                    # Preserve exact matches at the same coordinates. Never call
                    # shifted lines unchanged: patch and @copy use absolute numbers.
                    old_lines = originals[path].split("\n")
                    new_lines = new.split("\n")
                    for a, b in ranges:
                        start = a
                        stop = min(b, len(old_lines), len(new_lines))
                        for i in range(a, stop + 1):
                            if old_lines[i-1] != new_lines[i-1]:
                                if start < i:
                                    written.append((start, i - 1))
                                start = i + 1
                        if start <= stop:
                            written.append((start, stop))
                if written:
                    self.seen[path] = after.blob, self._merge(written)
        flow = []
        if not self.designing and len(plan) <= 5:
            from .codemap import flow_delta
            for path, (_, new) in plan.items():
                if path.suffix == ".py" and (delta := flow_delta(originals[path], new or "")):
                    flow.append(f"{self._name(path)}: {delta}")
        return "applied: " + summary + ("\nChanged flow: " + clip_line("; ".join(flow), 350) if flow else "")

    # -- run --------------------------------------------------------------

    def run(self, command: str, timeout: int = 0, network: bool = False) -> str:
        return self._drawn(command, self.trim(*self._run(command, timeout, network), command))

    def _run(self, command: str, timeout: int = 0, network: bool = False, whole: bool = False) -> tuple[str, str]:
        if not command.strip():
            raise ToolError("empty command")
        usual = DESIGN_TIMEOUT if DESIGN.search(command) else self.config.command_timeout
        ceiling = int(self.deadline - time.monotonic()) if self.deadline is not None else 1800
        timeout = max(1, min(int(timeout) or usual, ceiling))
        if self.unrestricted:
            return self.execute(command, timeout, whole=whole)
        asked, command = command, self._scratch(command)
        loose = self.loose()
        if loose and self.sandbox_auto:
            raise self._refused("Command blocked in Auto: sandbox unavailable. Use read and search instead.")
        # Ordinary network commands in Auto have no login broker.
        lender = git.Lender(command, self.root) if network and not loose and not self.sandbox_auto else None
        access = " WITHOUT A SANDBOX" if loose else " WITH NETWORK ACCESS" if network else ""
        question = f"Run{access}{lender.said if lender else ''}: {command}"
        if self.planning:
            question += "\n(plan mode: it can't change project files)"
        elif not self.journal.is_git:
            question += "\n(not a git repo, so /undo can't reverse what commands change)"
        key = f"run:{network}:{self.planning}:{command}"
        ok, why = self.ui.confirm(question, key=key, auto=not loose and not (network and self.planning))
        if not ok and why == ABSENT:  # nobody said no, so this shouldn't end the work
            raise self._refused("not run: nobody is here to allow " + (
                "the network. Do the work without network=true, and say at the end what that left unchecked" if self.ui.auto and not loose
                else "commands. Use read and search to look at files"))
        if not ok:
            raise self._declined("this command", why)
        # Shift-Tab can enable Auto while an Ask-mode network question is open.
        if self.sandbox_auto:
            push = git.github_push(command, self.root) if network else None
            lender = git.Lender(command, self.root, push=push) if push else None
        status, text = self.execute(command, timeout, bool(network), lender, whole)
        return status, text if command == asked else _told(text, ["/tmp is closed, so $TMPDIR was used in its place"])

    def loose(self) -> bool:
        """Whether commands can't be contained. Ask requires approval; Auto won't run them."""
        if self.unrestricted or not (why := sandbox.missing()):
            return False
        if self.planning:
            raise ToolError("plan mode is on, and on this computer nothing could keep a command from changing files; use read and search")
        if not self._said:
            self._said = True
            action = "Auto skips them" if self.sandbox_auto else "xeode asks before each one"
            self.ui.warn(f"Commands can't run in a sandbox here, so {action}: {why}.")
        return True

    def _scratch(self, command: str) -> str:
        """Small models write a script to /tmp to run it, and took the sandbox's no for the end of the work. So it goes to the chat's own folder,
        unless the user asked for something in /tmp: then they would look for it there. On Windows nothing is left of /tmp after a command."""
        if not WINDOWS and any(typed(e.item) and sandbox.wants_tmp(text_of(e.item)) for e in self.session.context.entries):
            return command
        return sandbox.scratch(command, self.session.tmp, self.config.writable_paths)

    def execute(self, command: str, timeout: int, network: bool = False, lender: git.Lender | None = None, whole: bool = False) -> tuple[str, str]:
        """Run and journal project changes. Returns (status, raw output).

        whole: this is a check, so all of a pipe has to end well. A shell only tells about its last command, and that of `pytest | tail` never fails."""
        # Only a command that uses git may change its settings, and only where all that it starts can be ended before they are checked.
        # On Windows they are checked after every command, because the rules there can't name folders that don't exist yet.
        making, tracked = bool(git.MAKES.search(command)), self.journal.is_git
        changing = making or bool(git.CALL.search(command))
        unrestricted = self.unrestricted
        mark = sandbox.new_mark() if not unrestricted and (changing or WINDOWS) and not self.planning and not sandbox.missing() else ""
        self.session.make_tmp()
        with ThreadPoolExecutor(1) as beside:  # on Windows, each of the two takes about 80 ms
            before = beside.submit(self.journal.snapshot)
            own = git.data_of(self.root)
            settings = git.Settings(self.root, own, making or WINDOWS) if mark else None
            closed, held = settings.closed(changing, making) if settings else ([], [])
            try:
                contained = sandbox.command("set -o pipefail\n" * whole + command, self.root, self.session.tmp, private=home(), network=network, writable=self.config.writable_paths, readable=self.config.readable_paths,
                                            readonly=self.planning, data=own, making=making and bool(mark), ssh=bool(lender and lender.ssh), mark=mark, closed=closed, held=held,
                                            unrestricted=unrestricted)
            except sandbox.SandboxUnavailable as e:
                raise ToolError(str(e))
        before = before.result()
        self._checkpoint(before)
        if DESIGN.search(command):
            self.prepare_design()
            if self.session.settings.get("designed") != self.journal.turn:
                self.session.set(designed=self.journal.turn, design_began=self.session.settings.get("design_began") or self.journal.turn)
        began, notes = time.monotonic(), []
        try:
            with self.ui.busy(f"Running {clip_line(command, 60)}"):
                if unrestricted:
                    text, status = self._watch(contained, timeout, sandbox.user_environment(), None)
                else:
                    text, status = self._execute(contained, timeout, network, lender)
        finally:
            if settings:
                notes = settings.check()  # before the journal, which uses git too
            if making:
                self.journal.look()
            self._record(before, tracked)
        self.ui.activity(f"{status}, {time.monotonic() - began:.1f}s")
        if status != "exit 0":
            for line in clean(text).split("\n")[-5:]:
                self.ui.activity(f"  {line}")
            notes += lender.advice(text) if lender else []
        if not unrestricted and not WINDOWS and TMP_REFUSED.search(text.replace(str(self.root), "")):
            notes.append("that was the sandbox, not the user. Write to $TMPDIR or the project in place of /tmp")
        for note in notes:
            self.ui.activity(f"  {note}")
        return status, _told(text, notes)

    def _record(self, before: Snapshot | None, tracked: bool) -> None:
        """Journal what has changed since a snapshot, and tell the user what /undo can't bring back."""
        missed, recorded = set(self.journal.unsaved), None
        with contextlib.suppress(subprocess.SubprocessError):
            recorded = self.journal.record_since(before)
        if tracked and recorded is None:
            self.ui.warn("Couldn't record what this command changed, so /undo won't cover it.")
        elif left := sorted(self.journal.unsaved - missed):
            self.ui.warn(f"/undo won't cover {', '.join(left[:5])}{' and more' * (len(left) > 5)}, because git can't save {'it' if len(left) == 1 else 'them'}.")

    def trim(self, status: str, text: str, command: str = "") -> str:
        """What the model sees of a command: a preview, with the full text saved to a file."""
        from .verification import test_result
        self.test_result = test_result(command, status, text)
        full, failed = clean(text), status != "exit 0"
        self.failed = failed or shows_failures(text)
        from . import observations
        self.failure_detail = full if self.failed else ""
        source = None
        if not self.designing and not self.failed and shows_files(command):
            source = observations.present(self, command, text)
        if self.designing:
            short, cut = (full, False) if estimate(full) <= DESIGN_TOKENS else preview(full, DESIGN_TOKENS)
        elif source:
            short, cut = source
            full = text
        elif shows_files(command):  # code the model wants to read, where a hole in the middle only makes it ask again
            short, cut = preview(full, self.config.output_show_tokens, start=0.5)
        else:
            folded = fold_blocks(quiet_tests(full) if not self.failed else full)
            short, cut = preview(folded, self.config.output_fail_tokens if self.failed else self.config.output_ok_tokens)
            cut |= folded != full
        if not self.designing and not source and len(short) > 600:
            key = hashlib.sha256((status + "\0" + full).encode("utf-8", "replace")).digest()
            if key in self._outputs:
                short, cut = "[same output and status as above]", True
            elif not cut and not self.failed and shows_files(command):
                delta = observations.listing_delta(self._listings, command, short)
                short, cut = delta, delta != short
            self._outputs.add(key)
        if not self.designing and not source:
            annotated = observations.annotate(self, short, command)
            if not cut and not self.failed:
                grouped = observations.grep_rows(self, short, annotated, command)
                cut = grouped != annotated
                short = grouped
            else:
                short = annotated
        self.session.saved("shortened", min(estimate(text), SAVED_CAP) - estimate(short))
        parts = [status] if failed or not short else []
        if short:
            parts.append(short)
        if cut:
            parts.append(f"[full output: read {self.session.save_output(full)}, {full.count(chr(10)) + 1} lines]")
        return "\n".join(parts)

    def _lend(self, lender: git.Lender, wish: git.Wish) -> None:
        """A command that didn't say so wants a login, such as an install that takes something from a private repository."""
        found = git.login(wish.host, wish.path)
        if found and (self.sandbox_auto or not self.ui.confirm(f"This command asks for your {git.called(wish.host)} login. Lend it?", key=f"login:{wish.host}", auto=False)[0]):
            found = None
        lender.grant(wish, found)

    def _execute(self, command: sandbox.Command, timeout: int, network: bool, lender: git.Lender | None) -> tuple[str, str]:
        env = sandbox.environment(self.session.tmp, network)
        if not lender:
            return self._watch(command, timeout, env, None)
        with lender:
            text, status = self._watch(command, timeout, lender.environment(env, self.session.tmp), lender)
        return lender.hide(text), status

    def _watch(self, command: sandbox.Command, timeout: int, env: dict[str, str], lender: git.Lender | None, where: Path | None = None, tries: int = 3) -> tuple[str, str]:
        # A pipe, not a file: the sandbox can't touch ~/.xeode, which broke cat and pytest when output went there.
        process = command.start(where or self.root, env)
        output, status = bytearray(), ""

        def collect():
            while data := process.stdout.read1(65536):
                if len(output) <= MAX_OUTPUT:
                    output.extend(data)

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            deadline = time.monotonic() + timeout
            heartbeat = time.monotonic() + 300
            while process.poll() is None:
                if getattr(self.ui, "cancel", None) and self.ui.cancel.is_set():
                    status = "agent stopped"
                    break
                if self.deadline is not None:
                    now = time.monotonic()
                    if now >= self.deadline:
                        status = "watch time limit reached; command stopped"
                        break
                    if now >= heartbeat:
                        self.ui.warn(f"[watch {time.ctime()}] Command still running; {len(output):,} bytes received")
                        heartbeat = now + 300
                if lender and (wish := lender.wish()):
                    asked = time.monotonic()
                    self._lend(lender, wish)
                    deadline += time.monotonic() - asked
                if time.monotonic() > deadline:
                    status = f"timed out after {timeout}s and was stopped"
                    break
                if len(output) > MAX_OUTPUT:
                    status = "stopped: too much output"
                    break
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(0.05)
        finally:
            if not process.end():  # with anything the command left running in the background
                self.ui.warn("Something that command started is still running and couldn't be stopped. Look at .git/config before you use git.")
            reader.join(2)  # a process that left the group can hold the pipe open
            process.close()
        if process.returncode == windows.NOT_BEGUN and tries > 1:
            return self._watch(command, timeout, env, lender, where, tries - 1)
        return sandbox.text(bytes(output)), status or f"exit {process.returncode}"

    # -- MCP servers ------------------------------------------------------

    def connect(self, server: Server, sure: bool = False) -> None:
        """Start a server, or reach it, unless that is done. sure: the user has just said what it is to run."""
        if server.ready:
            return
        if not sure and not server.entry.get("start") and (what := server.inside()):
            ok, why = self._protected(f"Start the MCP server {server.name}? It runs outside the sandbox and uses {what}, which commands can change.\n{server.command}{server.details}",
                                      f"mcp-start:{server.name}", f"server startup requires /mcp allow {server.name}")
            if not ok and why == ABSENT:
                raise self._refused(f"{server.name} wasn't started: it uses files that commands can change, and nobody is here to allow that. The user can allow it for good with /mcp allow {server.name}")
            if not ok:
                raise self._declined(f"starting {server.name}", why)
        with self.ui.busy(f"{'Starting' if 'command' in server.entry else 'Connecting to'} {server.name}"):
            server.open()

    def mcp(self, server: str = "", tool: str = "", arguments: dict | str | None = None) -> str:
        """Use a tool of an MCP server, or tell which ones it has, or what one takes."""
        found = self.servers.find(server)
        if isinstance(arguments, str):  # some models write JSON into JSON
            arguments = json.loads(arguments) if arguments.strip() else {}
        if not isinstance(arguments, dict | None):
            raise ToolError("arguments must be an object")
        try:
            self.connect(found)
            if not tool or "*" in tool:
                return self._offered(found, tool)
            known = found.tool(tool)
            takes = signatures.Shape(known)
            if arguments is None and not (takes.empty and _only_reads(known)):  # one that takes nothing may still do something
                self.ui.activity(f"{found.name}: looked up {tool}")
                optional = "" if takes.top.get("required") else f"\n[{'It takes nothing' if takes.empty else 'Everything is optional'}: use it with arguments {{}}]"
                return self._short(found.hide(signatures.described(known))) + optional
            return self._use(found, known, arguments or {})
        except Refused as e:
            wants = "to sign in" if e.status == 401 else "to sign in again, for more rights than it got"
            self.ui.warn(f"{found.name} wants you {wants}. Type /mcp login {found.name}")
            raise self._refused(f"{found.name} wants the user {wants}. They can do that with /mcp login {found.name}") from None
        except McpError as e:  # with what the server said, which can be long
            raise ToolError(self._short(str(e), failed=True)) from None

    def _offered(self, server: Server, pattern: str) -> str:
        """The tools of a server, as text for the model."""
        tools = server.tools(pattern)
        self.ui.activity(f"{server.name}: {len(tools)} tool{'s' * (len(tools) != 1)}" + (f" for {pattern}" if pattern else ""))
        if not tools:
            return f"no tool fits {pattern}" if pattern else "this server has no tools"
        server.shown = True
        text = signatures.listed(tools, MCP_LIST, MCP_FULL)
        if not pattern and "command" in server.entry and server.folder() != self.root:
            text += f"\n[It runs in a folder of its own, so files need full paths. The project is {self.root}]"
        said = "" if pattern else signatures.wrapped(preview(server.link.instructions.strip(), 500, start=1)[0])
        return safe(server.hide(text + (f"\n\nWhat the server says about itself:\n{said}" if said else "")))

    def _use(self, server: Server, tool: dict, arguments: dict) -> str:
        """Call a tool, once the user agrees."""
        name = tool["name"]
        said = {key: value if isinstance(value, str) else json.dumps(value, ensure_ascii=False) for key, value in arguments.items()}
        shown = "\n".join(f"{key}: {value}".replace("\n", "\n    ") for key, value in said.items())  # so that no value can pass for another argument
        doubt = self.planning and not _only_reads(tool)
        if doubt or not server.allowed:
            question = f"Use {server.name}: {name}" + (f"\n{shown}" if shown else "") + ("\n(plan mode: the server doesn't say that this only reads)" if doubt else "")
            key = f"mcp:{server.name}" + ("" if self.unrestricted else f":{name}{':plan' * doubt}")
            ok, why = self._protected(question, key, f"tool requires approval or /mcp allow {server.name}")
            if not ok and why == ABSENT:
                raise self._refused(f"not used: nobody is here to allow it. The user can allow this server for good with /mcp allow {server.name}")
            if not ok:
                raise self._declined(f"the use of {name}", why)
        # What a program on this computer changes in the project can be undone, as with a command. One that says it only reads may still save a picture there.
        watched, tracked = server.local, self.journal.is_git
        before = self.journal.snapshot() if watched else None
        if watched:
            self._checkpoint(before)
        began, line = time.monotonic(), clip_line(" ".join(f"{server.name}: {name} {shown}".split()), 150)
        self.ui.activity(line)
        failed = lambda why: self.ui.activity(f"failed, {time.monotonic() - began:.1f}s: {clip_line(' '.join(safe(why).split()), 200)}")
        try:
            with self.ui.busy(line):
                came = server.use(name, arguments)
        except Refused:
            raise
        except McpError as e:
            failed(str(e))
            raise
        finally:
            if watched:
                self._record(before, tracked)
        text = self._answer(server, came)
        if came.get("isError"):
            failed(text)
            text = f"error: {text}"
        else:
            self.ui.activity(f"done, {time.monotonic() - began:.1f}s")
        if server.shown and server.link.changed:
            text += f"\n[{server.name} has other tools now. Name only the server to see them]"
        return text

    def _answer(self, server: Server, came: dict) -> str:
        """What a tool answered: its text, with pictures attached, and other files put where commands can use them."""
        texts, more = [], came.get("structuredContent")
        for part in came.get("content") or []:
            if not isinstance(part, dict):
                continue
            inner = part.get("resource") if isinstance(part.get("resource"), dict) else {}
            if isinstance(text := inner.get("text", part.get("text")), str):
                texts.append(server.hide(signatures.tidy(text)))
            elif data := part.get("data") or inner.get("blob"):
                texts.append(self._file(str(data), str(part.get("mimeType") or inner.get("mimeType") or "")))
            elif part.get("uri"):
                texts.append(server.hide("[link: " + " ".join(str(part[key]) for key in ("uri", "name", "description") if part.get(key)) + "]"))
        if more is not None and not any(self._same(text, more) for text in texts):
            folded = server.hide(signatures.folded(more))
            texts.append(folded if not texts or estimate(folded) <= 100 else f"[the same as data: read {self.session.save_output(signatures.wrapped(folded))}]")
        return self._short("\n".join(texts), failed=bool(came.get("isError"))) or "no output"

    @staticmethod
    def _same(text: str, value) -> bool:
        """Whether a text says what a value holds. Some libraries wrap what a tool returns as {"result": ...}."""
        if isinstance(value, dict) and value.keys() == {"result"}:
            value = value["result"]
        try:
            said = json.loads(text)
        except (ValueError, RecursionError):
            return text == value
        return said == value or isinstance(value, list) and said in value  # each of a list may come as a text of its own

    def _file(self, data: str, kind: str) -> str:
        """Keep what isn't text as a file, and attach it if it is a picture. Returns what to say about it."""
        try:
            content = base64.b64decode(data)
        except ValueError:
            return f"[{kind or 'a file'} that can't be read]"
        ending = {"image/jpeg": "jpg", "image/svg+xml": "svg", "audio/mpeg": "mp3", "audio/x-wav": "wav"}.get(kind) or re.sub(r"\W", "", kind.rpartition("/")[2])[:8] or "bin"
        path = self.session.make_tmp() / f"mcp-{secrets.token_hex(3)}.{ending}"
        with open(path, "xb") as file:  # a new one. Commands can write there too, and might have put a link in its place
            file.write(content)
        what = f"$TMPDIR/{path.name}, {len(content) / 1000:,.0f} kB"
        if images.is_image(path) and len(self.shown) < MCP_PICTURES:
            with contextlib.suppress(ValueError, OSError):
                self.shown.append(images.load(path, DESIGN_PIXELS if self.designing else self.config.image_pixels))
                return f"[picture attached; the original is {what}]"
        return f"[file: {what}]"

    def _short(self, text: str, failed: bool = False) -> str:
        """As much of a server's text as a file would get, mostly its start, or as an error of a command. All of it is saved."""
        full = signatures.wrapped(safe(text).strip("\n"))
        short, cut = preview(full, self.config.output_fail_tokens if failed else self.config.read_tokens, start=0.8)
        self.session.saved("shortened", min(estimate(text), SAVED_CAP) - estimate(short))
        return short + (f"\n[full output: read {self.session.save_output(full)}, {full.count(chr(10)) + 1} lines]" if cut else "")

    # -- memory -----------------------------------------------------------

    def note_failure(self, note: str) -> str:
        self.failures.add(note)
        self.ui.activity(f"noted: {note}")
        return "noted"

    def cleanup(self) -> None:
        shutil.rmtree(self.session.tmp, ignore_errors=True)
