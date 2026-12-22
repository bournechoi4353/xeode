"""Command line and prompt loop."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

import httpx

from . import __version__, commands, insight, themes, usage
from .agent import Agent, Stopped
from .api import ApiError, Client
from .auth import Auth, AuthError
from .config import Config, home, load_state, save_state, write_atomic
from .context import AUTO, message, text_of, typed
from .credentials import KeychainStore
from .journal import UndoConflict, git_root
from .output import clean, estimate
from .prompts import TOOLS
from .session import Session
from .tools import MAX_OUTPUT
from .ui import Terminal, short
from .usage import USAGE_URL

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
COMMANDS = {  # name: (arguments, description)
    "context": ("[show|pin|unpin|drop N]", "what's using space"),
    "compact": ("", "summarize the conversation now"),
    "cost": ("", "tokens used, by session, project and overall"),
    "budget": ("[N|off]", "limit this session's tokens, e.g. 200k"),
    "why": ("", "what used the tokens last turn, and how to use fewer"),
    "plan": ("[TEXT]", "plan mode on or off: look, but don't change files (Shift-Tab)"),
    "go": ("[NOTE]", "leave plan mode and carry out the plan"),
    "btw": ("QUESTION", "ask something without adding it to the conversation"),
    "undo": ("", "reverse the files changed by the last turn"),
    "redo": ("", "put back what /undo or /rewind reversed"),
    "rewind": ("[N [chat]]", "go back to an earlier message; chat keeps the files"),
    "check": ("[COMMAND|off]", "run this after edits; only failures reach the model"),
    "map": ("[on|off]", "show the code map, or add it to new sessions"),
    "new": ("", "start a new session"),
    "resume": ("[N]", "list or reopen earlier sessions"),
    "model": ("[NAME]", "list or change the model"),
    "effort": ("[LEVEL]", ", ".join(EFFORTS)),
    "theme": ("[NAME]", "list or change colours"),
    "vim": ("", "vim keys on or off"),
    "alerts": ("[off|bell|desktop]", "how to tell you when long work finishes"),
    "help": ("", "list commands"),
    "quit": ("", "leave (sessions save themselves)"),
}
HELP = "\n".join(f"{f'/{name} {args}':<34}{about}" for name, (args, about) in COMMANDS.items()) + """
@FILE or @FILE#20-45 attaches a file; @PICTURE.png attaches an image.
!COMMAND runs a command yourself; !!COMMAND also shows its output to the model.
Your own commands go in .xeode/commands/NAME.md or ~/.xeode/commands/NAME.md.
Enter sends; Ctrl-J or Esc then Enter adds a line. Ctrl-C stops the current work; Ctrl-D quits."""
MAP_TOKENS = 1_000


def bar(part: int, whole: int, width: int = 16) -> str:
    filled = min(width, round(width * part / whole)) if whole else 0
    return "█" * filled + "░" * (width - filled)


def parse_count(text: str) -> int:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([km]?)", text.lower().replace(",", "").replace("_", ""))
    if not match:
        raise ValueError(f"{text!r} isn't a number like 200k")
    return int(float(match[1]) * {"": 1, "k": 1_000, "m": 1_000_000}[match[2]])


class App:
    def __init__(self, client: Client, config: Config, ui: Terminal, root: Path):
        self.client, self.config, self.ui, self.root = client, config, ui, root
        self.agent: Agent | None = None
        self._lock = None
        self.custom = commands.load(root)
        self.draft = ""  # text to start the next prompt with

    def open(self, session_id: str | None = None) -> None:
        session = Session(self.root, session_id)
        lock = open(session.dir / "lock", "w")
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:  # Windows: added with the Windows milestone
            pass
        except BlockingIOError:
            lock.close()
            raise ValueError("That session is open in another window.") from None
        self.agent, self._lock = Agent(self.client, self.config, session, self.ui), lock

    def ask(self, text: str, action=None) -> bool:
        """Run one turn. Returns whether it finished."""
        try:
            (action or self.agent.turn)(text)
            return True
        except KeyboardInterrupt:
            self.ui.warn("Stopped. Files already changed are kept; /undo reverses them.")
        except (Stopped, ApiError, AuthError) as e:
            self.ui.warn(str(e))
        return False

    # -- slash commands ---------------------------------------------------

    def command(self, line: str) -> bool:
        """Handle a slash command. Returns False to quit."""
        name, _, rest = line[1:].partition(" ")
        if name in ("quit", "exit"):
            return False
        handler = getattr(self, f"do_{name}", None) if name.isalpha() else None
        if not handler and name in self.custom:
            self.work(self.custom[name].fill(rest.strip()))
            return True
        if not handler:
            self.ui.warn(f"Unknown command /{name}. Try /help.")
            return True
        try:
            handler(rest.strip())
        except (ValueError, UndoConflict, ApiError, AuthError) as e:
            self.ui.warn(str(e))
        except KeyboardInterrupt:
            self.ui.warn("Stopped.")
        return True

    def do_help(self, _):
        mine = [f"{'/' + name:<34}{command.about}" for name, command in self.custom.items() if name not in COMMANDS]
        self.ui.info("\n".join([HELP, *mine]))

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
        sections["tool definitions"] = estimate(str(TOOLS))
        for entry in context.entries:
            sections[entry.section] += entry.tokens
        whole = sum(sections.values())
        rows = [f"{name:<24}{tokens:>9,}  {bar(tokens, whole)}" for name, tokens in sections.items()]
        rows.append(f"{'total':<24}{context.tokens(TOOLS):>9,}  (summarized above {self.config.compact_at:,})")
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
        summaries = usage.total(usage.read(session=self.agent.session.id, kind="compact"))
        if summaries.requests:
            text.append(f"of which summaries: {summaries.line()}")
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
        self.ui.info("Rewound." + (f" Files restored: {', '.join(files)}. /redo puts them back." if files else
                                   " Files were left alone." if option else " No files needed restoring."))

    def do_why(self, _):
        self.ui.info(insight.why(self.agent))

    def do_plan(self, rest):
        if rest:
            self.agent.session.set(plan=True)
            self.work(rest)
            return
        self.toggle_plan()
        self.ui.info("Plan mode on: files won't be changed. /go carries out the plan." if self.agent.tools.planning
                     else "Plan mode off.")

    def toggle_plan(self):
        self.agent.session.set(plan=not self.agent.tools.planning)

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
        self.ui.info(f"After edits: {check}\nIt runs in the sandbox without asking, and without network access."
                     if check else "No automatic check. Set one with, for example, /check pytest -q")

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

    def do_theme(self, rest):
        if rest:
            self.ui.use_theme(rest)
            self.config.theme = rest
            self.config.save("theme")
        roles = " ".join(self.ui.paint(role, role) for role in self.ui.theme)
        self.ui.info(f"Theme: {self.config.theme}. Available: {', '.join(themes.names())}")
        print(roles)

    def do_vim(self, _):
        self.config.vim = not self.config.vim
        self.config.save("vim")
        self.ui.info("Vim keys " + ("on." if self.config.vim else "off."))

    def do_alerts(self, rest):
        if rest:
            if rest not in ("off", "bell", "desktop"):
                raise ValueError("Choose off, bell or desktop.")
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
        args = [os.environ.get("SHELL") or "/bin/sh", "-c", command]
        output = bytearray()
        process = subprocess.Popen(args, cwd=self.root, stdout=subprocess.PIPE if share else None,
                                   stderr=subprocess.STDOUT if share else None)
        try:
            while share and (chunk := os.read(process.stdout.fileno(), 65536)):
                sys.stdout.write(chunk.decode("utf-8", "replace"))
                sys.stdout.flush()
                output += chunk[:max(0, MAX_OUTPUT - len(output))]
            process.wait()
        except KeyboardInterrupt:  # Ctrl-C reached the command too
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if process.returncode:
            self.ui.activity(f"exit {process.returncode}")
        if share:
            shared = self.agent.tools.trim(f"exit {process.returncode}", output.decode("utf-8", "replace"))
            self.agent.session.add([message("user", f"{AUTO} The user ran `{command}`:\n{shared}")])
            self.ui.activity(f"added about {short(estimate(shared))} tokens to the conversation")

    def do_new(self, _):
        old = self.agent
        self.open()
        old.tools.cleanup()
        self.ui.info("New session.")

    def do_resume(self, rest):
        recent = [s for s in Session.recent(self.root) if s[0] != self.agent.session.id]
        if not rest:
            self.ui.info("\n".join(f"{i}. {title}  ({sid})" for i, (sid, title) in enumerate(recent, 1))
                         + "\nUse /resume N." if recent else "No earlier sessions here.")
            return
        ids = [sid for sid, _ in recent]
        target = ids[int(rest) - 1] if rest.isdigit() and 0 < int(rest) <= len(ids) else rest
        if target not in ids:
            raise ValueError("No such session. /resume lists them.")
        old = self.agent
        self.open(target)
        old.tools.cleanup()
        self.ui.info(f"Resumed {target}, about {self.agent.context.tokens(TOOLS):,} tokens of context.")
        self.recap()

    def recap(self) -> None:
        """Show where a reopened session left off."""
        for role in ("user", "assistant"):
            texts = [text_of(e.item) for e in self.agent.context.entries if e.item.get("role") == role
                     and (role == "assistant" or typed(e.item))]
            if texts:
                self.ui.activity(f"{'You' if role == 'user' else 'xeode'}: {' '.join(texts[-1].split())}")

    def do_model(self, rest):
        if not rest:
            models = "\n".join(f"{m['slug']}  {m.get('display_name', '')}" for m in self.client.models())
            self.ui.info(f"{models}\nCurrent: {self.agent.model}")
            return
        if rest not in [m["slug"] for m in self.client.models()]:
            raise ValueError(f"{rest} isn't available on this account. /model lists the choices.")
        self.agent.set_model(rest)
        self.config.model = rest
        self.config.save("model")
        self.ui.info(f"Using {rest}. The next request can't reuse the old model's cache.")

    def do_effort(self, rest):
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
        used = agent.context.tokens(TOOLS)
        parts = [f"{agent.model} {agent.session.settings['effort']}",
                 f"context {bar(used, self.config.compact_at, 8)} {short(used)}/{short(self.config.compact_at)}",
                 f"{short(agent.spent.fresh)} new, {short(agent.spent.cached)} cached",
                 "Using ChatGPT plan, /cost to manage"]
        if saved := insight.saved(agent):
            parts[2] += f", ~{short(saved)} avoided"
        if budget := agent.session.settings.get("budget"):
            parts[2] += f", budget {agent.spent.fresh * 100 // budget}%"
        width = shutil.get_terminal_size().columns
        if agent.tools.planning:
            parts.insert(0, "PLAN MODE")
        while len(" " + " | ".join(parts)) > width and len(parts) > 1:
            parts.pop(-2)  # the plan notice always stays
        return " " + " | ".join(parts)

    def work(self, text: str, action=None) -> None:
        """Run one turn, then say what it used."""
        before, began = self.agent.spent, time.monotonic()
        self.ui.waiting_since = began
        done = self.ask(text, action)
        after = self.agent.spent
        if requests := after.requests - before.requests:
            self.ui.activity(f"{short(after.fresh - before.fresh)} new tokens, {short(after.cached - before.cached)} "
                             f"cached, {requests} request{'s' * (requests > 1)}, {time.monotonic() - began:.0f}s")
        if done and not action and self.agent.tools.planning:
            self.ui.activity("Plan mode: /go carries this out, or reply to change it.")
        self.ui.alert("Finished" if done else "Stopped")

    def names(self) -> dict[str, str]:
        """Every slash command and what it does."""
        return {n: c.about for n, c in self.custom.items()} | {n: about for n, (_, about) in COMMANDS.items()}

    def loop(self) -> None:
        from . import prompt
        session = prompt.build(self)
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
            if line.startswith("/") and re.match(r"/[\w-]+(\s|$)", line):
                if not self.command(line):
                    break
            elif line.startswith("!"):
                self.shell(line)
            elif line:
                self.work(line)
        self.agent.tools.cleanup()


def choose_model(client: Client, config: Config, ui: Terminal) -> None:
    models = client.models()
    if not models:
        raise SystemExit("This account has no models available to xeode.")
    choice = models[0]
    if ui.interactive and len(models) > 1:
        for i, m in enumerate(models, 1):
            ui.info(f"{i}. {m.get('display_name') or m['slug']}")
        answer = input(f"Choose a model [1-{len(models)}, default 1]: ").strip()
        if answer.isdigit() and 0 < int(answer) <= len(models):
            choice = models[int(answer) - 1]
    config.model = choice["slug"]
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="xeode", description="A token-frugal coding agent for your ChatGPT plan.")
    parser.add_argument("action", nargs="?", choices=["login", "logout", "models", "probe"],
                        help="leave out to start working in this folder")
    parser.add_argument("-p", "--print", metavar="PROMPT", help="handle one request, then exit")
    parser.add_argument("-c", "--continue", dest="last", action="store_true", help="reopen the latest session")
    parser.add_argument("--auto", action="store_true",
                        help="don't ask before project edits and sandboxed commands (network still asks)")
    parser.add_argument("--new", action="store_true", help="with login: add another account")
    parser.add_argument("--model", help="use this model for this run")
    parser.add_argument("--effort", choices=EFFORTS, help="use this effort for this run")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    config, ui = Config.load(), Terminal(auto=args.auto, interactive=False if args.print else None)
    ui.use_theme(config.theme)
    ui.alerts, ui.alert_after = config.alerts, config.alert_after
    http = httpx.Client(timeout=httpx.Timeout(30, read=300), headers={"User-Agent": f"xeode/{__version__}"})
    auth = Auth(KeychainStore(), http)
    client = Client(auth, http)
    try:
        if args.action == "login":
            first = auth.account() is None
            record = auth.login(new_account=args.new)
            ui.info(f"Signed in as {record.get('email') or 'your account'}.")
            auth.access_token()  # explains what to do if plan use wasn't allowed
            if first or args.new:
                ui.info(f"You're using your ChatGPT plan. Requests in xeode count toward it. Manage usage: {USAGE_URL}")
            if not config.model:
                choose_model(client, config, ui)
            return 0
        if args.action == "logout":
            confirmed = auth.logout()
            ui.info("Signed out." if confirmed else "Signed out here, but OpenAI didn't confirm it. "
                    "You can also disconnect xeode in ChatGPT Settings.")
            return 0
        if args.action == "models":
            ui.info("\n".join(f"{m['slug']}  {m.get('display_name', '')}" for m in client.models()))
            return 0
        auth.access_token()
        if not (args.model or config.model):
            choose_model(client, config, ui)
        config.model, config.effort = args.model or config.model, args.effort or config.effort
        if args.action == "probe":
            return probe(client, config, ui)
        cwd = Path.cwd().resolve()
        root = git_root(cwd) or cwd
        if root == Path.home().resolve():
            raise SystemExit("Start xeode inside a project folder, not your home folder.")
        app = App(client, config, ui, root)
        recent = Session.recent(root, 1) if args.last else []
        app.open(recent[0][0] if recent else None)
        if recent and args.model:
            app.agent.set_model(args.model)
        if recent and args.effort:
            app.agent.set_effort(args.effort)
        if args.print:
            done = app.ask(args.print)
            app.agent.tools.cleanup()
            ui.warn(app.agent.spent.line())
            return 0 if done else 1
        home_dir = Path.home().resolve()
        folder = f"~/{root.relative_to(home_dir)}" if root.is_relative_to(home_dir) else str(root)
        ui.welcome(f"xeode {__version__}", [folder, f"{app.agent.model} {app.agent.session.settings['effort']}",
                                            "Using ChatGPT plan", "/ lists commands"])
        if recent:
            app.recap()
        elif earlier := [title for sid, title in Session.recent(root, 2) if sid != app.agent.session.id]:
            ui.activity(f"Last session: {earlier[0]} (/resume 1)")
        app.loop()
        return 0
    except (AuthError, ApiError, ValueError) as e:
        ui.warn(str(e))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
