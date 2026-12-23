"""How parts, joints and values are called. ChatGPT may write "L bracket" in one place and l_bracket in the next, and means the same."""
from __future__ import annotations

import re

ID = re.compile(r"[a-z][a-z0-9_]{0,39}")  # of a part


def plain(name: str) -> str:
    """A name as it is kept: "L bracket" becomes l_bracket."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
