"""Command line and prompt loop."""
from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from collections import defaultdict
from pathlib import Path

import httpx

from . import __version__, commands, git, insight, sandbox, signatures, themes, usage, windows
from .agent import Agent, Stopped
from .api import ApiError, Client
from .auth import Auth, AuthError
from .config import WINDOWS, Config, home, load_state, lock, log_error, save_state, write_atomic
from .context import AUTO, arguments, message, text_of
from .credentials import system_store
from .journal import UndoConflict, git_root
from .mcp import McpError, Refused
from .output import clip_line, estimate
from .prompts import TOOLS, chat_command
from .render import replay
from .servers import ACTIONS, Server, Servers, typed
from .session import DESIGN, Session, project_dir, saved_events, saved_totals
from .tools import MAX_OUTPUT, ToolError
from .ui import Terminal, short
from .usage import USAGE_URL
from .viewer import designs
from .watch import Watch, chat_hours, chat_turn

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "adaptive")
FULL_MODE = ("Full access", "runs commands without a sandbox or approval, including network access")
MODES = {  # in the order that Shift-Tab goes through them
    "ask": ("Ask first", "asks before it edits files or runs commands"),
    "auto": ("Auto", "project edits and sandboxed internet access without asking; skips protected actions"),
    "full": FULL_MODE,
    "plan": ("Plan", "looks and plans, but changes no files"),
}
ACCESS = {"sandbox": "use normal sandbox protections", "full": "allow full shell, SSH and network access in auto mode"}
ALERTS = {"off": "do nothing", "bell": "ring the terminal's bell"} | ({"desktop": "show a notification"} if sys.platform == "darwin" else {})
COMMANDS = {  # name: (arguments, description)
    "agent": ("TASK", "start a coding agent in a side pane"),
    "agents": ("[N|stop N|clear]", "list agents, share a result, stop one or clear finished panes"),
    "context": ("[show|pin|unpin|drop N]", "what's using space"),
    "compact": ("", "summarize the conversation now"),
    "cost": ("", "tokens used and estimated savings by session, project and overall"),
    "budget": ("[N|off]", "limit this session's tokens, e.g. 200k"),
    "why": ("", "what used the tokens last turn, and how to use fewer"),
    "mode": ("[ask|auto|full|plan]", "what it may do without asking (Shift-Tab)"),
    "access": ("[sandbox|full]", "choose and remember shell access for this project"),
    "plan": ("[TEXT]", "plan mode on or off: look, but don't change files"),
    "go": ("[NOTE]", "leave plan mode and carry out the plan"),
    "btw": ("QUESTION", "ask something without adding it to the conversation"),
    "undo": ("", "reverse the files changed by the last turn"),
    "redo": ("", "put back what /undo or /rewind reversed"),
    "rewind": ("[N [chat]]", "go back to an earlier message; chat keeps the files"),
    "check": ("[COMMAND|off]", "run this after edits; only failures reach the model"),
    "map": ("[on|off]", "show the code map, or add it to new sessions"),
    "3d": ("PROMPT", "design a 3D model, with a viewer, checks and files to print"),
    "view": ("[DIR]", "show a 3D design in the browser"),
    "pieces": ("[on|off]", "a round of work for each piece of a 3D design, and how far it is"),
    "new": ("", "start a new chat"),
    "resume": ("[N]", "list or reopen earlier chats"),
    "rename": ("NAME", "rename this chat"),
    "github": ("[login]", "connect GitHub, and see whether this project can be pushed"),
    "mcp": ("[add|remove|on|off|...]", "connect MCP servers, which give the model more tools"),
    "model": ("[NAME]", "list or change the model"),
    "effort": ("[LEVEL]", ", ".join(EFFORTS)),
    "theme": ("[NAME]", "list or change colours"),
    "vim": ("", "vim keys on or off"),
    "alerts": (f"[{'|'.join(ALERTS)}]", "how to tell you when long work finishes"),
    "help": ("", "list commands"),
    "quit": ("", "leave (sessions save themselves)"),
}
HELP = "\n".join(f"{f'/{name} {args}':<34}{about}" for name, (args, about) in COMMANDS.items()) + """
\n@FILE or @FILE#20-45 attaches a file; @PICTURE.png attaches an image.
!COMMAND runs a command yourself; !!COMMAND also shows its output to the model.
Your own commands go in .xeode/commands/NAME.md or ~/.xeode/commands/NAME.md."""
KEYS = "Enter sends; Ctrl-J or Esc then Enter adds a line. Ctrl-C stops the current work; Ctrl-D quits."
MCP_HELP = """\
/mcp add NAME COMMAND          connect a program on this computer
/mcp add NAME https://ADDRESS  connect a server by its address
/mcp add --scope user ...      the same for all your projects
/mcp NAME                      see what a server offers
/mcp off|on|remove NAME        stop using it, use it again, forget it
/mcp allow|ask NAME            use its tools without asking, or ask each time
/mcp login|logout NAME         sign in to a server in your browser, or out of it"""
MAP_TOKENS = 1_000


def bar(part: int, whole: int, width: int = 16) -> str:
    filled = min(width, round(width * part / whole)) if whole else 0
    return "█" * filled + "░" * (width - filled)


def parse_count(text: str) -> int:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([km]?)", text.lower().replace(",", "").replace("_", ""))
    if not match:
        raise ValueError(f"{text!r} isn't a number like 200k")
    return int(float(match[1]) * {"": 1, "k": 1_000, "m": 1_000_000}[match[2]])


def _count(server: Server) -> str:
    return f"{len(server.offered)} tool{'s' * (len(server.offered) != 1)}"


