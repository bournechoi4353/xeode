"""The agent loop: send context, run the tools asked for, repeat until there are none."""
from __future__ import annotations

import hashlib
import platform
import re
import time

from . import codemap, mentions, record, sandbox, usage, windows
from .api import ApiError, Client
from .config import WINDOWS, Config
from .context import AUTO, CALLS, Entry, item_tokens, message, pictures, result, text_of, typed
from .journal import Journal, git_root
from .output import clip_line, estimate, preview, shows_failures
from .pieces import Pieces
from .prompts import (CHECK_OFF, CHECK_ON, DESIGN_RULES, LEFT_OUT, MCP_HOW, MCP_OFF, MCP_OFFERED, MCP_ON, MCP_TOOL, NEXT_PART, PLAN_OFF, PLAN_ON,
                      RULES, SIDE_QUESTION, SMALL_RULES, SMALL_TOOLS, SUMMARY_REQUEST, TOO_MUCH, TOOLS)
from .servers import Servers
from .session import Failures, Session, project_dir
from .tools import Toolbox, ToolError

CACHE_SECONDS = 30 * 60
KEEP_USER_TOKENS = 2_000  # user messages carried word for word through a summary
DESIGN_CONTEXT, DESIGN_STEPS = 200_000, 500  # for work on a 3D design, in place of compact_at and max_steps

# How a model closes when it stopped early. Small models do that with big requests, and say so: of the 2,000 closings saved while this
# was written, these matched 223 of the 479 from gpt-6.1-terra, and none about code from the bigger models.
PARTLY = re.compile(r"\b(?:incomplete|unfinished|partial(?:ly)?|unimplemented|(?:only|just) (?:implements? )?(?:a |some |the )?(?:\w+ )?"
                    r"(?:subset|part|portion|basics)|starting point|remaining (?:\w+ )?(?:features?|functionality|requirements?|parts?|work)|"
                    r"(?:not|\w+n['’]t)(?: \w+){0,2} (?:implement|support|cover|meet|finish|complete)(?:ed|s)?)\b", re.I)
# These may also tell what a program does, as in "None if the header is missing".
MISSING = re.compile(r"\A(?!.*\b(?:if|when|unless|whether)\b).*\b(?:(?:are|still|remains?) missing|(?:still|remains?) (?:unsupported|outstanding)|"
                     r"missing (?:features?|parts?|functionality|methods?)|lacks?|not yet (?:an?|the|fully|\w+-(?:comp|conf)\w+)|"
                     r"not (?:yet )?(?:fully|completely) (?:[\w.-]+ ){0,3}?(?:compatible|conformant|compliant|complete|implemented|supported))\b", re.I | re.S)
GAVE_UP = re.compile(r"\b(?:could ?n['’]t|could not|can['’]t|cannot|was(?:n['’]t| not) able to|unable to|did(?:n['’]t| not)|have(?:n['’]t| not))"
                     r"(?:(?: \w+){0,2} (?:implement|complete|finish|deliver)(?:e?d)?|(?: \w+){0,2} buil[dt]| honestly claim|"
                     r"[^.!?\n]{0,200} in (?:this|one|a single) (?:response|reply|turn))\b", re.I)
# Reasons that asking again doesn't change, such as a push without a login. The sandbox isn't one: what it refuses in /tmp works elsewhere.
OUTSIDE = re.compile(r"\b(?:network|offline|internet|declined?|push(?:ed|ing)?|log(?:ged)? ?in|sign(?:ed)? ?in|authenticat\w+|credentials?|"
                     r"passwords?|account|install(?:ed)?|without (?:your|knowing)|need (?:you|your)|find|locate|(?:\w+n['’]t|not) (?:exist|found)|no such)\b", re.I)
# How often to ask for the rest, and after how many answers in a row that brought nothing to stop. A turn that has written this many tokens
# isn't asked: by then most of the job is there, and in our runs what followed was long testing and small fixes at the price of all the rest.
LEFT_OUT_MOST, LEFT_OUT_IDLE, LEFT_OUT_WRITTEN = 4, 3, 8_000
ASKED = "?"  # in place of the names of MCP servers: the model knows how the user can connect one


class Stopped(Exception):
    """The turn paused for a reason the user should see."""


