"""Explain where tokens went, from the local usage log and the current context."""
from __future__ import annotations

from . import usage
from .agent import Agent
from .config import Config
from .context import text_of
from .output import estimate
from .ui import short


def saved(agent: Agent) -> int:
    return sum(agent.session.settings.get("saved", {}).values())

def dollars(tokens: int, cents_per_million: int) -> str:
    return _usd(tokens * cents_per_million)

def usage_dollars(spent: usage.Usage, config: Config) -> str:
    """Round once, after pricing cached input and output at their own rates."""
    return _usd(max(0, spent.input - spent.cached) * config.input_cents_per_million
                + spent.cached * config.cached_cents_per_million
                + spent.output * config.output_cents_per_million)

def _usd(value: int) -> str:
    if 0 < value < 1_000_000:
        return "<$0.01"
    cents = (value + 500_000) // 1_000_000
    return f"${cents // 100:,}.{cents % 100:02}"


def saved_line(agent: Agent) -> str:
    kinds = agent.session.settings.get("saved", {})
    if not kinds:
        return ""
    parts = ", ".join(f"{short(n)} {name}" for name, n in kinds.items())
    return f"kept out of context this session, estimated: {parts}"


def receipt(agent: Agent, before: usage.Usage, kept: int) -> str:
    """One line on what was used since then. `new` is what the cache didn't have. What was kept out is an estimate of what xeode cut
    from long output or didn't send a second time, not a comparison with another tool."""
    now, kept = agent.spent, saved(agent) - kept
    fresh, requests = now.fresh - before.fresh, now.requests - before.requests
    share = kept * 100 // (kept + fresh) if kept > 0 and fresh > 0 else 0
    more = f" (about {kept:,} more kept out, {share}%)" if share else ""
    return f"Tokens used: {fresh:,} new, {now.cached - before.cached:,} cached{more}, {requests} request{'s' * (requests != 1)}"


def why(agent: Agent) -> str:
    """What the last turn used, what added the most, and what would cut it."""
    turn = agent.session.turn
    # A natural-language command costs tokens but isn't the work /why refers to.
    if turn in agent.session.routed_turns:
        turn = next((n for n, _ in reversed(agent.session.asked) if n not in agent.session.routed_turns), 0)
    rows = usage.read(session=agent.session.id, turn=turn) if turn else []
    if not rows:
        return "Nothing to explain yet."
    u = usage.total(rows)
    lines = [f"Last turn: {short(u.fresh)} new tokens in {u.requests} request{'s' * (u.requests > 1)}",
             f"  {short(u.input - u.cached):>7}  input not served from cache",
             f"  {short(u.output - u.reasoning):>7}  replies, edits and tool calls",
             f"  {short(u.reasoning):>7}  reasoning",
             f"Plus {short(u.cached)} cached input, which costs far less: the history is re-read on every request."]

    entries = agent.context.entries
    start = next((i for i, e in enumerate(entries) if e.turn == turn), 0)
    end = next((i for i in range(start, len(entries)) if entries[i].turn > turn), len(entries))
    added = sorted((e for e in entries[start:end] if e.item.get("type") != "reasoning" and e.tokens > 200),
                   key=lambda e: -e.tokens)[:4]
    if added:
        lines += ["Largest additions still in context (estimates):",
                  *(f"  {short(e.tokens):>7}  #{e.id} {e.section}: {e.label[:60]}" for e in added)]

    tips = []
    first = usage.total(rows[:1])
    if first.input > 5_000 and first.cached < first.input / 2 and len(usage.read(session=agent.session.id)) > len(rows):
        tips.append("The first request mostly missed the cache. That happens after about 30 idle minutes, a model "
                    "change, or /context drop.")
    if u.reasoning > u.fresh * 0.4 and u.reasoning > 2_000 and agent.session.settings["effort"] not in ("none", "minimal", "low"):
        tips.append("Reasoning was a large share. /effort low suits simple changes.")
    if any(r["kind"] == "compact" for r in rows):
        tips.append("This includes summarizing older context, which makes later requests smaller.")
    results = [e for e in added if e.section in ("tool results", "attached") and e.tokens > 3_000]
    if results:
        tips.append(f"If #{results[0].id} is no longer needed and the session will be long, /context drop {results[0].id}.")
    if agent.context.entries and u.requests and u.cached / u.requests > agent.compact_at * 0.5:
        tips.append("The history is large. /new for an unrelated task, or /compact to keep going with less.")
    if len(agent.context.prefix) > 1 and estimate(text_of(agent.context.prefix[1])) > 2_000:
        tips.append("Project notes (AGENTS.md, PLAN.md, code map) are over 2k tokens and go with every request.")
    return "\n".join(lines + (["To use less:", *(f"  - {t}" for t in tips)] if tips else []))
