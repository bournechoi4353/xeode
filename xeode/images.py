"""Pictures sent to the model: shrunk first, because their cost grows with their size."""
from __future__ import annotations

import base64
import math
import re
import struct
import subprocess
import sys
from pathlib import Path

KINDS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".gif": "gif"}
MAX_IMAGE = 20_000_000
IMAGE_TOKENS = 1_300  # about the most a 1024px image costs; the API's count replaces it
MOST_TOKENS = 36_000  # the API takes no picture that costs more


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in KINDS


def load(path: Path, limit: int, tmp: Path) -> dict:
    """The part of a message that holds a picture, at most `limit` pixels a side."""
    if path.stat().st_size > MAX_IMAGE:
        raise ValueError("the image is over 20 MB")
    kind = KINDS[path.suffix.lower()]
    if size(path) > limit:
        kind = "jpeg" if kind == "jpeg" else "png"
        tmp.mkdir(exist_ok=True, mode=0o700)
        small = tmp / f"image.{kind}"
        done = subprocess.run(["/usr/bin/sips", "-s", "format", kind, "-Z", str(limit), str(path), "--out", str(small)],
                              capture_output=True)
        if done.returncode == 0 and small.exists():
            path = small
    data = base64.b64encode(path.read_bytes()).decode()
    return {"type": "input_image", "image_url": f"data:image/{kind};base64,{data}", "detail": "auto"}


def size(path: Path) -> int:
    """The longer side in pixels, or 0 where there is nothing to measure it with."""
    if sys.platform != "darwin":
        return 0
    out = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                         capture_output=True, text=True).stdout
    return max((int(n) for n in re.findall(r"pixel(?:Width|Height): (\d+)", out)), default=0)


def tokens(part: dict) -> int:
    """An estimate. Measured December 2026: a 512px picture costs about 310, 1.2 for each 32px square."""
    head, _, data = part.get("image_url", "").partition(";base64,")
    if head == "data:image/png":
        try:
            width, height = struct.unpack(">II", base64.b64decode(data[:44])[16:24])
            return min(math.ceil(width / 32) * math.ceil(height / 32) * 6 // 5, MOST_TOKENS)
        except (ValueError, struct.error):
            pass
    return IMAGE_TOKENS
