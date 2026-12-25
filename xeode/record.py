"""A short record of a session, made by code instead of the model.

After a break the cache is gone, so all history would be sent again at the full rate. Changing it costs nothing at
that moment, and the bulk of it (files read, output, code written) is on disk anyway."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .context import CALLS, Entry, arguments, text_of, typed
from .output import estimate, preview
from .patch import split_ending

START = "Notes from earlier in this session (full conversation: @log)."
HANDLED = "Those messages were already handled. Wait for the next one."
PINNED = "Pinned by the user, word for word:"
OLDER = "(Earlier messages are only in @log.)"
USER, REPLY = 1_000, 300  # tokens kept of each message
COMMANDS = 5  # kept per message, newest


@dataclass
class Turn:
    user: str
    read: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)
    reply: str = ""

    def __str__(self) -> str:
        rows = [("User", self.user), ("Read", ", ".join(self.read)), ("Changed", "; ".join(self.changed)),
                ("Ran", "; ".join(self.ran[-COMMANDS:])), ("You", self.reply)]
        return "\n".join(f"{name}: {text}" for name, text in rows if text)

    def add(self, call: dict, output: str) -> None:
        """Note what a tool call did."""
        if call["name"] == "patch":
            passed = False
            if done := re.match(r"applied: (.+)", output):
                self.changed.append(done[1])
                if ran := re.search(r"^\$ (.+)\n(exit -?\d+(?:, but tests failed)?)?", output, re.M):
                    passed = ran[2] == "exit 0"
                    self.ran.append(_command(ran[1], ran[2]))
            if passed and (closing := split_ending(text_of(call))[2]):
                self.reply = _cut(closing, REPLY)
            return
        try:
            args = arguments(call)
        except ValueError:
            return
        if not isinstance(args, dict):
            return
        if call["name"] == "run":
            status = re.match(r"exit \S+", output)
            self.ran.append(_command(str(args.get("command", "")), status[0] if status else "exit 0"))
        elif call["name"] == "read" and not output.startswith("error") and (path := str(args.get("path", ""))) not in self.read:
            self.read.append(path)
        elif call["name"] == "mcp" and args.get("tool") and "arguments" in args:
            self.ran.append(_command(f"{args.get('server')}: {args['tool']} {json.dumps(args['arguments'], ensure_ascii=False)}", "failed" if output.startswith("error") else "done"))


def _cut(text: str, tokens: int) -> str:
    return preview(text.strip(), tokens)[0]


def _command(command: str, status: str | None) -> str:
    return f"{' '.join(command.split())[:120]} -> {status or 'failed'}"


def make(entries: list[Entry], limit: int) -> str:
    """Every message and what was done for it. If that's too long, the oldest are left to the log."""
    outputs = {e.item.get("call_id"): text_of(e.item) for e in entries if e.item.get("type") in CALLS.values()}
    always: list[str] = []  # summaries by the model and pinned text from earlier notes
    turns: list[str | Turn] = []
    for entry in entries:
        item, text = entry.item, text_of(entry.item)
        if item.get("role") == "user" and typed(item):
            if text.startswith(START):  # from an earlier break or summary
                old = text.removeprefix(START).strip().removesuffix(HANDLED).strip()
                for part in re.split(rf"\n\n(?=User: |{PINNED})", old):
                    (turns if part.startswith("User: ") else always).append(part)
            else:
                turns.append(Turn(_cut(text, USER)))
        elif turns and isinstance(turns[-1], Turn):
            if item.get("role") == "assistant":
                turns[-1].reply = _cut(text, REPLY)
            elif item.get("type") in CALLS:
                turns[-1].add(item, outputs.get(item["call_id"], ""))
    kept: list[str] = []
    for block in map(str, reversed(turns)):
        limit -= estimate(block)
        if limit < 0 and kept:
            always.append(OLDER)
            break
        kept.append(block)
    return "\n\n".join([*dict.fromkeys(always), *reversed(kept)])
