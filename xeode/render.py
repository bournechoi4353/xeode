"""Turn a conversation into wrapped, styled lines for the full-screen view.

Styled text is a list of (style, text) pairs, with a click handler as an optional third part.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from prompt_toolkit.utils import get_cwidth

from .context import AUTO, CALLS, arguments, text_of, typed
from .output import safe
from .patch import split_ending

STEPS_SHOWN = 4  # tool steps left visible in a longer run of them
DIFF_SHOWN = 14
OUTPUT_SHOWN = 12
INLINE_LIMIT = 4_000  # longer lines aren't searched for bold, code and links

INLINE = re.compile(r"(?P<tick>`+)(?P<code>.+?)(?<!`)(?P=tick)(?!`)"
                    r"|\*\*(?P<bold>(?=\S)[^*]+(?:\*[^*]+)*(?<=\S))\*\*"
                    r"|\[(?P<name>[^\]\n]+)\]\((?P<url>[^)\s]+)\)")
FENCE = re.compile(r"\s*(`{3,})\s*([\w+#.-]*)[^`]*$")
BULLET = re.compile(r"(\s*)([-*+]|\d{1,3}[.)])\s+(?=\S)")
RULE = re.compile(r"\s*(-{3,}|\*{3,}|_{3,})\s*$")
TABLE_RULE = re.compile(r"\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$")
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)")


@dataclass
class Line:
    parts: list
    lead: int = 0  # characters of decoration at the start, left out when copying
    glue: str | None = None  # what joined this to the line above before wrapping; None means a new line


def width_of(text: str) -> int:
    return len(text) if text.isascii() else sum(map(get_cwidth, text))


def fit(text: str, width: int, *, pad: bool = True) -> str:
    """Shorten to a width, or fill up to it."""
    if width_of(text) > width:
        while text and width_of(text) > width - 1:
            text = text[:-1]
        text = text + "…" if width > 0 else ""
    return text + " " * (width - width_of(text)) if pad else text


def wrap(parts: list, width: int, first: list = (), rest: list | None = None) -> list[Line]:
    """Break styled text at spaces. `first` starts the first line and `rest` the others."""
    first, rest = list(first), list(first if rest is None else rest)
    room = max(1, width - max(sum(width_of(p[1]) for p in lead) for lead in (first, rest)))
    rows, row = [], []
    for style, text, *_ in parts:
        for char in text:
            if char == "\n":
                rows.append(row)
                row = []
            else:
                row.append((style, char, 1 if " " <= char <= "~" else get_cwidth(char)))
    rows.append(row)
    lines = []
    for row in rows:
        glue = None
        while True:
            used = end = 0
            while end < len(row) and used + row[end][2] <= room:
                used += row[end][2]
                end += 1
            skip = 0
            end = max(end, min(1, len(row)))
            if end < len(row):
                cut = next((i for i in range(end, 0, -1) if row[i][1] == " "), 0)
                if cut and any(c != " " for _, c, _ in row[:cut]):
                    end, skip = cut, 1
            lead = rest if lines else first
            lines.append(Line([*lead, *_joined(row[:end])], sum(len(p[1]) for p in lead), glue))
            row = row[end + skip:]
            if not row:
                break
            glue = " " if skip else ""
    return lines


def _joined(chars: list) -> list:
    parts, style, text = [], None, []
    for s, char, _ in chars:
        if s != style:
            if text:
                parts.append((style, "".join(text)))
            style, text = s, []
        text.append(char)
    if text:
        parts.append((style, "".join(text)))
    return parts


# -- Markdown -------------------------------------------------------------

def inline(text: str, base: str = "") -> list:
    """Style bold, code and links within a line. Anything unclosed stays as it is."""
    if len(text) > INLINE_LIMIT:
        return [(base, text)]
    parts, last = [], 0
    for match in INLINE.finditer(text):
        if match["bold"] and (text[match.start() - 1:match.start()].isalnum()):
            continue  # 2**3 and a**b**c are arithmetic
        parts.append((base, text[last:match.start()]))
        last = match.end()
        if match["code"]:
            parts.append((f"{base} class:code", match["code"]))
        elif match["bold"]:
            parts += inline(match["bold"], f"{base} class:strong")
        else:
            name, url = match["name"], match["url"]
            parts.append((f"{base} class:link", name))
            if re.match(r"https?://", url) and url != name:
                parts.append((f"{base} class:dim", f" ({url})"))
    parts.append((base, text[last:]))
    return [p for p in parts if p[1]]


def markdown(text: str, width: int) -> list[Line]:
    lines: list[Line] = []
    source = text.split("\n")
    i = 0
    while i < len(source):
        line = source[i]
        i += 1
        if fence := FENCE.match(line):
            body = []
            while i < len(source) and not re.fullmatch(rf"\s*`{{{len(fence[1])},}}\s*", source[i]):
                body.append(source[i])
                i += 1
            i += 1
            lines += code_block(body, fence[2], width)
        elif not line.strip():
            if lines and lines[-1].parts:
                lines.append(Line([]))
        elif heading := re.match(r"#{1,6}\s+(.*?)\s*#*$", line):
            lines += wrap(inline(heading[1], "class:heading"), width)
        elif RULE.match(line):
            lines.append(Line([("class:line", "─" * width)], width))
        elif line.lstrip().startswith("|") and i < len(source) and TABLE_RULE.match(source[i]) and "|" in source[i]:
            rows = [line]
            i += 1
            while i < len(source) and source[i].lstrip().startswith("|"):
                rows.append(source[i])
                i += 1
            lines += table(rows, width)
        elif bullet := BULLET.match(line):
            mark = "•" if bullet[2] in "-*+" else bullet[2]
            space = " " * min(len(bullet[1].expandtabs(4)), 12)
            lines += wrap(inline(line[bullet.end():]), width, [("class:accent", f"{space}{mark} ")],
                          [("", space + " " * (len(mark) + 1))])
        elif quote := re.match(r"\s*> ?(.*)", line):
            lines += wrap(inline(quote[1], "class:dim"), width, [("class:line", "│ ")])
        else:
            lines += wrap(inline(line), width)
    while lines and not lines[-1].parts:
        lines.pop()
    return lines


def code_block(body: list[str], language: str, width: int) -> list[Line]:
    lines = [Line([("class:block class:dim", fit(f"  {language}", width))], width)] if language else []
    for line in wrap([("class:block", "\n".join(body))], width - 1, [("class:block", "  ")]):
        used = sum(width_of(p[1]) for p in line.parts)
        lines.append(Line([*line.parts, ("class:block", " " * (width - used))], line.lead, line.glue))
    return lines


def table(rows: list[str], width: int) -> list[Line]:
    cells = [[c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))] for row in rows]
    count = max(map(len, cells))
    cells = [row + [""] * (count - len(row)) for row in cells]
    styled = [[inline(c, "class:strong" if n == 0 else "") for c in row] for n, row in enumerate(cells)]
    sizes = [max(sum(width_of(p[1]) for p in row[c]) for row in styled) or 1 for c in range(count)]
    room = max(count * 3, width - 3 * (count - 1))
    while sum(sizes) > room:  # take from the widest column until they fit
        sizes[sizes.index(max(sizes))] -= 1
    lines = []
    for n, row in enumerate(styled):
        wrapped = [wrap(cell, size) for cell, size in zip(row, sizes)]
        for i in range(max(map(len, wrapped))):
            parts = []
            for c, (cell, size) in enumerate(zip(wrapped, sizes)):
                shown = cell[i].parts if i < len(cell) else []
                parts += [("class:line", " │ ")] * bool(c) + shown
                parts.append(("", " " * (size - sum(width_of(p[1]) for p in shown))))
            lines.append(Line(parts))
        if n == 0:
            lines.append(Line([("class:line", "─┼─".join("─" * size for size in sizes))]))
    return lines


# -- diffs ----------------------------------------------------------------

def _hunk_rows(lines: list[str], i: int, old: int, new: int, old_left: int, new_left: int):
    """Rows of one unified hunk, read by its line counts so that no content can pass for a header."""
    rows = []
    while i < len(lines) and (old_left > 0 or new_left > 0):
        mark, text = lines[i][:1], lines[i][1:]
        i += 1
        if mark == "+":
            rows.append(("add", new, text))
            new, new_left = new + 1, new_left - 1
        elif mark == "-":
            rows.append(("remove", old, text))
            old, old_left = old + 1, old_left - 1
        else:
            rows.append(("", new, text))
            old, new, old_left, new_left = old + 1, new + 1, old_left - 1, new_left - 1
    return rows, i


def read_diff(text: str) -> list[tuple[str, list]]:
    """Split a unified diff, or a patch in xeode's own format, into (file, rows)."""
    lines, files, i = text.split("\n"), [], 0
    if lines[0].startswith("*** Begin Patch"):
        for line in lines[1:]:
            if header := re.match(r"\*\*\* (Add|Update|Delete) File: (.*)", line):
                files.append((header[2] + {"Add": " (new)", "Delete": " (deleted)"}.get(header[1], ""), []))
            elif line.startswith("*** Move to: ") and files:
                files[-1] = (f"{files[-1][0]} → {line[13:]}", files[-1][1])
            elif files and line.startswith("@@"):
                files[-1][1].append(("hunk", 0, line[2:].strip()))
            elif files and not line.startswith("*** "):
                files[-1][1].append(({"+": "add", "-": "remove"}.get(line[:1], ""), 0, line[1:]))
        return files
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.startswith("--- ") and i < len(lines) and lines[i].startswith("+++ "):
            after = lines[i][4:]
            files.append((line[4:] + (" (deleted)" if after == "(deleted)" else ""), []))
            i += 1
        elif files and (hunk := HUNK.match(line)):
            old, a, new, b, label = hunk.groups()
            if files[-1][1]:
                files[-1][1].append(("hunk", 0, label))
            rows, i = _hunk_rows(lines, i, int(old), int(new), int(a or 1), int(b or 1))
            files[-1][1].extend(rows)
        elif files:
            files[-1][1].append(("", 0, line))
        elif line:
            files.append((line, []))
    return files


