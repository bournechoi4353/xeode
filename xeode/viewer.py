"""Shows 3D designs in xeode3d's viewer, and brings back what the user asks for there.

The viewer listens on a port of this computer, which the sandbox forbids, so xeode starts it itself: only the installed
xeode3d, with fixed arguments, on a folder in the project. It runs a design's code in a sandbox of its own.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .config import APART
from .sandbox import SECRET_NAME, holds, which

PATIENCE = 30  # seconds for a viewer to start


def installed(root: Path) -> tuple[str, str]:
    """The xeode3d on xeode's own PATH, or why not. It runs outside the sandbox, so it can't be one that a command put there, or a link to it."""
    found = shutil.which("xeode3d")
    if found and not holds(root, found):
        return found, ""
    if found := found or which("xeode3d"):
        return "", f"{found} is where commands can write, so it wasn't trusted"
    return "", "xeode3d isn't installed"


def environment() -> dict[str, str]:
    """For xeode3d outside the sandbox: no secrets, and nothing that could make its Python load files from the project."""
    return {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k) and not k.startswith("PYTHON")}


class Viewer:
    """One running viewer. It ends when we close its input, or when we end in any way."""

    def __init__(self, command: list[str], root: Path, on_ask):
        self.url, self.problem, self.ready, self.on_ask = "", "", threading.Event(), on_ask
        self.process = subprocess.Popen(command, cwd=root, env=environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, encoding="utf-8", errors="replace", **APART)
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        for line in self.process.stdout:
            try:
                said = json.loads(line)
            except ValueError:
                said = None
            if not isinstance(said, dict):
                self.problem = line.strip() or self.problem
            elif said.get("url"):
                self.url = str(said["url"])
                self.ready.set()
            elif said.get("ask"):
                self.on_ask(self, str(said["ask"]), said.get("id"))
        self.ready.set()

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def tell(self, **what) -> None:
        try:
            self.process.stdin.write(json.dumps(what) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass  # it has just ended

    def close(self) -> None:
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


class Viewers:
    """The viewers of this window, one for each design. `on_ask` takes a message the user sent from a page."""

    def __init__(self, on_ask=None):
        self.on_ask = on_ask
        self.open_ones: dict[Path, Viewer] = {}
        self.asked: dict[str, tuple[Viewer, int]] = {}  # messages that came from a page, until they are answered

    def open(self, root: Path, folder: Path) -> tuple[str, str]:
        """Show a design. Returns (its address, what went wrong), one of them empty."""
        viewer = self.open_ones.get(folder)
        if viewer and viewer.running:
            viewer.tell(open=True)
            return viewer.url, ""
        program, problem = installed(root)
        if problem:
            return "", problem
        where = os.path.relpath(folder, root)
        viewer = Viewer([program, "-C", where, "view", "--linked", *(["--asks"] if self.on_ask else [])], root, self._ask)
        until = time.monotonic() + PATIENCE
        while not viewer.ready.wait(0.1) and time.monotonic() < until:  # in short steps, so that it can be stopped on Windows too
            pass
        if not viewer.url:
            viewer.close()
            return "", viewer.problem or "it didn't start"
        self.open_ones[folder] = viewer
        return viewer.url, ""

    def _ask(self, viewer: Viewer, text: str, number) -> None:
        if not self.on_ask:
            return
        if text[:1] in ("/", "!"):  # in the message box these start commands
            text = f"In the 3D viewer: {text}"
        self.asked[text] = viewer, number
        self.on_ask(text)

    def answered(self, text: str, reply: str, done: bool) -> None:
        """Show the reply where the question was asked."""
        if found := self.asked.pop(text, None):
            found[0].tell(answered=found[1], reply=reply, done=done)

    def tell(self, chat: str) -> None:
        """Say what the chat is doing: working, waiting (for the user), or nothing."""
        for viewer in list(self.open_ones.values()):
            viewer.tell(chat=chat)

    def close(self) -> None:
        for viewer in self.open_ones.values():
            viewer.close()
        self.open_ones.clear()


def designs(root: Path, files: list[Path]) -> list[Path]:
    """The folders in a project that hold a 3D design."""
    return sorted({f.parent for f in files if f.name == "design.json" and ((f.parent / "model.py").exists() or (f.parent / "sketch.txt").exists())})
