"""The input line: keys, completion and the status line under it."""
from __future__ import annotations

import re

from prompt_toolkit import PromptSession
from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.cursor_shapes import CursorShape, DynamicCursorShapeConfig, ModalCursorShapeConfig
from prompt_toolkit.enums import EditingMode
from prompt_toolkit.filters import has_completions, vi_mode
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.styles import Style

from . import themes
from .config import home
from .servers import ACTIONS

MAX_FILES = 30


def match_files(typed: str, files: list[str]) -> list[str]:
    """Files containing the letters in order; name matches and shorter paths come first."""
    typed = typed.lower()
    loose = re.compile(".*?".join(map(re.escape, typed)))
    ranked = []
    for file in files:
        low = file.lower()
        name = low.rsplit("/", 1)[-1]
        if loose.search(low):
            ranked.append((not name.startswith(typed), typed not in name, typed not in low, len(file), file))
    return [r[-1] for r in sorted(ranked)[:MAX_FILES]]


class History(FileHistory):
    """Earlier lines, for the arrow keys. One that adds an MCP server may hold a key, so it isn't written to the file."""

    def store_string(self, string: str) -> None:
        if not re.match(r"\s*/mcp\s+add\b", string):
            super().store_string(string)


class Complete(Completer):
    def __init__(self, app):
        self.app, self.files = app, None

    def options(self, command: str) -> list[str]:
        from .cli import ALERTS, EFFORTS, MODES
        if command.startswith("mcp"):
            action, names = command[4:], self.app.servers.all_names()
            return [*ACTIONS, *names] if not action else names if action in ACTIONS and action != "add" else []
        return {"effort": list(EFFORTS), "mode": list(MODES), "theme": themes.names(), "alerts": list(ALERTS), "github": ["login"],
                "map": ["on", "off"], "check": ["off"], "budget": ["off"]}.get(command, [])

    def get_completions(self, document, event):
        text = document.text_before_cursor
        if match := re.fullmatch(r"/([\w-]*)", text):
            for name, about in self.app.names().items():
                if name.startswith(match[1]):
                    yield Completion(f"/{name}", -len(text), display_meta=about)
        elif match := re.fullmatch(r"/([\w-]+|mcp \w+) (\S*)", text):
            yield from (Completion(o, -len(match[2])) for o in self.options(match[1]) if o.startswith(match[2]))
        if match := re.search(r"(?:^|(?<=[\s(]))@([^\s\"#]*)$", text):
            if self.files is None:  # listed once per prompt
                root = self.app.root
                self.files = [p.relative_to(root).as_posix() for p in self.app.agent.tools.files(root)]
            for file in match_files(match[1], self.files):
                quoted = f'@"{file}"' if re.search(r"[\s,`]", file) else f"@{file}"
                yield Completion(quoted, -len(match[1]) - 1, display=file)


def history_file():
    path = home() / "history"
    path.touch(mode=0o600)
    return path


def build(app) -> PromptSession:
    keys = KeyBindings()

    @keys.add("escape", "enter", filter=~vi_mode)
    @keys.add("c-j")
    def _(event):
        event.current_buffer.insert_text("\n")

    @keys.add("s-tab", filter=~has_completions)
    async def _(event):
        if app.selected_mode == "auto":
            await run_in_terminal(app.next_mode)
        else:
            app.next_mode()
        event.app.invalidate()

    return PromptSession(
        history=History(str(history_file())), key_bindings=keys, completer=Complete(app), complete_while_typing=True,
        complete_in_thread=True,
        cursor=DynamicCursorShapeConfig(lambda: ModalCursorShapeConfig() if app.config.vim else CursorShape._NEVER_CHANGE),
        bottom_toolbar=lambda: ANSI(app.ui.paint("dim", app.toolbar())),
        style=Style.from_dict({"bottom-toolbar": "noreverse"} if app.ui.colour else {}))


def read(session: PromptSession, app) -> str:
    session.completer.files = None
    session.editing_mode = EditingMode.VI if app.config.vim else EditingMode.EMACS
    draft, app.draft = app.draft, ""
    return session.prompt(lambda: ANSI(app.ui.paint("accent", "plan> " if app.agent.tools.planning else "> ")),
                          default=draft)
