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
*** End Patch
"""
from __future__ import annotations

from dataclasses import dataclass, field


class PatchError(Exception):
    pass


@dataclass
class Hunk:
    anchor: str = ""
    old: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    at_end: bool = False


@dataclass
class FileChange:
    kind: str  # add, update or delete
    path: str
    move_to: str = ""
    hunks: list[Hunk] = field(default_factory=list)
    content: str = ""


def parse(text: str) -> list[FileChange]:
    lines = text.strip("\n").split("\n")
    if lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        raise PatchError("A patch must start with '*** Begin Patch' and end with '*** End Patch'")
    changes: list[FileChange] = []
    added: list[str] = []
    for line in lines[1:-1]:
        change = changes[-1] if changes else None
        header = next((k for k in ("Add", "Update", "Delete") if line.startswith(f"*** {k} File: ")), None)
        if header:
            changes.append(FileChange(header.lower(), line.split(": ", 1)[1].strip()))
            added = []
        elif change is None:
            raise PatchError(f"Expected a file header, got: {line[:80]}")
        elif change.kind == "add":
            if not line.startswith("+"):
                raise PatchError(f"{change.path}: every line of a new file must start with '+'")
            added.append(line[1:])
            change.content = "\n".join(added) + "\n"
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
            hunk, mark, rest = change.hunks[-1], line[:1], line[1:]
            if mark not in ("", " ", "-", "+"):
                raise PatchError(f"{change.path}: lines must start with ' ', '-' or '+', got: {line[:80]}")
            if mark != "+":
                hunk.old.append(rest)
            if mark != "-":
                hunk.new.append(rest)
    if not changes:
        raise PatchError("The patch changes no files")
    for c in changes:
        if c.kind == "update" and not c.move_to and not any(h.old or h.new for h in c.hunks):
            raise PatchError(f"{c.path}: no changes given")
    return changes


def _find(lines: list[str], want: list[str], start: int, at_end: bool) -> list[int]:
    """Positions where `want` matches, preferring exact over whitespace-tolerant matches."""
    last = len(lines) - len(want)
    for normal in (lambda s: s, str.rstrip, str.strip):
        target = [normal(s) for s in want]
        spots = [last] if at_end else range(start, last + 1)
        found = [i for i in spots if i >= start and [normal(s) for s in lines[i:i + len(want)]] == target]
        if found:
            return found
    return []


def apply_hunks(path: str, original: str, hunks: list[Hunk]) -> str:
    newline = "\r\n" if "\r\n" in original else "\n"
    body = original.replace("\r\n", "\n")
    ends = body.endswith("\n") or not body
    lines = (body[:-1] if body.endswith("\n") else body).split("\n") if body else []
    cursor = 0
    for number, hunk in enumerate(hunks, 1):
        where = f"{path}, change {number}"
        if hunk.anchor:
            spots = _find(lines, [hunk.anchor], cursor, False)
            if not spots:
                raise PatchError(f"{where}: no line matches '@@ {hunk.anchor[:80]}'")
            if len(spots) > 1 and not hunk.old:
                raise PatchError(f"{where}: '@@ {hunk.anchor[:80]}' matches {len(spots)} lines")
            cursor = spots[0] + 1
            # The anchor is sometimes repeated as the first context line.
            if hunk.old and hunk.old[0].strip() == hunk.anchor:
                cursor -= 1
        if hunk.old:
            spots = _find(lines, hunk.old, cursor, hunk.at_end)
            if not spots:
                raise PatchError(f"{where}: these lines aren't in the file (read it again):\n"
                                 + "\n".join(hunk.old[:5]))
            if len(spots) > 1 and not hunk.anchor:
                raise PatchError(f"{where}: matches {len(spots)} places; add context lines or an @@ line")
            at = spots[0]
        else:
            at = cursor if hunk.anchor else len(lines)
        lines[at:at + len(hunk.old)] = hunk.new
        cursor = at + len(hunk.new)
    result = "\n".join(lines) + ("\n" if ends and lines else "")
    return result.replace("\n", newline)
