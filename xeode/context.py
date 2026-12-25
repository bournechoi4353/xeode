"""What the model sees: a fixed prefix plus an append-only list of items."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from . import images
from .output import estimate

CALLS = {"function_call": "function_call_output", "custom_tool_call": "custom_tool_call_output"}
DROPPED = "[removed by the user to save space]"
OPTIONS = re.compile(r"#((?:[ ,]*\b(?:network|timeout) ?[=:] ?\w+)+)[ ,]*(?:\n|\Z)")  # above a command that comes as plain text
AUTO = "[added by xeode, not typed by the user]"  # starts user-role text such as attached files


def message(role: str, text: str) -> dict:
    kind = "output_text" if role == "assistant" else "input_text"
    return {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}


def text_of(item: dict) -> str:
    kind = item.get("type")
    if kind == "message":
        content = item.get("content") or ""
        return content if isinstance(content, str) else "".join(p.get("text", "") for p in content)
    if kind == "function_call":
        return f"{item['name']} {item.get('arguments', '')}"
    if kind == "custom_tool_call":
        return f"{item['name']}\n{item.get('input', '')}"
    if kind in CALLS.values():
        output = item.get("output") or ""
        return output if isinstance(output, str) else "".join(p.get("text", "") for p in output)
    return ""


def arguments(call: dict) -> dict:
    """What a call asks for. Commands from small models are plain text, with the settings in a first line such as "# network=true timeout=600"."""
    if call.get("type") != "custom_tool_call":
        return json.loads(call.get("arguments") or "{}")
    text, found = (call.get("input") or "").strip("\n"), {}
    if text.startswith('{"command"'):  # the other form, all the same
        return json.loads(text)
    while given := OPTIONS.match(text):
        found |= {name: value for name, value in re.findall(r"(network|timeout) ?[=:] ?(\w+)", given[1])}
        text = text[given.end():]
    return {"command": text, "network": found.get("network", "").lower() in ("true", "yes", "1"), "timeout": int(found.get("timeout", "0").rstrip("s"))}


def pictures(item: dict) -> list[dict]:
    content = item.get("output") if item.get("type") in CALLS.values() else item.get("content")
    return [p for p in content if p.get("type") == "input_image"] if isinstance(content, list) else []


def item_tokens(item: dict) -> int:
    if item.get("type") == "additional_tools":
        return estimate(json.dumps(item["tools"]))
    return estimate(text_of(item)) + 4 + sum(map(images.tokens, pictures(item)))


def typed(item: dict) -> bool:
    """Whether this is something the user typed, rather than text xeode added."""
    return item.get("role") == "user" and not text_of(item).startswith(AUTO)


@dataclass
class Entry:
    id: int
    item: dict
    tokens: int
    pinned: bool = False
    turn: int = 0  # set on the message that starts a turn

    @property
    def section(self) -> str:
        kind = self.item.get("type")
        if kind == "message":
            if self.item["role"] == "user" and not typed(self.item):
                return "attached"
            return {"user": "your messages", "assistant": "replies"}.get(self.item["role"], "rules and project notes")
        if kind == "additional_tools":
            return "tool definitions"
        if kind in CALLS:
            return "tool calls"
        return "tool results" if kind in CALLS.values() else "reasoning"

    @property
    def label(self) -> str:
        return " ".join(text_of(self.item).removeprefix(AUTO).split())[:90] or self.item.get("type", "")


class Context:
    def __init__(self) -> None:
        self.prefix: list[dict] = []
        self.entries: list[Entry] = []
        self._next = 1
        self._measured: list[tuple[int, int]] = []  # (tokens, number of entries counted), oldest first
        self.cached = 0  # leading entries the API has probably cached; 0 also means the prefix isn't

    def reset(self, prefix: list[dict], items: list[dict]) -> None:
        self.prefix, self.entries, self._measured, self.cached = prefix, [], [], 0
        self.add(items)

    def add(self, items: list[dict], reasoning_tokens: int = 0, turn: int = 0) -> list[Entry]:
        """`turn` is for the first item: what follows it was attached to it."""
        count = len(self.entries)
        for item in items:
            tokens = reasoning_tokens if item.get("type") == "reasoning" else item_tokens(item)
            if item.get("type") == "reasoning":
                reasoning_tokens = 0  # the API gives one total per reply
            self.entries.append(Entry(self._next, item, tokens, turn=turn))
            self._next, turn = self._next + 1, 0
        return self.entries[count:]

    def measured(self, tokens: int) -> None:
        """Record the real size, as reported by the API for everything up to now."""
        self.cached = len(self.entries)
        self._measured.append((tokens, self.cached))

    def items(self) -> list[dict]:
        return self.prefix + [e.item for e in self.entries]

    def prefix_tokens(self) -> int:
        return sum(estimate(text_of(i)) + 4 for i in self.prefix)

    def tokens(self, tools: list[dict]) -> int:
        if self._measured:
            base, count = self._measured[-1]
            return base + sum(e.tokens for e in self.entries[count:])
        return self.prefix_tokens() + estimate(json.dumps(tools)) + sum(e.tokens for e in self.entries)

    def find(self, entry_id: int) -> Entry | None:
        return next((e for e in self.entries if e.id == entry_id), None)

    def drop(self, entry: Entry) -> None:
        """Blank an item's text but keep its place, so call/result pairs stay valid."""
        item = dict(entry.item)
        if item.get("type") in CALLS.values():
            item["output"] = DROPPED
        elif item.get("type") == "message" and item["role"] == "user":
            item = message("user", DROPPED)
        else:
            raise ValueError("Only tool results and your messages can be dropped.")
        entry.item, entry.tokens, entry.pinned = item, estimate(DROPPED), False
        self._measured, self.cached = [], min(self.cached, self.entries.index(entry))

    def rewind(self, entry: Entry) -> None:
        """Forget this entry and everything after it. What stays is unchanged, so it stays cached."""
        index = self.entries.index(entry)
        del self.entries[index:]
        self._measured = [m for m in self._measured if m[1] <= index]
        self.cached = min(self.cached, index)

    def uncached(self, tools: list[dict]) -> int:
        """Tokens the next request will probably send at the full rate."""
        return sum(e.tokens for e in self.entries[self.cached:]) if self.cached else self.tokens(tools)

    def unanswered(self) -> list[dict]:
        done = {e.item.get("call_id") for e in self.entries if e.item.get("type") in CALLS.values()}
        return [e.item for e in self.entries if e.item.get("type") in CALLS and e.item["call_id"] not in done]


def result(call: dict, output: str, shown: list[dict] = ()) -> dict:
    """What a tool call returned. `shown` holds pictures to go with the text."""
    if shown:
        output = [{"type": "input_text", "text": output}, *shown]
    return {"type": CALLS[call["type"]], "call_id": call["call_id"], "output": output}
