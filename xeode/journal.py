"""Record every change the agent makes, so /undo can reverse exactly those changes."""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import weakref
from dataclasses import dataclass
from pathlib import Path

from .config import WINDOWS, is_link, remove, write_atomic

# Repo config must not be able to run programs when xeode calls git, nor may a folder pass itself off as a repository.
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", "-c", "safe.bareRepository=explicit"]
ABSENT = ""
LINK = 0o120000  # git's mode for a symlink
REPOSITORY = 0o160000.to_bytes(4)  # and for a repository inside another, as it is in git's index


@dataclass
class State:
    """A file's content (as a blob name) and mode; of a symlink, where it leads. ABSENT means that nothing is there."""
    blob: str = ABSENT
    mode: int = 0o644

    def same(self, other: "State") -> bool:
        return self.blob == other.blob and (self.mode == LINK) == (other.mode == LINK)


@dataclass
class Snapshot:
    """The files of a project at one time, in a copy of git's index that goes with this object.
    ignored: files and folders that were there too, but that git takes no notice of."""
    index: Path
    ignored: frozenset[str] = frozenset()
    tree: str = ""  # its name in git, once it was asked for

    def __post_init__(self):
        weakref.finalize(self, self.index.unlink, missing_ok=True)

    def written(self) -> tuple[int, ...]:
        """Changes when git writes the index again."""
        there = self.index.stat() if self.index.exists() else None
        return (there.st_ino, there.st_mtime_ns, there.st_size) if there else ()

    def hides(self, path: str) -> bool:
        return path in self.ignored or any(f"{above.as_posix()}/" in self.ignored for above in Path(path).parents)


class UndoConflict(Exception):
    pass


