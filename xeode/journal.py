"""Record every change the agent makes, so /undo can reverse exactly those changes."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import write_atomic

# Repo config must not be able to run programs when xeode calls git, nor may a folder pass itself off as a repository.
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", "-c", "safe.bareRepository=explicit"]
ABSENT = ""
LINK = 0o120000  # git's mode for a symlink


@dataclass
class State:
    """A file's content (as a blob name) and mode; of a symlink, where it leads. ABSENT means that nothing is there."""
    blob: str = ABSENT
    mode: int = 0o644

    def same(self, other: "State") -> bool:
        return self.blob == other.blob and (self.mode == LINK) == (other.mode == LINK)


@dataclass(frozen=True)
class Snapshot:
    """The files of a project at one time, as a git tree. ignored: files and folders that were there too, but that git takes no notice of."""
    tree: str
    ignored: frozenset[str]

    def hides(self, path: str) -> bool:
        return path in self.ignored or any(f"{above.as_posix()}/" in self.ignored for above in Path(path).parents)


class UndoConflict(Exception):
    pass


def git_root(path: Path) -> Path | None:
    try:
        out = subprocess.run([*GIT, "-C", str(path), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


class Journal:
    def __init__(self, root: Path, directory: Path, session: str):
        self.root, self.dir, self.session = root, directory, session
        self.blobs = directory / "blobs"
        self.blobs.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log = directory / "journal.jsonl"
        self.unsaved: set[str] = set()  # what git couldn't save, so nobody knows whether a command changed it
        self.look()
        self.turn = max((e["turn"] for e in self._entries()), default=0)

    def look(self) -> None:
        """Whether this is a git repository, which a command may just have made of it."""
        self.is_git = git_root(self.root) is not None

    # -- recording --------------------------------------------------------

    def _entries(self) -> list[dict]:
        if not self.log.exists():
            return []
        entries = []
        for line in self.log.read_text().splitlines():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries

    def _append(self, entry: dict) -> None:
        with open(self.log, "a") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def begin_turn(self) -> None:
        self.turn += 1

    def put(self, data: bytes) -> str:
        name = hashlib.sha256(data).hexdigest()
        path = self.blobs / name
        if not path.exists():
            write_atomic(path, data)
        return name

    def state(self, path: Path) -> State:
        if path.is_symlink():
            return State(self.put(os.fsencode(os.readlink(path))), LINK)
        if not path.is_file():
            return State()
        return State(self.put(path.read_bytes()), path.stat().st_mode & 0o777)

    def record(self, path: str, before: State, after: State) -> None:
        self._append({"turn": self.turn, "path": path, "before": vars(before), "after": vars(after)})

    # -- git --------------------------------------------------------------

    def _call(self, *args: str | bytes, index: str | None = None) -> subprocess.CompletedProcess:
        env = os.environ | ({"GIT_INDEX_FILE": index} if index else {})
        return subprocess.run([*GIT, "-C", str(self.root), *args], env=env, capture_output=True)

    def _git(self, *args: str | bytes, index: str | None = None) -> bytes:
        out = self._call(*args, index=index)
        out.check_returncode()
        return out.stdout

    def snapshot(self) -> Snapshot | None:
        """Write the working tree as a git tree, using a private copy of the index. None if git can't."""
        if not self.is_git:
            return None
        real = Path(self._git("rev-parse", "--absolute-git-dir").decode().strip()) / "index"
        fd, index = tempfile.mkstemp(dir=self.dir, prefix="index-")
        os.close(fd)
        try:
            if real.exists():
                shutil.copy2(real, index)  # with its time, by which git knows what may have changed right after it was written
            else:
                os.unlink(index)
            # Repositories inside this one stay as they are: git would look into them with their own settings, which can name programs.
            inner = [row.split(b"\t", 1)[1] for row in self._git("ls-files", "-s", "-z", index=index).split(b"\0") if row.startswith(b"160000 ")]
            ignored = self._git("ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory", index=index)
            added = self._call("add", "-A", "--ignore-errors", "--", ".", *(b":(exclude,literal)" + name for name in inner), index=index)
            if added.returncode == 1:  # all but some, such as a new repository that has no commit yet
                left = self._git("ls-files", "-z", "-m", "-o", "--exclude-standard", index=index).split(b"\0")
                self.unsaved |= {os.fsdecode(name) for name in left if name and name not in inner}
            else:
                added.check_returncode()
            return Snapshot(self._git("write-tree", index=index).decode().strip(), frozenset(map(os.fsdecode, ignored.split(b"\0"))))
        except subprocess.CalledProcessError:
            return None
        finally:
            Path(index).unlink(missing_ok=True)

    def checkpoint(self, label: str) -> str | None:
        """Keep a snapshot under refs/xeode/. Branches, index and stash are untouched."""
        made = self.snapshot()
        if not made:
            return None
        identity = ["-c", "user.name=xeode", "-c", "user.email=xeode@localhost", "-c", "commit.gpgsign=false"]
        commit = self._git(*identity, "commit-tree", made.tree, "-m", f"xeode checkpoint: {label}").decode().strip()
        self._git("update-ref", f"refs/xeode/{self.session}/{self.turn}-{label}", commit)
        return commit

    def record_trees(self, before: Snapshot | None, after: Snapshot | None) -> list[str]:
        """Journal what a command changed, by comparing snapshots."""
        if not before or not after or before.tree == after.tree:
            return []
        prefix = self._git("rev-parse", "--show-prefix").decode().strip()
        raw = self._git("diff-tree", "-r", "-z", "--no-renames", before.tree, after.tree).decode("utf-8", "surrogateescape")
        parts, changed = raw.split("\0"), []
        for meta, path in zip(parts[::2], parts[1::2]):
            old_mode, new_mode, old, new, _ = meta.lstrip(":").split()
            relative = path.removeprefix(prefix)
            if not path.startswith(prefix) or relative in self.unsaved:
                continue
            if old_mode == "000000" and before.hides(relative):  # the command changed what git ignores, and may not have made this file
                continue

            def load(mode, blob):
                if mode in ("000000", "160000"):  # nothing, or a repository of its own, which isn't undone
                    return State()
                if mode == "120000":
                    return State(self.put(self._git("cat-file", "blob", blob)), LINK)
                data = self._git("cat-file", "--filters", f"--path={path}", blob)
                return State(self.put(data), 0o755 if mode == "100755" else 0o644)
            was, now = load(old_mode, old), load(new_mode, new)
            if new_mode == "000000" and (there := self._there(relative)).blob != ABSENT:  # it isn't gone, only ignored now
                now = was if there.same(was) else there
            if was != now:
                self.record(relative, was, now)
                changed.append(relative)
        return changed

    # -- undo and redo ----------------------------------------------------

    def _turns(self) -> tuple[list[int], list[int]]:
        """Turns whose changes are in place, and undone turns that can still be redone."""
        changed, undone, stale = set(), set(), set()
        for entry in self._entries():
            if "undo" in entry:
                undone.add(entry["undo"])
            elif "redo" in entry:
                undone.discard(entry["redo"])
            elif "path" in entry:
                changed.add(entry["turn"])
                stale |= undone  # new work replaces what was undone
        return sorted(changed - undone), sorted(undone - stale)

    def changes(self, turn: int) -> int:
        return sum(1 for e in self._entries() if "path" in e and e["turn"] == turn)

    def changed_since(self, turn: int) -> bool:
        return any(t >= turn for t in self._turns()[0])

    def undo(self, since: int | None = None) -> list[str]:
        """Reverse the latest turn that changed files, or every turn from `since` on. All or nothing."""
        live, _ = self._turns()
        return self._shift(live[-1:] if since is None else [t for t in live if t >= since], "undo")

    def redo(self) -> list[str]:
        """Put back the earliest turn that was undone."""
        return self._shift(self._turns()[1][:1], "redo")

    def _shift(self, turns: list[int], kind: str) -> list[str]:
        if not turns:
            return []
        steps = [(e["path"], State(**e["before"]), State(**e["after"]))
                 for e in self._entries() if "path" in e and e["turn"] in turns]
        if kind == "undo":
            steps = [(path, after, before) for path, before, after in reversed(steps)]
        planned: dict[str, State] = {}
        originals: dict[str, State] = {}
        for path, source, goal in steps:
            if path not in planned:
                planned[path] = originals[path] = self._there(path)
            planned[path] = self._reverse(path, planned[path], goal, source)
        self._check_room(planned)
        try:
            self.checkpoint(f"before-{kind}")
        except subprocess.SubprocessError as e:
            raise UndoConflict("git couldn't save a checkpoint first. Nothing was changed.") from e
        for path in planned:
            if self._there(path) != originals[path]:
                raise UndoConflict(f"{path} changed in the meantime. Try again.")
        done = []
        try:
            for path in sorted(planned, key=lambda p: planned[p].blob != ABSENT):  # what goes makes room for the rest
                if planned[path] != originals[path]:
                    done.append(path)
                    self._place(path, planned[path])
        except OSError as e:
            for one in reversed(done):
                if self._there(one) != originals[one]:
                    self._place(one, originals[one])
            raise UndoConflict(f"{path} couldn't be written ({e.strerror}). Nothing was changed.") from e
        for turn in turns:
            self._append({"turn": turn, kind: turn})
        return sorted(planned)

    def _above(self, path: str) -> list[Path]:
        """The folders in the project that a path goes through."""
        return [self.root / p for p in [*Path(path).parents][-2::-1]]

    def _there(self, path: str) -> State:
        """What is at a path now. Below a link there is nothing of the project's own."""
        try:
            return State() if any(p.is_symlink() for p in self._above(path)) else self.state(self.root / path)
        except OSError as e:
            raise UndoConflict(f"{path} can't be read ({e.strerror}). Nothing was changed.") from e

    def _check_room(self, planned: dict[str, State]) -> None:
        """Files can't go below a link, which may lead out of the project, or where a folder now holds something else."""
        goes = {self.root / path for path, state in planned.items() if state.blob == ABSENT}
        for path, state in planned.items():
            target = self.root / path
            if state.blob == ABSENT:
                continue
            for p in self._above(path):
                if (p.is_symlink() or p.is_file()) and p not in goes:
                    raise UndoConflict(f"{path} can't be put back: {p.relative_to(self.root)} is a {'link' if p.is_symlink() else 'file'} now. Nothing was changed.")
            if target.is_dir() and not target.is_symlink() and any(p not in goes for p in target.rglob("*") if p.is_symlink() or not p.is_dir()):
                raise UndoConflict(f"{path} can't be put back: a folder with other files is in its place. Nothing was changed.")

    def _place(self, path: str, state: State) -> None:
        """Make a path what a state says. Of a folder in its place only empty ones are left."""
        target = self.root / path
        if target.is_dir() and not target.is_symlink():
            for folder, *_ in os.walk(target, topdown=False):
                os.rmdir(folder)
        if state.blob == ABSENT or state.mode == LINK:
            target.unlink(missing_ok=True)
        if state.blob == ABSENT:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (self.blobs / state.blob).read_bytes()
        os.symlink(os.fsdecode(data), target) if state.mode == LINK else write_atomic(target, data, state.mode)

    def _reverse(self, path: str, current: State, before: State, after: State) -> State:
        if current.same(after):
            if ABSENT in (current.blob, before.blob) or LINK in (current.mode, before.mode):
                return before
            mode = current.mode  # who may read a file isn't part of a change, only whether it can be run
            if bool(before.mode & 0o111) != bool(after.mode & 0o111):
                mode = mode | (mode & 0o444) >> 2 if before.mode & 0o111 else mode & ~0o111
            return State(before.blob, mode)
        if current.same(before):
            return current
        conflict = UndoConflict(f"{path} was edited after the agent changed it, and the edits overlap. "
                                "Nothing was changed.")
        if ABSENT in (current.blob, before.blob, after.blob) or LINK in (current.mode, before.mode, after.mode):
            raise conflict
        merged = subprocess.run(
            [*GIT, "merge-file", "-p", *(str(self.blobs / s.blob) for s in (current, after, before))],
            capture_output=True)
        if merged.returncode != 0:
            raise conflict
        return State(self.put(merged.stdout), current.mode)
