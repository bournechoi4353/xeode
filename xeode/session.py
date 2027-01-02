"""Sessions on disk. Every event is appended and synced as it happens, so a crash loses nothing."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .config import home, is_link, read, write_atomic
from .context import CALLS, Context, Entry, result, text_of, typed
from .output import safe

TITLE = 70  # characters
TMP = "xeode-"  # how the folders for commands' own files begin
DESIGN = "Design this as a 3D model: "  # how /3d begins a message
INTERRUPTED = "Interrupted before a result was recorded. Check the current state before repeating this."


def _append(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", errors="backslashreplace", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # the last write was cut short
    return rows


def saved_events(path: Path) -> list[dict]:
    return _jsonl(path)

def saved_totals(root: Path) -> tuple[int, int]:
    """Project and overall totals for /cost. Each saved event replaces the previous counts."""
    project = project_dir(root) / "sessions"
    local = overall = 0
    for path in (home() / "projects").glob("*/sessions/*/events.jsonl"):
        count = 0
        try:
            with path.open("rb") as events:
                for line in events:
                    if b'"saved"' not in line:
                        continue
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if isinstance(event, dict) and event.get("e") == "set":
                        values = event.get("values")
                        counts = values.get("saved") if isinstance(values, dict) else None
                        if isinstance(counts, dict) and all(type(n) is int and n >= 0 for n in counts.values()):
                            count = sum(counts.values())
        except OSError:
            continue
        overall += count
        if path.parent.parent == project:
            local += count
    return local, overall


@dataclass
class Chat:
    id: str
    title: str
    when: float  # last used


def project_dir(root: Path) -> Path:
    name = re.sub(r"[^\w-]", "_", root.name) or "root"
    path = home() / "projects" / f"{name}-{hashlib.sha256(str(root).encode()).hexdigest()[:8]}"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def is_tmp(path: str) -> bool:
    """Whether a path leads through a folder where commands keep their own files. Each chat has one."""
    ways, there = (Path(path), Path(os.path.realpath(path))), os.path.realpath(tempfile.gettempdir()).lower()
    return any(place.name.lower().startswith(TMP) and os.path.realpath(place.parent).lower() == there for way in ways for place in (way, *way.parents))


class Failures:
    """Approaches that didn't work, kept per project across sessions."""

    def __init__(self, root: Path):
        self.path = project_dir(root) / "failures.jsonl"

    def add(self, note: str) -> None:
        note = " ".join(note.split())[:400]
        if note and note not in self.all():
            _append(self.path, json.dumps({"date": time.strftime("%Y-%m-%d"), "note": note}) + "\n")

    def all(self) -> list[str]:
        return [row["note"] for row in _jsonl(self.path)]


