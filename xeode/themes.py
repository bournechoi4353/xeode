"""Colours by role, as terminal style codes such as "1;36". Empty means no styling."""
from __future__ import annotations

import re
import tomllib

from .config import home

DEFAULT = {"accent": "1;36", "strong": "1", "code": "36", "dim": "2", "warn": "33",
           "add": "32", "remove": "31", "hunk": "36"}
THEMES = {
    "default": DEFAULT,
    "light": DEFAULT | {"accent": "1;34", "code": "35", "dim": "38;5;242", "warn": "38;5;130", "hunk": "34"},
    "colorblind": DEFAULT | {"add": "38;5;33", "remove": "38;5;208", "warn": "1;33"},
    "mono": DEFAULT | {"accent": "1", "code": "4", "warn": "1", "add": "1", "remove": "2", "hunk": "4"},
}


def load(name: str) -> dict[str, str]:
    """A built-in theme, or ~/.xeode/themes/NAME.toml with any of the same roles."""
    if name in THEMES:
        return THEMES[name]
    if name not in names():
        raise ValueError(f"No theme called {name}. Choose from {', '.join(names())}.")
    try:
        custom = tomllib.loads((home() / "themes" / f"{name}.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ValueError(f"Couldn't read theme {name}: {e}") from None
    for role, code in custom.items():
        if role not in DEFAULT or not re.fullmatch(r"(\d+(;\d+)*)?", str(code)):
            raise ValueError(f"Theme {name}: {role} = {code!r} isn't valid. Roles are {', '.join(DEFAULT)}; "
                             'values look like "1;36".')
    return DEFAULT | {role: str(code) for role, code in custom.items()}


def names() -> list[str]:
    return [*THEMES, *sorted(p.stem for p in (home() / "themes").glob("*.toml") if p.stem not in THEMES)]
