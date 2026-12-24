"""@file, @file#20-45 and @picture.png in a message: attach them so the model needn't search."""
from __future__ import annotations

import os
import re

from .config import WINDOWS
from .context import AUTO, message
from .images import is_image
from .tools import Toolbox, ToolError

MENTION = re.compile(r'(?<![\w`@/.])@(?:"([^"\n]+)"(?:#(\d+)(?:-(\d+))?)?|([^\s"`,]+))')
RANGE = re.compile(r"(.+?)#(\d+)(?:-(\d+))?$")


def find(text: str, tools: Toolbox) -> list[tuple[str, int, int | None]]:
    """(path, first line, last line) for each mention that names something real."""
    found = []
    for quoted, first, last, bare in MENTION.findall(text):
        for name in (quoted,) if quoted else (bare, bare.rstrip(".;:!?)]}>'")):
            if not quoted and (match := RANGE.match(name)):
                name, first, last = match.groups()
            real = tools.session.resolve(f"@{name}")
            if real or (tools.root / os.path.expanduser(name)).exists():
                name = f"@{name}" if real else name
                item = (name.replace("\\", "/") if WINDOWS else name, int(first or 1), int(last or first) if first else None)
                if item not in found:
                    found.append(item)
                break
    return found


def attach(text: str, tools: Toolbox) -> list[dict]:
    """The extra message to send for a message's mentions, if there are any."""
    texts, images = [], []
    for name, start, end in find(text, tools):
        try:
            if is_image(name):
                images.append(tools.picture(name))
                texts.append(f"{name} is the attached image.")
            else:
                texts.append(tools.read(name, start, end))
        except (ToolError, OSError, ValueError) as e:
            tools.ui.warn(f"Couldn't attach {name}: {e}")
    if not texts:
        return []
    item = message("user", f"{AUTO} Files the user mentioned:\n" + "\n\n".join(texts))
    item["content"] += images
    return [item]
