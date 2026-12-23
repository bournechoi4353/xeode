"""tabs/build.json: what a builder has to know beside the order, which is worked out from the shapes. Everything in it can be left out.

    tools     what it takes: ["hex keys 2.5 and 3 mm", "a vice"]
    first     what to do before the first step
    notes     what to know when a part goes in: {"nose": "Press it by its outer ring."}
    last      what to do and to check at the end"""
from __future__ import annotations

import json

from .errors import ProjectError
from .files import read_text
from .names import plain

FORM = {"tools": [], "first": "", "notes": {}, "last": ""}
GOOD = {"tools": lambda v: isinstance(v, list) and all(isinstance(t, str) for t in v), "first": lambda v: isinstance(v, str), "last": lambda v: isinstance(v, str),
        "notes": lambda v: isinstance(v, dict) and all(isinstance(t, str) for t in v.values())}
SHAPE = {"tools": 'a list such as ["a vice"]', "first": "text", "last": "text", "notes": 'parts with a text each, such as {"nose": "Press it by its outer ring."}'}


def read(project, report: dict) -> dict:
    """The file as it was written, checked against the design."""
    try:
        found = json.loads(read_text(project.root / "tabs" / "build.json"))
    except FileNotFoundError:
        found = {}
    except (OSError, ValueError) as e:
        raise ProjectError(f"tabs/build.json isn't valid JSON: {e}") from None
    if not isinstance(found, dict):
        raise ProjectError("tabs/build.json should be an object, like {}")
    if lost := sorted(set(found) - set(FORM)):
        raise ProjectError(f"tabs/build.json: there is no {lost[0]!r}; it can have {', '.join(FORM)}")
    for name, value in found.items():
        if not GOOD[name](value):
            raise ProjectError(f"tabs/build.json: {name} should be {SHAPE[name]}")
    said = FORM | found
    said["notes"] = {plain(id): text for id, text in said["notes"].items()}
    if lost := sorted(set(said["notes"]) - {p["id"] for p in report["parts"]}):
        raise ProjectError(f"tabs/build.json: no part called {lost[0]}")
    return said


def rows(steps: list[dict]) -> list[str]:
    """The steps as text, and what is wrong with them."""
    wrong = [id for step in steps for id in step["wrong"]]
    return [f"goes together in {len(steps)} steps" if steps else "one part, so there is nothing to put together",
            *(f"  {step['n']}{' on the bench' * step['bench']}: {' '.join(step['say'])}".replace("`", "") for step in steps),
            *([f"CHECK {', '.join(dict.fromkeys(wrong))}: no clear way to {'its' if len(set(wrong)) == 1 else 'their'} place; see the steps. A part that can't get in is a fault of the design, unless it bends, tilts, or a key or a clip goes in after it"] if wrong else [])]
