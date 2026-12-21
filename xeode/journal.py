"""Record every change the agent makes, so /undo can reverse exactly those changes."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import write_atomic

# Repo config must not be able to run programs when xeode calls git.
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0"]
ABSENT = ""


@dataclass
class State:
    """A file's content (as a blob name) and mode. ABSENT means no file."""
    blob: str = ABSENT
    mode: int = 0o644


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
        self.is_git = git_root(root) is not None
        self.turn = max((e["turn"] for e in self._entries()), default=0)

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
        if path.is_symlink() or not path.is_file():
            return State()
        return State(self.put(path.read_bytes()), path.stat().st_mode & 0o777)

    def record(self, path: str, before: State, after: State) -> None:
        self._append({"turn": self.turn, "path": path, "before": vars(before), "after": vars(after)})

    # -- git --------------------------------------------------------------

    def _git(self, *args: str, index: str | None = None, data: bytes | None = None) -> bytes:
        env = os.environ | ({"GIT_INDEX_FILE": index} if index else {})
        return subprocess.run([*GIT, "-C", str(self.root), *args], input=data, env=env,
                              capture_output=True, check=True).stdout

    def snapshot(self) -> str | None:
        """Write the working tree as a git tree, using a private copy of the index."""
        if not self.is_git:
            return None
        real = Path(self._git("rev-parse", "--absolute-git-dir").decode().strip()) / "index"
        fd, index = tempfile.mkstemp(dir=self.dir, prefix="index-")
        os.close(fd)
        try:
            if real.exists():
                Path(index).write_bytes(real.read_bytes())
            else:
                os.unlink(index)
            self._git("add", "-A", "--", ".", index=index)
            return self._git("write-tree", index=index).decode().strip()
        except subprocess.CalledProcessError:
            return None
        finally:
            Path(index).unlink(missing_ok=True)

    def checkpoint(self, label: str) -> str | None:
        """Keep a snapshot under refs/xeode/. Branches, index and stash are untouched."""
        tree = self.snapshot()
        if not tree:
            return None
        identity = ["-c", "user.name=xeode", "-c", "user.email=xeode@localhost", "-c", "commit.gpgsign=false"]
        commit = self._git(*identity, "commit-tree", tree, "-m", f"xeode checkpoint: {label}").decode().strip()
        self._git("update-ref", f"refs/xeode/{self.session}/{self.turn}-{label}", commit)
        return commit

    def record_trees(self, before: str | None, after: str | None) -> list[str]:
        """Journal what a command changed, by comparing snapshots."""
        if not before or not after or before == after:
            return []
        prefix = self._git("rev-parse", "--show-prefix").decode().strip()
        raw = self._git("diff-tree", "-r", "-z", "--no-renames", before, after).decode("utf-8", "surrogateescape")
        parts, changed = raw.split("\0"), []
        for meta, path in zip(parts[::2], parts[1::2]):
            old_mode, new_mode, old, new, _ = meta.lstrip(":").split()
            if "120000" in (old_mode, new_mode) or "160000" in (old_mode, new_mode):
                continue  # symlinks and submodules aren't undone
            if not path.startswith(prefix):
                continue
            relative = path[len(prefix):]

            def load(mode, blob):
                if mode == "000000":
                    return State()
                data = self._git("cat-file", "--filters", f"--path={path}", blob)
                return State(self.put(data), 0o755 if mode == "100755" else 0o644)
            self.record(relative, load(old_mode, old), load(new_mode, new))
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
                planned[path] = originals[path] = self.state(self.root / path)
            planned[path] = self._reverse(path, planned[path], goal, source)
        self.checkpoint(f"before-{kind}")
        for path in planned:
            if self.state(self.root / path) != originals[path]:
                raise UndoConflict(f"{path} changed in the meantime. Try again.")
        for path, state in planned.items():
            target = self.root / path
            if state.blob == ABSENT:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(target, (self.blobs / state.blob).read_bytes(), state.mode)
        for turn in turns:
            self._append({"turn": turn, kind: turn})
        return sorted(planned)

    def _reverse(self, path: str, current: State, before: State, after: State) -> State:
        if current.blob == after.blob:
            return before
        if current.blob == before.blob:
            return current
        conflict = UndoConflict(f"{path} was edited after the agent changed it, and the edits overlap. "
                                "Nothing was changed.")
        if ABSENT in (current.blob, before.blob, after.blob):
            raise conflict
        merged = subprocess.run(
            [*GIT, "merge-file", "-p", *(str(self.blobs / s.blob) for s in (current, after, before))],
            capture_output=True)
        if merged.returncode != 0:
            raise conflict
        return State(self.put(merged.stdout), current.mode)