class App:
    def __init__(self, client: Client, config: Config, ui: Terminal, root: Path):
        self.client, self.config, self.ui, self.root = client, config, ui, root
        self.agent: Agent | None = None
        self.in_turn = False  # only regular agent turns have side-question checkpoints
        self._lock = None
        self.custom = commands.load(root)
        self.servers = Servers(root, config.writable_paths, lambda: client.auth.store)
        self.draft = ""  # text to start the next prompt with
        self.first = ""  # a line to handle before the first prompt
        self.hint = ""  # for a new chat: what the project offers and the user hasn't decided about

    def open(self, session_id: str | None = None) -> None:
        session = Session(self.root, session_id)
        claim = self._claim(session.dir)
        self.agent, self._lock = Agent(self.client, self.config, session, self.ui, self.servers), claim
        offers = [*self.servers.offers()]
        self.hint = f"This project suggests {'an MCP server' if len(offers) == 1 else 'MCP servers'}: {', '.join(offers)}. See /mcp" if offers else ""

    @staticmethod
    def _claim(folder: Path):
        """Make sure only one window uses a session."""
        claim = open(folder / "lock", "a")
        if not lock(claim):
            claim.close()
            raise ValueError("That chat is open in another window.")
        return claim

    def switch(self, session_id: str | None = None) -> None:
        """Leave this session for another, or for a new one."""
        old = self.agent
        self.open(session_id)
        old.tools.cleanup()
        if not old.context.entries:  # nothing was ever said in it
            shutil.rmtree(old.session.dir, ignore_errors=True)
        self.ui.opened(self.agent)

    def delete(self, session_id: str) -> None:
        """Remove a session for good."""
        if session_id == self.agent.session.id:
            self.switch()
        folder = project_dir(self.root) / "sessions" / session_id
        self._claim(folder).close()
        shutil.rmtree(folder)

    def close(self) -> None:
        self.ui.viewers.close()
        self.servers.close()
        self.agent.tools.cleanup()
        self._lock.close()  # Windows deletes no file that is open
        if not self.agent.context.entries:
            shutil.rmtree(self.agent.session.dir, ignore_errors=True)

    def ask(self, text: str, action=None) -> bool:
        """Run one turn. Returns whether it finished."""
        try:
            (action or self.agent.turn)(text)
            return True
        except KeyboardInterrupt:
            self.ui.warn("Stopped. Files already changed are kept; /undo reverses them.")
        except (Stopped, ApiError, AuthError) as e:
            self.ui.warn(str(e))
        except Exception as e:
            self.ui.warn(log_error(e))
        return False

    # -- slash commands ---------------------------------------------------

    def command(self, line: str) -> bool:
        """Handle a slash command. Returns False to quit."""
        name, rest = (*re.split(r"\s+", line[1:], maxsplit=1), "")[:2]
        if name in ("quit", "exit"):
            return False
        handler = getattr(self, f"do_{name}") if name in COMMANDS else None
        if not handler and name in self.custom:
            self.work(self.custom[name].fill(rest.strip()))
            return True
        if not handler:
            self.ui.warn(f"Unknown command /{name}. Try /help.")
            return True
        try:
            handler(rest.strip())
        except (ValueError, UndoConflict, ApiError, AuthError, McpError, ToolError, OSError) as e:
            self.ui.warn(clip_line(str(e), 2_000))
        except KeyboardInterrupt:
            self.ui.warn("Stopped.")
        except Exception as e:
            self.ui.warn(log_error(e))
        return True

    def do_help(self, _):
        mine = [f"{'/' + name:<34}{command.about}" for name, command in self.custom.items() if name not in COMMANDS]
        if self.ui.fullscreen:
            from .screen import HELP as keys
        else:
            keys = KEYS
        self.ui.info("\n".join([HELP, keys, *mine]))

    def do_agent(self, rest):
        if not self.ui.fullscreen:
            raise ValueError("Use /agent in the full-screen interface.")
        self.ui.start_agent(rest)

    def do_agents(self, rest):
        if not self.ui.fullscreen:
            raise ValueError("Use /agents in the full-screen interface.")
        self.ui.manage_agents(rest)

    def do_context(self, rest):
        context = self.agent.context
        if rest:
            action, _, number = rest.partition(" ")
            entry = context.find(int(number)) if number.isdigit() else None
            if action not in ("show", "pin", "unpin", "drop") or not entry:
                raise ValueError("Use /context show|pin|unpin|drop N, with a number from /context.")
            if action == "show":
                self.ui.info(text_of(entry.item) or "(encrypted reasoning; not readable)")
            elif action == "drop":
                resent = sum(e.tokens for e in context.entries if e.id > entry.id)
                saved = entry.tokens
                self.agent.session.drop(entry.id)
                self.agent.tools.forget()
                self.ui.info(f"Dropped about {saved:,} tokens. The next request re-sends about {resent:,} "
                             "tokens uncached, so this pays off for large items or long sessions.")
            else:
                if not text_of(entry.item):
                    raise ValueError("That item has no text to pin.")
                self.agent.session.pin(entry.id, action == "pin")
                self.ui.info("Pinned: kept word for word when context is summarized." if action == "pin" else "Unpinned.")
            return
        sections = defaultdict(int)
        for item, label in zip(context.prefix, ("xeode rules", "project notes")):
            sections[label] += estimate(text_of(item))
        sections["tool definitions"] = estimate(str(self.agent.offered))
        for entry in context.entries:
            sections[entry.section] += entry.tokens
        whole = sum(sections.values())
        rows = [f"{name:<24}{tokens:>9,}  {bar(tokens, whole)}" for name, tokens in sections.items()]
        rows.append(f"{'total':<24}{context.tokens(self.agent.offered):>9,}  (summarized above {self.agent.compact_at:,})")
        rows.append("Sections are estimates; the total uses the API's count when there is one.\n")
        rows += [f"{e.id:>4} {e.tokens:>7,} {'*' if e.pinned else ' '} {e.section}: {e.label}"
                 for e in context.entries if text_of(e.item)]
        self.ui.info("\n".join(rows))

    def do_compact(self, _):
        if not self.agent.compact():
            self.ui.info("Nothing to summarize yet.")

    def do_cost(self, _):
        rows = [("this session", self.agent.spent),
                ("this project", usage.total(usage.read(project=str(self.root)))),
                ("all projects", usage.total(usage.read()))]
        text = [f"{name}: {u.line()}, {u.requests} requests" for name, u in rows]
        text += [f"  {name}: {u.input + u.output:,} tokens used (est. {insight.usage_dollars(u, self.config)})"
                 for name, u in rows]
        text.append("Illustrative USD per million tokens, not a plan charge: "
                    f"{insight.dollars(1_000_000, self.config.input_cents_per_million)} uncached input, "
                    f"{insight.dollars(1_000_000, self.config.cached_cents_per_million)} cached input, "
                    f"{insight.dollars(1_000_000, self.config.output_cents_per_million)} output.")
        summaries = usage.total(usage.read(session=self.agent.session.id, kind="compact"))
        if summaries.requests:
            text.append(f"of which summaries: {summaries.line()}")
        rate = self.config.input_cents_per_million
        text.append(f"Estimated input avoided at {insight.dollars(1_000_000, rate)} USD per million uncached tokens "
                    "(illustrative, not plan savings):")
        totals = (insight.saved(self.agent), *saved_totals(self.root))
        for (name, _), tokens in zip(rows, totals):
            text.append(f"  {name}: {tokens:,} tokens ({insight.dollars(tokens, rate)})")
        text.append("Gauge: avoided input divided by avoided plus actual uncached input.")
        if line := insight.saved_line(self.agent):
            text.append(line)
        text.append(f"OpenAI doesn't publish how tokens map to plan limits. Manage usage: {USAGE_URL}")
        self.ui.info("\n".join(text))

    def do_budget(self, rest):
        if rest:
            self.agent.session.set(budget=0 if rest == "off" else parse_count(rest))
            self.agent._warned = False
        budget, used = self.agent.session.settings.get("budget") or 0, self.agent.spent.fresh
        self.ui.info(f"{used:,} of {budget:,} tokens used" if budget else f"{used:,} tokens used, no limit set")
        self.ui.info("Counts uncached input plus output, for this session.")

    def do_undo(self, _):
        self._shift(self.agent.journal.undo(), "undo", "I undid your last file changes: ", "Undone: ")

    def do_redo(self, _):
        self._shift(self.agent.journal.redo(), "redo", "I put back these file changes: ", "Restored: ")

    def _shift(self, files, kind, told, shown):
        if not files:
            self.ui.info(f"Nothing to {kind}.")
            return
        self.agent.tools.forget()
        self.agent.session.add([message("user", f"{AUTO} {told}{', '.join(files)}")])
        self.ui.info(shown + ", ".join(files))

    def do_rewind(self, rest):
        points = self.agent.points()
        if not rest and points and (rest := self.ui.pick("Go back to just before", [
                (str(i), " ".join(text_of(e.item).split())[:80]) for i, e in reversed([*enumerate(points, 1)])])):
            option = self.ui.pick("Go back with", [("files", "undo the file changes made since then too"),
                                                   ("chat", "keep the files as they are now")])
            if not option:
                return
            rest += " chat" * (option == "chat")
        elif rest == "" and points:
            return
        if not rest:
            rows = [f"{i:>3}. {' '.join(text_of(e.item).split())[:80]}" for i, e in enumerate(points, 1)]
            self.ui.info("\n".join([*rows[-20:], "/rewind N goes back to just before that message and restores files; "
                                    "/rewind N chat keeps the files."]) if rows else "Nothing to rewind to.")
            return
        number, _, option = rest.partition(" ")
        if not number.isdigit() or not 0 < int(number) <= len(points) or option not in ("", "chat"):
            raise ValueError("Use /rewind N or /rewind N chat, with a number from /rewind.")
        entry = points[int(number) - 1]
        self.draft = text_of(entry.item)
        try:
            files = self.agent.rewind(entry, files=not option)
        except UndoConflict:
            self.draft = ""
            raise
        self.ui.opened(self.agent)
        self.ui.info("Rewound." + (f" Files restored: {', '.join(files)}. /redo puts them back." if files else
                                   " Files were left alone." if option else " No files needed restoring."))

    def do_why(self, _):
        self.ui.info(insight.why(self.agent))

    @property
    def mode(self) -> str:
        return "plan" if self.agent.tools.planning else "auto" if self.ui.auto else "ask"

    def set_mode(self, mode: str) -> None:
        self.agent.session.set(plan=mode == "plan")
        self.ui.auto = mode == "auto"  # so /go asks, unless the user says otherwise

    @property
    def selected_mode(self) -> str:
        return "full" if self.agent.tools.unrestricted else self.mode

    def select_mode(self, mode: str, *, cycling=False) -> None:
        full = mode == "full"
        if full and not self.ui.no_sandbox:
            question = ("Enable full access for this run? Commands and checks can use your files, "
                        "credentials and network without a sandbox or approval.")
            if not self.ui.confirm_full(question, cycling):
                if cycling:
                    self.set_mode("plan")
                return
        self.set_mode("auto" if full else mode)
        if self.ui.no_sandbox != full:
            self.ui.no_sandbox = full
            self.agent.refresh_access()

    def next_mode(self) -> None:
        modes = list(MODES)
        self.select_mode(modes[(modes.index(self.selected_mode) + 1) % len(modes)], cycling=True)

    def do_access(self, rest):
        saved_access = "full" if str(self.root) in self.config.full_access_projects else "sandbox"
        choice = rest or self.ui.pick("Saved project access", list(ACCESS.items()), saved_access)
        if choice is None:
            current = "full" if self.ui.no_sandbox else "sandbox"
            self.ui.info(f"Access: {current} in auto mode. Saved: {saved_access}. Use /access sandbox or /access full.")
            return
        if not choice:
            return
        if choice not in ACCESS:
            raise ValueError("Use /access sandbox or /access full.")
        full = choice == "full"
        if full and not self.ui.confirm(
                f"Enable full access now and for future interactive chats in {self.root}? "
                "Auto mode will run commands and checks with your files, credentials and network without asking. "
                "Only allow this for a trusted project.", key=None, auto=False)[0]:
            return
        saved = Config.load()
        roots = [p for p in saved.full_access_projects if p != str(self.root)]
        if full:
            roots.append(str(self.root))
        saved.full_access_projects = roots
        saved.save("full_access_projects")
        self.config.full_access_projects = roots
        self.ui.no_sandbox = full
        if full and not self.agent.tools.planning:
            self.set_mode("auto")
        self.agent.refresh_access()
        self.ui.info(f"Saved for this project: {choice} access in auto mode. Current mode: {self.mode}.")

    def do_mode(self, rest):
        rest = rest or self.ui.pick("Mode", [(mode, about) for mode, (_, about) in MODES.items()], self.selected_mode)
        if rest == "":
            return
        if rest:
            mode, _, always = rest.partition(" ")
            if mode not in MODES or always not in ("", "always"):
                raise ValueError("Use /mode ask, /mode auto, /mode full or /mode plan. /mode auto always starts every chat that way.")
            if always:
                if mode not in ("ask", "auto"):
                    raise ValueError("Only ask and auto can be the mode that chats start in.")
                self.config.mode = mode
                self.config.save("mode")
            self.select_mode(mode)
        name, about = MODES[self.selected_mode]
        if self.mode == "auto" and not self.ui.no_sandbox and sandbox.missing():
            about = "edits files; there is no sandbox here, so it skips commands"
        self.ui.info(f"{name}: {about}.")

    def do_plan(self, rest):
        if rest:
            self.agent.session.set(plan=True)
            self.work(rest)
            return
        self.agent.session.set(plan=not self.agent.tools.planning)
        self.ui.info("Plan mode on: files won't be changed. /go carries out the plan." if self.agent.tools.planning
                     else "Plan mode off.")

    def do_go(self, rest):
        if not self.agent.tools.planning:
            raise ValueError("Plan mode is off. /plan turns it on.")
        self.agent.session.set(plan=False)
        self.work("Go ahead with the plan." + (f" {rest}" if rest else ""))

    def do_btw(self, rest):
        if not rest:
            raise ValueError("Use /btw QUESTION.")
        self.work(rest, self.agent.side)

    def do_check(self, rest):
        path = self.agent.check_path
        if rest == "off":
            path.unlink(missing_ok=True)
        elif rest:
            write_atomic(path, rest.encode())
        check = self.agent.check_command
        how = "There is no sandbox here, so Ask prompts and Auto skips checks." if sandbox.missing() else "It runs in the sandbox without asking, and without network access."
        if self.ui.no_sandbox:
            how = "In auto mode it runs without a sandbox, with your permissions."
        self.ui.info(f"After edits: {check}\n{how}" if check else "No automatic check. Set one with, for example, /check pytest -q")

    def do_map(self, rest):
        if rest in ("on", "off"):
            self.config.map_tokens = MAP_TOKENS if rest == "on" else 0
            self.config.save("map_tokens")
            self.ui.info(f"The code map is {rest}, starting with the next session.")
            return
        if rest:
            raise ValueError("Use /map, /map on or /map off.")
        text = self.agent.code_map(self.config.map_tokens or MAP_TOKENS)
        state = "on" if self.config.map_tokens else "off; /map on adds it to new sessions"
        size = f"\n\nAbout {estimate(text):,} tokens." if text else ""
        self.ui.info(f"{text or 'No code found to map.'}{size} The map is {state}.")

    def do_3d(self, rest):
        if not sandbox.which("xeode3d"):
            raise ValueError("The 3D mode came with xeode, but its command, xeode3d, isn't on your PATH. "
                             "Add the folder that holds the xeode command to your PATH, or install xeode again.")
        if not rest:
            raise ValueError("Say what to design, for example: /3d a mounting bracket for a NEMA 17 motor")
        self.work(DESIGN + rest)

    def do_view(self, rest):
        found = {os.path.relpath(d, self.root): d for d in designs(self.root, self.agent.tools.files(self.root))}
        if not rest and len(found) > 1 and (rest := self.ui.pick("Show", [(name, "") for name in found])) == "":
            return
        if not found:
            raise ValueError("There is no 3D design here yet. Ask for one, such as: design a phone stand.")
        folder = found.get(os.path.normpath(rest)) if rest else next(iter(found.values())) if len(found) == 1 else None
        if not folder:
            raise ValueError(f"Use /view DIR, with one of: {', '.join(found)}")
        self.agent.tools.prepare_design()
        self.ui.show_design(self.root, folder)

    def do_pieces(self, rest):
        if rest in ("on", "off"):
            self.config.pieces = rest == "on"
            self.config.save("pieces")
        elif rest:
            raise ValueError("Use /pieces, /pieces on or /pieces off.")
        else:
            for name, said in self.agent.pieces.listed():
                self.ui.info(f"{name}:\n{said}")
        self.ui.info("Once a 3D design stands, each piece of it gets a round of its own, with its own tests." if self.config.pieces
                     else "Designs are only worked on as a whole. /pieces on gives each piece a round of its own.")

    def do_theme(self, rest):
        rest = rest or self.ui.pick("Colours", [(name, "") for name in themes.names()], self.config.theme)
        if rest == "":
            return
        if rest:
            self.ui.use_theme(rest)
            self.config.theme = rest
            self.config.save("theme")
        self.ui.info(f"Theme: {self.config.theme}. Available: {', '.join(themes.names())}")
        self.ui.samples()

    def do_vim(self, _):
        self.config.vim = not self.config.vim
        self.config.save("vim")
        self.ui.use_vim(self.config.vim)
        self.ui.info("Vim keys " + ("on." if self.config.vim else "off."))

    def do_alerts(self, rest):
        rest = rest or self.ui.pick("When long work finishes", list(ALERTS.items()), self.config.alerts)
        if rest == "":
            return
        if rest:
            if rest not in ALERTS:
                raise ValueError(f"Choose from {', '.join(ALERTS)}.")
            self.config.alerts = self.ui.alerts = rest
            self.config.save("alerts")
        self.ui.info(f"Alerts: {self.config.alerts}, after {self.config.alert_after}s of work")

    # -- running the user's own commands ----------------------------------

    def shell(self, line: str) -> None:
        """!command is the user's own shell: not sandboxed, not journaled. !! also shares the output."""
        share, command = line.startswith("!!"), line.lstrip("!").strip()
        if not command:
            self.ui.warn("Use !COMMAND, or !!COMMAND to show the output to the model.")
            return
        output = bytearray()
        code = (self._windows_shell if WINDOWS else self._shell)(command, output, share)
        if code:
            self.ui.activity(f"exit {code}" if code > 0 else "stopped")
        if share:
            shared = self.agent.tools.trim(f"exit {code}", sandbox.text(bytes(output)), command)
            self.agent.session.add([message("user", f"{AUTO} The user ran `{command}`:\n{shared}")])
            self.ui.activity(f"added about {short(estimate(shared))} tokens to the conversation")

    def _shell(self, command: str, output: bytearray, share: bool) -> int:
        args = [os.environ.get("SHELL") or "/bin/sh", "-c", command]
        full = self.ui.fullscreen  # the terminal is taken, so the command can't use it
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        process = subprocess.Popen(args, cwd=self.root, env=sandbox.user_environment(), stdin=subprocess.DEVNULL if full else None,
                                   stdout=subprocess.PIPE if share or full else None,
                                   stderr=subprocess.STDOUT if share or full else None, start_new_session=full)
        try:
            while process.stdout and (chunk := os.read(process.stdout.fileno(), 65536)):
                self.ui.output(decoder.decode(chunk))
                output += chunk[:max(0, MAX_OUTPUT - len(output))]
            process.wait()
        except KeyboardInterrupt:  # Ctrl-C reached the command too, unless it's in a group of its own
            try:
                if full:
                    os.killpg(process.pid, signal.SIGINT)
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL) if full else process.kill()
                process.wait()
        return process.returncode

    def _windows_shell(self, command: str, output: bytearray, share: bool) -> int:
        args, env = windows.shell(command)
        env = sandbox.user_environment() | env
        if not share and not self.ui.fullscreen:
            return subprocess.run(args, cwd=self.root, env=env).returncode  # with the terminal, where Ctrl-C reaches it too
        process, read = windows.Process(args, self.root, env), windows.reader()
        try:
            for chunk in windows.waiting(iter(lambda: process.stdout.read1(65536), b"")):
                self.ui.output(read(chunk))
                output += chunk[:max(0, MAX_OUTPUT - len(output))]
            return process.wait()
        except KeyboardInterrupt:
            return -1
        finally:
            process.end()
            process.close()

    def do_new(self, _):
        self.switch()
        if not self.ui.fullscreen:
            self.ui.info("New chat.")

    def do_rename(self, rest):
        if not rest:
            raise ValueError("Use /rename NAME.")
        self.agent.session.rename(rest)
        self.ui.info(f"This chat is now called {Session.title(self.agent.session.dir)}.")

    def do_resume(self, rest):
        recent = [s for s in Session.recent(self.root) if s[0] != self.agent.session.id]
        if not rest and recent:
            rest = self.ui.pick("Open", [(str(i), title) for i, (_, title) in enumerate(recent, 1)])
            if rest == "":
                return
        if not rest:
            self.ui.info("\n".join(f"{i}. {title}  ({sid})" for i, (sid, title) in enumerate(recent, 1))
                         + "\nUse /resume N." if recent else "No earlier sessions here.")
            return
        ids = [sid for sid, _ in recent]
        target = ids[int(rest) - 1] if rest.isdigit() and 0 < int(rest) <= len(ids) else rest
        if target not in ids:
            raise ValueError("No such chat. /resume lists them.")
        self.switch(target)
        if not self.ui.fullscreen:
            self.ui.info(f"Resumed {target}, about {self.agent.context.tokens(self.agent.offered):,} tokens of context.")
            self.recap()

    def recap(self) -> None:
        """Show where a reopened session left off."""
        blocks = replay(saved_events(self.agent.session.events))
        for kind, who in (("user", "You"), ("reply", "xeode")):
            texts = [b.text for b in blocks if b.kind == kind]
            if texts:
                self.ui.activity(f"{who}: {' '.join(texts[-1].split())}")

    def do_github(self, rest):
        name = "" if rest == "login" else git.account()
        if not name:
            if not shutil.which("gh"):
                raise ValueError("Signing in needs GitHub's own command line tool. Get it with " + (
                    "`winget install GitHub.cli`, then start xeode in a new terminal and type /github again." if WINDOWS else "!brew install gh, then type /github again."))
            with self.ui.busy("Waiting for you to finish at GitHub"):
                if problem := git.sign_in(self._open_github):
                    raise ValueError(f"GitHub sign-in didn't finish: {problem}")
            name = git.account()
        with self.ui.busy("Asking GitHub"):
            about = git.about(self.root)
        self.ui.info(f"Connected to GitHub as {name}.\n{about}\nAuto can use this login for a standalone git push to a configured GitHub remote. Ask first requests approval.")

    def _open_github(self, code: str, url: str) -> None:
        self.ui.info(f"Your browser opens {url}\nType this code there: {code}")
        webbrowser.open(url)

    # -- MCP servers ------------------------------------------------------

    def do_mcp(self, rest):
        action, rest = (*re.split(r"\s+", rest, maxsplit=1), "")[:2]
        if action == "add":
            return self._add_servers(rest)
        if action in ACTIONS:
            if not (name := rest):
                raise ValueError(f"Say which one: /mcp {action} NAME")
            return getattr(self, f"_mcp_{action}")(name)
        known, offers = self.servers.all(), self.servers.offers()
        if self.servers.problem:
            self.ui.warn(self.servers.problem)
        if action in offers and action not in known:
            return self.ui.info(f"This project suggests {action}: {offers[action].command}{offers[action].details}\n/mcp on {action} connects it.")
        if action:
            return self._show_server(self.servers.get(action))
        rows = [f"{name:<15} {state:<21} {server.command}" for name, state, server in [
            *((name, self._state(server), server) for name, server in known.items()),
            *((name, "suggested anew" if name in known else "suggested", server) for name, server in offers.items())]]
        if offers:
            rows.append("This project's .mcp.json suggests what is marked so. /mcp on NAME connects it, /mcp off NAME leaves it out for good.")
        self.ui.info("\n".join([*(rows or ["No MCP servers yet."]), "", MCP_HELP]))

    @staticmethod
    def _state(server: Server) -> str:
        if not server.on:
            return "off"
        return (f"connected, {_count(server)}" if server.ready else "on") + (", allowed" if server.allowed else "")

    def _offered(self, name: str) -> Server | None:
        """A server that the project suggests and the user hasn't decided about."""
        return self.servers.offers().get(name)

    def _add_servers(self, text: str) -> None:
        found, scope = typed(text)
        for name, entry in found.items():
            if (old := self.servers.all().get(name)) and old.scope == scope and not self.ui.confirm(f"There already is a server {name}: {old.command}\nReplace it?", key=None, auto=False)[0]:
                continue
            entry, certain = self.servers.placed(entry)
            server = self.servers.put(name, entry, scope)
            self._ask_again(name)
            if server.scope != scope:
                self.ui.info(f"{name} is there for all your projects now. This one has a server of its own with that name, which it goes on using.")
                continue
            self._try(server, certain and not server.leads())

    def _ask_again(self, name: str) -> None:
        """Forget what the user allowed a server at a question."""
        self.ui.allowed = {key for key in self.ui.allowed if key not in (f"mcp:{name}", f"mcp-start:{name}") and not (key or "").startswith(f"mcp:{name}:")}

    def _try(self, server: Server, sure: bool = False) -> None:
        """Connect a server that the user has just added or turned on, and say how that went. sure: they have just said or seen what exactly it runs."""
        name = server.name
        if "url" in server.entry and server.entry["url"].startswith("http://") and not server.local:
            self.ui.warn(f"What goes to {name} isn't encrypted, because its address begins with http://")
        try:
            self.agent.tools.connect(server, sure)
        except Refused:
            self.ui.info(f"{name} wants you to sign in: /mcp login {name}")
        except (McpError, ToolError) as e:
            self.ui.warn(f"{clip_line(str(e), 2_000)}\n{name} stays in the list. /mcp {name} tries again, /mcp remove {name} takes it out.")
        else:
            self.ui.info(f"{name} is connected, with {_count(server)}. The model gets it with your next message" + (
                "." if server.allowed else f", and xeode asks you before each use. /mcp allow {name} stops the questions."))

    def _show_server(self, server: Server) -> None:
        if not server.on:
            return self.ui.info(f"{server.name} is off: {server.command}\n/mcp on {server.name} turns it on.")
        self.agent.tools.connect(server)
        about = server.link.about
        who = " ".join(str(said) for said in (about.get("title") or about.get("name"), about.get("version")) if said)
        tools = [f"  {tool['name']:<28} {signatures.brief(signatures.about(tool))}".rstrip() for tool in server.tools()]
        self.ui.info(server.hide("\n".join([f"{server.name}: {server.command}", self._state(server) + (f", {who}" if who else ""), *tools])))

    def _mcp_on(self, name):
        offer = self._offered(name)
        server = offer or self.servers.left_out(name) or self.servers.get(name)
        asks = offer or server.entry.get("from") and not server.on
        if asks:
            what = "This address came" if "url" in server.entry else "This program runs outside the sandbox. It came"
            leads = f"\nHere it leads to {way}, which commands can change." if (way := server.leads()) else ""
            if not self.ui.confirm(f"Connect the MCP server {name}? {what} with the project:\n{server.command}{server.details}{leads}", key=None, auto=False)[0]:
                return
            self._ask_again(name)  # what was allowed may have been said of another program
        self._try(self.servers.put(name, offer.entry, "project") if offer else self.servers.change(server, disabled=None), sure=bool(asks))

    def _mcp_off(self, name):
        if offer := self._offered(name):
            self.servers.put(name, offer.entry | {"disabled": True}, "project")
        else:
            self.servers.change(name, disabled=True)
        self._ask_again(name)
        self.ui.info(f"The {name} that came with this project is off. Your own {name} stays on." if self.servers.get(name).on else f"{name} is off. /mcp on {name} turns it on.")

    def _mcp_remove(self, name):
        self.servers.remove(name)
        self._ask_again(name)
        self.ui.info(f"{name} is removed.")

    def _mcp_allow(self, name):
        start = None
        if what := self.servers.get(name).inside():
            start = self.ui.confirm(f"{name} uses {what}, which commands can change, and it runs outside the sandbox. If a part of its program is in there, a command "
                                    "could change what it does. Start it without asking too?", key=None, auto=False)[0] or None
        self.servers.change(name, allow=True, start=start)
        self.ui.info(f"xeode uses the tools of {name} without asking, also in later chats and with -p. In plan mode it still asks about those that may change something. "
                     + ("It asks before it starts the server. " if what and not start else "") + f"/mcp ask {name} goes back.")

    def _mcp_ask(self, name):
        self.servers.change(name, allow=None, start=None)
        self._ask_again(name)
        self.ui.info(f"xeode asks before it uses a tool of {name}.")

    def _mcp_login(self, name):
        server = self.servers.get(name)
        if not server.on:
            raise ValueError(f"{name} is off. /mcp on {name} turns it on.")

        def browse(url: str, place: str) -> None:
            self.ui.info(f"Your browser opens {place}, where you sign in for {name}. If it doesn't, open this address:\n{url}")
            webbrowser.open(url)
        with self.ui.busy("Waiting for you to finish in the browser"):
            server.sign_in(browse)
        self._try(self.servers.get(name))

    def _mcp_logout(self, name):
        self.servers.get(name).sign_out()
        self.ui.info(f"Signed out of {name}.")

    def do_model(self, rest):
        models = self.client.models()
        rest = rest or self.ui.pick("Model", [(m["slug"], m.get("display_name", "")) for m in models], self.agent.model)
        if rest == "":
            return
        if not rest:
            self.ui.info("\n".join(f"{m['slug']}  {m.get('display_name', '')}" for m in models)
                         + f"\nCurrent: {self.agent.model}")
            return
        if rest == self.agent.model:
            return
        if rest not in [m["slug"] for m in models]:
            raise ValueError(f"{rest} isn't available on this account. /model lists the choices.")
        self.agent.set_model(rest)
        self.config.model = rest
        self.config.save("model")
        self.ui.info(f"Using {rest}. The next request can't reuse the old model's cache.")

    def do_effort(self, rest):
        rest = rest or self.ui.pick("Reasoning effort", [(e, "") for e in EFFORTS], self.agent.session.settings["effort"])
        if rest == "":
            return
        if rest:
            if rest not in EFFORTS:
                raise ValueError("Choose from " + ", ".join(EFFORTS))
            self.agent.set_effort(rest)
            self.config.effort = rest
            self.config.save("effort")
        self.ui.info(f"Effort: {self.agent.session.settings['effort']}")

    # -- prompt loop ------------------------------------------------------

    def toolbar(self) -> str:
        agent = self.agent
        used = agent.context.tokens(agent.offered)
        parts = [f"{agent.model} {agent.session.settings['effort']}",
                 f"context {bar(used, agent.compact_at, 8)} {short(used)}/{short(agent.compact_at)}",
                 f"{short(agent.spent.fresh)} new, {short(agent.spent.cached)} cached",
                 "Using ChatGPT plan, /cost to manage"]
        if saved := insight.saved(agent):
            parts[2] += f", ~{short(saved)} avoided"
        if budget := agent.session.settings.get("budget"):
            parts[2] += f", budget {agent.spent.fresh * 100 // budget}%"
        width = shutil.get_terminal_size().columns
        if self.mode != "ask":
            parts.insert(0, "FULL ACCESS" if agent.tools.unrestricted else f"{self.mode.upper()} MODE")
        while len(" " + " | ".join(parts)) > width and len(parts) > 1:
            parts.pop(-2)  # the mode always stays
        return " " + " | ".join(parts)

    def work(self, text: str, action=None, *, hours=None, chat=False) -> bool:
        """Run one turn, then say what it used. Returns whether it finished."""
        before, kept, began = self.agent.spent, insight.saved(self.agent), time.monotonic()
        self.ui.waiting_since = began
        self.in_turn = action is None
        try:
            if hours and not self.agent.tools.planning:
                action = Watch(self.agent, hours, None, None).run
            elif chat and not self.agent.tools.planning:
                action = lambda line: chat_turn(self.agent, line)
            done = self.ask(text, action)
        finally:
            self.in_turn = False
        if self.agent.spent.requests > before.requests:
            self.ui.summary(f"{insight.receipt(self.agent, before, kept)}, {time.monotonic() - began:.0f}s")
        if done and not action and self.agent.tools.planning:
            self.ui.summary("Plan mode: /go carries this out, or reply to change it.")
        self.ui.alert("Finished" if done else "Stopped")
        return done

    def names(self) -> dict[str, str]:
        """Every slash command and what it does."""
        return {n: c.about for n, c in self.custom.items()} | {n: about for n, (_, about) in COMMANDS.items()}

    def _chat_command(self, text, call) -> bool:
        try:
            args = arguments(call)
        except (TypeError, ValueError):
            args = None
        quote = args.get("request") if isinstance(args, dict) else None
        line = args.get("line") if isinstance(args, dict) else None
        if (not isinstance(quote, str) or not quote.strip() or quote not in text
                or not isinstance(line, str) or not line.isprintable() or not line.startswith("/")
                or line[1:].partition(" ")[0] not in self.names()):
            self.ui.warn("Rejected an invalid chat command. Ask again or use /help.")
            return True
        # Never let a model-generated command inherit Auto approval, even in full access.
        if line not in ("/cost", "/why", "/context", "/help", "/budget", "/agents"):
            if not self.ui.confirm(f"Apply this Xeode command?\n{line}", key=None, auto=False)[0]:
                self.ui.warn("Chat command cancelled.")
                return True
        return self.command(line)

    def handle(self, line: str) -> bool:
        """Do what one line of input asks. Returns False to quit."""
        self.custom = commands.load(self.root)
        if line.startswith("/") and re.match(r"/[\w-]+(\s|$)", line):
            return self.command(line)
        if line.startswith("!"):
            self.shell(line)
        elif line:
            agent = self.agent
            hours = chat_hours(line)
            if not hours:
                catalog = "\n".join(f"/{name} {args} — {about}" for name, (args, about) in COMMANDS.items())
                custom = "".join(f"\n/{name}" for name in sorted(self.custom) if name not in COMMANDS)
                agent.chat_tool = chat_command(catalog + custom)
            try:
                done = self.work(line, hours=hours, chat=True)
            finally:
                call = agent.pending_command
                agent.chat_tool = agent.pending_command = None
            if done and call:
                return self._chat_command(line, call)
        return True

    def loop(self) -> None:
        from . import prompt
        session = prompt.build(self)
        if self.first:
            self.handle(self.first)
        while True:
            print()
            self.custom = commands.load(self.root)
            try:
                line = prompt.read(session, self).strip()
            except KeyboardInterrupt:
                self.ui.activity("Ctrl-D quits")
                continue
            except EOFError:
                break
            if not self.handle(line):
                break


