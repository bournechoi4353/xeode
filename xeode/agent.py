"""The agent loop: send context, run the tools asked for, repeat until there are none."""
from __future__ import annotations

import hashlib
import platform
import re
import time

from . import codemap, mentions, usage
from .api import ApiError, Client
from .config import Config
from .context import AUTO, CALLS, Entry, has_image, item_tokens, message, result, text_of, typed
from .journal import Journal
from .output import estimate, preview
from .prompts import CHECK_OFF, CHECK_ON, PLAN_OFF, PLAN_ON, RULES, SIDE_QUESTION, SUMMARY_REQUEST, TOOLS
from .session import Failures, Session, project_dir
from .tools import Toolbox, ToolError

CACHE_SECONDS = 30 * 60
KEEP_USER_TOKENS = 2_000  # user messages carried word for word through a summary


class Stopped(Exception):
    """The turn paused for a reason the user should see."""


def model_version(name: str) -> tuple[int, int]:
    match = re.search(r"gpt-(\d+)(?:\.(\d+))?", name)
    return (int(match[1]), int(match[2] or 0)) if match else (0, 0)


class Agent:
    def __init__(self, client: Client, config: Config, session: Session, ui):
        self.client, self.config, self.session, self.ui = client, config, session, ui
        self.journal = Journal(session.root, session.dir, session.id)
        self.journal.turn = max(self.journal.turn, session.turn)
        self.tools = Toolbox(session, config, ui, self.journal)
        self.context = session.context
        self.spent = usage.total(usage.read(session=session.id))
        self._compact_after = config.compact_at
        self._warned = False
        self._checked = 0  # changes this turn that the automatic check has seen
        if not self.context.prefix:
            session.reset(self._prefix(), [])
            session.set(model=config.model, effort=config.effort, base_effort=config.effort,
                        budget=config.budget, agents=self._agents_hash())

    # -- fixed start of the context ---------------------------------------

    def _agents_text(self) -> str:
        try:
            return (self.session.root / "AGENTS.md").read_text(errors="replace").strip()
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
        parts = [f"Project: {root}\nSystem: {platform.system()} {platform.machine()}"]
        if agents := self._agents_text():
            parts.append("AGENTS.md:\n" + self._limited("AGENTS.md", agents, self.config.agents_tokens))
        try:
            plan = (root / "PLAN.md").read_text(errors="replace").strip()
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
        project = message("developer", "\n\n".join(parts))
        if model_version(self.session.settings.get("model") or self.config.model) >= (5, 6):
            # Lets a new session in the same project start from the cache.
            project["content"][0]["prompt_cache_breakpoint"] = {"mode": "explicit"}
        return [message("developer", RULES), project]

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
            return self.check_path.read_text().strip()
        except OSError:
            return ""

    def _tell(self) -> None:
        """Tell the model about settings that changed since it was last told."""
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

    # -- requests ---------------------------------------------------------

    @property
    def model(self) -> str:
        return self.session.settings["model"]

    def body(self) -> dict:
        settings = self.session.settings
        return {
            "model": settings["model"],
            "input": self.context.items(),
            "tools": TOOLS,
            "parallel_tool_calls": True,
            "reasoning": {"effort": settings["base_effort"]},
            "text": {"verbosity": self.config.verbosity},
        }

    def _send(self, body: dict, kind: str, on_text=lambda _: None):
        with self.ui.busy("Summarizing" if kind == "compact" else "Working"):
            reply = self.client.complete(body, on_text, self.ui.warn)
        usage.log(reply.usage, session=self.session.id, project=str(self.session.root),
                  model=body["model"], kind=kind, turn=self.journal.turn)
        self.spent += reply.usage
        return reply

    def set_effort(self, effort: str) -> None:
        """Appending the change keeps the cached prefix; older models need a new setting instead."""
        if model_version(self.model) >= (6, 0) and self.context.entries:
            self.session.add([{"type": "configuration_update", "reasoning": {"effort": effort}}])
            self.session.set(effort=effort)
        else:
            self.session.set(effort=effort, base_effort=effort)

    def set_model(self, model: str) -> None:
        self.session.set(model=model)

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
        resent = self.context.tokens(TOOLS) if self.cold else self.context.uncached(TOOLS)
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
        self._checked = 0
        if self.cold and self.context.tokens(TOOLS) > self.config.cold_compact_at:
            self.ui.warn("The cached context has probably expired; summarizing it is cheaper than resending it.")
            self.compact(cold=True)
        self._tell()
        self.session.add(new[:1], turn=self.journal.turn)
        if new[1:]:
            self.session.add(new[1:])
        fixes = 0
        for _ in range(self.config.max_steps):
            self._check_budget()
            if self.context.tokens(TOOLS) > self._compact_after:
                self.compact(working=True)
            reply = self._request()
            calls = [item for item in reply.items if item.get("type") in CALLS]
            if calls:
                self._run_calls(calls)
                continue
            problem = self._auto_check()
            if not problem:
                return reply.text
            if fixes == self.config.check_retries:
                self.ui.warn("The check still fails. Say continue to keep trying.")
                return reply.text
            fixes += 1
            self.session.add([message("user", problem)])
        raise Stopped(f"Paused after {self.config.max_steps} steps. Say continue to keep going.")

    def _request(self):
        try:
            reply = self._send(self.body(), "turn", self.ui.stream)
        except ApiError as e:
            pictures = [x for x in self.context.entries[self.context.cached:] if has_image(x.item)]
            if e.status == 400 and pictures:  # otherwise every later request would fail too
                for entry in pictures:
                    self.session.drop(entry.id)
                self.ui.warn("OpenAI refused the request, so the image was removed. This model may not accept images.")
            raise
        finally:
            self.ui.end_stream()
        u = reply.usage
        self.session.add(reply.items, reasoning=u.reasoning, measured=u.input + u.output)
        return reply

    def _auto_check(self) -> str:
        """Run the user's check if files changed. Returns what to tell the model, or nothing if it passed."""
        command, changes = self.check_command, self.journal.changes(self.journal.turn)
        if not command or self.tools.planning or changes == self._checked:
            return ""
        self.ui.activity(f"check: {command}")
        try:
            status, output = self.tools.execute(command, self.config.command_timeout)
        except ToolError as e:
            self.ui.warn(f"Couldn't run the check: {e}")
            return ""
        self._checked = self.journal.changes(self.journal.turn)
        if status == "exit 0":
            return ""
        return f"{AUTO} The automatic check `{command}` failed. Fix the cause.\n{self.tools.trim(status, output)}"

    def side(self, question: str) -> str:
        """Answer from the current context without adding to it."""
        self._check_budget()
        self._confirm_cost([])
        body = self.body() | {"tool_choice": "none"}
        body["input"] = body["input"] + self._low_effort() + [message("user", SIDE_QUESTION + question)]
        try:
            return self._send(body, "btw", self.ui.stream).text
        finally:
            self.ui.end_stream()

    def _low_effort(self) -> list[dict]:
        if model_version(self.model) >= (6, 0):
            return [{"type": "configuration_update", "reasoning": {"effort": "low"}}]
        return []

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
        if any(e.item.get("type") == "configuration_update" for e in removed):
            efforts = [e.item["reasoning"]["effort"] for e in self.context.entries
                       if e.item.get("type") == "configuration_update"]
            lost["effort"] = efforts[-1] if efforts else self.session.settings["base_effort"]
        if lost:
            self.session.set(**lost)
        self.tools.forget()
        if self.journal.changed_since(entry.turn):
            self.session.add([message("user", f"{AUTO} The conversation was rewound to here, but files changed "
                                              "after this point were kept. Read them again before relying on them.")])
        return restored

    def _run_calls(self, calls: list[dict]) -> None:
        for i, call in enumerate(calls):
            try:
                output = self.tools.call(call)
            except KeyboardInterrupt:
                self.session.add([result(c, "stopped by the user") for c in calls[i:]])
                raise
            self.session.add([result(call, output)])

    # -- compaction -------------------------------------------------------

    def compact(self, *, working: bool = False, cold: bool = False) -> bool:
        """Replace history with a summary. Everything stays searchable in @log."""
        if not self.context.entries:
            return False
        before = self.context.tokens(TOOLS)
        body = self.body() | {"tool_choice": "none"}
        body["input"] = body["input"] + self._low_effort() + [message("user", SUMMARY_REQUEST)]
        if cold and model_version(self.model) >= (5, 6):
            # Nothing will reuse this prefix, so don't pay to cache it.
            body["prompt_cache_options"] = {"mode": "explicit"}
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
        self.session.set(base_effort=self.session.settings["effort"], agents=self._agents_hash(),
                         check_told="", plan_told=False)
        self.session.reset(self._prefix(), [message("user", self._carry_over(summary, working))])
        self._tell()
        self.tools.forget()
        after = self.context.tokens(TOOLS)
        self._compact_after = max(self.config.compact_at, int(after * 1.5))
        self.ui.warn(f"Context summarized: about {before:,} to {after:,} tokens. The full log is kept.")
        return True

    def _carry_over(self, summary: str, working: bool) -> str:
        entries = self.context.entries
        pinned = [text_of(e.item) for e in entries if e.pinned]
        users, budget = [], KEEP_USER_TOKENS
        for entry in reversed(entries):
            if not typed(entry.item) or entry.pinned:
                continue
            text = text_of(entry.item)
            if text.startswith("Notes from earlier in this session"):
                continue  # the new summary covers the old one
            budget -= estimate(text)
            if budget < 0 and users:
                break
            users.append(text)
        parts = ["Notes from earlier in this session (full conversation: @log).", summary]
        if pinned:
            parts.append("Pinned by the user, word for word:\n" + "\n---\n".join(pinned))
        if users:
            parts.append("The user's recent messages, oldest first, word for word:\n"
                         + "\n---\n".join(reversed(users)))
        parts.append("The last message is still in progress. Continue from the notes." if working
                     else "Those messages were already handled. Wait for the next one.")
        return "\n\n".join(parts)
