"""The patch format: free-form text, matched by context, so it needs no line numbers.

*** Begin Patch
*** Update File: path        (optionally followed by "*** Move to: path")
@@ optional line that appears before the change
 context
-old
+new
*** Add File: path
+content
*** Delete File: path
*** Replace In: glob         (then pairs of lines: -regex, +replacement)
*** Run: command             (last: checks the change in the same step)
*** Done: message            (last: what to tell the user if that check passes)
*** End Patch

"+@copy path a-b" stands for those lines of a file, and "-@cut a-b" for removing them, so moving code doesn't
mean writing it out. Line numbers are those from before the patch.
"""
from __future__ import annotations

import json
import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass, field


class PatchError(Exception):
    pass

class Ambiguous(PatchError):
    snapshot = None

    def __init__(self, message, key, candidates, lines):
        super().__init__(message)
        self.key = key
        self.candidates = candidates[:12]
        self.context = "\n".join(f"{n}: " + " / ".join(lines[max(0, i-1):i+2])[:150]
                                 for n, i in self.candidates)
        self.candidates = [n for n, _ in self.candidates]

def generated(text, name, new):
    """Only mark substantial, unique blocks explicitly written for this file."""
    body = "\n" + _plain(new)[0] + "\n"
    active = False
    written = []
    for addition, group in itertools.groupby(text.split("\n"), key=lambda line: line.startswith("+")):
        if not addition:
            for line in group:
                if line.startswith(("*** Update File:", "*** Add File:", "*** Move to:")):
                    active = line.split(":", 1)[1].strip() == name
                elif line.startswith(("*** Delete File:", "*** Replace In:")):
                    active = False
        elif active:
            lines = [line[1:] for line in group]
            block = "\n" + "\n".join(lines) + "\n"
            if len(lines) < 3 or len(block) < 120 or any(s.lstrip().startswith(("@copy ", "@repeat ")) for s in lines):
                continue
            at = body.find(block)
            if at >= 0 and body.find(block, at + 1) < 0:
                start = body.count("\n", 0, at + 1)
                written.append((start, start + len(lines) - 1))
    return written

def _repeated(text):
    """Expand bounded templates into literal added lines, never patch directives."""
    lines = iter(text.split("\n"))
    size = 0
    for line in lines:
        if not line.startswith("+@repeat "):
            yield line
            continue
        try:
            _, count, values = line.split(" ", 2)
            count, values = int(count), json.loads(values)
            if not 1 <= count <= 100 or not isinstance(values, list) or not 1 <= len(values) <= 100:
                raise ValueError
            template = [next(lines, "") for _ in range(count)]
            if any(not s.startswith("+") or s[1:].lstrip().startswith("@copy ") for s in template):
                raise ValueError
            if not any("{{}}" in s for s in template):
                raise ValueError
            for value in values:
                if not isinstance(value, str) or "\n" in value or "\r" in value:
                    raise ValueError
                for s in template:
                    size += len(s) + s.count("{{}}") * len(value)
                    if size > 1_000_000:
                        raise ValueError
                    result = s.replace("{{}}", value)
                    if result[1:].lstrip().startswith("@copy "):
                        raise ValueError
                    yield result
        except (ValueError, RecursionError):
            raise PatchError("@repeat: give a line count and JSON strings for {{}} in literal +lines") from None


@dataclass
class Hunk:
    anchor: str = ""
    body: list[tuple[str, str]] = field(default_factory=list)  # (mark, text), where the mark is " ", "-" or "+"
    at_end: bool = False
    line: int = 0  # where the old lines were before the patch, when that's known

    @property
    def changes(self) -> bool:
        return any(mark != " " for mark, _ in self.body)

    @property
    def old(self) -> list[str]:
        return [text for mark, text in self.body if mark != "+"]

    @property
    def new(self) -> list[str]:
        return [text for mark, text in self.body if mark != "-"]


@dataclass
class FileChange:
    kind: str  # add, update, delete or replace
    path: str
    move_to: str = ""
    hunks: list[Hunk] = field(default_factory=list)
    content: str = ""


