"""Command line and prompt loop."""
from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

import httpx

from . import __version__, usage
from .agent import Agent, Stopped
from .api import ApiError, Client
from .auth import Auth, AuthError
from .config import Config, home, load_state, save_state
from .context import message, text_of
from .credentials import KeychainStore
from .journal import UndoConflict, git_root
from .output import estimate
from .prompts import TOOLS
from .session import Session
from .ui import Terminal
from .usage import USAGE_URL

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
HELP = """\
/context            what's using space; /context show|pin|unpin|drop N
/compact            summarize the conversation now
/cost               tokens used, by session, project and overall
/budget [N|off]     limit this session's tokens, e.g. /budget 200k
/undo               reverse the files changed by the last turn
/new, /resume [ID]  start or reopen a session
/model [NAME]       list or change the model
/effort [LEVEL]     none, minimal, low, medium, high, xhigh or max
/quit               leave (sessions save themselves)
Enter sends; Esc then Enter adds a line. Ctrl-C stops the current work."""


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

    def ask(self, text: str) -> bool:
        """Run one turn. Returns whether it finished."""
        try:
            self.agent.turn(text)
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
        self.ui.info(HELP)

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
        rows = [f"{name:<24}{tokens:>9,}" for name, tokens in sections.items()]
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
        files = self.agent.journal.undo()
        if not files:
            self.ui.info("Nothing to undo.")
            return
        self.agent.tools.forget()
        self.agent.session.add([message("user", "I undid your last file changes: " + ", ".join(files))])
        self.ui.info("Undone: " + ", ".join(files))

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
        return (f" {agent.model}, {agent.session.settings['effort']} | context {agent.context.tokens(TOOLS) / 1000:.1f}k"
                f" | session {agent.spent.fresh / 1000:.1f}k new + {agent.spent.cached / 1000:.1f}k cached"
                " | Using ChatGPT plan, /cost to manage")

    def loop(self) -> None:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import WordCompleter
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.key_binding import KeyBindings

        keys = KeyBindings()

        @keys.add("escape", "enter")
        def _(event):
            event.current_buffer.insert_text("\n")

        names = [f"/{n[3:]}" for n in dir(self) if n.startswith("do_")] + ["/quit"]
        history = home() / "history"
        history.touch(mode=0o600)
        prompt = PromptSession(history=FileHistory(str(history)), key_bindings=keys, bottom_toolbar=self.toolbar,
                               completer=WordCompleter(names, sentence=True), complete_while_typing=False)
        while True:
            try:
                line = prompt.prompt("> ").strip()
            except KeyboardInterrupt:
                continue
            except EOFError:
                break
            if line.startswith("/"):
                if not self.command(line):
                    break
            elif line:
                before = self.agent.spent
                self.ask(line)
                after = self.agent.spent
                self.ui.activity(f"{after.fresh - before.fresh:,} new tokens, {after.cached - before.cached:,} cached")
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
        "cache breakpoint (write)": base | {"input": [first, *base["input"]]},
        "cache breakpoint (read)": base | {"input": [first, message("user", "Reply with exactly: yes")]},
        "explicit cache mode": base | {"prompt_cache_options": {"mode": "explicit"}},
        "effort change mid-session": base | {"input": [
            {"type": "configuration_update", "reasoning": {"effort": "medium"}}, *base["input"]]},
    }
    failed = 0
    save_state(refused=[])
    for name, body in checks.items():
        before = set(load_state().get("refused", []))
        try:
            reply = client.complete(body)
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
        ui.info(f"xeode {__version__} in {root}\nUsing ChatGPT plan. /help lists commands.")
        app.loop()
        return 0
    except (AuthError, ApiError, ValueError) as e:
        ui.warn(str(e))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
