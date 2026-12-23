"""Starts a real viewer for a test and talks to it."""
import json
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from websockets.sync.client import connect


class Viewer:
    def __init__(self, root, *options, cwd=None):
        self.root = root
        self.process = subprocess.Popen([sys.executable, "-I", "-m", "xeode3d.cli", "-C", str(root), "view", "--linked", "--asks", "--no-open", *options],
                                        cwd=cwd or root.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.lines = queue.Queue()
        threading.Thread(target=lambda: [self.lines.put(json.loads(line)) for line in self.process.stdout], daemon=True).start()
        self.url = self.said()["url"]
        self.base, self.key = self.url.split("/#")
        self.host = self.base.removeprefix("http://")

    def said(self, seconds=20) -> dict:
        """The next thing it tells the program that started it."""
        return self.lines.get(timeout=seconds)

    def ask(self, method, path, body=None, **headers):
        """(status, answer). A header given as None is left out."""
        headers = {"X-Key": self.key, "Origin": self.base, "Content-Type": "application/json"} | {k.replace("_", "-"): v for k, v in headers.items()}
        request = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={k: v for k, v in headers.items() if v is not None})
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                self.headers, data = answer.headers, answer.read()
                return answer.status, json.loads(data) if answer.headers["content-type"] == "application/json" else data
        except urllib.error.HTTPError as e:
            self.headers = e.headers
            return e.code, json.loads(e.read())["detail"]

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
