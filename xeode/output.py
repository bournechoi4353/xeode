"""Clean and shorten text before it costs tokens."""
from __future__ import annotations

import re

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
HALF = re.compile("[\ud800-\udfff]")  # of a character. Programs that cut a text in the middle of an emoji leave one, and it can't be sent or printed
UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\u2800\u3164\ufeff\uffa0\ufff9-\ufffb"
                    "\ud800-\udfff\U000e0000-\U000e007f]")
CHARS_PER_TOKEN = 3.6  # a cautious guess for code; real counts come from the API
MAX_LINE = 500

TESTS_FAILED = re.compile(r"""
    ^(?:=+\ )?(?=.*\ in\ [\d.]+s\b)(?:\d+\ \w+,\ )*[1-9]\d*\ (?:failed|errors?)\b  # pytest
    | ^FAILED\ \((?:failures|errors|unexpected)                                     # unittest
    | ^test\ result:\ FAILED                                                        # cargo
    | ^\ *(?:---\ )?FAIL(?:$|[\s:])                                                 # go, jest, vitest
    | ^\s*Tests:?\s.*\b[1-9]\d*\ failed\b                                          # jest, vitest
    | ^\s*[1-9]\d*\ failing\b                                                      # mocha
    | ^\#\ fail\ [1-9] | ^not\ ok\ \d+(?!.*\#\ (?:TODO|SKIP))                      # node, TAP
""", re.M | re.X)

QUOTED = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*\"""")
WRITES = re.compile(r">(?!\s*/dev/null|&\d)")
STEPS = re.compile(r"&&|\|\||[;|\n()]|(?<!\S)[{}](?!\S)")  # a brace on its own opens a group; in a/{b,c}.py it is part of a name
SHOWS = {"cat", "sed", "head", "tail", "nl", "awk", "less", "more", "bat", "git show", "git diff", "git blame"}
BESIDE = {"cd", "ls", "echo", "printf", "pwd", "grep", "egrep", "fgrep", "rg", "find", "fd", "wc", "sort", "uniq", "cut", "tr", "column", "tree",
          "file", "stat", "test", "[", "true", "for", "done", "if", "fi", "which", "git status", "git log", "git ls-files", "git grep"}


def estimate(text: str) -> int:
    wide = sum(1 for c in text if ord(c) > 0x2E80) if not text.isascii() else 0
    return int((len(text) - wide) / CHARS_PER_TOKEN + wide) + 1


def safe(text: str) -> str:
    """Remove escape sequences, so untrusted text can't control the terminal."""
    return HALF.sub("\ufffd", CONTROL.sub("", ANSI.sub("", text)))


def visible(text: str) -> str:
    """Text that the user is asked to agree to. What a terminal would obey or not show is written out, so that nothing is missing from a question."""
    return UNSEEN.sub(lambda one: f"\\u{ord(one[0]):04x}", text.replace("\r\n", "\n"))


def overwrite(text: str) -> str:
    """What a terminal would show: after a carriage return, as in a progress bar, the line is written anew."""
    return re.sub(r"[^\n]*\r(?=[^\n])", "", text.replace("\r\n", "\n"))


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


def fold_blocks(text: str) -> str:
    """Fold adjacent identical multi-line log blocks, without guessing at variable fields."""
    if len(text) < 400:
        return text
    lines = text.split("\n")
    out, i = [], 0
    while i < len(lines):
        for size in range(2, min(12, (len(lines) - i) // 3) + 1):
            if lines[i] != lines[i + size]:
                continue
            block = lines[i:i + size]
            end = i + size
            while lines[end:end + size] == block:
                end += size
            if end - i >= 3 * size and len("\n".join(lines[i + size:end])) > 60:
                out.extend(block)
                out.append(f"[previous {size} lines repeated {(end - i) // size - 1} more times]")
                i = end
                break
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out)


_PASS = re.compile(r"^(?:\S+::.+ PASSED(?:\s+\[\s*\d+%\])?|[.s]+(?:\s+\[\s*\d+%\])?|test .+ \.\.\. ok|PASS\s+\S+"
                   r"|\s*--- PASS: \S+ \([\d.]+s\)|\s*=== (?:RUN|PAUSE|CONT)\s+\S+"
                   r"|\s*[✓✔] .+ \(\d+ ms\)|\s*ok \d+ - .+)$")
_SUMMARY = re.compile(r"(?:\b\d+ passed\b|^test result: ok\.|^Ran \d+ tests? in |^ok\s+\S+\s+[\d.]+s\b|^# pass [1-9])", re.M)

def quiet_tests(text: str) -> str:
    """Filter only recognized success chatter; keep warnings, summaries and other commands."""
    if len(text) < 400 or not _SUMMARY.search(text):
        return text
    kept = [line for line in text.split("\n") if not _PASS.fullmatch(line)]
    short = "\n".join(kept)
    return short if len(text) - len(short) > 200 else text

def shows_failures(text: str) -> bool:
    """Whether a test run says that tests failed. The exit code doesn't always: `pytest; echo done` ends with 0."""
    return bool(TESTS_FAILED.search(clean(text)))


def shows_files(command: str) -> bool:
    """Whether a command only prints files, so that what it prints was asked for and isn't noise."""
    command, shows = QUOTED.sub("x", command), False
    if WRITES.search(command):
        return False
    for step in STEPS.split(command):
        words = step.split()
        while words and words[0] in ("do", "then", "else"):
            words = words[1:]
        if not words or words[1:] in (["-V"], ["--version"]):
            continue
        name = " ".join(words[:2]) if words[0] == "git" else words[0]
        if name not in SHOWS and name not in BESIDE:
            return False
        shows |= name in SHOWS
    return shows


def clip_line(line: str, limit: int = MAX_LINE) -> str:
    return line if len(line) <= limit else f"{line[:limit]}[+{len(line) - limit} chars]"


def preview(text: str, tokens: int, start: float = 0.3) -> tuple[str, bool]:
    """Keep the start and (mostly) the end. Returns the text and whether it was cut."""
    lines = [clip_line(line) for line in text.split("\n")]
    if estimate("\n".join(lines)) <= tokens:
        return "\n".join(lines), any(len(line) > MAX_LINE for line in text.split("\n"))
    head, tail, i, j = [], [], 0, len(lines)
    head_budget, tail_budget = tokens * start, tokens * (1 - start)
    while i < j and (cost := estimate(lines[i])) <= head_budget:
        head.append(lines[i])
        head_budget -= cost
        i += 1
    while j > i and (cost := estimate(lines[j - 1])) <= tail_budget:
        j -= 1
        tail.append(lines[j])
        tail_budget -= cost
    return "\n".join([*head, f"[... lines {i + 1}-{j} left out ...]", *reversed(tail)]), True
