"""The user's own slash commands: Markdown prompts in .xeode/commands or ~/.xeode/commands."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from .config import WINDOWS, home

MAX_SIZE = 50_000


@dataclass
class Command:
    about: str
    body: str

    def fill(self, arguments: str) -> str:
        """Put arguments in place of $ARGUMENTS and $1 to $9, or at the end if there are no placeholders."""
        try:
            words = shlex.split(arguments.replace("\\", "\\\\") if WINDOWS else arguments)  # there it is part of a path
        except ValueError:
            words = arguments.split()

        def value(match):
            if match[1] == "ARGUMENTS":
                return arguments
            return words[int(match[1]) - 1] if int(match[1]) <= len(words) else ""
        text, used = re.subn(r"\$(ARGUMENTS\b|[1-9](?!\d))", value, self.body)
        return text if used or not arguments else f"{text}\n\n{arguments}"


def load(root: Path) -> dict[str, Command]:
    """Project commands win over personal ones with the same name."""
    found = {}
    for base, where in ((home() / "commands", "yours"), (root / ".xeode" / "commands", "project")):
        for path in sorted(base.glob("*.md")):
            # A link in a cloned repo mustn't be able to send some other file.
            if not re.fullmatch(r"[\w-]+", path.stem) or base.resolve() not in path.resolve().parents:
                continue
            try:
                if path.stat().st_size > MAX_SIZE:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            about = ""
            if header := re.match(r"---\n(.*?)\n---\n", text, re.S):
                text = text[header.end():]
                if line := re.search(r"^description:\s*(.+)$", header[1], re.M):
                    about = line[1].strip(" \"'")
            if text := text.strip():
                found[path.stem] = Command(f"{about or ' '.join(text.split())[:50]} ({where})", text)
    return found