def split_ending(text: str) -> tuple[str, str, str]:
    """Take the closing "Run" and "Done" off a patch. Returns the patch, the command and the message."""
    lines = [line for line in text.strip("\n").split("\n") if line.strip() != "*** End Patch"]
    found = {}
    for mark in ("*** Done:", "*** Run:"):
        last = max((i for i, line in enumerate(lines) if line.startswith("*** ")), default=0)
        if lines[last].startswith(mark):
            found[mark] = "\n".join(lines[last:]).removeprefix(mark).strip()
            del lines[last:]
    if not found:
        return text, "", ""
    return "\n".join([*lines, "*** End Patch"]), found.get("*** Run:", ""), found.get("*** Done:", "")


def expand(text: str, read: Callable[[str], str]) -> str:
    """Put in the lines that "+@copy path a-b" and "-@cut a-b" stand for."""
    out, path = [], ""
    held: list[str] = []  # the old lines of this change so far
    begin = 0  # the line number of the first one, once a cut tells
    for line in _repeated(text):
        if header := re.match(r"\*\*\* Update File: (.+)", line):
            path = header[1].strip()
        moved = re.fullmatch(r"\+\s*@copy (?P<path>.+?) (?P<a>\d+)-(?P<b>\d+)"
                             r"(?: \| (?P<old>.+?) => (?P<new>.*))?\s*|-\s*@cut (?P<c>\d+)-(?P<d>\d+)\s*", line)
        if line.startswith(("***", "@@")):
            held, begin = [], 0
        elif moved:
            source, first, last = moved["path"] or path, int(moved["a"] or moved["c"]), int(moved["b"] or moved["d"])
            lines = _plain(read(source))[0].removesuffix("\n").split("\n")
            if not 1 <= first <= last <= len(lines):
                raise PatchError(f"{line[1:].strip()}: {source} has {len(lines)} lines")
            if moved["c"]:
                begin = begin or max(first - len(held), 0)
                if begin + len(held) != first or held != [x.rstrip() for x in lines[begin - 1:first - 1]]:
                    out.append("@@")  # not right below the lines before it, so it's a change of its own
                    held, begin = [], first
                out.append(f"*** At: {first}")  # so it's found by number, not by what it says
                held += [x.rstrip() for x in lines[first - 1:last]]
            block = lines[first - 1:last]
            if old := moved["old"]:
                occurrences = sum(x.count(old) for x in block)
                if not occurrences:
                    raise PatchError(f"@copy: {old!r} not found in {source} lines {first}-{last}")
                if occurrences * (len(moved["new"]) - len(old)) > 1_000_000:
                    raise PatchError("@copy: substitution adds more than one million characters")
                block = [x.replace(old, moved["new"]) for x in block]
            out += [line[0] + x for x in block]
            continue
        elif not line.startswith("+"):
            if begin and [line[1:].rstrip()] != [x.rstrip() for x in _plain(read(path))[0].split("\n")[begin - 1 + len(held):][:1]]:
                out.append("@@")
                held, begin = [], 0
            held.append(line[1:].rstrip())
        out.append(line)
    return "\n".join(out)


def parse(text: str) -> list[FileChange]:
    lines = text.strip("\n").split("\n")
    if lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        raise PatchError("A patch must start with '*** Begin Patch' and end with '*** End Patch'")
    changes: list[FileChange] = []
    added: list[str] = []
    for line in lines[1:-1]:
        change = changes[-1] if changes else None
        header = next((k for k in ("Add", "Update", "Delete") if line.startswith(f"*** {k} File: ")), None)
        if line.startswith("*** Replace In: "):
            changes.append(FileChange("replace", line.split(": ", 1)[1].strip()))
        elif header:
            changes.append(FileChange(header.lower(), line.split(": ", 1)[1].strip()))
            added = []
        elif change is None:
            raise PatchError(f"Expected a file header, got: {line[:80]}")
        elif change.kind == "add":
            if not line.startswith("+"):
                raise PatchError(f"{change.path}: every line of a new file must start with '+'")
            added.append(line[1:])
            change.content = "\n".join(added) + "\n"
        elif change.kind == "replace":
            if line.startswith("-"):
                change.hunks.append(Hunk(anchor=line[1:]))
            elif line.startswith("+") and change.hunks:
                change.hunks[-1].body.append(("+", line[1:]))
            elif line.strip():
                raise PatchError(f"Replace In {change.path}: give pairs of lines, -regex and then +replacement")
        elif change.kind == "delete":
            if line.strip():
                raise PatchError(f"{change.path}: a deleted file has no content")
        elif line.startswith("*** Move to: "):
            change.move_to = line.split(": ", 1)[1].strip()
        elif line.startswith("@@"):
            change.hunks.append(Hunk(anchor=line[2:].strip().removesuffix("@@").strip()))
        elif line.strip() == "*** End of File":
            if change.hunks:
                change.hunks[-1].at_end = True
        else:
            if not change.hunks:
                change.hunks.append(Hunk())
            if at := re.fullmatch(r"\*\*\* At: (\d+)", line):
                change.hunks[-1].line = change.hunks[-1].line or int(at[1]) - len(change.hunks[-1].old)
                continue
            if line[:1] not in ("", " ", "-", "+"):
                raise PatchError(f"{change.path}: lines must start with ' ', '-' or '+', got: {line[:80]}")
            change.hunks[-1].body.append((line[:1] or " ", line[1:]))
    if not changes:
        raise PatchError("The patch changes no files")
    for c in changes:
        if c.kind == "update" and not c.move_to and not any(h.changes for h in c.hunks):
            raise PatchError(f"{c.path}: no changes given")
        if c.kind == "replace" and not (c.hunks and all(h.anchor and h.new for h in c.hunks)):
            raise PatchError(f"Replace In {c.path}: give pairs of lines, -regex and then +replacement")
    return changes


