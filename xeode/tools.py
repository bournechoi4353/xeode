"""The tools the model can call. Each returns a short string; errors are strings too."""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import ContextManager, Protocol

from . import patch as patches
from . import sandbox
from .config import Config, home, write_atomic
from .journal import GIT, Journal, State, git_root
from .output import clean, clip_line, estimate, preview
from .session import Failures, Session

SENSITIVE = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".npmrc",
             ".pypirc", "credentials", "credentials.json", ".git-credentials", "*.keychain*", ".env", ".env.*")
NOT_SENSITIVE = (".env.example", ".env.sample", ".env.template", "*.pub")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build",
             "target", ".next", ".tox"}
MAX_FILE = 5_000_000
MAX_OUTPUT = 20_000_000
SAVED_CAP = 10_000  # credit at most this per result; nobody would send megabytes
MAX_MATCHES, MAX_PER_FILE, MAX_FILES = 60, 12, 150


class ToolError(Exception):
    pass


class UI(Protocol):
    def show_diff(self, diff: str) -> None: ...
    def activity(self, text: str) -> None: ...
    def warn(self, text: str) -> None: ...
    def busy(self, label: str) -> ContextManager: ...
    def confirm(self, question: str, *, key: str | None, auto: bool) -> tuple[bool, str]: ...


def is_sensitive(path: Path) -> bool:
    name = path.name.lower()
    match = lambda patterns: any(fnmatch.fnmatch(name, p) for p in patterns)
    return match(SENSITIVE) and not match(NOT_SENSITIVE)


