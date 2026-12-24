"""Counts how many tokens each command's output costs the model that reads it."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .files import here, read_text

# Splits text the way OpenAI's o200k tokenizer does before it merges letters: words with their space, numbers in
# threes, runs of symbols, and line breaks. Longer words are then counted by length.
PIECES = re.compile(r" ?[A-Za-z]+(?:'[a-z]+)?|\d{1,3}| ?[^\sA-Za-z\d]+[\r\n]*|\s*[\r\n]+|\s+")


def count(text: str) -> int:
    total = 0
    for piece in PIECES.findall(text):
        word = piece.strip()
        if word.isalpha() and word.isascii():
            total += 1 if len(word) <= 7 else 1 + (len(word) - 3) // 6
        elif word and not word.isalnum():
            total += max(1, (len(word) + 1) // 2) if word.isascii() else len(word.encode()) // 2 + 1
        else:
            total += 1
    return total


def log(cache: Path, command: str, text: str) -> None:
    if not cache.is_dir():
        return
    try:
        with open(cache / "stats.jsonl", "a", encoding="utf-8", opener=here) as f:
            f.write(json.dumps({"t": int(time.time()), "command": command, "tokens": count(text)}) + "\n")
    except OSError:
        pass  # counting must never stop a command


def table(cache: Path) -> str:
    seen: dict[str, list[int]] = {}
    try:
        rows = read_text(cache / "stats.jsonl").splitlines()
    except OSError:
        rows = []
    for row in rows:
        try:
            item = json.loads(row)
            seen.setdefault(item["command"], []).append(int(item["tokens"]))
        except (ValueError, KeyError, TypeError):
            continue
    if not seen:
        return "nothing counted yet"
    lines = [f"{'command':<10}{'runs':>6}{'average':>9}{'most':>7}{'total':>8}"]
    lines += [f"{name:<10}{len(n):>6}{sum(n) / len(n):>9.0f}{max(n):>7}{sum(n):>8}" for name, n in sorted(seen.items(), key=lambda i: -sum(i[1]))]
    return "\n".join(lines) + "\nEstimated tokens of output. A picture adds about 1,230 at 1024 px, and 310 at 512 px."
