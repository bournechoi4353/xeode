"""@file, @file#20-45 and @picture.png in a message: attach them so the model needn't search."""
from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from pathlib import Path

from .context import AUTO, message
from .tools import Toolbox, ToolError

MENTION = re.compile(r'(?<![\w`@/.])@(?:"([^"\n]+)"(?:#(\d+)(?:-(\d+))?)?|([^\s"`,]+))')
RANGE = re.compile(r"(.+?)#(\d+)(?:-(\d+))?$")
IMAGES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".gif": "gif"}
MAX_IMAGE = 20_000_000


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
                item = (name, int(first or 1), int(last or first) if first else None)
                if item not in found:
                    found.append(item)
                break
    return found


def attach(text: str, tools: Toolbox) -> list[dict]:
    """The extra message to send for a message's mentions, if there are any."""
    texts, images = [], []
    for name, start, end in find(text, tools):
        try:
            if Path(name).suffix.lower() in IMAGES:
                images.append(image(name, tools))
                texts.append(f"{name} is the attached image.")
            else:
                texts.append(tools.read(name, start, end))
        except (ToolError, OSError) as e:
            tools.ui.warn(f"Couldn't attach {name}: {e}")
    if not texts:
        return []
    item = message("user", f"{AUTO} Files the user mentioned:\n" + "\n\n".join(texts))
    item["content"] += images
    return [item]


def image(name: str, tools: Toolbox) -> dict:
    path = tools._readable(name)
    if path.stat().st_size > MAX_IMAGE:
        raise ToolError("the image is over 20 MB")
    kind = IMAGES[Path(name).suffix.lower()]
    limit = tools.config.image_pixels
    if sys.platform == "darwin" and max(_size(path), default=0) > limit:
        kind = "jpeg" if kind == "jpeg" else "png"
        small = tools.session.tmp / f"image.{kind}"
        done = subprocess.run(["/usr/bin/sips", "-s", "format", kind, "-Z", str(limit), str(path), "--out", str(small)],
                              capture_output=True)
        if done.returncode == 0 and small.exists():
            path = small
    tools.ui.activity(f"attached {name}")
    data = base64.b64encode(path.read_bytes()).decode()
    return {"type": "input_image", "image_url": f"data:image/{kind};base64,{data}", "detail": "auto"}


def _size(path: Path) -> list[int]:
    out = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                         capture_output=True, text=True).stdout
    return [int(n) for n in re.findall(r"pixel(?:Width|Height): (\d+)", out)]
