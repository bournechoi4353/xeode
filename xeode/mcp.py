"""A client for MCP servers: programs on this computer, and addresses on the web.

The protocol (modelcontextprotocol.io) has two generations. Up to version 2025-11-25 a connection opens with a handshake. Since 2026-07-28 there is none,
and each request says by itself what it needs. xeode opens with the handshake: a server that only knows the newer way has to refuse it with an error,
while an older one may never answer a question it doesn't know.
"""
from __future__ import annotations

import base64
import collections
import contextlib
import ipaddress
import itertools
import json
import os
import queue
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Protocol

import httpx

from . import __version__, windows
from .api import events
from .config import WINDOWS
from .output import clip_line, safe

HANDSHAKE, MODERN = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"), "2026-07-28"
CLIENT, META = {"name": "xeode", "version": __version__}, "io.modelcontextprotocol/"
UNSUPPORTED_VERSION, WRONG_HEADERS, NO_SUCH_METHOD = -32022, -32020, -32601
START_PATIENCE, PATIENCE = 120, 600  # seconds without a sign of life: of a new server, which npx may still be fetching, and of a call
MAX_MESSAGE = 20_000_000
MAX_PAGES = 100
MAX_ERROR = 20_000  # characters
MAX_ROUNDS = 20
LAST_WORDS = 6  # lines of what a failed program said


class McpError(Exception):
    """What went wrong with a server, for the user and the model to read. code and data come from an error the server sent, status from HTTP."""

    def __init__(self, text: str, code: int | None = None, data=None, status: int = 0):
        super().__init__(text)
        self.code, self.data, self.status = code, data, status


def _said(error: dict, status: int = 0) -> McpError:
    """An error that the server sent. Some say only in its data what is wrong."""
    text, more = str(error.get("message") or (f"HTTP {status}" if status else "it refused without a reason")), error.get("data")
    more = more if isinstance(more, str) else json.dumps(more, ensure_ascii=False) if more else ""
    return McpError(clip_line(f"{text}: {more}" if more and more not in text else text, MAX_ERROR), error.get("code"), error.get("data"), status)


class Refused(McpError):
    """The server wants a sign-in, or more rights than the one it got. asks: how it says so, its WWW-Authenticate header."""

    def __init__(self, text: str, asks: str, status: int):
        super().__init__(text, status=status)
        self.asks = asks


class Lost(McpError):
    """The server doesn't know this connection any more, so it took nothing in, and a new one can begin."""


class Login(Protocol):
    def token(self, rejected: str = "") -> str: ...  # rejected: one that the server just refused. Nothing if there is no sign-in


def is_message(one: dict) -> bool:
    """Whether this belongs to the protocol. Some programs print their log as JSON too, in the same place."""
    if "method" in one:
        return "jsonrpc" in one
    return ("result" in one or isinstance(one.get("error"), dict)) and ("jsonrpc" in one or one.get("id") is not None)


