"""Measure what xeode's trimming saves, without using the API.

Replays one fixed list of tool calls twice: with xeode's limits, and with trimming and
repeat-read detection turned off. Sums the context sent across all requests, using
xeode's own token estimate. This isolates tool-output handling; it isn't a comparison
with other agents (see compare.py for that).
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def replay(calls, folder: Path, trimmed: bool) -> tuple[int, int]:
    from xeode.config import Config
    from xeode.journal import Journal
    from xeode.output import estimate
    from xeode.prompts import RULES, TOOLS
    from xeode.session import Session
    from xeode.tools import Toolbox
    from xeode.ui import Terminal

    huge = 10**9
    config = Config() if trimmed else Config(read_tokens=huge, output_ok_tokens=huge, output_fail_tokens=huge)
    session = Session(folder)
    tools = Toolbox(session, config, Terminal(auto=True, interactive=False, quiet=True),
                    Journal(folder, session.dir, session.id))
    context = estimate(RULES) + estimate(json.dumps(TOOLS))
    sent = context
    for name, args in calls:
        if not trimmed:
            tools.forget()
        output = tools.call({"type": "function_call", "name": name, "arguments": json.dumps(args)})
        context += estimate(json.dumps(args)) + estimate(output)
        sent += context
    return context, sent


def main() -> None:
    from compare import TASKS, prepare
    calls = [
        ("search", {"pattern": "is_ipv4_hostname"}),
        ("read", {"path": "httpx/_utils.py"}),
        ("run", {"command": "python -m pytest -v 2>&1"}),
        ("read", {"path": "httpx/_utils.py", "start": 225, "end": 242}),
        ("run", {"command": "python -m pytest -q 2>&1"}),
        ("read", {"path": "httpx/_client.py"}),
        ("run", {"command": "git status --short"}),
    ]
    os.environ["PATH"] = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["XEODE_HOME"] = f"{tmp}/home"
        folder = Path(tmp).resolve() / "project"
        folder.mkdir()
        prepare(TASKS["noisy-tests"], folder)
        plain, trimmed = replay(calls, folder, False), replay(calls, folder, True)
    print(f"{'':<12}{'final context':>15}{'sent in total':>15}")
    print(f"{'untrimmed':<12}{plain[0]:>15,}{plain[1]:>15,}")
    print(f"{'xeode':<12}{trimmed[0]:>15,}{trimmed[1]:>15,}")
    print(f"{'saved':<12}{1 - trimmed[0] / plain[0]:>15.0%}{1 - trimmed[1] / plain[1]:>15.0%}")


if __name__ == "__main__":
    main()
