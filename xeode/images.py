"""Pictures sent to the model: shrunk first, because their cost grows with their size."""
from __future__ import annotations

import base64
import math
import re
import struct
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

KINDS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".gif": "gif"}
MAX_IMAGE = 20_000_000
IMAGE_TOKENS = 1_300  # about the most a 1024px image costs; the API's count replaces it
MOST_TOKENS = 36_000  # the API takes no picture that costs more


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in KINDS


def load(path: Path, limit: int) -> dict:
    """The part of a message that holds a picture, at most `limit` pixels a side."""
    if path.stat().st_size > MAX_IMAGE:
        raise ValueError("the image is over 20 MB")
    kind = KINDS[path.suffix.lower()]
    with tempfile.TemporaryDirectory(prefix="xeode-") as folder:  # not one where commands can write: the tool would follow a link that they left there
        if size(path) > limit:
            kind = "jpeg" if kind == "jpeg" else "png"
            small = Path(folder) / f"image.{kind}"
            if _shrink(path, kind, limit, small):
                path = small
        data = base64.b64encode(path.read_bytes()).decode()
    return {"type": "input_image", "image_url": f"data:image/{kind};base64,{data}", "detail": "auto"}


def _shrink(path: Path, kind: str, limit: int, small: Path) -> bool:
    """Save a picture with at most `limit` pixels a side. Returns whether it worked."""
    if sys.platform == "darwin":
        done = subprocess.run(["/usr/bin/sips", "-s", "format", kind, "-Z", str(limit), str(path), "--out", str(small)], capture_output=True)
        return done.returncode == 0 and small.exists()
    from PIL import Image, ImageOps  # macOS brings its own tool, which is quicker to start
    with suppress(OSError, ValueError, Image.DecompressionBombError), Image.open(path) as picture:
        turned = ImageOps.exif_transpose(picture)  # as a phone was held
        turned.thumbnail((limit, limit))
        turned.convert("RGB" if kind == "jpeg" else "RGBA").save(small, kind)
        return True
    return False


def size(path: Path) -> int:
    """The longer side in pixels, or 0 if that can't be told."""
    if sys.platform == "darwin":
        out = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                             capture_output=True, encoding="utf-8", errors="replace").stdout
        return max((int(n) for n in re.findall(r"pixel(?:Width|Height): (\d+)", out)), default=0)
    from PIL import Image
    with suppress(OSError, ValueError, Image.DecompressionBombError), Image.open(path) as picture:
        return max(picture.size)
    return 0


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
