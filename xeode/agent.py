"""The agent loop: send context, run the tools asked for, repeat until there are none."""
from __future__ import annotations

import hashlib
import platform
import re
import time

from . import usage
from .api import ApiError, Client
from .config import Config
from .context import CALLS, message, result, text_of
from .journal import Journal
from .output import estimate, preview
from .prompts import RULES, SUMMARY_REQUEST, TOOLS
from .session import Failures, Session
from .tools import Toolbox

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
        self.tools = Toolbox(session, config, ui, self.journal)
        self.context = session.context
        self.spent = usage.total(usage.read(session=session.id))
        self._compact_after = config.compact_at
        self._warned = False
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
        project = message("developer", "\n\n".join(parts))
        if model_version(self.session.settings.get("model") or self.config.model) >= (5, 6):
            # Lets a new session in the same project start from the cache.
            project["content"][0]["prompt_cache_breakpoint"] = {"mode": "explicit"}
        return [message("developer", RULES), project]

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
        reply = self.client.complete(body, on_text, self.ui.warn)
        usage.log(reply.usage, session=self.session.id, project=str(self.session.root),
                  model=body["model"], kind=kind)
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

    def turn(self, text: str) -> str:
        """Handle one user message. Returns the final reply text."""
        self._check_budget()
        cold = time.time() - self.session.last_reply > CACHE_SECONDS
        if self.session.last_reply and cold and self.context.tokens(TOOLS) > self.config.cold_compact_at:
            self.ui.warn("The cached context has probably expired; summarizing it is cheaper than resending it.")
            self.compact(cold=True)
        if self._agents_hash() != self.session.settings.get("agents"):
            note = self._limited("AGENTS.md", self._agents_text() or "(removed)", self.config.agents_tokens)
            self.session.add([message("developer", f"AGENTS.md changed and now reads:\n{note}")])
            self.session.set(agents=self._agents_hash())
        self.journal.begin_turn()
        self.session.add([message("user", text)])
        for _ in range(self.config.max_steps):
            self._check_budget()
            if self.context.tokens(TOOLS) > self._compact_after:
                self.compact(working=True)
            reply = self._send(self.body(), "turn", self.ui.stream)
            self.ui.end_stream()
            u = reply.usage
            self.session.add(reply.items, reasoning=u.reasoning, measured=u.input + u.output)
            calls = [item for item in reply.items if item.get("type") in CALLS]
            if not calls:
                return reply.text
            self._run_calls(calls)
        raise Stopped(f"Paused after {self.config.max_steps} steps. Say continue to keep going.")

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
        extra = [message("user", SUMMARY_REQUEST)]
        if model_version(self.model) >= (6, 0):
            extra.insert(0, {"type": "configuration_update", "reasoning": {"effort": "low"}})
        body["input"] = body["input"] + extra
        if cold and model_version(self.model) >= (5, 6):
            # Nothing will reuse this prefix, so don't pay to cache it.
            body["prompt_cache_options"] = {"mode": "explicit"}
        self.ui.activity("summarizing context")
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
        self.session.set(base_effort=self.session.settings["effort"], agents=self._agents_hash())
        self.session.reset(self._prefix(), [message("user", self._carry_over(summary, working))])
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
            if entry.item.get("role") != "user" or entry.pinned:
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
