"""Starts the viewer from the command line."""
from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import webbrowser

from . import sketch
from .errors import ProjectError
from .files import here, read_text
from .start import PYTHON


def start(project, open_page: bool = True) -> str:
    """Start the viewer in the background, or point to the one that runs. Returns what to say about it."""
    root = project.root
    if not any((root / name).exists() for name in ("model.py", "sketch.txt", "design.json")):
        raise ProjectError(f"there is no design in {root}; make one with xeode3d new NAME")
    project.own()
    problems = sketch.parse(read_text(root / "sketch.txt", "replace"))[1] if (root / "sketch.txt").exists() else []
    problems = [f"sketch.txt {p}" for p in problems[:5]]
    if os.environ.get("XEODE"):  # it opens the viewer itself when it sees this line, and connects it to the chat
        return "\n".join([f"viewer wanted: {root}", *problems])
    if url := project.viewer():
        if open_page:
            webbrowser.open(url)
        return "\n".join([f"the viewer is open at {url}", *problems])
    command = (subprocess.list2cmdline if os.name == "nt" else shlex.join)(["xeode3d", "-C", str(root), "view"])
    try:
        with socket.socket() as test:
            test.bind(("127.0.0.1", 0))
    except PermissionError:
        return f"This sandbox blocks local ports, so the viewer can't open from here. Ask the user to run: {command}"
    project.cache.mkdir(parents=True, exist_ok=True)
    command = [*PYTHON, "-m", "xeode3d.cli", "-C", str(root), "view", "--serve", *([] if open_page else ["--no-open"])]
    apart = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}  # it stays when this command ends
    with open(project.cache / "viewer.log", "w", encoding="utf-8", opener=here) as log:
        process = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, **apart)
    try:
        url = json.loads(process.stdout.readline())["url"]
    except (ValueError, KeyError):
        raise ProjectError(f"the viewer didn't start: {read_text(project.cache / 'viewer.log', 'replace')[-300:].strip()}") from None
    return "\n".join([f"the viewer is open at {url}", "It closes itself 10 minutes after its page is closed.", *problems])