def git_root(path: Path) -> Path | None:
    try:
        out = subprocess.run([*GIT, "-C", str(path), "rev-parse", "--show-toplevel"],
                             capture_output=True, encoding="utf-8", errors="surrogateescape")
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
        self.batch = ""
        self.look()
        self.turn = max((e["turn"] for e in self._entries()), default=0)

    def look(self) -> None:
        """Whether this is a git repository, which a command may just have made of it, and where git keeps its data."""
        try:
            said = self._call("rev-parse", "--show-toplevel", "--absolute-git-dir", "--show-prefix")
        except FileNotFoundError:  # there is no git
            said = None
        self.is_git = said is not None and said.returncode == 0
        _, data, self.prefix = os.fsdecode(said.stdout).split("\n")[:3] if self.is_git else ("", "", "")
        self.data = Path(data)

    # -- recording --------------------------------------------------------

    def _entries(self) -> list[dict]:
        if not self.log.exists():
            return []
        entries = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries

    def _append(self, entry: dict) -> None:
        with open(self.log, "a", encoding="utf-8", newline="\n") as f:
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
        if is_link(path):
            return State(self.put(os.fsencode(os.readlink(path))), LINK)
        if not path.is_file():
            return State()
        return State(self.put(path.read_bytes()), path.stat().st_mode & 0o777)

    def record(self, path: str, before: State, after: State) -> None:
        self._append({"turn": self.turn, "path": path, "before": vars(before), "after": vars(after), "batch": self.batch})

    # -- git --------------------------------------------------------------
    # On Windows a start of git takes about 40 ms, so there are as few as possible around each command.

    def _call(self, *args: str | bytes, index: Path | None = None, data: bytes | None = None) -> subprocess.CompletedProcess:
        env = os.environ | ({"GIT_INDEX_FILE": str(index)} if index else {})
        return subprocess.run([*GIT, "-C", str(self.root), *args], env=env, input=data, capture_output=True)

    def _git(self, *args: str | bytes, index: Path | None = None, data: bytes | None = None) -> bytes:
        out = self._call(*args, index=index, data=data)
        out.check_returncode()
        return out.stdout

    def snapshot(self, since: Snapshot | None = None) -> Snapshot | None:
        """The files as they are now. None if git can't tell. since: an earlier snapshot, so that git reads only what has changed after it.
        If nothing has, that one is returned."""
        if not self.is_git:
            return None
        fd, name = tempfile.mkstemp(dir=self.dir, prefix="index-")
        os.close(fd)
        made, start = Snapshot(Path(name), since.ignored if since else frozenset()), since.index if since else self.data / "index"
        try:
            times = start.stat()
            shutil.copyfile(start, made.index)
            os.utime(made.index, ns=(times.st_atime_ns, times.st_mtime_ns))  # git tells by it what may have changed right after it was written
        except FileNotFoundError:  # nothing was ever added
            made.index.unlink()
        was, inner = made.written(), []
        try:
            # Repositories inside this one stay as they are: git would look into them with their own settings, which can name programs.
            if was and (REPOSITORY in (content := made.index.read_bytes()) or b"link" in content):  # "link": a part of the index is in another file
                inner = [row.split(b"\t", 1)[1] for row in self._git("ls-files", "-s", "-z", index=made.index).split(b"\0") if row.startswith(b"160000 ")]
            hidden = None if since else subprocess.Popen(  # beside the next one, which takes as long
                [*GIT, "-C", str(self.root), "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            # As the files are, not with the line endings that git would give them.
            added = self._call("-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "add", "-A", "--ignore-errors", "--", ".",
                               *(b":(exclude,literal)" + name for name in inner), index=made.index)
            if hidden:
                made.ignored = frozenset(map(os.fsdecode, hidden.communicate()[0].split(b"\0")))
            if added.returncode == 1:  # all but some, such as a new repository that has no commit yet
                left = self._git("ls-files", "-z", "-m", "-o", "--exclude-standard", index=made.index).split(b"\0")
                self.unsaved |= {os.fsdecode(name) for name in left if name and name not in inner}
            else:
                added.check_returncode()
        except subprocess.CalledProcessError:
            return None
        return since if since and made.written() == was else made

    def tree(self, one: Snapshot) -> str:
        """The files of a snapshot as a git tree."""
        one.tree = one.tree or self._git("write-tree", index=one.index).decode().strip()
        return one.tree

    def checkpoint(self, label: str, made: Snapshot | None = None) -> str | None:
        """Keep a snapshot under refs/xeode/. Branches, index and stash are untouched."""
        made = made or self.snapshot()
        try:
            tree = self.tree(made) if made else ""
        except subprocess.CalledProcessError:
            return None
        if not tree:
            return None
        identity = ["-c", "user.name=xeode", "-c", "user.email=xeode@localhost", "-c", "commit.gpgsign=false"]
        commit = self._git(*identity, "commit-tree", tree, "-m", f"xeode checkpoint: {label}").decode().strip()
        self._git("update-ref", f"refs/xeode/{self.session}/{self.turn}-{label}", commit)
        return commit

    def record_since(self, before: Snapshot | None) -> list[str] | None:
        """Journal what has changed since a snapshot: what a command did that ran in between. None if git can't tell."""
        after = self.snapshot(before) if before else None
        if not after:
            return None
        if after is before:
            return []
        parts, rows, changed = os.fsdecode(self._git("diff-index", "--cached", "-z", "--no-renames", self.tree(before), index=after.index)).split("\0"), [], []
        for meta, path in zip(parts[::2], parts[1::2]):
            old_mode, new_mode, old, new, _ = meta.lstrip(":").split()
            relative = path.removeprefix(self.prefix)
            if WINDOWS and any(map(is_link, self._above(relative))):  # git looks into linked folders there, but an undo doesn't write to them
                self.unsaved.add(relative)
            if not path.startswith(self.prefix) or relative in self.unsaved:
                continue
            if old_mode != "000000" or not before.hides(relative):  # if hidden, the command changed what git ignores and may not have made this file
                rows.append((relative, old_mode, old, new_mode, new))
        had = self._contents(before, {path: (mode, blob) for path, mode, blob, *_ in rows})
        has = {path: self.put(data) for path, *_, blob in rows if (data := self._on_disk(path, blob)) is not None}
        has |= self._contents(after, {path: (mode, blob) for path, _, _, mode, blob in rows if path not in has})

        def state(found: dict[str, str], path: str, mode: str) -> State:
            return State(found[path], LINK if mode == "120000" and self._links else 0o755 if mode == "100755" else 0o644) if path in found else State()
        for path, old_mode, _, new_mode, _ in rows:
            was, now = state(had, path, old_mode), state(has, path, new_mode)
            if was != now:
                self.record(path, was, now)
                changed.append(path)
        return changed

    @functools.cached_property
    def _links(self) -> bool:
        """Whether git makes links here. If not, it writes small files that say where they lead."""
        return not WINDOWS or self._call("config", "--type=bool", "core.symlinks").stdout.strip() == b"true"

    def _on_disk(self, path: str, blob: str) -> bytes | None:
        """What a file holds, if it is still what git saw."""
        file = self.root / path
        try:
            data = os.fsencode(os.readlink(file)) if is_link(file) else file.read_bytes()
        except OSError:
            return None
        name = lambda kept: hashlib.new("sha1" if len(blob) == 40 else "sha256", b"blob %d\0" % len(kept) + kept, usedforsecurity=False).hexdigest()
        return data if name(data) == blob or b"\r\n" in data and name(data.replace(b"\r\n", b"\n")) == blob else None

    def _contents(self, one: Snapshot, wanted: dict[str, tuple[str, str]]) -> dict[str, str]:
        """What files held when a snapshot was taken, given their modes and names in git. Returns the names of the blobs. Git may keep files with
        other line endings, and gives them back with those that its settings ask for, not with those they had: then their size tells."""
        found = {path: self.put(data) for path, data in self._blobs({path: blob for path, (mode, blob) in wanted.items() if mode == "120000"}).items()}
        files = [(path, blob) for path, (mode, blob) in wanted.items() if mode.startswith("100")]
        sizes = self._sizes(one, [path for path, _ in files]) if files else {}
        while files:
            some, size = {}, 0
            while files and (not some or size + sizes.get(files[-1][0], 0) < 50_000_000):  # not all in memory at once
                path, some[path] = files.pop()
                size += sizes.get(path, 0)
            for path, data in self._blobs(some, "--filters").items():
                plain = data.replace(b"\r\n", b"\n")
                found[path] = self.put(next((one for one in (data, plain, plain.replace(b"\n", b"\r\n")) if len(one) == sizes.get(path)), data))
        return found

    def _sizes(self, one: Snapshot, paths: list[str]) -> dict[str, int]:
        """How long files were on disk when a snapshot was taken, as git noted it in the index. 0 also means that it isn't sure."""
        some = ["--", *paths] if len(paths) < 50 else []  # a command line has its limits
        said = os.fsdecode(self._git("--literal-pathspecs", "ls-files", "-z", "--debug", *some, index=one.index))
        return {match[1]: int(match[2]) for match in re.finditer(r"([^\0]+)\0  ctime: .*\n(?:  .*\n)*?  size: (\d+)\t.*\n", said)}

    def _blobs(self, wanted: dict[str, str], *how: str) -> dict[str, bytes]:
        """Files as git keeps them, or with --filters as it would write them to their paths."""
        get = ("-c", "core.autocrlf=false", "cat-file")  # as they were added
        found = {path: self._git(*get, *how, f"--path={self.prefix}{path}", blob) for path, blob in wanted.items() if how and "\n" in path}
        rest, mark = {path: blob for path, blob in wanted.items() if path not in found}, f"xeode-{os.urandom(8).hex()}"  # git only tells the unfiltered size
        if rest:
            asked = "".join(f"{blob} {self.prefix}{path}\n" if how else f"{blob}\n" for path, blob in rest.items())
            given = (b"\n" + self._git(*get, f"--batch={mark}", *how, data=os.fsencode(asked)))[:-1].split(f"\n{mark}\n".encode())[1:]
            if len(given) != len(rest):
                raise subprocess.SubprocessError("git doesn't have all of these files any more")
            found |= zip(rest, given)
        return found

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

    def net_paths(self, turn: int) -> set[str]:
        """Compare the first and last recorded states, not the user's pre-existing git diff."""
        return set(self.net_states(turn))

    def net_states(self, turn: int) -> dict[str, tuple[State, State]]:
        before, after = {}, {}
        for entry in self._entries():
            if "path" in entry and entry["turn"] == turn:
                path = entry["path"]
                before.setdefault(path, entry["before"])
                after[path] = entry["after"]
        return {path: (State(**before[path]), State(**after[path])) for path in before if before[path] != after[path]}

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
            return State() if any(map(is_link, self._above(path))) else self.state(self.root / path)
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
                if (is_link(p) or p.is_file()) and p not in goes:
                    raise UndoConflict(f"{path} can't be put back: {p.relative_to(self.root).as_posix()} is a {'link' if is_link(p) else 'file'} now. Nothing was changed.")
            if target.is_dir() and not is_link(target) and any(p not in goes for p in target.rglob("*") if is_link(p) or not p.is_dir()):
                raise UndoConflict(f"{path} can't be put back: a folder with other files is in its place. Nothing was changed.")

    def _place(self, path: str, state: State) -> None:
        """Make a path what a state says. Of a folder in its place only empty ones are left."""
        target = self.root / path
        if target.is_dir() and not is_link(target):
            for folder, *_ in os.walk(target, topdown=False):
                os.rmdir(folder)
        if state.blob == ABSENT or state.mode == LINK:
            remove(target)
        if state.blob == ABSENT:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (self.blobs / state.blob).read_bytes()
        if state.mode == LINK:
            os.symlink(os.fsdecode(data), target, target_is_directory=(target.parent / os.fsdecode(data)).is_dir())
        else:
            write_atomic(target, data, state.mode)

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