def sign_in(auth: Auth, client: Client, config: Config, ui: Terminal, *, new: bool = False) -> None:
    first = auth.account() is None
    record = auth.login(new_account=new)
    ui.info(f"Signed in as {record.get('email') or 'your account'}.")
    auth.access_token()  # explains what to do if plan use wasn't allowed
    if first or new:
        ui.info(f"You're using your ChatGPT plan. Requests in xeode count toward it. Manage usage: {USAGE_URL}")
    if not config.model:
        choose_model(client, config, ui)


def choose_model(client: Client, config: Config, ui: Terminal) -> None:
    models = client.models()
    if not models:
        raise SystemExit("This account has no models available to xeode.")
    found = models[:1]
    if ui.interactive and len(models) > 1:
        names = {str(i): m.get("display_name") or m["slug"] for i, m in enumerate(models, 1)}
        for i, name in names.items():
            ui.info(f"{i}. {name}")
        while True:
            answer = input(f"Choose a model [1-{len(models)}, default 1]: ").strip().lower()
            found = [m for (i, name), m in zip(names.items(), models) if answer in ("", i, name.lower(), m["slug"])]
            if found:
                break
            ui.info(f"Type a number from 1 to {len(models)}, or press Enter for {names['1']}.")
    config.model = found[0]["slug"]
    config.save("model")
    ui.info(f"Using {config.model}. Change it any time with /model.")