class Session:
    def __init__(self, root: Path, session_id: str | None = None):
        self.root = root
        self.id = session_id or time.strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex()
        self.dir = project_dir(root) / "sessions" / self.id
        self.outputs = self.dir / "outputs"
        # Outside ~/.xeode, which commands can't see into: SQLite and others need to read the parent folders.
        name = hashlib.sha256(str(self.dir).encode()).hexdigest()[:12]
        self.tmp = Path(os.path.realpath(tempfile.gettempdir())) / f"{TMP}{name}"
        self.outputs.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.make_tmp()
        self.events, self.transcript = self.dir / "events.jsonl", self.dir / "log.txt"
        self.context = Context()
        self.settings: dict = {}
        self.last_reply = 0.0
        self.turn = 0
        self.routed_turns = set()
        self.asked: list[tuple[int, list[Entry]]] = []  # each message from the user with what came with it, by turn
        self._load()

    def make_tmp(self) -> Path:
        """The folder for commands' own files. The system may have tidied it away, and a link in its place could lead anywhere."""
        if is_link(self.tmp):
            self.tmp.unlink()
        self.tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self.tmp

    # -- loading ----------------------------------------------------------

    def _load(self) -> None:
        for event in _jsonl(self.events):
            self._apply(event)
        missing = [result(call, INTERRUPTED) for call in self.context.unanswered()]
        if missing:
            self.add(missing)

    def _apply(self, event: dict) -> None:
        kind, context = event["e"], self.context
        if kind == "reset":
            context.reset(event["prefix"], event["items"])
        elif kind == "prefix":
            context.prefix = event["prefix"]
        elif kind == "add":
            added, turn = context.add(event["items"], event.get("reasoning", 0), event.get("turn", 0)), event.get("turn", 0)
            if turn:
                self.turn = max(self.turn, turn)
                self.asked.append((turn, added))
            if event.get("routed"):
                self.routed_turns.add(self.turn)
            if event.get("measured"):
                context.measured(event["measured"])
                self.last_reply = event["ts"]
        elif kind == "archive":
            context.archive(event["cards"])
        elif kind == "set":
            if event["values"].get("model", self.settings.get("model")) != self.settings.get("model"):
                context.cached = 0  # each model has its own cache
            self.settings.update(event["values"])
        elif entry := context.find(event["id"]):
            if kind == "pin":
                entry.pinned = event["on"]
            elif kind == "drop":
                context.drop(entry)
            elif kind == "rewind":
                context.rewind(entry)
                self.asked = [(turn, said) for turn, said in self.asked if turn < (entry.turn or turn + 1)]

    # -- changes ----------------------------------------------------------

    def _write(self, event: dict) -> None:
        event = {"ts": time.time()} | event
        _append(self.events, json.dumps(event) + "\n")
        self._apply(event)

    def add(self, items: list[dict], **extra) -> None:
        self._write({"e": "add", "items": items} | extra)
        for item in items:
            if text := text_of(item):
                who = item.get("role") or ("call" if item["type"] in CALLS else "result")
                _append(self.transcript, f"--- {who}\n{text}\n")

    def reset(self, prefix: list[dict], items: list[dict]) -> None:
        self._write({"e": "reset", "prefix": prefix, "items": items})

    def set_prefix(self, prefix: list[dict]) -> None:
        self._write({"e": "prefix", "prefix": prefix})

    def set(self, **values) -> None:
        self._write({"e": "set", "values": values})

    def pin(self, entry_id: int, on: bool) -> None:
        self._write({"e": "pin", "id": entry_id, "on": on})

    def drop(self, entry_id: int) -> None:
        self._write({"e": "drop", "id": entry_id})

    def rewind(self, entry_id: int) -> None:
        self._write({"e": "rewind", "id": entry_id})

    def saved(self, kind: str, tokens: int) -> None:
        """Count tokens kept out of context (an estimate)."""
        if tokens > 0:
            totals = self.settings.get("saved", {})
            self.set(saved=totals | {kind: totals.get(kind, 0) + tokens})

    def archive(self, entries: list[Entry]) -> None:
        cards = {}
        before = sum(e.tokens for e in entries)
        for entry in entries:
            text = text_of(entry.item)
            path = self.save_output(text)
            cards[str(entry.id)] = f"[archived {text.count(chr(10)) + 1} lines; read {path}] {entry.label[:65]}"
        self._write({"e": "archive", "cards": cards})
        self.saved("archived", before - sum(e.tokens for e in entries))

    # -- saved output -----------------------------------------------------

    def save_output(self, text: str) -> str:
        number = len(list(self.outputs.iterdir())) + 1
        (self.outputs / str(number)).write_text(text, encoding="utf-8", errors="backslashreplace", newline="\n")
        return f"@out/{number}"

    def resolve(self, path: str) -> Path | None:
        """Map the short names used in context to real files."""
        if path == "@log":
            return self.transcript
        match = re.fullmatch(r"@out/(\d+)", path)
        return self.outputs / match[1] if match else None

    # -- listing ----------------------------------------------------------

    @staticmethod
    def title(folder: Path) -> str:
        """The name the user gave a session, or its first message. Empty if there's neither."""
        return Session._title(folder, listing=False)

    @staticmethod
    def _title(folder: Path, *, listing: bool) -> str:
        try:
            named = read(folder / "title").decode("utf-8", "replace").strip()
        except OSError:
            named = None
        if named is not None and not listing:
            return named
        try:
            with open(folder / "events.jsonl", encoding="utf-8", errors="replace") as events:
                for line in events:  # the first message is near the start, so this rarely reads far
                    if '"user"' not in line and not (listing and ('"parent_chat"' in line or '"reset"' in line)):
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if listing and event["e"] == "set" and event["values"].get("parent_chat"):
                        return ""
                    if listing and event["e"] == "reset":
                        # Older workers lack parent metadata. Only match their initial
                        # developer rules, never project notes, task titles or user text.
                        prefix = event["prefix"]
                        if prefix and prefix[0].get("role") == "developer":
                            rules = text_of(prefix[0])
                            if rules.startswith("You are a read-only research agent. Inspect the project with read and search.") or re.search(
                                    r"\nYou are agent \d+\. Work only on your assignment in the shared checkout\.", rules):
                                return ""
                        listing = False
                    if named is not None:
                        return named
                    if event["e"] == "add" and (text := next((text_of(i) for i in event["items"] if typed(i)), "")):
                        return " ".join(safe(text.removeprefix(DESIGN)).split())[:TITLE]
        except OSError:
            pass
        return named or ""

    def rename(self, title: str) -> None:
        write_atomic(self.dir / "title", " ".join(safe(title).split())[:TITLE].encode())

    @staticmethod
    def chats(root: Path) -> list[Chat]:
        """Sessions with at least one message, the last used first."""
        found = []
        for events in (project_dir(root) / "sessions").glob("*/events.jsonl"):
            try:
                found.append((events.stat().st_mtime, events.parent))
            except OSError:
                continue  # deleted by another window
        return [Chat(folder.name, title, when) for when, folder in sorted(found, reverse=True)
                if (title := Session._title(folder, listing=True))]

    @staticmethod
    def recent(root: Path, limit: int = 10) -> list[tuple[str, str]]:
        """(id, title) of the last sessions used."""
        return [(chat.id, chat.title) for chat in Session.chats(root)[:limit]]