def _plain(text: str) -> tuple[str, str, str]:
    """A text without what isn't seen in it: how all its lines end, and a mark at the start. Returns the two after it. In a file with both kinds of line
    endings, every line keeps its own: there, \\r is a part of the line."""
    mark = "\ufeff" if text.startswith("\ufeff") else ""
    newline = "\r\n" if "\r\n" in text and text.count("\r\n") == text.count("\n") else "\n"
    return text.removeprefix(mark).replace(newline, "\n"), mark, newline


def replace(text: str, rules: list[Hunk]) -> str:
    """Apply each rule of a Replace In section to a file's text."""
    text, mark, newline = _plain(text)
    for rule in rules:
        try:
            text = re.sub(rule.anchor, "\n".join(rule.new), text, flags=re.M)
        except (re.error, IndexError) as e:
            raise PatchError(f"Replace In: {rule.anchor[:80]}: {e}")
    return mark + text.replace("\n", newline)


def _find(lines: list[str], want: list[str], start: int, at_end: bool, anchor: bool = False) -> list[int]:
    """Positions where `want` stands exactly, or else but for spaces at line ends. Only an anchor may be indented differently:
    new lines would end up at the wrong depth."""
    last = len(lines) - len(want)
    for normal in (lambda s: s, str.rstrip, *([str.strip] if anchor else [])):
        target = [normal(s) for s in want]
        spots = [last] if at_end else range(start, last + 1)
        found = [i for i in spots if i >= start and [normal(s) for s in lines[i:i + len(want)]] == target]
        if found:
            return found
    return []


def _room(lines: list[str], later: list[Hunk], start: int) -> int:
    """Where a change has to end at the latest so that all the later ones can follow it in order."""
    end = len(lines)
    for hunk in reversed(later):
        want = hunk.old or [hunk.anchor] if hunk.anchor else hunk.old
        spots = [i for i in _find(lines, want, start, hunk.at_end, not hunk.old) if i + len(want) <= end]
        end = spots[-1] if spots else end
    return end


def _fitted(lines: list[str], at: int, hunk: Hunk) -> list[str]:
    """The new lines. Those that stay are taken from the file, and new ones end like the line above."""
    new, end = [], "\r" if lines and lines[max(at - (not hunk.old), 0)].endswith("\r") else ""
    for mark, text in hunk.body:
        if mark == "+":
            new.append(text + end)
            continue
        if mark == " ":
            new.append(lines[at])
        at += 1
    return new


