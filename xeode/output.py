"""Clean and shorten text before it costs tokens."""
from __future__ import annotations

import re

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
CHARS_PER_TOKEN = 3.6  # a cautious guess for code; real counts come from the API
MAX_LINE = 500


def estimate(text: str) -> int:
    wide = sum(1 for c in text if ord(c) > 0x2E80) if not text.isascii() else 0
    return int((len(text) - wide) / CHARS_PER_TOKEN + wide) + 1


def safe(text: str) -> str:
    """Remove escape sequences, so untrusted text can't control the terminal."""
    return CONTROL.sub("", ANSI.sub("", text))


def clean(text: str) -> str:
    """Drop colours, overwritten progress lines, repeats and extra blank lines."""
    out: list[str] = []
    repeats = 0

    def flush():
        nonlocal repeats
        if repeats:
            out.append(f"[previous line repeated {repeats} more times]" if repeats > 1 else out[-1])
        repeats = 0

    for line in ANSI.sub("", text).replace("\r\n", "\n").split("\n"):
        line = CONTROL.sub("", line.rstrip("\r").rsplit("\r", 1)[-1]).rstrip()
        if out and line == out[-1] and not repeats or repeats and line == out[-1]:
            repeats += bool(line)
            continue
        flush()
        out.append(line)
    flush()
    return "\n".join(out).strip("\n")


def clip_line(line: str, limit: int = MAX_LINE) -> str:
    return line if len(line) <= limit else f"{line[:limit]}[+{len(line) - limit} chars]"


def preview(text: str, tokens: int) -> tuple[str, bool]:
    """Keep the start and (mostly) the end. Returns the text and whether it was cut."""
    lines = [clip_line(line) for line in text.split("\n")]
    if estimate("\n".join(lines)) <= tokens:
        return "\n".join(lines), any(len(line) > MAX_LINE for line in text.split("\n"))
    head, tail, i, j = [], [], 0, len(lines)
    head_budget, tail_budget = tokens * 0.3, tokens * 0.7
    while i < j and (cost := estimate(lines[i])) <= head_budget:
        head.append(lines[i])
        head_budget -= cost
        i += 1
    while j > i and (cost := estimate(lines[j - 1])) <= tail_budget:
        j -= 1
        tail.append(lines[j])
        tail_budget -= cost
    return "\n".join([*head, f"[... {j - i} lines omitted ...]", *reversed(tail)]), True
