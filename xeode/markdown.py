"""Style Markdown as it streams, without waiting for whole paragraphs or redrawing anything."""
from __future__ import annotations

import re

RESET = "\x1b[0m"
FENCE = re.compile(r"\s*(`{3,})[^`]*$")
# A line start that could still turn into a heading, bullet or fence.
UNDECIDED = re.compile(r"\s*(#{1,6}|[-*]|`{1,2}|`{3,}[^`]*)?$")


class Markdown:
    """Feed it pieces of text; it returns what to print. Only terminals with colour need it."""

    def __init__(self, strong: str = "1", code: str = "36"):
        self.strong, self.code_style = (f"\x1b[{c}m" if c else "" for c in (strong, code))
        self._reset()

    def _reset(self) -> None:
        self.held = ""  # text that can't be styled until more arrives
        self.start = True  # at the start of a line
        self.fence = 0  # length of the open code fence
        self.bold = self.code = self.heading = False
        self.last = " "

    def feed(self, text: str) -> str:
        self.held += text
        return self._drain(final=False)

    def close(self) -> str:
        out = self._drain(final=True)
        styled = self.bold or self.code or self.heading or self.fence
        self._reset()
        return out + (RESET if styled else "")

    def _style(self) -> str:
        return RESET + (self.strong if self.bold or self.heading else "") + (self.code_style if self.code or self.fence else "")

    def _toggles(self, mark: str) -> bool:
        if mark == "`":
            return True
        if not self.held.startswith(mark):
            return False
        if self.bold:
            return not self.last.isspace()
        return not self.last.isalnum() and not (self.held[2:3] or " ").isspace()

    def _closes(self, mark: str) -> bool | None:
        """Whether this opening mark is closed on its line. None if it's too early to say."""
        line, newline, _ = self.held[len(mark):].partition("\n")
        return True if mark in line else False if newline else None

    def _drain(self, final: bool) -> str:
        out = []
        while self.held:
            if self.start:
                line, newline, rest = self.held.partition("\n")
                if not newline and not final and UNDECIDED.match(line):
                    break
                self.start = False
                fence = FENCE.match(line)
                if fence and (not self.fence or len(fence[1]) >= self.fence and line.strip() == fence[1]):
                    self.fence = 0 if self.fence else len(fence[1])
                    self.held, self.start = rest, True
                    out.append(self._style())
                    continue
                if self.fence:
                    continue
                if heading := re.match(r"#{1,6} +", line):
                    self.heading, self.held = True, self.held[heading.end():]
                    out.append(self._style())
                elif bullet := re.match(r"(\s*)[-*] +", line):
                    out.append(bullet[1] + "• ")
                    self.held = self.held[bullet.end():]
                self.last = " "
                continue
            char = self.held[0]
            if char == "\n":
                if self.bold or self.code or self.heading:
                    self.bold = self.code = self.heading = False
                    out.append(self._style())
                self.start = True
            elif not self.fence and (char == "`" or char == "*" and not self.code):
                if char == "*" and len(self.held) < 3 and not final:
                    break  # need the character after ** to tell bold from 2**3
                mark = "`" if char == "`" else "**"
                if self._toggles(mark):
                    is_open = self.code if mark == "`" else self.bold
                    closing = is_open or self._closes(mark)
                    if closing is None and not final:
                        break  # hold it until the closing mark or the line's end arrives
                    if closing:
                        if mark == "`":
                            self.code = not self.code
                        else:
                            self.bold = not self.bold
                        out.append(self._style())
                    else:
                        out.append(mark)  # never closed, so it's ordinary text
                    self.held, self.last = self.held[len(mark):], mark[-1]
                    continue
            out.append(char)
            self.last, self.held = char, self.held[1:]
        return "".join(out)
