"""Terminal output and approval questions."""
from __future__ import annotations

import os
import sys

from .output import safe

DIFF_LINES = 200


class Terminal:
    def __init__(self, *, auto: bool = False, interactive: bool | None = None, quiet: bool = False):
        self.auto, self.quiet = auto, quiet
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.colour = sys.stdout.isatty() and "NO_COLOR" not in os.environ
        self.allowed: set[str] = set()
        self._streaming = False

    def paint(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.colour else text

    def stream(self, text: str) -> None:
        self._streaming = True
        sys.stdout.write(safe(text))
        sys.stdout.flush()

    def end_stream(self) -> None:
        if self._streaming:
            print()
        self._streaming = False

    def info(self, text: str) -> None:
        self.end_stream()
        print(safe(text))

    def activity(self, text: str) -> None:
        if not self.quiet:
            self.end_stream()
            print(self.paint("2", f"  {safe(text)[:200]}"), file=sys.stderr)

    def warn(self, text: str) -> None:
        self.end_stream()
        print(self.paint("33", safe(text)), file=sys.stderr)

    def show_diff(self, diff: str) -> None:
        if self.quiet:
            return
        self.end_stream()
        lines = safe(diff).split("\n")
        for line in lines[:DIFF_LINES] if self.auto else lines:
            code = "1" if line.startswith(("+++", "---")) else {"+": "32", "-": "31", "@": "36"}.get(line[:1])
            print(self.paint(code, line) if code else line)
        if self.auto and len(lines) > DIFF_LINES:
            print(f"[{len(lines) - DIFF_LINES} more lines]")

    def confirm(self, question: str, *, key: str | None, auto: bool) -> tuple[bool, str]:
        """Ask before acting. Returns (allowed, note for the model)."""
        if (auto and self.auto) or key in self.allowed:
            if question.startswith("Run"):
                self.activity(question)
            return True, ""
        if not self.interactive:
            return False, " (nobody is available to approve it)"
        self.end_stream()
        print(self.paint("1", safe(question)))
        choices = "[y]es, [n]o" + (", [a]lways this session" if key else "") + ", or type what to do instead: "
        while True:
            try:
                answer = input(choices).strip()
            except EOFError:
                return False, ""
            if answer.lower() in ("y", "yes"):
                return True, ""
            if key and answer.lower() in ("a", "always"):
                self.allowed.add(key)
                return True, ""
            if answer.lower() in ("n", "no"):
                return False, ""
            if len(answer) > 1:
                return False, f" and said: {answer}"