def model_version(name: str) -> tuple[int, int]:
    match = re.search(r"gpt-(\d+)(?:\.(\d+))?", name)
    return (int(match[1]), int(match[2] or 0)) if match else (0, 0)


class Agent:
    def __init__(self, client: Client, config: Config, session: Session, ui, servers: Servers | None = None):
        self.client, self.config, self.session, self.ui = client, config, session, ui
        self.journal = Journal(session.root, session.dir, session.id)
        self.journal.turn = max(self.journal.turn, session.turn)
        self.tools = Toolbox(session, config, ui, self.journal, servers)
        self.context = session.context
        self.spent = usage.total(usage.read(session=session.id))
        self._compact_after = config.compact_at
        self._warned = False
        self._mcp_problem = ""  # with the settings of MCP servers, as last shown
        self._checked = 0  # changes this turn that the automatic check has seen
        self.doing, self.pieces = "Working", Pieces(self)
        if not self.context.prefix:
            session.reset(self._prefix(), [])
        if "model" not in session.settings:  # new, or it was cut short while being created
            session.set(model=config.model, effort=config.effort,
                        budget=config.budget, agents=self._agents_hash())

    # -- fixed start of the context ---------------------------------------

    def _agents_text(self) -> str:
        try:
            return (self.session.root / "AGENTS.md").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""

    def _agents_hash(self) -> str:
        return hashlib.sha256(self._agents_text().encode()).hexdigest()

    def _limited(self, name: str, text: str, tokens: int) -> str:
        short, cut = preview(text, tokens)
        if cut:
            self.ui.warn(f"{name} is over its {tokens:,}-token limit, so only part of it is loaded.")
            short += f"\n[shortened; read {name} for the rest]"
        return short

    def _prefix(self) -> list[dict]:
        """Rules first (same for every project), then project notes."""
        root = self.session.root
        # Without this line the model searches for them, on most messages.
        files = self.tools.files(root) if git_root(root) else root.glob("*/AGENTS.md")  # a plain folder can be huge
        others = [clip_line(" ".join(p.relative_to(root).as_posix().split()), 100) for p in files if p.name == "AGENTS.md" and p.parent != root]
        agents = self._agents_text()
        where = [*(["below"] if agents else []), *others[:20]]
        there = [name for name in ("python", "python3") if (found := sandbox.which(name)) and not windows.is_offer(found)]
        python = ", python3 but no python" if there == ["python3"] else ", python but no python3" if WINDOWS and there == ["python"] else ""  # as on every new Mac, and PC
        shell = "; commands run in Git Bash and can read only this project and installed programs" if WINDOWS else ""
        parts = [f"Project: {root.as_posix()}\nSystem: {platform.system()} {platform.machine()}{python}{shell}\n"
                 f"AGENTS.md files: {', '.join(where) or 'none'}" + (" (read one before changing files in its folder)" if others else "")]
        if self.small and all(p.name in (".git", ".DS_Store") for p in root.iterdir()):  # it would spend a step on finding that out
            parts[0] += "\nThe project is empty: there are no files yet."
        if sandbox.which("xeode3d"):
            parts[0] += "\n" + DESIGN_RULES
        if agents:
            parts.append("AGENTS.md:\n" + self._limited("AGENTS.md", agents, self.config.agents_tokens))
        try:
            plan = (root / "PLAN.md").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            plan = ""
        if plan:
            parts.append("PLAN.md:\n" + self._limited("PLAN.md", plan, self.config.plan_tokens))
        notes, budget = [], self.config.failures_tokens
        for note in reversed(Failures(root).all()):
            budget -= estimate(note)
            if budget < 0:
                break
            notes.append(f"- {note}")
        if notes:
            parts.append("Approaches that already failed here:\n" + "\n".join(reversed(notes)))
        if self.config.map_tokens and (code := self.code_map(self.config.map_tokens)):
            parts.append("Code map, partial (file: names it defines):\n" + code)
        return [message("developer", self.rules), self.kept(message("developer", "\n\n".join(parts)))]

    def kept(self, item: dict) -> dict:
        """Mark where a later context may differ from this one: up to there, it can start from the cache."""
        if model_version(self.model) >= (5, 6):
            item["content"][0]["prompt_cache_breakpoint"] = {"mode": "explicit"}
        return item

    def code_map(self, tokens: int) -> str:
        return codemap.build(self.session.root, self.tools.files(self.session.root), tokens)

    # -- notes sent when a setting changes, so earlier context stays cached ----

    @property
    def check_path(self):
        return project_dir(self.session.root) / "check"

    @property
    def check_command(self) -> str:
        """Kept outside the project, so a cloned repo can't choose what runs."""
        try:
            return self.check_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _tell(self, asked: str = "") -> None:
        """Tell the model about settings that changed since it was last told. asked: what the user says now."""
        settings, check = self.session.settings, self.check_command
        if self._agents_hash() != settings.get("agents"):
            note = self._limited("AGENTS.md", self._agents_text() or "(removed)", self.config.agents_tokens)
            self.session.add([message("developer", f"AGENTS.md changed and now reads:\n{note}")])
            self.session.set(agents=self._agents_hash())
        if settings.get("check_told", "") != check:
            self.session.add([message("developer", CHECK_ON.format(check) if check else CHECK_OFF)])
            self.session.set(check_told=check)
        if settings.get("plan_told", False) != self.tools.planning:
            self.session.add([message("developer", PLAN_ON if self.tools.planning else PLAN_OFF)])
            self.session.set(plan_told=self.tools.planning)
        self._tell_servers(asked)

    def _tell_servers(self, asked: str) -> None:
        """Without MCP servers nothing is sent about them, unless the user speaks of them."""
        servers, told = self.tools.servers, self.session.settings.get("mcp_told", "")
        now = ", ".join(servers.names())
        if servers.problem and servers.problem != self._mcp_problem:
            self.ui.warn(f"MCP servers: {servers.problem}")
        self._mcp_problem = servers.problem
        if now and told != now:
            tool = [] if self.session.settings.get("mcp_tool") else [MCP_TOOL]
            self.session.add([*tool, message("developer", MCP_ON.format(now))])
            self.session.set(mcp_told=now, mcp_tool=True)
        elif not now and told not in ("", ASKED):
            self.session.add([message("developer", MCP_OFF)])
            self.session.set(mcp_told="")
        elif not now and not told and re.search(r"\bmcps?\b", asked, re.I):
            offers = ", ".join(servers.offers())
            self.session.add([message("developer", MCP_HOW + (MCP_OFFERED.format(offers) if offers else ""))])
            self.session.set(mcp_told=ASKED)

    # -- requests ---------------------------------------------------------

    @property
    def model(self) -> str:
        return self.session.settings.get("model") or self.config.model

    @property
    def small(self) -> bool:
        return any(name in self.model for name in self.config.small_models)

    @property
    def rules(self) -> str:
        return SMALL_RULES if self.small else RULES

    @property
    def offered(self) -> list[dict]:
        """The tools, as this model gets them."""
        return SMALL_TOOLS if self.small else TOOLS

    @property
    def compact_at(self) -> int:
        """Tokens in context before it is summarized."""
        return max(self.config.compact_at, DESIGN_CONTEXT if self.tools.designing else 0)

    def _verbosity(self) -> str:
        """Low also shortens code, so a 3D design gets more. Measured on the plan route: a change here loses the
        cached prefix, so it lasts until the history is replaced."""
        if self.tools.designing and not self.session.settings.get("wordy"):
            self.session.set(wordy=True)
        return "medium" if self.config.verbosity == "low" and self.session.settings.get("wordy") else self.config.verbosity

    def body(self) -> dict:
        settings = self.session.settings
        return {
            "model": settings["model"],
            "input": self.context.items(),
            "tools": self.offered,
            "parallel_tool_calls": True,
            "reasoning": {"effort": settings["effort"]},
            "text": {"verbosity": self._verbosity()},
        }

    def first_request(self, text: str) -> dict:
        """What a new chat would send for a message."""
        self._tell(text)
        self.session.add([message("user", text), *mentions.attach(text, self.tools)], turn=1)
        return self.body()

    def _send(self, body: dict, kind: str, on_text=lambda _: None):
        with self.ui.busy("Summarizing" if kind == "compact" else self.doing):
            reply = self.client.complete(body, on_text, self.ui.warn, session=self.session.id)
        usage.log(reply.usage, session=self.session.id, project=str(self.session.root),
                  model=body["model"], kind=kind, turn=self.journal.turn)
        self.spent += reply.usage
        return reply

    def set_effort(self, effort: str) -> None:
        """Measured on the plan route: changing this between requests keeps the cached prefix."""
        self.session.set(effort=effort)

    def set_model(self, model: str) -> None:
        before = self.rules
        self.session.set(model=model)
        if self.rules != before:  # this costs nothing, because each model has its own cache
            self.session.set_prefix([message("developer", self.rules), *self.context.prefix[1:]])

    def _check_budget(self) -> None:
        budget = self.session.settings.get("budget") or 0
        if not budget:
            return
        if self.spent.fresh >= budget:
            raise Stopped(f"Session budget reached ({self.spent.fresh:,} of {budget:,} tokens). "
                          "Raise it with /budget, then say continue.")
        if self.spent.fresh >= budget * 0.8 and not self._warned:
            self._warned = True
            self.ui.warn(f"{self.spent.fresh * 100 // budget}% of this session's token budget is used.")

    # -- turns ------------------------------------------------------------

    @property
    def cold(self) -> bool:
        return bool(self.session.last_reply) and time.time() - self.session.last_reply > CACHE_SECONDS

    def _confirm_cost(self, new: list[dict]) -> None:
        """Ask before a message that will send a lot at the full, uncached rate."""
        added = sum(map(item_tokens, new))
        resent = self.context.uncached(self.offered)
        if self.cold:
            resent = self.context.tokens(self.offered) - max(self._shorter()[1], 0)
        limit = self.config.warn_tokens
        if not limit or added + resent < limit:
            return
        why = ("the cache has probably expired" if self.cold else
               "earlier context changed, so its cache is lost" if resent > added else "the attached files are large")
        if not self.ui.ask(f"This sends about {added + resent:,} uncached tokens, because {why}. Send it?"):
            self.tools.forget()  # attached files were read but never sent
            raise Stopped("Not sent. /new starts fresh, /compact shortens this session, /context shows what's large.")

    def turn(self, text: str) -> str:
        """Handle one user message. Returns the final reply text."""
        self._check_budget()
        new = [message("user", text), *mentions.attach(text, self.tools)]
        self._confirm_cost(new)
        self.journal.begin_turn()
        self._checked, self.doing, self.tools.refused = 0, "Working", False
        self.pieces.begin()
        if self.cold:
            self._shorten()
        self._tell(text)
        self.session.add(new, turn=self.journal.turn)
        question = text.rstrip().endswith("?")  # "I can't" may be the answer to it
        fixes = steps = asked = idle = there = written = 0
        while steps < max(self.config.max_steps, DESIGN_STEPS if self.tools.designing else 0):
            steps += 1
            self._check_budget()
            if self.context.tokens(self.offered) > max(self._compact_after, self.compact_at):
                self.compact(working=True)
            reply = self._request()
            written += reply.usage.output
            calls = [item for item in reply.items if item.get("type") in CALLS]
            text = self._run_calls(calls) if calls else reply.text
            if calls and not text:
                if self.pieces.handed(self.context.entries[-len(calls):]):
                    steps = 0
                continue
            problem = self._auto_check()
            if not problem:
                if calls:
                    self.ui.stream(text)
                    self.ui.end_stream()
                before, there = there, self.journal.changes(self.journal.turn)
                idle = 0 if there > before else idle + 1
                if (there or not question) and self._left_out(text):
                    if asked < LEFT_OUT_MOST and idle <= LEFT_OUT_IDLE and written < LEFT_OUT_WRITTEN:
                        asked += 1
                        self.ui.activity("that isn't all that was asked for, so xeode asks for the rest")
                        if idle and not calls:
                            self._ask_again(reply)
                        else:
                            self.session.add([message("user", f"{AUTO} {LEFT_OUT}")])
                        continue
                    self.ui.warn("The model says that something is still missing. Say continue to have it go on.")
                if self.pieces.more(text):
                    steps = 0
                    continue
                return text
            if fixes == self.config.check_retries:
                self.ui.warn("The check still fails. Say continue to keep trying.")
                return text
            fixes += 1
            self.session.add([message("user", problem)])
        raise Stopped(f"Paused after {steps} steps. Say continue to keep going.")

    def _request(self):
        try:
            reply = self._send(self.body(), "turn", self.ui.stream)
        except ApiError as e:
            shown = [x for x in self.context.entries[self.context.cached:] if pictures(x.item)]
            if e.status == 400 and shown:  # otherwise every later request would fail too
                for entry in shown:
                    self.session.drop(entry.id)
                self.ui.warn("OpenAI refused the request, so the image was removed. This model may not accept images.")
            raise
        finally:
            self.ui.end_stream()
        u = reply.usage
        self.session.add(reply.items, reasoning=u.reasoning, measured=u.input + u.output)
        return reply

    def _left_out(self, text: str) -> bool:
        """Whether the model says itself that part of the request is missing. An answer to a question may well say that something isn't
        supported, so without changed files it has to say that it gave up."""
        if self.tools.planning or self.tools.designing or self.tools.refused:
            return False
        if GAVE_UP.search(text) and not OUTSIDE.search(text) and "?" not in text:  # what the model asks is for the user to answer
            return True
        return bool(self.journal.changes(self.journal.turn)) and any(
            (PARTLY.search(said) or MISSING.search(said)) and not OUTSIDE.search(said)
            for said in re.split(r"(?<=[.!?])\s+|\n+", text.replace("*", "")))  # some of it may be in bold

    def _ask_again(self, reply) -> None:
        """Take an answer that only says no out of the conversation, or the next one will say the same. The log keeps it."""
        self.session.rewind(self.context.entries[-len(reply.items)].id)
        if note := {TOO_MUCH: NEXT_PART, NEXT_PART: ""}.get(text_of(self.context.entries[-1].item), TOO_MUCH):
            self.session.add([message("developer", note)])

    def _auto_check(self) -> str:
        """Run the user's check if files changed. Returns what to tell the model, or nothing if it passed."""
        command, changes = self.check_command, self.journal.changes(self.journal.turn)
        if not command or self.tools.planning or changes == self._checked:
            return ""
        self.ui.activity(f"check: {command}")
        if self.tools.loose() and not self.ui.confirm(f"Run WITHOUT A SANDBOX: {command}", key=f"check:{command}", auto=False)[0]:
            return ""
        try:
            status, output = self.tools.execute(command, self.config.command_timeout, whole=True)
        except ToolError as e:
            self.ui.warn(f"Couldn't run the check: {e}")
            return ""
        self._checked = self.journal.changes(self.journal.turn)
        if status in ("exit 0", "exit 141") and not shows_failures(output):  # 141: `| head` had seen enough
            return ""
        return f"{AUTO} The automatic check `{command}` failed. Fix the cause.\n{self.tools.trim(status, output)}"

    def side(self, question: str) -> str:
        """Answer from the current context without adding to it."""
        self._check_budget()
        self._confirm_cost([])
        body = self.body() | {"tool_choice": "none", "reasoning": {"effort": "low"}}
        body["input"] = body["input"] + [message("user", SIDE_QUESTION + question)]
        try:
            return self._send(body, "btw", self.ui.stream).text
        finally:
            self.ui.end_stream()

    # -- rewind -----------------------------------------------------------

    def points(self) -> list[Entry]:
        """Messages the conversation can go back to. Earlier ones are only in the log after a summary."""
        return [e for e in self.context.entries if e.turn]

    def rewind(self, entry: Entry, *, files: bool = True) -> list[str]:
        """Go back to just before a message. Returns the files restored."""
        restored = self.journal.undo(since=entry.turn) if files else []
        removed = self.context.entries[self.context.entries.index(entry):]
        self.session.rewind(entry.id)
        notes = [text_of(e.item) for e in removed if e.item.get("role") == "developer"]
        lost = {}
        if any(n.startswith("AGENTS.md changed") for n in notes):
            lost["agents"] = ""
        if any(n in (PLAN_ON, PLAN_OFF) for n in notes):
            lost["plan_told"] = None  # None never matches, so the current setting is sent again
        if any(n == CHECK_OFF or n.startswith(CHECK_ON.split("`")[0]) for n in notes):
            lost["check_told"] = None
        if any(n.startswith((MCP_ON.split("{")[0], MCP_OFF, MCP_HOW)) for n in notes):
            lost["mcp_told"] = ""
        if any(e.item.get("type") == "additional_tools" for e in removed):
            lost["mcp_tool"] = False
        if lost:
            self.session.set(**lost)
        self.tools.forget()
        if self.journal.changed_since(entry.turn):
            self.session.add([message("user", f"{AUTO} The conversation was rewound to here, but files changed "
                                              "after this point were kept. Read them again before relying on them.")])
        return restored

    def _run_calls(self, calls: list[dict]) -> str:
        """Returns the closing message if the model wrote one in advance and its check passed."""
        self.tools.closing = ""
        for i, call in enumerate(calls):
            try:
                output = self.tools.call(call)
            except KeyboardInterrupt:
                self.session.add([result(c, "stopped by the user") for c in calls[i:]])
                raise
            closing = self.tools.closing if len(calls) == 1 else ""
            self.session.add([result(call, output, self.tools.shown)], **({"closing": closing} if closing else {}))
        return closing

    # -- compaction -------------------------------------------------------

    def _shorter(self) -> tuple[str, int]:
        """The session as a record made without the model, and the tokens it would save."""
        entries = self.context.entries
        text = record.make(entries, self.config.record_tokens)
        return text, sum(e.tokens for e in entries) - estimate(text)

    def _shorten(self) -> None:
        """After a break nothing is cached, so sending less costs nothing extra. Everything stays searchable in @log."""
        text, saved = self._shorter()
        if saved < self.config.cold_saves:
            return
        self.tools.forget()
        self.restart([message("user", self._notes(text, record.HANDLED))])
        self.ui.warn(f"The cache has expired, so old output and code were left out: about {saved:,} tokens less to send. The full log is kept.")

    def restart(self, items: list[dict]) -> None:
        """Begin a new context with these. The tools must have forgotten what they showed before them."""
        self.session.set(agents=self._agents_hash(), check_told="", plan_told=False, wordy=False, mcp_told="", mcp_tool=False)
        self.session.reset(self._prefix(), items)
        self._tell()

    def _notes(self, text: str, last: str) -> str:
        pinned = [text_of(e.item) for e in self.context.entries if e.pinned]
        return "\n\n".join([record.START, text,
                            *([record.PINNED + "\n" + "\n---\n".join(pinned)] if pinned else []), last])

    def compact(self, *, working: bool = False) -> bool:
        """Replace history with a summary. Everything stays searchable in @log."""
        if not self.context.entries:
            return False
        before = self.context.tokens(self.offered)
        body = self.body() | {"tool_choice": "none", "reasoning": {"effort": "low"}}
        body["input"] = body["input"] + [message("user", SUMMARY_REQUEST)]
        try:
            summary = self._send(body, "compact").text.strip()
        except ApiError as e:
            if not working:
                raise
            summary, reason = "", str(e)
        else:
            reason = "the summary was empty"
        if not summary:
            self._compact_after = int(before * 1.25)
            self.ui.warn(f"Couldn't summarize, so the full context was kept: {reason}")
            return False
        self.tools.forget()
        self.restart([message("user", self._carry_over(summary, working))])
        after = self.context.tokens(self.offered)
        self._compact_after = max(self.config.compact_at, int(after * 1.5))
        self.ui.warn(f"Context summarized: about {before:,} to {after:,} tokens. The full log is kept.")
        return True

    def _carry_over(self, summary: str, working: bool) -> str:
        entries = self.context.entries
        users, budget = [], KEEP_USER_TOKENS
        for entry in reversed(entries):
            if not typed(entry.item) or entry.pinned:
                continue
            text = text_of(entry.item)
            if text.startswith(record.START):
                continue  # the new summary covers the old one
            budget -= estimate(text)
            if budget < 0 and users:
                break
            users.append(text)
        if users:
            summary += "\n\nThe user's recent messages, oldest first, word for word:\n" + "\n---\n".join(reversed(users))
        return self._notes(summary, "The last message is still in progress. Continue from the notes." if working else record.HANDLED)