class Connection:
    """An open server. Its messages come in on other threads, so that the wait for one can be stopped."""

    def __init__(self) -> None:
        self.version, self.about, self.capabilities, self.instructions = "", {}, {}, ""
        self.changed = False  # the server says that its tools have changed
        self.ended: McpError | None = None
        self._ids = itertools.count(1)
        self._boxes: dict[int, queue.SimpleQueue] = {}  # for the requests that wait: what came for them, and None as a sign of life

    def _send(self, message: dict) -> None:
        raise NotImplementedError

    def _stopped(self, number: int) -> None:
        """Nobody waits for this answer any more."""
        self._send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": number, "reason": "stopped by the user"}})

    def close(self) -> None:
        raise NotImplementedError

    def _notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    # -- opening ----------------------------------------------------------

    def start(self) -> None:
        self.version = ""
        try:
            said = self.request("initialize", {"protocolVersion": HANDSHAKE[0], "capabilities": {}, "clientInfo": CLIENT}, START_PATIENCE)
        except McpError as e:
            if e.code is None:
                raise
            said = self._discover(e)
        else:
            if (version := said.get("protocolVersion")) not in HANDSHAKE:
                raise McpError(f"it speaks version {version} of MCP, which xeode doesn't know")
            self.version = version
            self._notify("notifications/initialized")
        about, can, instructions = said.get("serverInfo") or (said.get("_meta") or {}).get(META + "serverInfo"), said.get("capabilities"), said.get("instructions")
        self.about, self.capabilities = (x if isinstance(x, dict) else {} for x in (about, can))
        self.instructions = instructions if isinstance(instructions, str) else ""

    def _discover(self, refusal: McpError) -> dict:
        """Open the newer way. refusal: what the server said to the handshake."""
        self.version, supported = MODERN, None
        try:
            said = self.request("server/discover", patience=START_PATIENCE)
            supported = said.get("supportedVersions")
            if isinstance(supported, list) and MODERN in supported:
                return said
        except McpError as e:
            if e.code == UNSUPPORTED_VERSION and isinstance(e.data, dict):
                supported = e.data.get("supported")
        self.version = ""
        raise McpError(f"it only speaks versions of MCP that xeode doesn't know: {', '.join(map(str, supported))}") if isinstance(supported, list) else refusal

    # -- asking -----------------------------------------------------------

    def request(self, method: str, params: dict | None = None, patience: float = PATIENCE) -> dict:
        """Ask the server for something and wait for the answer. patience: how many seconds may pass without a sign of life."""
        for _ in range(MAX_ROUNDS):
            found = self._ask(method, params, patience)
            if found.get("resultType") != "input_required":
                return found
            if found.get("inputRequests") or not isinstance(note := found.get("requestState"), str):
                raise McpError("it wants to ask the user something in the middle of this, which xeode doesn't support")
            params = (params or {}) | {"requestState": note}  # it only wants to be asked again, with this
        raise McpError(f"it still isn't done after being asked {MAX_ROUNDS} times")

    def _ask(self, method: str, params: dict | None, patience: float) -> dict:
        number, meta, answer = next(self._ids), {}, None
        if method == "tools/call":
            meta["progressToken"] = number  # it may then say how far it is, which also shows that it still works
        if self.version == MODERN:
            meta |= {META + "protocolVersion": MODERN, META + "clientInfo": CLIENT, META + "clientCapabilities": {}}
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": (params or {}) | ({"_meta": meta} if meta else {})}
        box = self._boxes[number] = queue.SimpleQueue()
        try:
            self._send(message)
            until = time.monotonic() + patience
            while answer is None:
                try:
                    answer = box.get(timeout=0.05)  # in short steps, because on Windows the main thread can't be stopped in a long one
                    until = time.monotonic() + patience
                except queue.Empty:
                    if time.monotonic() > until:
                        raise McpError(f"no answer for {patience:.0f} seconds") from None
        finally:
            del self._boxes[number]
            if answer is None and method != "initialize":
                self._stopped(number)
        if isinstance(answer, McpError):
            raise answer
        if isinstance(error := answer.get("error"), dict):
            raise _said(error)
        if not isinstance(found := answer.get("result"), dict):
            raise McpError("its answer isn't what MCP asks for")
        return found

    def _received(self, came, number: int | None = None) -> bool:
        """Deal with something the server sent. number: the request it came for, if that is certain. Returns whether that one is answered now."""
        answered = False
        for one in came if isinstance(came, list) else [came]:
            if not isinstance(one, dict):
                continue
            method, about, params = one.get("method"), one.get("id"), one.get("params")
            if not is_message(one):
                continue
            if method and about is not None:
                known = {"result": {}} if method == "ping" else {"error": {"code": NO_SUCH_METHOD, "message": "xeode doesn't offer this to servers"}}
                self._send({"jsonrpc": "2.0", "id": about} | known)
            elif method == "notifications/progress":
                if box := self._box(params.get("progressToken") if isinstance(params, dict) else None):
                    box.put(None)
            elif method:
                self.changed |= method == "notifications/tools/list_changed"
            else:
                if about is None:  # it couldn't read the request, not even its number
                    about = number if number is not None else next(iter(self._boxes), None)
                if box := self._box(about):
                    box.put(one)
                answered |= str(about) == str(number)
        return answered

    def _box(self, number) -> queue.SimpleQueue | None:
        return next((box for known, box in list(self._boxes.items()) if str(known) == str(number)), None)  # some servers make a text of it

    def _end(self, why: McpError) -> None:
        self.ended = why
        for box in list(self._boxes.values()):
            box.put(self.ended)

    # -- what servers offer -----------------------------------------------

    def _all(self, method: str, key: str) -> list[dict]:
        """A list that may come in pages."""
        found, cursor = [], None
        for _ in range(MAX_PAGES):
            page = self.request(method, {} if cursor is None else {"cursor": cursor}, START_PATIENCE)
            found += [one for one in page.get(key) or [] if isinstance(one, dict)]
            if (cursor := page.get("nextCursor")) is None:  # an empty text is a cursor too
                break
        return found

    def tools(self) -> list[dict]:
        self.changed = False
        try:
            # A name that can't be shown as it is could make a question to the user say something else.
            return [tool for tool in self._all("tools/list", "tools") if isinstance(name := tool.get("name"), str) and name.isprintable() and 0 < len(name) <= 256]
        except McpError as e:
            if e.code == NO_SUCH_METHOD:  # it only has other things
                return []
            raise

    def resources(self) -> list[dict]:
        return self._all("resources/list", "resources")

    def read(self, uri: str) -> list[dict]:
        return [part for part in self.request("resources/read", {"uri": uri}).get("contents") or [] if isinstance(part, dict)]

    def call(self, tool: str, arguments: dict) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": arguments})


