"""Drives a real Chrome without a window, with its own empty profile, so the viewer can be tested as a person uses it."""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from websockets.sync.client import connect

PLACES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium",
          "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
          *(os.path.join(os.environ.get(top, ""), name) for name in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")
            for top in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")))
CHROME = os.environ.get("XEODE3D_CHROME") or next((p for p in PLACES if Path(p).exists()), "") or shutil.which("google-chrome") or shutil.which("chromium") or ""


class Browser:
    def __init__(self, width=1280, height=800, dark=True):
        self.home = Path(tempfile.mkdtemp(prefix="xeode3d-chrome-"))
        self.process = subprocess.Popen(
            [CHROME, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.home}", "--no-first-run", "--no-default-browser-check",
             "--disable-extensions", "--disable-sync", "--disable-background-networking", "--mute-audio", "--enable-unsafe-swiftshader", f"--window-size={width},{height}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port, path = self.until(lambda: self._door(self.home / "DevToolsActivePort"), "Chrome to start")
        self.line = connect(f"ws://127.0.0.1:{port}{path}", max_size=50_000_000)
        self.link = self.line.__enter__()
        self.count, self.session, self.errors = 0, None, []
        target = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        for domain in ("Page", "Runtime", "Log"):
            self.call(f"{domain}.enable")
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        self.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark" if dark else "light"}])

    @staticmethod
    def _door(note):
        """The port and the address that Chrome writes down, once they are there. Until then, Windows may keep others from reading them."""
        try:
            lines = note.read_text().splitlines()
        except OSError:
            return None
        return lines if len(lines) == 2 else None

    def call(self, method, **params):
        self.count += 1
        self.link.send(json.dumps({"id": self.count, "method": method, "params": params, **({"sessionId": self.session} if self.session else {})}))
        while True:
            said = json.loads(self.link.recv(timeout=30))
            if said.get("method") == "Runtime.exceptionThrown":
                self.errors.append(said["params"]["exceptionDetails"].get("exception", {}).get("description") or said["params"]["exceptionDetails"]["text"])
            elif said.get("method") == "Log.entryAdded" and said["params"]["entry"]["level"] == "error":
                self.errors.append(f"{said['params']['entry']['text']} {said['params']['entry'].get('url', '')}")
            elif said.get("id") == self.count:
                assert "error" not in said, said["error"]
                return said["result"]

    @staticmethod
    def until(check, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if found := check():
                return found
            time.sleep(.05)
        raise AssertionError(f"waited {seconds} s for {what}")

    def open(self, url):
        self.call("Page.navigate", url=url)

    def js(self, code):
        """The value of an expression in the page."""
        said = self.call("Runtime.evaluate", expression=code, returnByValue=True, awaitPromise=True)
        assert "exceptionDetails" not in said, said["exceptionDetails"]
        return said["result"].get("value")

    def wait(self, code, seconds=20):
        return self.until(lambda: self.js(code), code, seconds)

    def click(self, x, y, clicks=1):
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=clicks)

    def drag(self, x, y, dx, dy, held=lambda: None):
        """held: called at the end of the way, before the mouse lets go. Returns what that says."""
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
        for i in range(1, 6):
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x + dx * i / 5, y=y + dy * i / 5, button="left", buttons=1)
        try:
            return held()
        finally:
            self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x + dx, y=y + dy, button="left", clickCount=1)

    def press(self, text):
        """Click the button that says `text`."""
        self.js(f"""(() => {{ const b = [...document.querySelectorAll('button')].find((b) => !b.closest('[hidden]') && b.textContent.trim() === {json.dumps(text)});
                     if (!b) throw new Error('no button ' + {json.dumps(text)}); b.click(); }})()""")

    def slide(self, name, value):
        """Put the slider with this name somewhere, as dragging it does."""
        self.js(f"""(() => {{ const s = [...document.querySelectorAll('input[type=range]')].find((s) => !s.closest('[hidden]') && s.ariaLabel === {json.dumps(name)});
                     if (!s) throw new Error('no slider ' + {json.dumps(name)}); s.value = {value}; s.dispatchEvent(new Event('input')); }})()""")

    def type(self, text):
        self.call("Input.insertText", text=text)

    def key(self, key, code=0):
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=kind, key=key, windowsVirtualKeyCode=code or ord(key[0].upper()), **({"text": "\r"} if key == "Enter" and kind == "keyDown" else {}))

    def picture(self, path):
        Path(path).write_bytes(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))

    def close(self):
        self.line.__exit__(None, None, None)
        self.process.terminate()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        shutil.rmtree(self.home, ignore_errors=True)