def _find_loosely(lines: list[str], hunk: Hunk, start: int) -> list[tuple[int, int, list[str]]]:
    """Places that match apart from blank lines, which models often miscount: (position, lines covered, new lines)."""
    want = [text.rstrip() for text in hunk.old if text.strip()]
    solid = [i for i in range(start, len(lines)) if lines[i].strip()]
    found = []
    for s in range(len(solid) - len(want) + 1) if want else ():
        spots = solid[s:s + len(want)]
        if [lines[i].rstrip() for i in spots] != want:
            continue
        at, new, rest, kept = spots[0], [], iter(spots), True
        for mark, text in hunk.body:
            if mark == "+":
                new.append(text)
            elif text.strip():
                spot = next(rest)
                kept = kept or mark == " "
                new += lines[at:spot] if kept else []  # blank lines the patch didn't mention
                new += [lines[spot]] if mark == " " else []
                at, kept = spot + 1, mark == " "
            elif at <= spots[-1] and not lines[at].strip():
                new += [lines[at]] if mark == " " else []
                at += 1
        found.append((spots[0], spots[-1] + 1 - spots[0], new))
    return found


def apply_hunks(path: str, original: str, hunks: list[Hunk], section=0, choices=None) -> str:
    body, mark, newline = _plain(original)
    ends = body.endswith("\n") or not body
    lines = (body[:-1] if body.endswith("\n") else body).split("\n") if body else []
    before, cursor = list(lines), 0
    numbered = any(hunk.line for hunk in hunks)
    for number, hunk in enumerate(hunks, 1):
        where = f"{path}, change {number}"
        def choose(spots, message):
            key = section, number
            candidates = [(i + 1 + len(before) - len(lines), i) for i in spots]
            chosen = (choices or {}).get(key)
            if chosen is None:
                raise Ambiguous(message, key, candidates, lines)
            if chosen not in dict(candidates):
                raise PatchError(f"{where}: candidate no longer matches")
            return [dict(candidates)[chosen]]
        order = f"{where}: list the changes to a file from top to bottom"
        if not hunk.anchor and not hunk.changes:
            continue
        at = hunk.line - 1 + len(lines) - len(before)  # changes go from top to bottom, so all earlier ones are above it
        if hunk.line and at < cursor:
            raise PatchError(order)
        known = hunk.line and [x.rstrip() for x in lines[at:at + len(hunk.old)]] == [x.rstrip() for x in hunk.old]
        if hunk.anchor and not known:
            spots = _find(lines, [hunk.anchor], cursor, False, True)
            above = [] if spots else _find(lines, [hunk.anchor], 0, False, True)
            if not spots and not above:
                raise PatchError(f"{where}: no line matches '@@ {hunk.anchor[:80]}'")
            if len(spots) > 1 and not hunk.old:
                spots = choose(spots, f"{where}: '@@ {hunk.anchor[:80]}' matches {len(spots)} lines")
            if above:  # it can name the function that the change before this one is in, too
                below = _find(lines, hunk.old, above[-1], False) if hunk.old else []
                if not below or below[0] < cursor:
                    raise PatchError(order)
            else:
                cursor = spots[0] + 1
                # The anchor is sometimes repeated as the first context line.
                if hunk.old and hunk.old[0].strip() == hunk.anchor:
                    cursor -= 1
        new, covered = None, len(hunk.old)
        if hunk.old:
            spots = [at] if known else _find(lines, hunk.old, cursor, hunk.at_end)
            loose = [] if spots else _find_loosely(lines, hunk, cursor)
            if len(loose) == 1 or loose and hunk.anchor:
                at, covered, new = loose[0]
                spots = [at]
            above = [] if spots or hunk.anchor else _find(lines, hunk.old, 0, False)
            if above and _find(before, hunk.old, 0, False):
                if len(above) > 1 or numbered:
                    raise PatchError(order)
                spots = above  # there's no other place, so the order doesn't matter
            if not spots:
                raise PatchError(f"{where}: these lines aren't in the file (read it again):\n"
                                 + "\n".join(hunk.old[:5]))
            if len(spots) > 1 and not hunk.anchor:
                end = _room(lines, hunks[number:], cursor)
                fits = [i for i in spots if i + covered <= end]
                if len(fits) != 1:
                    fits = choose(fits or spots, f"{where}: matches {len(spots)} places; add context lines or an @@ line")
                spots = fits
            at = spots[0]
        else:
            at = cursor if hunk.anchor else len(lines)
        new = _fitted(lines, at, hunk) if new is None else new
        lines[at:at + covered] = new
        cursor = at + len(new)
    result = "\n".join(lines) + ("\n" if ends and lines else "")
    if not original.endswith(("\r", "\n")):
        result = result.removesuffix("\r")  # half of a line ending, and the last line has none
    return mark + result.replace("\n", newline)
