"""Colours by role, as terminal style codes such as "1;36". Empty means no styling."""
from __future__ import annotations

import os
import re
import tomllib

from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.styles import Style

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
        custom = tomllib.loads((home() / "themes" / f"{name}.toml").read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ValueError(f"Couldn't read theme {name}: {e}") from None
    for role, code in custom.items():
        if role not in DEFAULT or not re.fullmatch(r"(\d+(;\d+)*)?", str(code)):
            raise ValueError(f"Theme {name}: {role} = {code!r} isn't valid. Roles are {', '.join(DEFAULT)}; "
                             'values look like "1;36".')
    return DEFAULT | {role: str(code) for role, code in custom.items()}


# The full-screen view paints its own background, so it looks the same in any terminal.
DARK = {"ground": "bg:#121218 #dcdce6", "side": "bg:#1c1c24", "raised": "bg:#26262f", "here": "bg:#30303c bold",
        "picked": "bg:#4a4580 #ffffff", "hover": "bg:#26262f", "choice": "bg:#3a3a48", "chosen": "bg:#8787f8 #121218 bold",
        "marked": "bg:#4a4580 #ffffff", "line": "#3c3c4a", "edge": "#6c68a8", "thumb": "#4c4c5c",
        "faint": "#7a7a8e", "dim": "#9c9cb0", "accent": "#b8a8f8", "heading": "bold #c8bcff", "strong": "bold",
        "code": "#a8b8ff", "link": "underline #a8b8ff", "button": "#a8b8ff", "block": "bg:#1c1c24", "output": "#b4b4c4",
        "said": "bg:#26262f", "warn": "#e8c07a", "added": "#87d7a0", "removed": "#ff9c9c", "hunk": "#8787f8",
        "add": "bg:#15301f #b4ecc4", "remove": "bg:#3c1a20 #ffc4c4", "number": "#6c6c80"}
LIGHT = DARK | {"ground": "bg:#fcfcfe #23232d", "side": "bg:#eeeef4", "raised": "bg:#e6e6ef", "here": "bg:#d8d8e8 bold",
                "picked": "bg:#5a4fd0 #ffffff", "hover": "bg:#e4e4ee", "choice": "bg:#d4d4e2", "chosen": "bg:#5a4fd0 #ffffff bold",
                "marked": "bg:#c4bcff #000000", "line": "#c8c8d6", "edge": "#8c84d8", "thumb": "#b0b0c4",
                "faint": "#77778a", "dim": "#5c5c6e", "accent": "#5a3fd0", "heading": "bold #4a30b8", "code": "#3a4cc0",
                "link": "underline #3a4cc0", "button": "#3a4cc0", "block": "bg:#eeeef4", "output": "#44444f",
                "said": "bg:#e6e6ef", "warn": "#8a5a00", "added": "#1a7038", "removed": "#b02030", "hunk": "#5a4fd0",
                "add": "bg:#dcf4e2 #14502a", "remove": "bg:#fbe0e2 #7c1420", "number": "#8c8c9c"}
MONO = DARK | {"ground": "bg:#121212 #dadada", "side": "bg:#1c1c1c", "raised": "bg:#262626", "here": "bg:#303030 bold",
               "picked": "reverse", "hover": "bg:#262626", "choice": "bg:#3a3a3a", "chosen": "reverse bold",
               "marked": "reverse", "line": "#444444", "edge": "#808080", "thumb": "#585858", "faint": "#808080",
               "dim": "#a0a0a0", "accent": "bold", "heading": "bold", "code": "underline", "link": "underline",
               "button": "underline", "block": "bg:#1c1c1c", "output": "", "said": "bg:#262626", "warn": "bold",
               "added": "bold", "removed": "", "hunk": "", "add": "bold bg:#262626", "remove": "#a0a0a0", "number": "#808080"}


def screen(name: str) -> Style:
    """Styles for the full-screen view. Roles a theme changes are changed here too."""
    if os.environ.get("NO_COLOR"):
        name = "mono"
    base = {"light": LIGHT, "mono": MONO}.get(name, DARK)
    roles = {}
    if name not in ("default", "light", "mono"):
        for role, code in load(name).items():
            if code != DEFAULT[role]:
                style = to_formatted_text(ANSI(f"\x1b[{code}mx"))[0][0]
                roles |= {role: style} | ({{"add": "added", "remove": "removed"}[role]: style}
                                          if role in ("add", "remove") else {})
    return Style.from_dict(base | roles)


def names() -> list[str]:
    return [*THEMES, *sorted(p.stem for p in (home() / "themes").glob("*.toml") if p.stem not in THEMES)]
