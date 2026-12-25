import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from xeode import cli, git, sandbox, windows
from xeode.api import Client
from xeode.auth import ISSUER, SCOPES, Auth
from xeode.config import WINDOWS
from xeode.credentials import MemoryStore
from xeode.tools import Toolbox


@pytest.fixture(autouse=True)
def xeode_home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    monkeypatch.setenv("XEODE_HOME", str(path))
    monkeypatch.setenv("PATH", os.environ["PATH"])  # cli.main() changes it
    monkeypatch.setattr(sandbox, "_user_path", "")
    return path


@pytest.fixture(autouse=True)
def no_real_logins(monkeypatch):
    """macOS asks the user for their password each time that a program it doesn't know reads their Keychain, so no test may get there."""
    def refuse(*_, **__):
        raise AssertionError("a test reached for the user's own logins")
    monkeypatch.setattr(cli, "system_store", refuse)
    monkeypatch.setattr(git, "_outside", refuse)


@pytest.fixture(autouse=True)
def ready_3d(monkeypatch):
    """Each test has a home of its own, where a real xeode3d on the PATH would be made ready again. test_viewer.py tests that step."""
    monkeypatch.setattr(Toolbox, "prepare_design", lambda self: None)


# -- both systems ------------------------------------------------------------------

PYTHON = "python" if WINDOWS else "python3"
contained = pytest.mark.skipif(sys.platform != "darwin" and (not WINDOWS or bool(windows.trouble())), reason="commands can't be contained here")
mac = pytest.mark.skipif(sys.platform != "darwin", reason="only for macOS")
pc = pytest.mark.skipif(not WINDOWS or bool(windows.trouble()), reason="only for a Windows that can contain commands")


def shell(script):
    """How to start a script outside the sandbox, as the user would, and with which variables."""
    if not WINDOWS:
        return ["/bin/sh", "-c", script], dict(os.environ)
    env = os.environ | windows.environment(Path(tempfile.gettempdir()), os.environ["PATH"]) | {"XEODE_TEST": script}
    return [str(windows.git_programs().parent / "usr/bin/bash.exe"), "-c", 'eval "$XEODE_TEST"'], env


def sh(script, cwd, check=True):
    args, env = shell(script)
    return subprocess.run(args, cwd=cwd, env=env, check=check, capture_output=True, encoding="utf-8").stdout


def link(path, to):
    """Make a link. Windows lets everyone do that only for folders."""
    if not WINDOWS:
        path.symlink_to(to)
    elif Path(to).is_dir():
        import _winapi
        _winapi.CreateJunction(str(to), str(path))
    else:
        pytest.skip("on Windows only some users can make links to files")


def unlink(path):
    os.rmdir(path) if WINDOWS else path.unlink()


def program(path, script):
    """Make a program from a script that begins with #!. Returns the file that starts it. On Windows that is another one: only Git's bash starts the script."""
    path.parent.mkdir(exist_ok=True)
    path.write_text(script, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    if not WINDOWS:
        return path
    tools = windows.git_programs().parent / "usr/bin"
    runs = sys.executable if "python" in script.partition("\n")[0] else tools / "bash.exe"
    start = path.with_name(f"{path.name}.cmd")
    start.write_text(f'@set PATH={tools};%PATH%\n@"{runs}" "%~dp0{path.name}" %*\n')
    return start


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1", "alg": "RS256"}


def id_token(client_id="oaiapp_1", nonce="n", key=KEY, **changes):
    claims = {"iss": ISSUER, "aud": client_id, "sub": "user-1", "email": "a@example.com",
              "iat": int(time.time()), "exp": int(time.time()) + 600, "nonce": nonce} | changes
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def signed_in_store(**changes):
    store = MemoryStore()
    store.set("active", {"client_id": "oaiapp_1"})
    store.set("account:oaiapp_1", {
        "client_id": "oaiapp_1", "subject": "user-1", "email": "a@example.com", "id_token": "IDTOK",
        "access_token": "ACCESS1", "refresh_token": "REFRESH1", "scopes": SCOPES.split(),
        "expires_at": time.time() + 3000} | changes)
    return store


def message(text):
    return {"type": "message", "role": "assistant", "id": "m", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def sse(*events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def completed(*items, usage=None):
    events = []
    for i, item in enumerate(items):
        if item["type"] == "message":
            events.append({"type": "response.output_text.delta", "output_index": i,
                           "delta": item["content"][0]["text"]})
        events.append({"type": "response.output_item.done", "output_index": i, "item": item})
    usage = usage or {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40},
                      "output_tokens": 10, "output_tokens_details": {"reasoning_tokens": 4}}
    return sse(*events, {"type": "response.completed", "response": {"output": list(items), "usage": usage}})


class FakeAPI:
    """Plays back scripted replies and records what was sent."""

    def __init__(self, *replies):
        self.replies, self.bodies, self.requests = list(replies), [], []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"models": [
                {"slug": "gpt-6.2-test", "display_name": "Test", "visibility": "list"},
                {"slug": "hidden", "visibility": "hide"}]})
        self.bodies.append(json.loads(request.content))
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply(self.bodies[-1])
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, content=reply)

    def client(self, store=None):
        http = httpx.Client(transport=httpx.MockTransport(self))
        return Client(Auth(store or signed_in_store(), http), http, sleep=lambda _: None)