class Toolbox:
    def __init__(self, session: Session, config: Config, ui: UI, journal: Journal):
        self.session, self.config, self.ui, self.journal = session, config, ui, journal
        self.root = session.root
        self.failures = Failures(self.root)
        self.seen: dict[Path, tuple[str, list[tuple[int, int]]]] = {}  # what's still in context
        self._checkpointed = 0
        self.closing = ""  # what the model wrote for the user in advance, once its check has passed

    @property
    def planning(self) -> bool:
        return bool(self.session.settings.get("plan"))

    def forget(self) -> None:
        """Call when earlier results leave the context."""
        self.seen.clear()

    def call(self, item: dict) -> str:
        name = item["name"].rsplit(".", 1)[-1]
        try:
            if item["type"] == "custom_tool_call":
                if name != "patch":
                    raise ToolError(f"unknown tool {name}")
                return self._patch_and_check(item.get("input") or "")
            method = {"read": self.read, "search": self.search, "run": self.run,
                      "note_failure": self.note_failure}.get(name)
            if method is None:
                raise ToolError(f"unknown tool {name}")
            args = json.loads(item.get("arguments") or "{}")
            if not isinstance(args, dict):
                raise ToolError("arguments must be an object")
            return method(**{k: v for k, v in args.items() if v is not None})
        except (ToolError, patches.PatchError) as e:
            return f"error: {e}"
        except (TypeError, ValueError) as e:
            return f"error: bad arguments: {e}"
        except OSError as e:
            return f"error: {e.strerror or e}"
        except subprocess.SubprocessError:
            return "error: git couldn't save a checkpoint, so nothing was changed"

    # -- paths ------------------------------------------------------------

    def _inside(self, path: Path) -> bool:
        return path == self.root or self.root in path.parents

    def _readable(self, name: str) -> Path:
        if saved := self.session.resolve(name):
            if not saved.exists():
                raise ToolError(f"{name} doesn't exist")
            return saved
        path = Path(os.path.realpath(self.root / os.path.expanduser(name)))
        if home().resolve() in path.parents:
            raise ToolError("xeode's own files are off limits")
        reason = None if self._inside(path) else "outside the project"
        if is_sensitive(path):
            reason = "a file that may hold secrets"
        if reason and path.exists():
            ok, why = self.ui.confirm(f"Read {path} ({reason})?", key=f"read:{path}", auto=False)
            if not ok:
                raise ToolError(f"the user declined reading {name}{why}")
        return path

    def _writable(self, name: str) -> Path:
        path = self.root / name
        real = Path(os.path.realpath(path.parent)) / path.name
        if not self._inside(real) or real == self.root:
            raise ToolError(f"{name} is outside the project")
        if any(part.lower() == ".git" for part in real.relative_to(self.root).parts):
            raise ToolError(f"{name}: git's own files can't be edited")
        if real.is_symlink():
            raise ToolError(f"{name} is a symlink; edit its target instead")
        if real.is_dir():
            raise ToolError(f"{name} is a directory")
        return real

    def _name(self, path: Path) -> str:
        return str(path.relative_to(self.root)) if self._inside(path) else str(path)

    @staticmethod
    def _text(path: Path, *, exact: bool = False) -> str:
        if path.stat().st_size > MAX_FILE:
            raise ToolError("file is too large to read; use run with a filter")
        data = path.read_bytes()
        if b"\0" in data[:8000]:
            raise ToolError("binary file")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            if exact:  # writing back a lossy copy would corrupt it
                raise ToolError(f"{path.name} isn't UTF-8 text, so it can't be patched") from None
            return data.decode("utf-8", "replace")

    # -- read -------------------------------------------------------------

    def read(self, path: str, start: int = 1, end: int | None = None) -> str:
        target = self._readable(path)
        if target.is_dir():
            return self.search(path=path)
        if not target.exists():
            raise ToolError(f"{path} doesn't exist")
        text = self._text(target)
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        total = len(lines)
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
        if any(a <= start and end <= b for a, b in ranges):
            self.session.saved("not repeated", min(estimate("\n".join(lines[start - 1:end])), self.config.read_tokens))
            return f"{path}:{start}-{end} is unchanged since you read it above"
        shown, budget = [], self.config.read_tokens
        for line in lines[start - 1:end]:
            line = clip_line(line)
            budget -= estimate(line)
            if budget < 0 and shown:
                break
            shown.append(line)
        last = start + len(shown) - 1
        self.seen[target] = (digest, self._merge([*ranges, (start, last)]))
        note = "" if last == end else f"\n[stopped at line {last} of {total}; read from {last + 1} for more]"
        where = f"{path}:{start}-{last}" + (f" of {total}" if last < total or start > 1 else "")
        return f"{where}\n" + "\n".join(shown) + note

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
            return "\n".join(name(f) for f in files[:MAX_FILES]) + more
        try:
            regex = re.compile(pattern)
        except re.error as e:
            raise ToolError(f"invalid regex: {e}")
        out, matches, extra_files, budget = [], 0, 0, self.config.read_tokens
        deadline = time.monotonic() + 20
        for file in files:
            if time.monotonic() > deadline:
                out.append("[stopped after 20 seconds; narrow the search]")
                break
            if base != file and is_sensitive(file):
                continue
            try:
                lines = self._text(file).split("\n")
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
            block = [name(file)] + [f"{j + 1}: {clip_line(lines[j], 200)}" for j in wanted]
            if len(hits) > len(keep):
                block.append(f"[{len(hits) - len(keep)} more in this file]")
            budget -= estimate("\n".join(block))
            out.append("\n".join(block))
        if extra_files:
            out.append(f"[matches in {extra_files} more files; narrow the search]")
        return "\n".join(out) or "no matches"

    # -- patch ------------------------------------------------------------

    def _checkpoint(self) -> None:
        """One git checkpoint per turn, before the first change."""
        if self._checkpointed != self.journal.turn:
            self.journal.checkpoint("start")
            self._checkpointed = self.journal.turn

    def _patch_and_check(self, text: str) -> str:
        """Apply a patch, then run the check it ends with. If that passes, its closing message can end the turn."""
        self.closing = ""
        text, command, message = patches.split_ending(text)
        done = self.patch(text)
        if not command:
            return done
        try:
            status, output = self._run(command)
        except ToolError as e:
            return f"{done}\n$ {command}\nerror: {e}"
        passed = status == "exit 0"
        if passed and message:
            last = clip_line(clean(output).split("\n")[-1], 120)
            self.closing = f"{message}\n\nChecked: `{command}` passed" + (f" ({last})" if last else "")
        return f"{done}\n$ {command}\n" + ("exit 0\n" if passed else "") + self.trim(status, output)

    def _source(self, name: str) -> str:
        path = self._readable(name)
        if not path.is_file():
            raise ToolError(f"{name} doesn't exist")
        return self._text(path)

    def _matching(self, glob: str, new: list[Path]) -> list[Path]:
        """Files a Replace In section covers: the project's own text files, never secrets or links. `new` ones aren't on disk yet."""
        fits = lambda name: any(fnmatch.fnmatch(name, g) or fnmatch.fnmatch(name, g.replace("**/", ""))
                                for g in glob.replace(" ", "").split(","))
        return [f for f in [*self.files(self.root), *new] if fits(self._name(f)) and not is_sensitive(f) and not f.is_symlink()]

    def patch(self, text: str) -> str:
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

        for change in patches.parse(patches.expand(text, self._source)):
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
                put(path, change.content)
                continue
            if old is None:
                raise ToolError(f"{change.path} doesn't exist")
            if change.kind == "delete":
                put(path, None)
                continue
            new = patches.apply_hunks(change.path, old, change.hunks)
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
        if not ok:
            raise ToolError(f"the user declined this change{why}")
        for path, (before, _) in plan.items():
            if self.journal.state(path).blob != before.blob:
                raise ToolError(f"{self._name(path)} changed while waiting for approval; read it again")
        self._checkpoint()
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
        return "applied: " + summary

    # -- run --------------------------------------------------------------

    def run(self, command: str, timeout: int = 0, network: bool = False) -> str:
        return self.trim(*self._run(command, timeout, network))

    def _run(self, command: str, timeout: int = 0, network: bool = False) -> tuple[str, str]:
        if not command.strip():
            raise ToolError("empty command")
        timeout = max(1, min(int(timeout) or self.config.command_timeout, 1800))
        question = f"Run{' WITH NETWORK ACCESS' if network else ''}: {command}"
        if self.planning:
            question += "\n(plan mode: it can't change project files)"
        elif not self.journal.is_git:
            question += "\n(not a git repo, so /undo can't reverse what commands change)"
        ok, why = self.ui.confirm(question, key=f"run:{network}:{self.planning}:{command}", auto=not network)
        if not ok:
            raise ToolError(f"the user declined this command{why}")
        return self.execute(command, timeout, bool(network))

    def execute(self, command: str, timeout: int, network: bool = False) -> tuple[str, str]:
        """Run in the sandbox and journal what changed. Returns (status, raw output)."""
        try:
            args = sandbox.command(command, self.root, self.session.tmp, private=home(), network=network,
                                   writable=self.config.writable_paths, readonly=self.planning)
        except sandbox.SandboxUnavailable as e:
            raise ToolError(str(e))
        self.session.tmp.mkdir(exist_ok=True, mode=0o700)  # the system may tidy it away
        self._checkpoint()
        before, began = self.journal.snapshot(), time.monotonic()
        try:
            with self.ui.busy(f"Running {clip_line(command, 60)}"):
                text, status = self._execute(args, timeout)
        finally:
            try:
                self.journal.record_trees(before, self.journal.snapshot())
            except subprocess.SubprocessError:
                self.ui.warn("Couldn't record what this command changed, so /undo won't cover it.")
        self.ui.activity(f"{status}, {time.monotonic() - began:.1f}s")
        if status != "exit 0":
            for line in clean(text).split("\n")[-5:]:
                self.ui.activity(f"  {line}")
        return status, text

    def trim(self, status: str, text: str) -> str:
        """What the model sees of a command: a preview, with the full text saved to a file."""
        full, failed = clean(text), status != "exit 0"
        short, cut = preview(full, self.config.output_fail_tokens if failed else self.config.output_ok_tokens)
        self.session.saved("shortened", min(estimate(text), SAVED_CAP) - estimate(short))
        parts = [status] if failed or not short else []
        if short:
            parts.append(short)
        if cut:
            parts.append(f"[full output: {self.session.save_output(full)}, {full.count(chr(10)) + 1} lines]")
        return "\n".join(parts)

    def _execute(self, args: list[str], timeout: int) -> tuple[str, str]:
        # A pipe, not a file: the sandbox can't touch ~/.xeode, which broke cat and pytest when output went there.
        process = subprocess.Popen(args, cwd=self.root, env=sandbox.environment(self.session.tmp),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        output, status = bytearray(), ""

        def collect():
            while data := process.stdout.read1(65536):
                if len(output) <= MAX_OUTPUT:
                    output.extend(data)

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            deadline = time.monotonic() + timeout
            while process.poll() is None:
                if time.monotonic() > deadline:
                    status = f"timed out after {timeout}s and was stopped"
                    break
                if len(output) > MAX_OUTPUT:
                    status = "stopped: too much output"
                    break
                time.sleep(0.02)
        finally:
            # Also ends anything the command left running in the background.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()
        reader.join(2)  # a process that left the group can hold the pipe open
        return bytes(output).decode("utf-8", "replace"), status or f"exit {process.returncode}"

    # -- memory -----------------------------------------------------------

    def note_failure(self, note: str) -> str:
        self.failures.add(note)
        self.ui.activity(f"noted: {note}")
        return "noted"

    def cleanup(self) -> None:
        shutil.rmtree(self.session.tmp, ignore_errors=True)