def diff_lines(text: str, width: int) -> list[Line]:
    lines = []
    for name, rows in read_diff(text):
        added, removed = (sum(r[0] == kind for r in rows) for kind in ("add", "remove"))
        lines += wrap([("class:strong", name), ("class:added", f"  +{added}"), ("class:removed", f" -{removed}")],
                      width, [("class:accent", "✎ ")], [("", "  ")])
        digits = max([len(str(r[1])) for r in rows if r[1]], default=0)
        for kind, number, content in rows:
            if kind == "hunk":
                lines.append(Line([("class:dim", fit(" " * digits + f"  ⋯ {content}", width))], width))
                continue
            style = f"class:{kind}" if kind else ""
            gutter = f"{number or '':>{digits}} " if digits else ""
            mark = {"add": "+ ", "remove": "- "}.get(kind, "  ")
            for line in wrap([(style, content)], width, [(f"{style} class:number", gutter), (style, mark)],
                             [(style, " " * (len(gutter) + 2))]):
                used = sum(width_of(p[1]) for p in line.parts)
                lines.append(Line([*line.parts, (style, " " * (width - used))], line.lead, line.glue))
    return lines


# -- blocks ---------------------------------------------------------------

@dataclass(eq=False)
class Block:
    """One part of the conversation: what the user said, a reply, a run of tool steps, a diff..."""
    kind: str
    text: str = ""
    rows: list[str] = field(default_factory=list)  # tool steps
    open: bool = False  # show all of it
    entry: int = 0  # the first context entry it came from
    _made: tuple = ()
    side: bool = False  # not part of the response to a viewer

    def lines(self, width: int, toggle=None) -> list[Line]:
        key = (width, self.text, len(self.rows), self.open)
        if not self._made or self._made[0] != key:
            self._made = (key, getattr(self, f"_{self.kind}")(width))
        lines, hidden, at = self._made[1]
        if not hidden and not (self.open and at is not None):
            return lines
        label = "▾ Show less" if self.open else f"▸ {hidden} more {'steps' if self.kind == 'steps' else 'lines'}"
        button = Line([("", "  "), ("class:button", label, lambda: toggle(self))], 99)
        return [*lines[:at], button, *lines[at:]]

    def _cut(self, lines: list[Line], limit: int, *, tail: bool = False):
        """(lines, how many are hidden, where the button goes, or None if it all fits)"""
        if len(lines) <= limit + 2:
            return lines, 0, None
        at = 0 if tail else len(lines) if self.open else limit
        if self.open:
            return lines, 0, at
        return lines[-limit:] if tail else lines[:limit], len(lines) - limit, at

    def _user(self, width):
        bar = [("class:said class:accent", "▌ ")]
        lines = [Line([*line.parts, ("class:said", " " * (width - sum(width_of(p[1]) for p in line.parts)))],
                      line.lead, line.glue)
                 for line in wrap([("class:said", self.text)], width - 1, bar)]
        return lines, 0, None

    def _reply(self, width):
        return markdown(self.text, width), 0, None

    def _steps(self, width):
        lines = []
        for row in self.rows:
            deeper = row.startswith("  ")
            lines += wrap([("class:dim", row.strip())], width,
                          [("class:faint", "    " if deeper else "  › ")], [("", "    ")])
        return self._cut(lines, STEPS_SHOWN, tail=True)

    def _diff(self, width):
        return self._cut(diff_lines(self.text, width), DIFF_SHOWN)

    def _output(self, width):
        # The end counts, as in a terminal: that's where the result of a test run is.
        return self._cut(wrap([("class:output", self.text.rstrip("\n"))], width, [("class:line", "  │ ")]), OUTPUT_SHOWN, tail=True)

    def _info(self, width):
        return wrap([("class:info", self.text)], width, [("", "  ")]), 0, None

    def _ask(self, width):
        return wrap([("class:strong", self.text)], width, [("class:warn", "? ")], [("", "  ")]), 0, None

    def _warn(self, width):
        return wrap([("class:warn", self.text)], width, [("class:warn", "! ")], [("", "  ")]), 0, None

    def _note(self, width):
        return wrap([("class:faint", self.text)], width, [("", "  ")]), 0, None

    def _divider(self, width):
        label = f" {self.text} "
        side = max(2, (width - width_of(label)) // 2)
        return [Line([("class:line", "─" * side), ("class:dim", label), ("class:line", "─" * side)], 999)], 0, None


def plain_text(lines: list[Line], start: tuple[int, int], end: tuple[int, int]) -> str:
    """The text between two (line, character) points, as it was before wrapping."""
    start, end = sorted((start, end))
    out = []
    for number in range(start[0], min(end[0] + 1, len(lines))):
        line = lines[number]
        text = "".join(p[1] for p in line.parts)
        last = end[1] if number == end[0] else len(text)
        piece = text[max(line.lead, start[1] if number == start[0] else 0):last].rstrip()
        out.append(("" if number == start[0] else "\n" if line.glue is None else line.glue) + piece)
    return "".join(out).strip("\n")


def highlight(parts: list, start: int, end: int) -> list:
    """Mark the characters from start to end as selected."""
    out, at = [], 0
    for style, text, *rest in parts:
        a, b = (min(max(edge - at, 0), len(text)) for edge in (start, end))
        out += [(s, t, *rest) for s, t in ((style, text[:a]), (f"{style} class:marked", text[a:b]), (style, text[b:])) if t]
        at += len(text)
    return out


# -- saved conversations --------------------------------------------------

def step_of(call: dict) -> str:
    """One line about a tool call."""
    try:
        args = arguments(call)
    except ValueError:
        args = {}
    args = args if isinstance(args, dict) else {}
    name = call.get("name", "").rsplit(".", 1)[-1]
    path = args.get("path") or "."
    if name == "read":
        span = f":{args.get('start') or 1}-{args.get('end') or ''}" if args.get("start") or args.get("end") else ""
        return f"read {path}{span}"
    if name == "search":
        return (f"search {args['pattern']!r} in {path}" if args.get("pattern") else f"list {path}") + (
            f" ({args['glob']})" if args.get("glob") else "")
    if name == "run":
        return f"Run: {args.get('command', '')}"
    if name == "mcp":
        given = args.get("arguments")
        return f"{args.get('server', 'mcp')}: {args.get('tool') or 'tools'}" + (f" {json.dumps(given, ensure_ascii=False)}" if given else "")
    return f"noted: {args.get('note', '')}" if name == "note_failure" else name


def one_line(text: str, limit: int = 200) -> str:
    return " ".join(safe(text).split())[:limit]


def replay(events: list[dict]) -> list[Block]:
    """The conversation in a session's saved events, including parts since summarized."""
    blocks: list[Block] = []
    number = 0  # entry IDs, counted the way Context does
    calls = {}

    def step(text: str) -> None:
        if not blocks or blocks[-1].kind != "steps":
            blocks.append(Block("steps", entry=number))
        blocks[-1].rows.append(text)

    for event in events:
        kind = event.get("e")
        if kind == "rewind":
            blocks = [b for b in blocks if b.entry < event["id"]]
        elif kind == "reset":
            if blocks:
                blocks.append(Block("divider", "Summarized for xeode up to here", entry=number + 1))
            number += len(event["items"])
        elif kind == "add":
            for item in event["items"]:
                number += 1
                text = safe(text_of(item)).expandtabs(4)
                if item.get("type") == "custom_tool_call" and item.get("name") != "run":
                    calls[item.get("call_id")] = Block("diff", safe(split_ending(item.get("input", ""))[0]).expandtabs(4), entry=number)
                    blocks.append(calls[item.get("call_id")])
                elif item.get("type") in CALLS:
                    step(one_line(step_of(item)))
                elif item.get("type") in CALLS.values():
                    edit = calls.get(item.get("call_id"))
                    if edit in blocks and text.startswith("error:"):  # never applied, so don't show it as a change
                        blocks.remove(edit)
                        step(one_line(f"edit not made: {text.removeprefix('error:')}", 120))
                elif item.get("role") == "user" and typed(item):
                    blocks.append(Block("user", text.strip(), entry=number))
                elif item.get("role") == "user":
                    step(one_line(text.removeprefix(AUTO), 100))
                elif item.get("role") == "assistant" and text.strip():
                    blocks.append(Block("reply", text.strip(), entry=number))
            if event.get("closing"):
                blocks.append(Block("reply", safe(event["closing"]).strip(), entry=number))
    return blocks
