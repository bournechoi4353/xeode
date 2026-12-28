"""Token accounting. Counts come from the API; nothing here is an estimate of plan allowance."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass

from .config import home

USAGE_URL = "https://chatgpt.com/settings/usage"


@dataclass
class Usage:
    input: int = 0  # includes cached and cache_write
    cached: int = 0
    cache_write: int = 0
    output: int = 0  # includes reasoning
    reasoning: int = 0
    requests: int = 0

    @classmethod
    def from_response(cls, raw: dict | None) -> "Usage":
        raw = raw or {}
        inp = raw.get("input_tokens_details") or {}
        out = raw.get("output_tokens_details") or {}
        return cls(raw.get("input_tokens") or 0, inp.get("cached_tokens") or 0,
                   inp.get("cache_write_tokens") or 0, raw.get("output_tokens") or 0,
                   out.get("reasoning_tokens") or 0, 1)

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(*(a + b for a, b in zip(asdict(self).values(), asdict(other).values())))

    @property
    def fresh(self) -> int:
        """Input that wasn't served from cache, plus output. Budgets use this."""
        return self.input - self.cached + self.output

    def line(self) -> str:
        percent = f" ({self.cached * 100 // self.input}%)" if self.input else ""
        return (f"input {self.input:,}, cached {self.cached:,}{percent}, "
                f"output {self.output:,}, reasoning {self.reasoning:,}")


def log(usage: Usage, *, session: str, project: str, model: str, kind: str, turn: int = 0,
        effort: str = "", phase: str = "", tool_tokens: int = 0) -> None:
    entry = {"ts": round(time.time()), "session": session, "project": project,
             "model": model, "kind": kind, "turn": turn, "effort": effort,
             "phase": phase, "estimated_tool_tokens": tool_tokens} | asdict(usage)
    fd = os.open(home() / "usage.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(entry) + "\n")


def read(**match) -> list[dict]:
    try:
        lines = (home() / "usage.jsonl").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue  # a write was cut short
        if all(entry.get(k) == v for k, v in match.items()):
            entries.append(entry)
    return entries


def total(entries: list[dict]) -> Usage:
    names = Usage.__dataclass_fields__
    return sum((Usage(**{k: e.get(k, 0) for k in names}) for e in entries), Usage())
