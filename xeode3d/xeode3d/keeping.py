"""What the last build worked out, kept so that the next one does it again only for what changed."""
from __future__ import annotations

import functools
import hashlib
import inspect
import json
import shutil
from pathlib import Path

from .files import read_json


def _name(key) -> str:
    return hashlib.sha256(repr(key).encode()).hexdigest()[:24]


class Kept:
    """old: the folder of the last good build, or None. new: the folder of this one. mark: changes when xeode3d does, since
    it could then answer in another way. What this build doesn't ask for is forgotten."""

    def __init__(self, old: Path | None, new: Path, mark: str):
        self.old, self.new, self.mark, self.now = old, new, mark, {}
        found = read_json(old / "kept.json", {}) if old else {}
        self.before = found.get("values", {}) if found.get("mark") == mark else {}

    def value(self, *key, make):
        """What make() gives, which JSON can hold and which depends on nothing but the key."""
        name = _name(key)
        if name not in self.now:
            self.now[name] = self.before[name] if name in self.before else make()
        return self.now[name]

    def files(self, makes: dict, *key) -> None:
        """Write files of the build that belong together: all of them from the last build, or all new.
        makes: what gives the bytes of each, by its name. They depend on nothing but the key."""
        mark = _name(("files", *makes, *key))
        old = mark in self.before and all((self.old / name).exists() for name in makes)
        for name, make in makes.items():
            if old:
                shutil.copyfile(self.old / name, self.new / name)
            else:
                (self.new / name).write_bytes(make())
        self.now[mark] = 1

    def shape(self, *key, make):
        """The shape that make() gives. It always comes from its file, so that it is the same in the first build as in the next."""
        from .shapes import Shape, as_part, pack, unpack
        name = f"shapes/{_name((self.mark, *key))}"
        file, old = self.new / name, self.old and self.old / name
        if not file.exists():
            file.parent.mkdir(exist_ok=True)
            if old and old.exists():
                shutil.copyfile(old, file)
            else:
                made = make()
                head = json.dumps([made.anchors, made.meta]).encode()
                file.write_bytes(len(head).to_bytes(4, "little") + head + pack(made.raw))
        data = file.read_bytes()
        end = 4 + int.from_bytes(data[:4], "little")
        anchors, meta = json.loads(data[4:end])
        return Shape(as_part(unpack(data[end:])), {name: tuple(at) for name, at in anchors.items()}, meta)

    def close(self) -> None:
        (self.new / "kept.json").write_text(json.dumps({"mark": self.mark, "values": self.now}), encoding="utf-8")


def lasting(make):
    """For a slow function that makes a shape from nothing but its arguments and the fits of the design."""
    @functools.wraps(make)
    def new(*args, **kwargs):
        from . import design
        from .hardware import fit
        kept = design.current.kept
        try:
            given = inspect.signature(make).bind(*args, **kwargs)
        except TypeError:
            kept = None  # the function itself says what is wrong
        if not kept:
            return make(*args, **kwargs)
        given.apply_defaults()
        return kept.shape(make.__name__, sorted(given.arguments.items()), fit("snug"), make=lambda: make(*args, **kwargs))
    return new
