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
        self._rent = 0

    def reset(self, prefix: list[dict], items: list[dict]) -> None:
        self._rent = 0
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

    def sweep(self, pressure: bool, remaining: int) -> list[Entry]:
        """Charge one cached read per stale token. A rewritten suffix costs 19 extra
        reads per retained token at 20:1. Batch edits; don't rewrite on a short tail."""
        if remaining < 2 or self.cached == 0:
            return []
        entries = self.entries
        calls = {e.item.get("call_id"): e.item.get("name", "").rsplit(".", 1)[-1]
                 for e in entries if e.item.get("type") in CALLS}
        marked, recent, retained, saved = [], 0, 256, 0
        # The step limit isn't a forecast. Increase the horizon only as a session grows.
        horizon = min(remaining, 2 + len(self._measured) // 2)
        best, count = 0, 0
        previous_turn = any(e.turn for e in entries[self.cached:])
        for i in range(self.cached - 1, -1, -1):
            e = entries[i]
            item = e.item
            previous_turn |= bool(e.turn)
            if item.get("type") in CALLS.values():
                recent += 1
                if ((previous_turn or recent > 6) and not e.pinned and e.tokens >= 400 and isinstance(item.get("output"), str)
                        and calls.get(item.get("call_id")) in ("run", "read", "search")
                        and not item["output"].startswith(("error:", "exit ", "[archived "))):
                    marked.append(e)
                    saved += e.tokens - 50
                    retained += 50
                    # Evaluate each suffix separately: an older result may invalidate
                    # a large cached decision or patch that isn't worth rewriting.
                    price = retained * 19
                    gain = saved * horizon - price
                    if saved >= 2000 and (pressure or (gain > best and self._rent >= price)):
                        best, count = gain, len(marked)
                    continue
            retained += e.tokens
        if saved < 2000:
            self._rent = 0
            return []
        if count:
            return marked[:count][::-1]
        self._rent += saved
        return []

    def archive(self, cards: dict[str, str]) -> None:
        self._rent = 0
        for i, entry in enumerate(self.entries):
            if card := cards.get(str(entry.id)):
                entry.item = entry.item | {"output": card}
                entry.tokens = item_tokens(entry.item)
                self.cached = min(self.cached, i)
        self._measured = [m for m in self._measured if m[1] <= self.cached]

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
        self._rent = 0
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
        self._rent = 0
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