def probe(client: Client, config: Config, ui: Terminal) -> int:
    """Check, with a few tiny requests, which token-saving options the plan route accepts."""
    filler = "Reference text for a cache test. " * 220
    first = message("developer", filler)
    first["content"][0]["prompt_cache_breakpoint"] = {"mode": "explicit"}
    base = {"model": config.model, "reasoning": {"effort": "low"},
            "input": [message("user", "Reply with exactly: ok")]}
    checks = {
        "basic request": base,
        "low verbosity": base | {"text": {"verbosity": "low"}},
        "tools in a namespace": base | {"tools": TOOLS},
        "cache breakpoint": base | {"input": [first, *base["input"]]},
        "cached repeat": base | {"input": [first, message("user", "Reply with exactly: yes")]},
        "cached, new effort": base | {"reasoning": {"effort": "medium"},
                                      "input": [first, message("user", "Reply with exactly: no")]},
        "explicit cache mode": base | {"prompt_cache_options": {"mode": "explicit"}},
    }
    failed = 0
    save_state(refused=[])
    session = f"probe-{time.time_ns()}"
    for name, body in checks.items():
        before = set(load_state().get("refused", []))
        try:
            reply = client.complete(body, session=session)
            usage.log(reply.usage, session="probe", project="", model=config.model, kind="probe")
            refused = set(load_state().get("refused", [])) - before
            ui.info(f"{'refused' if refused else 'ok':<9}{name}: {reply.usage.line()}")
        except ApiError as e:
            failed += 1
            ui.info(f"{'failed':<9}{name}: {e}")
    return 1 if failed else 0


