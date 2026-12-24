"""Each piece of a 3D design gets a round of its own.

Looked at only as a whole, a design keeps the weak spots that nobody noticed. So once it stands, xeode3d hands out one pair of
gears, one joint or one part after the other, with the forces on it and a test to pass. Every piece starts with a short context
of its own: the last one gets as much attention as the first, and none pays for what was said about the others."""
from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path

from .context import AUTO, item_tokens, message, pictures, text_of
from .tools import DESIGN_TIMEOUT, ToolError
from .viewer import designs

HANDED = re.compile(r"^piece (\d+) of (\d+)( is still open)?: (\w+)(?:, (.+))?$", re.M)  # how xeode3d starts what it says about a piece
CLOSE = re.compile(r"close it: xeode3d (.*?)pieces done ")  # and how it ends
ATTACHED = re.compile(r"^.+ is attached$", re.M)
SETTLED = "every piece is settled"
GUIDES = ("modeling", "hardware", "tests")
ASKED_TOKENS = 20_000  # what the user said and sent about a design, carried from piece to piece
PATIENCE = 2  # times in a row that the model is sent back to the same piece


class Pieces:
    def __init__(self, agent):
        self.agent, self.guides = agent, None
        self.begin()

    def begin(self) -> None:
        """A turn starts."""
        self.began, self.again, self.failed, self.count, self.finished = time.time(), 0, 0, 0, set()

    @property
    def wanted(self) -> bool:
        settings = self.agent.session.settings
        return self.agent.config.pieces and not self.agent.tools.planning and settings.get("designed") == self.agent.journal.turn

    # -- when the next piece comes up ---------------------------------------

    def handed(self, entries: list) -> bool:
        """After the model ran commands: whether they gave it a new piece."""
        for entry in reversed(entries if self.wanted else []):
            text = text_of(entry.item)
            found = next((m for m in HANDED.finditer(text) if self._is_new(m)), None)
            if found and (close := CLOSE.search(text, found.end())):
                where, earlier = shlex.split(close[1]), len(ATTACHED.findall(text[:found.start()]))  # "-C DIR", or nothing
                folder = self.agent.session.root / (where[1] if len(where) > 1 else ".")
                return self._start(folder, found, text[found.start():], pictures(entry.item)[earlier:], told=True)
        return False

    def _is_new(self, found: re.Match) -> bool:
        return not found[3] or found[4] != self.agent.session.settings.get("piece")

    def more(self, reply: str) -> bool:
        """After the model answered: whether a piece still needs work, which it has been told by now."""
        asks = self.agent.ui.interactive and reply.rstrip().endswith("?")
        return any(self._go_on(folder, asks) for folder in (self._worked_on() if self.wanted else []))

    def _worked_on(self) -> list[Path]:
        """Designs that changed in this turn and that keep a list of their pieces."""
        root, found = self.agent.session.root, []
        for folder in designs(root, self.agent.tools.files(root)):
            pieces, built = folder / "pieces.json", folder / ".cache" / "build" / "report.json"
            if folder not in self.finished and pieces.exists() and any(f.exists() and f.stat().st_mtime >= self.began for f in (pieces, built)):
                found.append(folder)
        return found

    def _go_on(self, folder: Path, asks: bool) -> bool:
        ui = self.agent.ui
        try:
            said, shown = self._ask(folder, "next")
            found = HANDED.search(said)
            if found and asks:
                ui.info("The rest of the design's pieces wait for your answer.")
                return False
            if found and not self._is_new(found) and self.again < PATIENCE:
                self.again += 1
                return self._tell(f"{said[found.start():].split(chr(10) * 2)[0]}\n`{self._command(folder, 'next')}` tells all about it again.")
            if found and not self._is_new(found):
                ui.warn(f"{found[4]} stays open: the model stopped before it was settled. /pieces lists what is open.")
                said, shown = self._ask(folder, "leave")
                found = HANDED.search(said)
        except ToolError as e:
            said, found = str(e), None
        if found:
            return self._start(folder, found, said[found.start():], shown)
        if SETTLED in said:
            self.finished.add(folder)
            self.agent.session.set(piece="")
        elif self.failed < PATIENCE:  # the design doesn't build, for example
            self.failed += 1
            return self._tell(f"`{self._command(folder, 'next')}` said:\n{said}")
        else:
            ui.warn(f"The pieces of {folder.name} can't go on: {said.strip().splitlines()[-1] if said.strip() else 'xeode3d said nothing'}")
        return False

    # -- one piece ----------------------------------------------------------

    def _start(self, folder: Path, found: re.Match, text: str, shown: list[dict], told: bool = False) -> bool:
        """Begin a piece. The first one stays with the work that led to it; each later one gets a new context."""
        number, count, _, name, about = found.groups()
        self.count += 1
        if self.count > 3 * int(count) + 10:  # none comes up more than three times, so something goes in circles
            return False
        agent, first, self.again = self.agent, not self.agent.session.settings.get("piece"), 0
        if first:
            agent.ui.info(f"The design stands. Now each piece of it gets a round of its own, with its own tests: {count} in all. /pieces off ends this.")
        agent.ui.info(f"Piece {number} of {count}: {name}{f', {about}' if about else ''}")
        agent.doing = f"Piece {number} of {count}"
        if first and not told:
            self._tell(text, shown)
        elif not first:
            agent.restart([*self._asked(), *self._read_guides(), self._message("\n\n".join([text, *self._files(folder)]), shown)])
        agent.session.set(piece=name)
        return True

    def _files(self, folder: Path) -> list[str]:
        """The design as it is now, so that the first request about a piece can already change it."""
        tools, found = self.agent.tools, []
        tools.forget()
        if not (folder / "pieces.json").exists() and (others := self._worked_on()):  # the model went into the folder before it ran xeode3d
            folder = others[0]
            found.append(f"The design is in {self._name(folder)}: the commands above have to run there.")
        for name in ("model.py", "params.json"):
            try:
                found.append(tools.read(Path(self._name(folder), name).as_posix()))
            except (ToolError, OSError):
                continue  # a design traced from a picture has none
        return found

    def _asked(self) -> list[dict]:
        """What the user said and sent since the design began, word for word."""
        since, budget, kept = self.agent.session.settings.get("design_began", 0), ASKED_TOKENS, []
        said = [[e.item for e in entries] for turn, entries in self.agent.session.asked if turn >= since]
        for i, items in enumerate(reversed(said), 1):
            budget -= sum(map(item_tokens, items))
            if budget >= 0 or i == len(said):  # the first one says what it is all about
                kept.append(items)
        return [item for items in reversed(kept) for item in items]

    def _read_guides(self) -> list[dict]:
        """The guides that every piece needs. They stay the same, so from the second piece on they come from the cache."""
        if self.guides is None:
            status, text = self.agent.tools.execute("; ".join(f"xeode3d --help {name}" for name in GUIDES), DESIGN_TIMEOUT)
            self.guides = text.strip() if status == "exit 0" else ""
        return [self.agent.kept(message("developer", self.guides))] if self.guides else []

    # -- talking to xeode3d and to the model ----------------------------------

    def _name(self, folder: Path) -> str:
        return Path(os.path.relpath(folder, self.agent.session.root)).as_posix()

    def _command(self, folder: Path, what: str) -> str:
        name = self._name(folder)
        return f"xeode3d {'' if name == '.' else f'-C {shlex.quote(name)} '}pieces {what}"

    def _ask(self, folder: Path, what: str) -> tuple[str, list[dict]]:
        """Run `xeode3d pieces`. Returns what it says and the pictures it drew."""
        tools, command = self.agent.tools, self._command(folder, what)
        tools.shown = []
        said = tools._drawn(command, tools.trim(*tools.execute(command, DESIGN_TIMEOUT)))
        return said, tools.shown

    @staticmethod
    def _message(text: str, shown: list[dict] = ()) -> dict:
        item = message("user", f"{AUTO}\n{text}")
        item["content"] += shown
        return item

    def _tell(self, text: str, shown: list[dict] = ()) -> bool:
        self.agent.session.add([self._message(text, shown)])
        return True

    def listed(self) -> list[tuple[str, str]]:
        """Each design here and how far its pieces are."""
        root = self.agent.session.root
        found = [d for d in designs(root, self.agent.tools.files(root)) if (d / "pieces.json").exists()]
        return [(self._name(d), self._ask(d, "list")[0]) for d in found]
