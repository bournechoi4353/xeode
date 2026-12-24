"""Starts a real viewer for a test and talks to it."""
import json
import queue
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import psutil
from conftest import WINDOWS
from websockets.sync.client import connect

from xeode3d.start import PYTHON


class Viewer:
    def __init__(self, root, *options, cwd=None):
        self.root = root
        self.process = subprocess.Popen([*PYTHON, "-m", "xeode3d.cli", "-C", str(root), "view", "--linked", "--asks", "--no-open", *options],
                                        cwd=cwd or root.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8")
        self.lines = queue.Queue()
        threading.Thread(target=lambda: [self.lines.put(json.loads(line)) for line in self.process.stdout], daemon=True).start()
        self.url = self.said()["url"]
        self.base, self.key = self.url.split("/#")
        self.host = self.base.removeprefix("http://")

    def programs(self) -> list[psutil.Process]:
        """The viewer and what it started. On Windows, the python of an environment only starts the real one."""
        first = psutil.Process(self.process.pid)
        return [first, *first.children(recursive=True)]

    def said(self, seconds=20) -> dict:
        """The next thing it tells the program that started it."""
        return self.lines.get(timeout=seconds)

    def ask(self, method, path, body=None, **headers):
        """(status, answer). A header given as None is left out."""
        headers = {"X-Key": self.key, "Origin": self.base, "Content-Type": "application/json"} | {k.replace("_", "-"): v for k, v in headers.items()}
        request = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={k: v for k, v in headers.items() if v is not None})
        for again in (True, True, True, False):
            try:
                with urllib.request.urlopen(request, timeout=60) as answer:
                    self.headers, data = answer.headers, answer.read()
                    return answer.status, json.loads(data) if answer.headers["content-type"] == "application/json" else data
            except urllib.error.HTTPError as e:
                self.headers = e.headers
                return e.code, json.loads(e.read())["detail"]
            except (ConnectionError, urllib.error.URLError) as e:  # Windows loses a refusal that comes before all of the request was sent
                if not (again and WINDOWS and isinstance(getattr(e, "reason", e), ConnectionError)):
                    raise

    def live(self, path="/live", key=None, origin=None, name="127.0.0.1"):
        """name: what this computer is called in the request; it always goes to the viewer."""
        port = int(self.host.split(":")[1])
        return connect(f"ws://{name}:{port}{path}?key={self.key if key is None else key}", origin=self.base if origin is None else origin,
                       sock=socket.create_connection(("127.0.0.1", port)), max_size=10_000_000)

    def until(self, check, seconds=30) -> dict:
        """The first state that passes `check`."""
        end, last = time.monotonic() + seconds, None
        with self.live() as page:
            while time.monotonic() < end:
                last = json.loads(page.recv(timeout=seconds))
                if check(last):
                    return last
        raise AssertionError(f"never came to pass; last state: {str(last)[:600]}")

    def close(self) -> int:
        """End it the way a CLI that closes or crashes does. Returns its exit code."""
        self.process.stdin.close()
        try:
            return self.process.wait(15)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