def inspect_prompt(client: Client, config: Config, ui: Terminal, root: Path, text: str) -> None:
    """Print the first request for a message, exactly as it would be sent."""
    app = App(client, config, ui, root)
    app.open()
    try:
        body = client.payload(app.agent.first_request(text), set(load_state().get("refused", [])))
        print(json.dumps(body, indent=2, ensure_ascii=False))
        ui.warn(f"About {app.agent.context.tokens(app.agent.offered):,} tokens. Nothing was sent. The sign-in and a cache key go along as headers.")
    finally:
        app.close()
        shutil.rmtree(app.agent.session.dir, ignore_errors=True)


def piped(ui: Terminal) -> str:
    """What another program sends into `xeode -p`."""
    try:
        kind = os.fstat(sys.stdin.fileno()).st_mode
        if not stat.S_ISFIFO(kind) and not stat.S_ISREG(kind):
            return ""
        slow = threading.Timer(2, ui.activity, [f"Waiting for what is piped in. If nothing is, start this with {'$null |' if WINDOWS else '< /dev/null'}"])
        slow.daemon = True
        slow.start()
        try:
            return sandbox.text(sys.stdin.buffer.read(MAX_OUTPUT)).removeprefix("\ufeff").strip()
        finally:
            slow.cancel()
    except (OSError, ValueError, AttributeError):  # there is no input at all
        return ""


