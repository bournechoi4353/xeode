"""Terminal output and approval questions.

Everything is printed once into normal scrollback. The only line ever redrawn is the
working indicator, so scrolling, selecting and searching keep working.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

from . import geode, themes
from .config import APART
from .markdown import Markdown
from .output import clip_line, safe, visible
from .tools import ABSENT
from .viewer import Viewers

DIFF_LINES = 200
FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def short(count: int) -> str:
    """12345 -> 12.3k"""
    if count < 1000:
        return str(count)
    return f"{count / 1000:.1f}k" if count < 999_950 else f"{count / 1_000_000:.1f}M"


class Terminal:
    fullscreen = False

    def __init__(self, *, auto: bool = False, interactive: bool | None = None, quiet: bool = False):
        self.no_sandbox = False
        self.auto, self.quiet = auto, quiet
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        plain = "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb"
        self.colour = sys.stdout.isatty() and not plain
        self.animated = self.colour and sys.stderr.isatty()
        self.allowed: set[str] = set()
        self._streaming = False
        self.alerts, self.alert_after = "off", 15
        self.waiting_since = time.monotonic()  # when the user last did something
        self.use_theme("default")
        self._lock = threading.RLock()
        self._indicator = False  # the working line is on screen
        self._asking = False  # a question is, so nothing may be drawn over it
        self.viewers = Viewers()
        self.missed = False  # whether something was left out that auto mode would have done

    def use_theme(self, name: str) -> None:
        self.mono = name == "mono"
        self.theme = themes.load(name)
        self._markdown = Markdown(self.theme["strong"], self.theme["code"])

    def use_vim(self, on: bool) -> None:
        """The plain prompt looks at the setting each time."""

    def paint(self, role: str, text: str) -> str:
        code = self.theme.get(role)
        return f"\x1b[{code}m{text}\x1b[0m" if self.colour and code else text

    def alert(self, text: str) -> None:
        """Get the user's attention, if they've been waiting long enough to have looked away."""
        if not self.animated or self.alerts == "off" or time.monotonic() - self.waiting_since < self.alert_after:
            return
        sys.stderr.write("\a")
        sys.stderr.flush()
        if self.alerts == "desktop" and sys.platform == "darwin":
            script = 'on run a\ndisplay notification (item 1 of a) with title "xeode"\nend run'
            try:
                subprocess.Popen(["/usr/bin/osascript", "-e", script, text], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **APART)
            except OSError:
                pass

    # -- working indicator ------------------------------------------------

    @contextmanager
    def busy(self, label: str):
        """Show that work is going on until the block ends."""
        if not self.animated or self.quiet:
            yield
            return
        stop, began = threading.Event(), time.monotonic()
        label = " ".join(safe(label).split())

        def spin():
            frame = 0
            while not stop.wait(0.1):
                with self._lock:
                    if self._streaming or self._asking or stop.is_set():
                        continue
                    text = f"{FRAMES[frame % len(FRAMES)]} {label} {time.monotonic() - began:.0f}s, Ctrl-C stops"
                    try:
                        width = os.get_terminal_size(sys.stderr.fileno()).columns
                    except OSError:
                        width = 80
                    if len(text) >= width:
                        text = f"{text[0]} working {time.monotonic() - began:.0f}s"[:max(1, width - 1)]
                    sys.stderr.write(f"\r\x1b[2m{text}\x1b[0m\x1b[K")
                    sys.stderr.flush()
                    self._indicator = True
                    frame += 1

        thread = threading.Thread(target=spin, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
            with self._lock:
                self._clear()

    def _clear(self) -> None:
        if self._indicator:
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()
            self._indicator = False

    # -- output -----------------------------------------------------------

    def _print(self, text: str, file=None) -> None:
        with self._lock:
            self.end_stream()
            print(text, file=file or sys.stdout, flush=True)

    def stream(self, text: str) -> None:
        """Print reply text as it arrives. An empty string means the message is finished."""
        with self._lock:
            if not text:
                return self.end_stream()
            self._clear()
            self._streaming = True
            sys.stdout.write(self._markdown.feed(safe(text)) if self.colour else safe(text))
            sys.stdout.flush()

    def side_questions(self) -> None:
        """The full-screen UI can take questions between agent steps."""

    def end_stream(self) -> None:
        with self._lock:
            self._clear()
            if self._streaming:
                print(self._markdown.close() if self.colour else "", flush=True)
            self._streaming = False

    def info(self, text: str) -> None:
        self._print(safe(text))

    def welcome(self, title: str, details: list[str]) -> None:
        """The startup screen: the geode beside a few facts, or only the facts where it can't be drawn."""
        title, details = safe(title), [safe(d) for d in details]
        room = shutil.get_terminal_size().columns - geode.WIDTH - 5
        utf8 = (sys.stdout.encoding or "").lower().replace("-", "") == "utf8"
        if not self.colour or not utf8 or room < max(map(len, [title, *details[1:]])):
            return self._print("\n".join([self.paint("accent", title), *details]))
        if len(details[0]) > room:  # the folder: its end says the most
            details[0] = "…" + details[0][1 - room:]
        text = ["", self.paint("accent", title), *(self.paint("dim", d) for d in details)]
        art = geode.rows(self.mono)
        text += [""] * (len(art) - len(text))
        self._print("\n" + "\n".join(f"  {a}   {t}".rstrip() for a, t in zip(art, text)) + "\n")

    def activity(self, text: str) -> None:
        if not self.quiet:
            self._print(self.paint("dim", f"  {safe(text)[:200]}"), sys.stderr)

    def summary(self, text: str) -> None:
        """What a turn used, shown after it."""
        self.activity(text)

    def output(self, text: str) -> None:
        """Part of the output of a command the user ran."""
        sys.stdout.write(text)
        sys.stdout.flush()

    def samples(self) -> None:
        """Show the current colours."""
        print(" ".join(self.paint(role, role) for role in self.theme))

    def opened(self, agent) -> None:
        """A different conversation is now open."""

    def show_design(self, root, folder) -> str:
        """Show a 3D design in the user's browser. Returns what to tell the model."""
        if not self.interactive:
            return "the viewer wasn't opened: nobody is at the screen"
        with self.busy("Opening the 3D viewer"):
            url, problem = self.viewers.open(root, folder)
        if problem:
            self.warn(f"The 3D viewer didn't open: {problem}")
            return "the viewer didn't open; the user has been told why"
        self.info(f"The 3D viewer is open in your browser: {url}")
        return "the viewer is open in the user's browser"

    def pick(self, title: str, options: list[tuple[str, str]], current: str = "") -> str | None:
        """Let the user choose from (value, description) pairs. None means this display can't."""
        return None

    def warn(self, text: str) -> None:
        self._print(self.paint("warn", safe(text)), sys.stderr)

    def show_diff(self, diff: str) -> None:
        if self.quiet:
            return
        lines = visible(diff).split("\n")
        approved = self.auto or "edits" in self.allowed
        shown = lines[:DIFF_LINES] if approved else lines
        roles = {"+": "add", "-": "remove", "@": "hunk"}
        painted = [self.paint("strong" if line.startswith(("+++ ", "--- ")) else roles.get(line[:1], ""), line)
                   for line in shown]
        if len(shown) < len(lines):
            painted.append(f"[{len(lines) - len(shown)} more lines]")
        self._print("\n".join(painted))

    # -- questions --------------------------------------------------------

    def _input(self, choices: str) -> str:
        with self._lock:
            self._clear()
            self._asking = True
        try:
            return input(choices).strip()
        finally:
            self._asking = False

    def ask(self, question: str) -> bool:
        """A yes/no question about cost. Without anyone to ask, the work goes ahead."""
        if not self.interactive or self.auto:
            return True
        self._print(self.paint("strong", visible(question)))
        while True:
            try:
                answer = self._input("[y]es, [n]o: ").lower()
            except EOFError:
                return False
            if answer in ("y", "yes", "n", "no"):
                return answer[0] == "y"

    def confirm_full(self, question: str, cycling: bool) -> bool:
        if cycling:
            question += " Say no to skip to Plan."
        return self.confirm(question, key=None, auto=False)[0]

    def confirm(self, question: str, *, key: str | None, auto: bool) -> tuple[bool, str]:
        """Ask before acting. Returns (allowed, note for the model)."""
        if (auto and self.auto) or key in self.allowed:
            if question.startswith("Run"):
                self.activity(question)
            return True, ""
        if not self.interactive:
            self.missed |= auto
            return False, ABSENT
        self.alert("Waiting for your approval")
        lines, (width, height) = visible(question).split("\n"), shutil.get_terminal_size()
        self._print(self.paint("strong", "\n".join(lines)))
        if sum(1 + len(line) // width for line in lines) > height - 3:  # its start is out of sight
            self._print(self.paint("strong", f"This was all of: {clip_line(lines[0], 200)}"))
        choices = ("[y]es, [n]o" + (", [a]lways this session" if key else "") + (", [s]top asking (auto mode)" if auto else "")
                   + ", or type what to do instead: ")
        while True:
            try:
                answer = self._input(choices)
            except EOFError:
                return False, ""
            finally:
                self.waiting_since = time.monotonic()
            if answer.lower() in ("y", "yes"):
                return True, ""
            if key and answer.lower() in ("a", "always"):
                self.allowed.add(key)
                return True, ""
            if auto and answer.lower() in ("s", "stop"):
                self.auto = True
                return True, ""
            if answer.lower() in ("n", "no"):
                return False, ""
            if re.match(r"!|/[\w-]+(\s|$)", answer):
                self.info("Answer the question first.")  # not a no with this as the reason
            elif len(answer) > 1:
                return False, f" and said: {answer}"