class Program(Connection):
    """A server that runs on this computer. Each line that goes in or comes out is a message. It ends when its input is closed, so also when xeode ends."""

    def __init__(self, args: list[str], cwd: Path, env: dict[str, str]):
        super().__init__()
        self._said: collections.deque[str] = collections.deque(maxlen=LAST_WORDS)  # what it printed that isn't a message
        self._out: queue.SimpleQueue[dict | None] = queue.SimpleQueue()
        read, write = os.pipe()
        errors, wrong = os.fdopen(read, "rb"), os.fdopen(write, "wb")
        try:
            if WINDOWS:
                self.process = windows.Process(windows.line(args), cwd, env, talks=True, errors=wrong)
            else:
                self.process = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=wrong, start_new_session=True)
        except BaseException:
            errors.close()
            raise
        finally:
            wrong.close()
        self._errors = threading.Thread(target=self._listen, args=(errors,), daemon=True)
        for thread in (self._errors, threading.Thread(target=self._read, daemon=True), threading.Thread(target=self._write, daemon=True)):
            thread.start()

    def _note(self, line: bytes) -> None:
        if text := safe(line[:2_000].decode("utf-8", "replace")).strip():
            self._said.append(clip_line(text, 300))

    def _listen(self, errors) -> None:
        with errors:
            while line := errors.readline(MAX_MESSAGE):
                self._note(line)

    def _write(self) -> None:
        with contextlib.suppress(OSError, ValueError):  # it has ended, as the reader finds out too
            while (message := self._out.get()) is not None:
                self.process.stdin.write(json.dumps(message).encode() + b"\n")
                self.process.stdin.flush()
        with contextlib.suppress(OSError, ValueError):
            self.process.stdin.close()

    def _read(self) -> None:
        with contextlib.suppress(OSError, ValueError):  # closed from outside
            while line := self.process.stdout.readline(MAX_MESSAGE):
                if len(line) == MAX_MESSAGE:
                    return self._end(McpError(f"it sent more than {MAX_MESSAGE // 1_000_000} MB at once"))
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    message = None
                if isinstance(message, list) or isinstance(message, dict) and is_message(message):
                    self._received(message)
                else:
                    self._note(line)
        self._errors.join(1)  # what it said last tells why it ended
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(1)
        code = self.process.poll()
        self._end(McpError("\n".join(["it ended" + (f" with exit code {code}" if code else ""), *self._said])))

    def _send(self, message: dict) -> None:
        if self.ended:
            raise self.ended
        self._out.put(message)

    def _stopped(self, number: int) -> None:
        if not self.ended:
            super()._stopped(number)

    def close(self) -> None:
        self._out.put(None)
        for ask in (None,) if WINDOWS else (None, signal.SIGTERM):
            with contextlib.suppress(OSError):
                if ask:
                    os.killpg(self.process.pid, ask)  # it leads a group, which has everything it started
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(2)
                break
        if WINDOWS:
            self.process.end()
            self.process.close()
            return
        with contextlib.suppress(OSError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()


def is_here(host: str) -> bool:
    """Whether an address is this computer itself."""
    host = host.strip("[]").rstrip(".").lower()
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(host).is_loopback
    return host == "localhost" or host.endswith(".localhost")


def header(value) -> str:
    """A value as a header can hold it."""
    text = str(value).lower() if isinstance(value, bool) else str(value)
    plain = re.fullmatch(r"(?! )[ -~]*(?<! )", text) and not (text.startswith("=?base64?") and text.endswith("?="))
    return text if plain else f"=?base64?{base64.b64encode(text.encode('utf-8', 'replace')).decode()}?="


def mirrored(schema) -> dict[tuple[str, ...], str] | None:
    """The arguments of a tool that its server wants to see in headers too: where they are, and the names of the headers. None if it asks for that in a
    way that the protocol forbids: then the tool can't be used."""
    found: dict[tuple[str, ...], str] = {}

    def look(node, path: tuple[str, ...] | None) -> bool:  # path: None where a value can't be taken from
        if isinstance(node, list):
            return all(look(one, None) for one in node)
        if not isinstance(node, dict):
            return True
        if "x-mcp-header" in node:
            name = node["x-mcp-header"]
            if not path or not isinstance(name, str) or not re.fullmatch(r"[\w!#$%&'*+.^`|~-]+", name, re.A) \
                    or node.get("type") not in ("string", "integer", "boolean") or name.lower() in map(str.lower, found.values()):
                return False
            found[path] = name
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                if not all(look(one, None if path is None else (*path, name)) for name, one in value.items()):
                    return False
            elif key not in ("default", "enum", "const", "examples") and not look(value, None):
                return False
        return True
    return found if look(schema, ()) else None


def whole(response: httpx.Response) -> str:
    """The text of an answer, if it isn't larger than any answer should be."""
    data = bytearray()
    for chunk in response.iter_bytes():
        data += chunk
        if len(data) > MAX_MESSAGE:
            raise McpError(f"it sent more than {MAX_MESSAGE // 1_000_000} MB at once")
    return data.decode("utf-8", "replace")


class Web(Connection):
    """A server behind an address. Each message is a request of its own, and the answer is one message or a stream of them."""

    def __init__(self, url: str, headers: dict[str, str], login: Login | None = None, old: bool = False):
        super().__init__()
        self.url = self._to = httpx.URL(url)
        self._headers, self._login, self._old = headers, login, old
        # A new line for every request. The server may close one that has been idle just as a call goes out, and then nobody could say if it was made.
        self.http = httpx.Client(timeout=httpx.Timeout(30, read=None), limits=httpx.Limits(max_keepalive_connections=0),
                                 trust_env=not is_here(self.url.host), headers={"User-Agent": f"xeode/{__version__}"})
        self._session = self._token = ""
        self._sockets: dict[int, socket.socket] = {}  # of the requests under way. 0: the stream of an older server
        self._mirrored: dict[str, dict[tuple[str, ...], str]] = {}

    # -- opening ----------------------------------------------------------

    def start(self) -> None:
        self._session = ""
        if self._old:
            self._open_stream()
        try:
            super().start()
        except McpError as e:
            if self._old or e.status not in (400, 404, 405) or e.code is not None:
                raise
            try:
                self._open_stream()
            except McpError as other:
                raise (other if other.status in (401, 403, 410) else e) from None  # 410: it says where the server has gone
            self._old = True
            super().start()

    def _open_stream(self) -> None:
        """Before March 2025, a server sent everything on one stream that stays open. It begins with the address that takes messages."""
        ready: queue.SimpleQueue = queue.SimpleQueue()

        def hear(token: str) -> None:
            for renewed in (False, True):
                with self.http.stream("GET", self.url, headers=self._with({"Accept": "text/event-stream"}, token), extensions=self._watch(0)) as response:
                    if response.status_code == 401 and token and not renewed and (new := self._login.token(rejected=token)):
                        token = new
                        continue
                    self._check(response)
                    if not self._is_stream(response):
                        raise McpError("there is no MCP server at this address")
                    for event in events(response.iter_bytes()):
                        if event.get("event") == "endpoint":
                            ready.put(self._same_place(self.url.join(event.get("data", ""))))
                        elif event.get("event", "message") == "message" and event.get("data"):
                            self._received(json.loads(event["data"]))
                    raise McpError("it ended the connection")

        def listen() -> None:
            try:
                hear(self._login.token() if self._login else "")
            except Exception as e:
                self._end(self._told(e))
            ready.put(self.ended)

        self.ended = None
        threading.Thread(target=listen, daemon=True).start()
        until, came = time.monotonic() + 30, None
        while came is None:
            try:
                came = ready.get(timeout=0.05)
            except queue.Empty:
                if time.monotonic() > until:
                    self._shut(0)
                    raise McpError("no answer for 30 seconds") from None
        if isinstance(came, McpError):
            raise came
        self._to = came

    # -- asking -----------------------------------------------------------

    def request(self, method: str, params: dict | None = None, patience: float = PATIENCE) -> dict:
        try:
            return super().request(method, params, patience)
        except Lost:
            self.start()
        except McpError as e:
            if e.code != WRONG_HEADERS or method != "tools/call" or self.version != MODERN:  # for others, the number may mean anything
                raise
            self.tools()  # what it wants in the headers has changed
            self.changed = True
        return super().request(method, params, patience)

    def tools(self) -> list[dict]:
        found = super().tools()
        if self.version != MODERN:
            return found
        self._mirrored = {tool["name"]: wanted for tool in found if (wanted := mirrored(tool.get("inputSchema"))) is not None}
        return [tool for tool in found if tool["name"] in self._mirrored]

    def _send(self, message: dict) -> None:
        if self.ended:
            raise self.ended
        threading.Thread(target=self._post, args=(message,), daemon=True).start()

    def _notify(self, method: str) -> None:
        """Wait until it is there: a server may refuse what comes before it knows that the handshake is over."""
        sending, until = threading.Thread(target=self._post, args=({"jsonrpc": "2.0", "method": method},), daemon=True), time.monotonic() + 30
        sending.start()
        while sending.is_alive() and time.monotonic() < until:
            sending.join(0.05)

    def _stopped(self, number: int) -> None:
        if self.version in HANDSHAKE and not self.ended:
            super()._stopped(number)  # for these servers, a closed connection doesn't say that
        self._shut(number)

    def _shut(self, number: int) -> None:
        if found := self._sockets.pop(number, None):
            with contextlib.suppress(OSError):
                found.shutdown(socket.SHUT_RDWR)  # which also wakes the thread that reads from it

    def _watch(self, number: int) -> dict:
        """Have httpx tell which connection it opened, so that it can be closed from outside while the server is still silent."""
        def seen(event: str, info: dict) -> None:
            if event.endswith(("connect_tcp.complete", "start_tls.complete")):
                self._sockets[number] = info["return_value"].get_extra_info("socket")
                if self._given_up(number):  # it was stopped before there was a connection to close
                    self._shut(number)
        return {"trace": seen}

    def _given_up(self, number: int | None) -> bool:
        """Whether nobody waits for the answer to this request any more."""
        return number is not None and number > 0 and number not in self._boxes

    def _with(self, more: dict[str, str], token: str | None = None) -> dict[str, str]:
        """The headers of a request."""
        self._token = token = self._login.token() if token is None and self._login else token or ""
        found = self._headers | more | ({"Authorization": f"Bearer {token}"} if token else {})
        if self.version:
            found["MCP-Protocol-Version"] = self.version
        if self._session:
            found["Mcp-Session-Id"] = self._session
        return found

    def _post(self, message: dict) -> None:
        """Send one message and take in what comes back. On a thread of its own."""
        number = message.get("id") if "method" in message else None
        try:
            self._exchange(message, number)
            problem = None if self._old else McpError("it ended the connection without an answer")
        except Exception as e:  # whatever it is, somebody waits to hear of it
            problem = self._told(e)
        finally:
            self._sockets.pop(number or -1, None)
        if problem and (box := self._box(number)):  # if the answer is in there already, nobody reads this
            box.put(problem)

    def _exchange(self, message: dict, number: int | None) -> None:
        body, more = json.dumps(message).encode(), {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"} | self._extra(message)
        token, renewed, moves = self._login.token() if self._login else "", False, 0
        while not self._given_up(number):
            with self.http.stream("POST", self._to, content=body, headers=self._with(more, token), extensions=self._watch(number or -1)) as response:
                if response.status_code in (301, 302, 307, 308) and "location" in response.headers and moves < 3:
                    self._to, moves = self._same_place(self._to.join(response.headers["location"])), moves + 1
                    continue
                if response.status_code == 401 and token and not renewed and (new := self._login.token(rejected=token)):
                    token, renewed = new, True
                    continue
                self._check(response, number)
                if message.get("method") == "initialize":
                    self._session = response.headers.get("mcp-session-id", "")
                if number is None or self._old:  # an older server answers on its stream, and here only says that it got this
                    return
                answered, last, pause = self._take(response, number)
                break
        else:
            return
        # A server may end the stream early and have us come back for the rest.
        while not answered and last and self.version in HANDSHAKE and number in self._boxes:
            time.sleep(pause)
            with self.http.stream("GET", self._to, headers=self._with({"Accept": "text/event-stream", "Last-Event-ID": last}, token),
                                  extensions=self._watch(number)) as response:
                try:
                    self._check(response)
                except Lost:  # it had the request, so this isn't one to make again
                    raise McpError("it lost the connection in the middle of this, so nobody can say whether it was done") from None
                answered, newer, pause = self._take(response, number)
                last = newer or last

    def _take(self, response: httpx.Response, number: int) -> tuple[bool, str, float]:
        """Take in an answer. Returns whether it was there, and if not, after what and in how many seconds the rest can be asked for."""
        last, pause = "", 1.0
        if not self._is_stream(response):
            text = whole(response)
            return bool(text) and self._received(json.loads(text), number), "", 0
        for event in events(response.iter_bytes()):
            last = event.get("id", last)
            if event.get("retry", "").isdigit():
                pause = min(int(event["retry"]) / 1000, 60)
            if event.get("data") and event.get("event", "message") == "message" and self._received(json.loads(event["data"]), number):
                return True, "", 0
        return False, last, pause

    def _extra(self, message: dict) -> dict[str, str]:
        """What the newer servers want to see in headers too."""
        if self.version != MODERN or "method" not in message:
            return {}
        found, params = {"Mcp-Method": message["method"]}, message.get("params") or {}
        if name := params.get("name") or params.get("uri"):
            found["Mcp-Name"] = header(name)
        for path, wanted in self._mirrored.get(params.get("name"), {}).items():
            value = params.get("arguments")
            for step in path:
                value = value.get(step) if isinstance(value, dict) else None
            if value is not None:
                found[f"Mcp-Param-{wanted}"] = header(value)
        return found

    # -- answers ----------------------------------------------------------

    @staticmethod
    def _is_stream(response: httpx.Response) -> bool:
        return response.headers.get("content-type", "").lower().startswith("text/event-stream")

    def _check(self, response: httpx.Response, number: int | None = None) -> None:
        """Raise what a refusal says. number: the request that it answers."""
        status, text = response.status_code, ""
        if status < 300:
            return
        with contextlib.suppress(httpx.HTTPError, McpError):
            text = whole(response)
        asks = response.headers.get("www-authenticate", "")
        if status == 401 or status == 403 and "insufficient_scope" in asks:
            raise Refused("it wants a sign-in" if status == 401 else "the sign-in doesn't allow this", asks, status)
        said, words = None, "" if "<" in text[:200] else clip_line(" ".join(safe(text).split()), 300)
        with contextlib.suppress(ValueError, RecursionError):
            said = json.loads(text)
        problem = McpError(f"it answered with HTTP {status}" + (f": {words}" if words else ""), status=status)
        if isinstance(said, dict) and isinstance(error := said.get("error"), dict) and "code" in error and said.get("jsonrpc"):
            problem = _said(error, status)
        if self._session and (status == 404 or status == 400 and re.search(r"session|not initialized", text, re.I)):  # the second is what many servers do after a restart
            if problem.code is None or number is None or str(said.get("id")) != str(number):
                raise Lost(str(problem), status=status)
            self._end(problem)  # it names the request, so it may have done something. The next one gets a new connection
        raise problem

    def _same_place(self, to: httpx.URL) -> httpx.URL:
        """An address that the server gave. What goes there, such as a sign-in, was meant for this server only."""
        if to.host != self.url.host or (to.scheme, to.port) not in ((self.url.scheme, self.url.port), ("https", None)):
            raise McpError(f"it leads to another place, {to.scheme}://{to.netloc.decode()}{to.path}. If that is right, add the server with that address")
        return to

    def _told(self, error: Exception) -> McpError:
        """What went wrong with a request, in words."""
        where = f"{self.url.scheme}://{self.url.netloc.decode()}"
        if isinstance(error, McpError):
            return error
        if isinstance(error, httpx.ConnectError):
            return McpError(f"nothing answers at {where}. Is it running?" if is_here(self.url.host) else f"{where} can't be reached ({error})")
        if isinstance(error, httpx.HTTPError):
            return McpError(f"the connection to {where} failed ({type(error).__name__})")
        return McpError("it sent something that isn't MCP" if isinstance(error, (ValueError, RecursionError)) else f"xeode has a fault of its own here ({type(error).__name__})")

    def close(self) -> None:
        if self._session and not self.ended:
            with contextlib.suppress(Exception):  # it may be gone, and nothing depends on this
                with self.http.stream("DELETE", self._to, headers=self._with({}, self._token), timeout=3):
                    pass  # what it says to this doesn't matter
        for number in list(self._sockets):
            self._shut(number)
        self.http.close()