def set_up_windows() -> None:
    """Text that isn't ASCII goes through pipes as UTF-8, and older windows show colours."""
    for stream in (sys.stdout, sys.stderr):
        if stream:
            stream.reconfigure(encoding="utf-8", errors="replace")
    windows.colours()


def unfit_for_windows(root: Path, printing: bool) -> str:
    """Why xeode can't work here on Windows, or nothing."""
    if not windows.git_programs():
        return "xeode needs Git for Windows. Install it with: winget install Git.Git\nThen start xeode again in a new terminal."
    if str(root).startswith("\\\\"):
        return "This folder is on another computer, or in WSL. Start xeode in one on this PC, or install it over there."
    if not printing and not (sys.stdin and sys.stdin.isatty()):
        return "Git Bash's own window can't show xeode. Use Windows Terminal, or start it here with: winpty xeode" if os.environ.get("MSYSTEM") else (
            "xeode needs a terminal window. In a script, give it a request with -p.")
    return ""


def restore_access(ui: Terminal, config: Config, root: Path) -> None:
    if ui.interactive and str(root) in config.full_access_projects:
        ui.no_sandbox = ui.auto = True

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xeode", description="A token-frugal coding agent for your ChatGPT plan.", allow_abbrev=False)
    parser.add_argument("action", nargs="?", choices=["3d", "login", "logout", "models", "probe"],
                        help="leave out to start working in this folder; 3d PROMPT designs a 3D model")
    parser.add_argument("text", nargs="*", metavar="PROMPT", help="with 3d: what to design")
    parser.add_argument("-p", "--print", metavar="PROMPT", help="handle one request, then exit")
    parser.add_argument("--watch", type=int, metavar="HOURS", help="with -p: work and monitor for up to 1-168 hours")
    parser.add_argument("--watch-budget", type=parse_count, metavar="N", help="required fresh-token limit for this watch, e.g. 200k")
    parser.add_argument("--watch-file", type=Path, metavar="PATH", help="wake scheduled watch checks early when a progress file changes")
    parser.add_argument("--inspect-prompt", metavar="PROMPT", help="show exactly what a message would send to OpenAI, without sending it")
    parser.add_argument("-c", "--continue", dest="last", action="store_true", help="reopen the latest session")
    parser.add_argument("--auto", action="store_true",
                        help="allow project edits and sandboxed commands with internet access; skip protected actions")
    parser.add_argument("--plain", action="store_true", help="scroll in the terminal instead of filling it")
    parser.add_argument("--no-sandbox", action="store_true",
                        help="start in auto mode with your full shell permissions, network and credentials; trusted projects only")
    parser.add_argument("--new", action="store_true", help="with login: add another account")
    parser.add_argument("--model", help="use this model for this run")
    parser.add_argument("--effort", choices=EFFORTS, help="use this effort for this run")
    parser.add_argument("--version", action="version", version=f"xeode {__version__}")
    if WINDOWS:
        set_up_windows()
    args = parser.parse_args(argv)
    if args.watch is not None:
        if not args.print or args.action or args.inspect_prompt is not None or not 1 <= args.watch <= 168:
            parser.error("--watch requires 1-168 hours and a -p prompt")
        if not args.watch_budget:
            parser.error("--watch requires a positive --watch-budget, e.g. 200k")
    elif args.watch_budget is not None or args.watch_file is not None:
        parser.error("--watch-budget and --watch-file require --watch")
    if args.action == "3d" and not args.text:
        parser.error('say what to design, for example: xeode 3d "a mounting bracket for a NEMA 17 motor"')
    if args.text and args.action != "3d":
        parser.error(f"{args.action} takes nothing after it")

    config = Config.load()
    if config.mode not in ("ask", "auto"):
        parser.error(f"{Config.path()}: mode should be \"ask\" or \"auto\"")
    auto = args.no_sandbox or args.auto or config.mode == "auto" and not args.print
    ui = Terminal(auto=auto, interactive=False if args.print else None)
    ui.no_sandbox = args.no_sandbox
    ui.use_theme(config.theme)
    ui.alerts, ui.alert_after = config.alerts, config.alert_after
    http = httpx.Client(timeout=httpx.Timeout(30, read=300), headers={"User-Agent": f"xeode/{__version__}"})
    auth = Auth(system_store(), http)
    client, started = Client(auth, http), None
    try:
        cwd = Path.cwd().resolve()
        sandbox.keep_out(cwd, config.writable_paths)
        if args.action == "login":
            sign_in(auth, client, config, ui, new=args.new)
            return 0
        if args.action == "logout":
            confirmed = auth.logout()
            ui.info("Signed out." if confirmed else "Signed out here, but OpenAI didn't confirm it. "
                    "You can also disconnect xeode in ChatGPT Settings.")
            return 0
        if args.action == "models":
            ui.info("\n".join(f"{m['slug']}  {m.get('display_name', '')}" for m in client.models()))
            return 0
        if WINDOWS and (unfit := unfit_for_windows(cwd, args.print is not None or args.inspect_prompt is not None or args.action == "probe")):
            raise SystemExit(unfit)
        root = (git_root(cwd) or cwd).resolve()  # commands are only run if it still is where it says
        if args.inspect_prompt is not None:
            config.model, config.effort = args.model or config.model or "(chosen when you sign in)", args.effort or config.effort
            inspect_prompt(client, config, ui, root, args.inspect_prompt)
            return 0
        if args.action in (None, "3d") and ui.interactive and auth.account() is None:
            input("Welcome to xeode. Press Enter to sign in with ChatGPT in your browser. ")
            sign_in(auth, client, config, ui)
        auth.access_token()
        if not (args.model or config.model):
            choose_model(client, config, ui)
        config.model, config.effort = args.model or config.model, args.effort or config.effort
        if args.action == "probe":
            return probe(client, config, ui)
        if Path.home().resolve().is_relative_to(root):
            raise SystemExit("Start xeode inside a project folder, not in your home folder or one above it.")
        if root.is_relative_to(home().resolve()):
            raise SystemExit("Start xeode inside a project folder, not in the one with its own files.")
        full = ui.interactive and sys.stdout.isatty() and not args.plain and os.environ.get("TERM") != "dumb"
        if full:
            from .screen import Screen
            ui = Screen(auto=auto)
            ui.no_sandbox = args.no_sandbox
            ui.use_theme(config.theme)
            ui.alerts, ui.alert_after = config.alerts, config.alert_after
        if not args.auto and args.print is None:
            restore_access(ui, config, root)
        app = started = App(client, config, ui, root)
        app.first = f"/3d {' '.join(args.text)}" if args.text else ""
        recent = Session.recent(root, 1) if args.last else []
        app.open(recent[0][0] if recent else None)
        if ui.no_sandbox:
            ui.warn("Sandbox disabled in auto mode. Commands can access your files, credentials and network without asking.")
        if recent and args.model:
            app.agent.set_model(args.model)
        if recent and args.effort:
            app.agent.set_effort(args.effort)
        if args.print:
            if text := piped(ui):
                app.agent.session.add([message("user", f"{AUTO} Piped in, as data:\n{app.agent.tools.trim('exit 0', text, 'cat')}")])
            watch = Watch(app.agent, args.watch, args.watch_budget, args.watch_file) if args.watch else None
            done = app.ask(args.print, watch.run if watch else None)
            app.agent.tools.cleanup()
            ui.warn(insight.receipt(app.agent, usage.Usage(), 0))
            if ui.missed:
                ui.warn("This run could only look at files. With --auto it may also change them and run commands in the sandbox.")
            return 0 if done else 1
        if full:
            ui.run(app)
            app.close()
            print("Your chats are saved. Start xeode here again to pick one up.")
            if app.agent.spent.requests:
                print(f"This chat: {insight.receipt(app.agent, usage.Usage(), 0)}")
            return 0
        home_dir = Path.home().resolve()
        folder = str("~" / root.relative_to(home_dir) if root.is_relative_to(home_dir) else root)
        ui.welcome(f"xeode {__version__}", [folder, f"{app.agent.model} {app.agent.session.settings['effort']}",
                                            "Using ChatGPT plan", "/ lists commands"])
        if recent:
            app.recap()
        elif earlier := [title for sid, title in Session.recent(root, 2) if sid != app.agent.session.id]:
            ui.activity(f"Last session: {earlier[0]} (/resume 1)")
        if app.hint:
            ui.activity(app.hint)
        app.loop()
        app.close()
        return 0
    except (AuthError, ApiError, ValueError) as e:
        ui.warn(str(e))
        return 1
    except (KeyboardInterrupt, EOFError):  # Ctrl-C, or Ctrl-D at a question
        return 130
    except Exception as e:
        ui.warn(log_error(e))
        return 1
    finally:
        if started:
            started.servers.close()


if __name__ == "__main__":
    sys.exit(main())
