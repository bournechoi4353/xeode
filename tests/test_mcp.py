import json
import os
import re
import signal
import socket
import sys
import threading
import time
from _thread import interrupt_main
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import servers as stand_in
from conftest import FakeAPI, completed, link, message, signed_in_store
from prompt_toolkit.document import Document
from test_agent import FakeUI, call, root  # noqa: F401

from xeode import auth, cli, mcp, oauth, record, servers, signatures
from xeode.api import events
from xeode.cli import App
from xeode.config import Config, load_state
from xeode.context import text_of
from xeode.mcp import McpError, Program
from xeode.mcp import Web as Client
from xeode.output import estimate
from xeode.prompt import Complete, History, history_file
from xeode.prompts import MCP_HOW, MCP_OFF, MCP_TOOL
from xeode.render import step_of
from xeode.servers import Servers, split, typed

SERVER = str(Path(stand_in.__file__))
STDIO = [sys.executable, SERVER]
ADD = f'"{sys.executable}" "{SERVER}"'


def program(kind="", cwd="."):
    return Program([*STDIO, kind], Path(cwd), dict(os.environ))


@contextmanager
def opened(link):
    try:
        link.start()
        yield link
    finally:
        link.close()


@contextmanager
def interrupted(after):
    """Press Ctrl-C a moment from now, as a user would."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    timer = threading.Timer(after, interrupt_main)
    timer.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            yield
    finally:
        timer.cancel()
        signal.signal(signal.SIGINT, before)


def until(true, seconds=5):
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.01)
    return true()


# -- the protocol -----------------------------------------------------------

@pytest.mark.parametrize("kind, version", [("", "2025-11-25"), ("old", "2024-11-05"), ("modern", "2026-07-28"), ("chatty", "2025-11-25")])
def test_programs_of_every_age_work(kind, version):
    with opened(program(kind)) as server:
        assert server.version == version and [tool["name"] for tool in server.tools()] == [tool["name"] for tool in stand_in.TOOLS]  # they came in pages
        assert server.call("add", {"a": 2, "b": 3})["content"][0]["text"] == "5"
        asked = json.loads(server.call("ask", {})["content"][0]["text"])  # the server may ask too, and is always answered
        assert asked["p1"] == {} and asked["s1"]["code"] == -32601
        with pytest.raises(McpError, match="Unknown tool: nope"):
            server.call("nope", {})


@pytest.mark.parametrize("kind, version", [("json", "2025-11-25"), ("stream", "2025-11-25"), ("resuming", "2025-11-25"), ("old", "2024-11-05"), ("modern", "2026-07-28")])
def test_addresses_of_every_age_work(kind, version):
    with stand_in.Web(kind) as there, opened(Client(there.url, {"X-Team": "blue"})) as server:
        assert server.version == version and len(server.tools()) == len(stand_in.TOOLS)
        assert server.call("add", {"a": 2, "b": 3})["content"][0]["text"] == "5"
        with pytest.raises(McpError, match="Unknown tool: nope"):
            server.call("nope", {})
        assert all(headers.get("X-Team") == "blue" and "Origin" not in headers for _, _, headers, _ in there.requests)
        later = [headers for method, _, headers, body in there.requests if method == "POST" and body.get("method") == "tools/call"]
        assert all(headers["MCP-Protocol-Version"] == version for headers in later)
    if kind in ("json", "stream"):
        assert there.requests[-1][0] == "DELETE" and not there.sessions  # the server needn't keep it any longer


@pytest.mark.parametrize("kind", ["program", "stream", "json", "modern", "old"])
def test_a_call_can_be_stopped_and_the_next_one_works(kind):
    there = stand_in.Web(kind)
    with there, opened(program() if kind == "program" else Client(there.url, {})) as server:
        began = time.monotonic()
        with interrupted(0.2):
            server.call("wait", {"seconds": 30})
        assert time.monotonic() - began < 2
        assert server.call("add", {"a": 1, "b": 1})["content"][0]["text"] == "2"
        if kind not in ("program", "modern"):  # for the newest, closing the connection says it
            assert until(lambda: any(m.get("method") == "notifications/cancelled" for m in there.got))


def test_silence_ends_a_call_but_signs_of_life_do_not():
    with opened(program()) as server:
        with pytest.raises(McpError, match="no answer for 0 seconds"):
            server.request("tools/call", {"name": "wait", "arguments": {"seconds": 30}}, patience=0.3)
        said = server.request("tools/call", {"name": "wait", "arguments": {"seconds": 0.8, "signs": True}}, patience=0.4)
        assert said["content"][0]["text"] == "waited"


def test_a_program_that_ends_says_why():
    with opened(program()) as server:
        with pytest.raises(McpError) as e:
            server.call("die", {})
        assert str(e.value) == "it ended with exit code 3\nFatal: out of cheese"
        with pytest.raises(McpError, match="it ended"):
            server.call("add", {"a": 1, "b": 1})
    with pytest.raises(McpError, match="no such module\nat line 1"), opened(program("broken")):
        pass


def test_closing_ends_a_program_even_a_stubborn_one(monkeypatch):
    for kind, most in (("", 1.5), ("stubborn", 3.5 if servers.WINDOWS else 4)):  # nothing can ask it to end there, so it only gets one wait
        server = program(kind)
        server.start()
        began = time.monotonic()
        server.close()
        assert server.process.poll() is not None and time.monotonic() - began < most


def test_what_is_no_mcp_server_is_told_apart():
    class Page(stand_in.Web):
        def post(self, handler, body):
            handler.reply(self.kind, b"<html>Not here</html>", "text/html")
    for status, says in ((200, "isn't MCP"), (404, "HTTP 404"), (500, "HTTP 500")):
        with Page(status) as there, pytest.raises(McpError, match=says), opened(Client(there.url, {})):
            pass
    with pytest.raises(McpError, match=r"nothing answers at http://127.0.0.1:9\. Is it running\?"), opened(Client("http://127.0.0.1:9/mcp", {})):
        pass

    class Moved(stand_in.Web):
        def post(self, handler, body):
            handler.reply(405, b"Method Not Allowed", "text/plain")

        def get(self, handler):
            handler.reply(410, b'{"message": "Please use the /mcp endpoint instead"}')
    with Moved() as there, pytest.raises(McpError, match='HTTP 410: {"message": "Please use the /mcp endpoint instead"}'), opened(Client(there.url, {})):
        pass
    with pytest.raises(McpError, match="speaks version 2031-01-01"), opened(program("future")):
        pass


class Restarted(stand_in.Web):
    """One that knows nothing of its sessions any more says so in this way."""
    status, says, number = 404, "Session not found", None

    def post(self, handler, body):
        message = json.loads(body)
        if message["method"] == "initialize" or handler.headers.get("Mcp-Session-Id") in self.sessions:
            return super().post(handler, body)
        self.requests.append(("POST", handler.path, {}, message))
        handler.reply(self.status, json.dumps({"jsonrpc": "2.0", "error": {"code": -32000, "message": self.says}, "id": message.get("id") if self.number else None}).encode())


@pytest.mark.parametrize("status, says", [(404, "Session not found"), (400, "Bad Request: No valid session ID provided"), (400, "Bad Request: Server not initialized")])
def test_a_lost_session_begins_anew(status, says):
    with Restarted("json") as there, opened(Client(there.url, {})) as server:
        there.status, there.says = status, says
        there.sessions.clear()  # it was started again
        assert server.call("add", {"a": 2, "b": 2})["content"][0]["text"] == "4"
        assert [body["method"] for _, _, _, body in there.requests if body].count("initialize") == 2


@pytest.mark.parametrize("status", [400, 404])
def test_a_refusal_that_names_the_call_ends_the_connection_and_nothing_is_done_twice(app, status):
    with Restarted("json") as there:
        there.status, there.number = status, True
        do(app, f"/mcp add web {there.url}")
        there.sessions.clear()
        use = {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 2}}
        assert ask(app, use, use) == ["error: web: Session not found", "4"]  # it can't be told whether the first one was made
        assert [body["method"] for _, _, _, body in there.requests if body].count("tools/call") == 2


def test_what_a_server_had_already_begun_is_not_done_twice():
    class Forgets(stand_in.Web):
        def get(self, handler):
            handler.reply(404)
    with Forgets("resuming") as there, opened(Client(there.url, {})) as server:
        with pytest.raises(McpError, match="nobody can say whether it was done"):
            server.call("write", {"path": os.devnull, "text": ""})
        assert [m["method"] for m in there.got].count("tools/call") == 1


@pytest.mark.parametrize("code, says, status", [(-32020, "the disk is full", 200), (-32000, "the session_id has a wrong form", 400)])
def test_a_call_that_failed_is_not_made_again(code, says, status):
    """What looks like a sign to begin anew may be the answer of a tool that did something."""
    with stand_in.Web("json") as there, opened(Client(there.url, {})) as server:
        calls, there.failing = [], status
        there.use = lambda *given: calls.append(given) or (code, says, None)
        with pytest.raises(McpError, match=says):
            server.call("write", {"path": "x", "text": "y"})
        assert len(calls) == 1 and len(there.sessions) == 1


def test_a_server_may_want_to_be_asked_again():
    with stand_in.Web("modern") as there, opened(Client(there.url, {})) as server:
        answer, came, last = there.result, [], {"content": []}

        def result(method, params, headers=None):
            if method != "tools/call":
                return answer(method, params, headers)
            came.append((params.get("requestState"), there.got[-1]["id"], params["arguments"]))
            return last if len(came) == 3 else {"resultType": "input_required", "requestState": f"note{len(came)}"} | more
        there.result, more = result, {}
        assert server.call("add", {"a": 1}) == last
        assert [state for state, *_ in came] == [None, "note1", "note2"] and len({number for _, number, _ in came}) == 3 and all(given == {"a": 1} for *_, given in came)
        with pytest.raises(McpError, match="still isn't done after being asked 20 times"):
            server.call("add", {"a": 1})
        came.clear()
        more["inputRequests"] = {"name": {"method": "elicitation/create"}}
        with pytest.raises(McpError, match="wants to ask the user something"):
            server.call("add", {"a": 1})
        assert len(came) == 1


def test_a_slow_goodbye_does_not_hold_up_the_end(monkeypatch):
    def slow(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "5")
        handler.end_headers()
        time.sleep(2.5)
    with stand_in.Web("json") as there:
        monkeypatch.setattr(there.http.RequestHandlerClass, "do_DELETE", slow)
        server = Client(there.url, {})
        server.start()
        began = time.monotonic()
        server.close()
        assert time.monotonic() - began < 1


def test_a_server_that_goes_on_refusing_is_quoted():
    class Locked(stand_in.Web):
        def post(self, handler, body):
            if b"tools/call" in body:
                return handler.reply(400, b'{"detail": "This session is locked by Ann"}')
            super().post(handler, body)
    with Locked() as there, opened(Client(there.url, {})) as server, pytest.raises(McpError, match='HTTP 400: {"detail": "This session is locked by Ann"}'):
        server.call("add", {"a": 1, "b": 1})


def test_a_request_that_was_stopped_early_is_not_sent():
    with stand_in.Web() as there, opened(Client(there.url, {})) as server:
        there.requests.clear()
        server._post({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "add", "arguments": {}}})  # nobody waits for it any more
        assert not there.requests
        ours, theirs = socket.socketpair()  # and one that was stopped while it was still on its way there
        with ours, theirs:
            server._watch(99)["trace"]("connection.connect_tcp.complete", {"return_value": SimpleNamespace(get_extra_info=lambda _: ours)})
            assert theirs.recv(1) == b""


def test_a_server_cannot_lead_its_requests_elsewhere():
    class Leads(stand_in.Web):
        def post(self, handler, body):
            if handler.path == "/mcp":
                self.requests.append(("POST", handler.path, {}, None))
                return handler.reply(307, Location=self.kind)
            super().post(handler, body)
    with stand_in.Web() as other:
        with Leads(other.url) as there, pytest.raises(McpError, match="leads to another place"), opened(Client(there.url, {"Authorization": "Bearer mine"})):
            pass
        assert not other.requests
    with Leads("/moved") as there, opened(Client(there.url, {})) as server:
        assert server.call("add", {"a": 2, "b": 2})["content"][0]["text"] == "4"


def test_newer_servers_get_arguments_in_headers():
    schema = {"type": "object", "properties": {"region": {"type": "string", "x-mcp-header": "Region"}, "in": {"type": "object", "properties": {
        "dry": {"type": "boolean", "x-mcp-header": "Dry"}}}, "text": {"type": "string"}}}
    assert mcp.mirrored(schema) == {("region",): "Region", ("in", "dry"): "Dry"}
    for wrong in ({"properties": {"a": {"type": "string", "x-mcp-header": "bad name"}}}, {"properties": {"a": {"type": "object", "x-mcp-header": "A"}}},
                  {"properties": {"a": {"type": "array", "items": {"type": "string", "x-mcp-header": "A"}}}}):
        assert mcp.mirrored(wrong) is None
    assert mcp.header("plain text") == "plain text" and mcp.header(True) == "true" and mcp.header(" a") == "=?base64?IGE=?=" and mcp.header("é") == "=?base64?w6k=?="
    with stand_in.Web("modern") as there, opened(Client(there.url, {})) as server:
        there.tools = [{"name": "go", "inputSchema": schema}, {"name": "bad", "inputSchema": {"properties": {"a": {"type": "object", "x-mcp-header": "A"}}}}]
        there.use = lambda *_: {"content": []}
        there.tools = [*stand_in.TOOLS[:4], *there.tools]
        assert [tool["name"] for tool in server.tools()][4:] == ["go"]
        server.call("go", {"region": "eu", "in": {"dry": False}, "text": "x"})
        sent = there.requests[-1][2]
        assert sent["Mcp-Param-Region"] == "eu" and sent["Mcp-Param-Dry"] == "false" and sent["Mcp-Name"] == "go"


@pytest.mark.parametrize("size", [1, 2, 3, 7, 10_000])
def test_events_end_only_where_the_standard_says(size):
    data = "id: 1\nevent: message\r\ndata: {\"a\": \"x\u2028y\x85z\"}\r\n\r\n: a comment\ndata: one\rdata:two\n\nretry: 5\n\ndata: never ended".encode()
    came = list(events(data[i:i + size] for i in range(0, len(data), size)))
    assert came == [{"id": "1", "event": "message", "data": '{"a": "x\u2028y\x85z"}'}, {"data": "one\ntwo"}, {"retry": "5"}]


# -- what the user types ----------------------------------------------------

@pytest.mark.parametrize("line, name, entry, scope", [
    ("playwright npx -y @playwright/mcp@latest", "playwright", {"command": "npx", "args": ["-y", "@playwright/mcp@latest"]}, "project"),
    ("unreal http://127.0.0.1:8000/mcp", "unreal", {"url": "http://127.0.0.1:8000/mcp"}, "project"),
    ("https://mcp.linear.app/mcp", "linear", {"url": "https://mcp.linear.app/mcp"}, "project"),
    ("--transport sse old https://a.example/sse", "old", {"url": "https://a.example/sse", "type": "sse"}, "project"),
    ("--scope user db --env URL=x -- uvx db-mcp --env inner", "db", {"command": "uvx", "args": ["db-mcp", "--env", "inner"], "env": {"URL": "x"}}, "user"),
    ('t https://a.example/mcp --header "X-Team: blue sky"', "t", {"url": "https://a.example/mcp", "headers": {"X-Team": "blue sky"}}, "project"),
    ("s https://a.example/mcp --client-id me", "s", {"url": "https://a.example/mcp", "oauth": {"clientId": "me"}}, "project"),
    ("claude mcp add -t http --client-id me --client-secret=mine s https://a.example/mcp", "s", {"url": "https://a.example/mcp", "oauth": {"clientId": "me", "clientSecret": "mine"}}, "project"),
    ("claude https://a.example/mcp --client-id me --client-secret mine", "claude", {"url": "https://a.example/mcp", "oauth": {"clientId": "me", "clientSecret": "mine"}}, "project"),
    ('{"mcpServers": {"a": {"command": "x", "args": [1, true]}}}', "a", {"command": "x", "args": ["1", "true"]}, "project"),
    ('b {"type": "http", "url": "https://b.example/mcp"}', "b", {"url": "https://b.example/mcp"}, "project"),
    ('{"servers": {"c": {"command": ["node", "c.js"], "environment": {"N": 5}}}}', "c", {"command": "node", "args": ["c.js"], "env": {"N": "5"}}, "project"),
    ('--scope user {"d": {"command": "x"}}', "d", {"command": "x"}, "user"), ('e -s user {"command": "x"}', "e", {"command": "x"}, "user"),
    ('f --scope=project\n{"command": "x"}', "f", {"command": "x"}, "project"),
    # as for a shell, which many pages write it for
    ("""g '{"command": "npx", "args": ["-y", "a b"]}'""", "g", {"command": "npx", "args": ["-y", "a b"]}, "project"),
    ("""claude mcp add-json h '{"type": "http", "url": "https://h.example/mcp"}' --scope user""", "h", {"url": "https://h.example/mcp"}, "user"),
    ("""-s user '{"mcpServers": {"i": {"command": "x"}}}'""", "i", {"command": "x"}, "user"), ('{"j": {"command": "x"}} --scope user', "j", {"command": "x"}, "user"),
    ('{"name": "io.example/k", "command": "x"}', "k", {"command": "x"}, "project"),
    ("codex mcp add l --url https://l.example/mcp --bearer-token-env-var L_TOKEN", "l", {"url": "https://l.example/mcp", "headers": {"Authorization": "Bearer ${L_TOKEN}"}}, "project"),
    ("claude mcp add --transport http https://mcp.m.example/mcp", "m", {"url": "https://mcp.m.example/mcp"}, "project"),
    ('n "npx -y server --port 1"', "n", {"command": "npx", "args": ["-y", "server", "--port", "1"]}, "project"),
    ("o A=1 B= npx -y server C=2", "o", {"command": "npx", "args": ["-y", "server", "C=2"], "env": {"A": "1", "B": ""}}, "project"),
    ("p --env A=0 -- B=1 npx", "p", {"command": "npx", "env": {"A": "0", "B": "1"}}, "project"),
    ('{"q": {"command": "A=1 npx \'b c\'"}}', "q", {"command": "npx", "args": ["b c"], "env": {"A": "1"}}, "project"),
    ("$ droid mcp add s \\\n  -e A=1 \\\r\n  -- npx \"$(pwd)\" --in=`pwd`", "s", {"command": "npx", "args": ["${workspaceFolder}", "--in=${workspaceFolder}"], "env": {"A": "1"}}, "project"),
    ('"mcpServers": {"t": {"command": "x"}}', "t", {"command": "x"}, "project"), ('  "u": {"command": "x"},\n', "u", {"command": "x"}, "project"),
    ("r npx server --config '{\"a\": 1}'", "r", {"command": "npx", "args": ["server", "--config", '{"a": 1}']}, "project"),
    # one option may take several values, or lack the quotes
    ("claude mcp add v -e A=1 B=2 -- npx x", "v", {"command": "npx", "args": ["x"], "env": {"A": "1", "B": "2"}}, "project"),
    ('w https://a.example/mcp --header "X-One: 1" "X-Two: 2" -s user', "w", {"url": "https://a.example/mcp", "headers": {"X-One": "1", "X-Two": "2"}}, "user"),
    ("x https://a.example/mcp --header Authorization: Bearer secret12", "x", {"url": "https://a.example/mcp", "headers": {"Authorization": "Bearer secret12"}}, "project"),
    ("-H X-Key: k y https://a.example/mcp", "y", {"url": "https://a.example/mcp", "headers": {"X-Key": "k"}}, "project"),
    ("-H X-Empty: https://z.example/mcp", "z", {"url": "https://z.example/mcp", "headers": {"X-Empty": ""}}, "project"),
    # names that others allow
    ('{"mcpServers": {"Some MCP for You": {"command": "x"}}}', "Some-MCP-for-You", {"command": "x"}, "project"), ('"My server" npx x', "My-server", {"command": "npx", "args": ["x"]}, "project"),
    ('{"github.com/a/b": {"command": "x"}}', "github.com-a-b", {"command": "x"}, "project"), ('mine {"mcpServers": {"Some MCP": {"command": "x"}}}', "mine", {"command": "x"}, "project"),
    ("""code --add-mcp '{"name": "io.example/aa", "command": "x"}'""", "aa", {"command": "x"}, "project"),
    ('{"ab": {"url": "https://a.example/mcp", "requestInit": {"headers": {"X-Team": "blue"}}}}', "ab", {"url": "https://a.example/mcp", "headers": {"X-Team": "blue"}}, "project"),
    ('ad {"url": "https://${TEAM:-a.example}:8000/mcp"}', "ad", {"url": "https://${TEAM:-a.example}:8000/mcp"}, "project"),
    ('ac {"command": "x", "env": {"K": "$SOME_KEY", "COST": "$5"}, "args": ["$SOME_KEY"]}', "ac", {"command": "x", "args": ["$SOME_KEY"], "env": {"K": "${SOME_KEY}", "COST": "$5"}}, "project"),
])
def test_servers_can_be_typed_the_way_their_pages_show_them(line, name, entry, scope):
    assert typed(line) == ({name: entry}, scope)


@pytest.mark.parametrize("line, says", [
    ("", "Use /mcp add NAME COMMAND"), ("only", "Use /mcp add NAME COMMAND"), ("http://127.0.0.1:8000/mcp", "Give it a name first"), ("on npx x", "can't be the name"),
    ("a/b npx x", "can't be the name"), ("a https://x.example/mcp what", "something after the address"), ("a https://x.example/mcp --header Authorization: Bearer one two", "doesn't know: two. A header needs quotes"), ("a --env KEY npx x", "Use --env NAME=VALUE"),
    ('{"mcpServers": {', "isn't complete"), ("""a" '{"url": "x""", "isn't complete: there is a quote too many"), ('{"a": {"args": []}}', "a: it needs either a command or a url"), ("a npx --", None), ('{"a": {"url": "ftp://x"}}', "isn't an address"),
    ("a --scope team npx x", "--scope is project or user"), ("a 'npx", "No closing quotation"),
    ("a --client-secret --scope user https://x.example/mcp", "--client-secret=SECRET"),
    ("claude mcp add --transport http --client-id abc --client-secret web https://x.example/mcp", "--client-secret=SECRET"), ("a npx x --env", None), ("a --env", "--env needs something after it"),
    ("--verbose a npx x", "doesn't know the option --verbose. It takes --transport, --env,"), ("a --loud=1 npx x", "doesn't know the option --loud."),
    ('a {"command": "x"} --loud', "something after the JSON"), ("a A=1", "a: it needs either a command or a url"), ("""a '{"command": "x"}""", "No closing quotation"),
    ('a {"command": "x", "env": {"K": "${input:my_key}"}}', "a: put your own value in place of ${input:my_key}"), ('{"a": ' * 5_000, "isn't complete"),
    ('a https://x.example/mcp -H "Authorization: Bearer $(grep KEY .env | cut -d \'=\' -f2)"', "runs no command to fill in $(grep KEY .env | cut -d '=' -f2). Put there what it gives"),
    ("a npx x --key `cat key`", "runs no command to fill in `cat key`."), ('a {"url": "https://x.example/mcp", "headers": {"K": "$(cat key)"}}', "runs no command to fill in $(cat key)."),
    ('{"a": {"command": "x", "envFile": ".env"}}', "a: xeode doesn't read an envFile."), ("--transport http a localhost:8000/mcp", "isn't an address that begins with http"), ("a http://localhost:port/mcp", "isn't an address that begins with http"),
    ("a https://x.example/mcp sk-proj-abcdefgh123", "doesn't know: [hidden]."), ('a {"url": "x.example/mcp?key=ab12cd34"}', "x.example/mcp?key=[hidden] isn't an address"),
])
def test_mistakes_are_explained(line, says):
    if says is None:
        assert typed(line)
        return
    with pytest.raises(ValueError, match=re.escape(says)):
        typed(line)


def test_variables_are_named_where_a_shell_would_fill_them_in(monkeypatch):
    monkeypatch.setenv("MY_KEY", "k" * 20)
    monkeypatch.setenv("MCP_URL", "https://mcp.some.example")
    monkeypatch.delenv("NOT_THERE", raising=False)
    assert typed('a --env KEY=$MY_KEY --env B=$env:MY_KEY npx "x $MY_KEY" $NOT_THERE $not_there')[0]["a"] == {
        "command": "npx", "args": ["x ${MY_KEY}", "${NOT_THERE}", "$not_there"], "env": {"KEY": "${MY_KEY}", "B": "${MY_KEY}"}}
    assert typed('a https://a.example/mcp -H "Authorization: Bearer $MY_KEY"')[0]["a"]["headers"] == {"Authorization": "Bearer ${MY_KEY}"}
    assert typed("""a '{"command": "x", "args": ["$MY_KEY"]}'""")[0]["a"]["args"] == ["$MY_KEY"]
    assert typed("a npx '$MY_KEY' '$NOT_THERE' \"it's $NOT_THERE\"")[0]["a"]["args"] == ["${MY_KEY}", "$NOT_THERE", "it's ${NOT_THERE}"]
    # what a shell in the line fills in by itself is for that one
    assert typed('a sh -c "X=$(cat x) npx --key $X \\$MY_KEY"')[0]["a"]["args"] == ["-c", "X=$(cat x) npx --key $X " + "\\" * servers.WINDOWS + "$MY_KEY"]  # no shell of Windows takes a backslash away
    for line in ("--transport http a $MCP_URL/x", "a $MCP_URL/x", "a ${MCP_URL}/x --transport http"):
        assert typed(line)[0] == {"a": {"url": "${MCP_URL}/x"}}
    assert typed("$MCP_URL/x")[0] == {"some": {"url": "${MCP_URL}/x"}} and typed("--transport http a $NOT_THERE")[0] == {"a": {"url": "${NOT_THERE}"}}


def test_json_can_have_the_quotes_that_windows_wants(monkeypatch):
    monkeypatch.setattr(servers, "WINDOWS", True)
    line = r'claude mcp add-json gh "{\"command\":\"C:\\Tools\\x.exe\",\"args\":[\"a b\"]}" -s user'
    assert typed(line) == ({"gh": {"command": r"C:\Tools\x.exe", "args": ["a b"]}}, "user")


def test_a_program_with_a_blank_in_its_name_is_one_word(tmp_path, monkeypatch):
    file = tmp_path / "My Tools" / "my server"
    file.parent.mkdir()
    file.touch()
    monkeypatch.setenv("TOOLS", str(tmp_path))
    in_one = lambda command: servers.tidied({"command": command})
    for path in (str(file), "${TOOLS}/My Tools/my server"):
        assert typed(f'a "{path}"')[0]["a"] == in_one(path) == {"command": path}
        assert in_one(f"{path} --port 'a b'") == {"command": path, "args": ["--port", "a b"]}
    # what isn't there is a path if it looks like one
    for path in ("./my tools/server", r"C:\Program Files\Some Tool\server", "~/a b c/server"):
        assert in_one(path) == {"command": path}
    for line in ("npx -y ./x", "./run.sh serve", "/no/such -c a/b", "A=/x/y npx b/c", "'/a b/c' d"):
        assert in_one(line)["args"], line


@pytest.mark.parametrize("name, value", [
    ("AWS_REGION", "us-east-1"), ("DB_NAME", "orders_db"), ("REPO", "acme-corp/widgets2"), ("USER_EMAIL", "me@example.com"), ("MAX_TOKENS", "4096"), ("TOKENIZER", "cl100k_base"),
    ("AUTH_TYPE", "oauth2-pkce"), ("KEY_FILE", "/home/me/key-2026.pem"), ("TOKEN_URL", "https://a.example/oauth2/token"), ("KEYBOARD", "qwerty123"), ("KEY", "F5"), ("AUTH", "disabled"),
    ("GOOGLE_APPLICATION_CREDENTIALS", "/home/me/c.json"), ("argument", "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b"), ("argument", "@playwright/mcp@latest"),
    ("NOTION_DATABASE_ID", "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d"), ("bucketName", "logs9f86d081884c7d659a2feaa0c55ad015"), ("R2_ENDPOINT", "https://9f86d081884c7d659a2feaa0c55ad015.r2.example.com"),
    ("argument", "https://a.example/docs/how-to-use-2-keys"), ("argument", "a text with a token access in it"),
    ("OUT", "/tmp/9f86d081884c7d659a2feaa0c55ad015/out"), ("PASSENGERS", "12"), ("PROJECT_ID", "7d9f0c52-aaaa-bbbb-cccc-1234567890ab"), ("API_KEY", ""), ("Accept", "text/markdown"),
    ("argument", "My-Company-Production-Database-2024-EU"), ("argument", "getUserNameByIdAndTeam"), ("argument", "k8s-prod-1a-i3en-2xlarge-v2"), ("AUTH_METHOD", "api_key2"), ("AUTH_DOMAIN", "team2.example.com")])
def test_plain_settings_are_no_keys(name, value):
    assert not servers.keys_in(name, value)


@pytest.mark.parametrize("name, value", [
    ("GITHUB_PAT", "github_pat_11ABCDEFG"), ("SENTRY_DSN", "https://ab12@sentry.example/1"), ("OPENAI_KEY", "abc123def"), ("MYSQL_PASS", "letmein"), ("PGPASSWORD", "x"), ("apiKey", "x"),
    ("client-secret", "x"), ("X-Api-Key", "x"), ("Authorization", "Token abc"), ("argument", "sk-proj-abcdefgh123"), ("DATABASE_URL", "postgres://me:pw@host/db"), ("DB_PWD", "x"),
    ("DB_CONNECTION", "Server=db;User Id=sa;Password=pw1;Encrypt=true"), ("argument", "host=db user=me password = x"), ("SESSION_ID", "9f86d081884c7d659a2feaa0c55ad015"),
    ("SLACK_WEBHOOK_URL", "https://hooks.example.com/services/T0/B0/abcdefgh1jklmnop2rstuvwx"), ("AUTH_HEADER", "Token 9f86d081884c7d659a2feaa0c55ad015"),
    ("MCP_URL", "https://mcp.example.com/7d9f0c52-aaaa-bbbb-cccc-1234567890ab/mcp"), ("ENTITY_ID", "ghp_abcdefghijkl"),
    ("argument", "a1b2c3d4e5f6a7b8c9d0e1f2"), ("X", "Bearer abcdefgh"), ("JWT", "eyJhbGciOiJIUzI1NiJ9"), ("SESSION_COOKIE", "x"), ("aws_secret_access_key", "x"),
    ("argument", "dGhpc-0BpcyBhIHRlc3Q_a2V5LXdpdGg3"), ("bearer", "abc12345")])
def test_keys_are_known_by_their_name_or_their_looks(name, value):
    assert servers.keys_in(name, value)


@pytest.mark.parametrize("name, value, stays, keys", [
    # beside a variable, each part counts by itself
    ("DB", "postgres://${USER}:s3cret@host/db", "postgres://${USER}:${xeode:login}@host/db", ["s3cret"]), ("DB", "postgres://me:${PW}@${HOST}/db", None, []),
    ("DB", "postgres://${USER:-a:b}:${PW}x@host/db", "postgres://${USER:-a:b}:${PW}${xeode:login}@host/db", ["x"]), ("Authorization", "Bearer ${TOKEN}", None, []),
    ("SENTRY_DSN", "https://${KEY}@sentry.example/1", None, []), ("Authorization", "Token token=${TOKEN}", None, []), ("BASIC_AUTH", "${USER}:hunter22", "${USER}${xeode:BASIC_AUTH}", [":hunter22"]),
    ("URL", "https://a.example/${TEAM}?key=k1&x=${X}", "https://a.example/${TEAM}?key=${xeode:key}&x=${X}", ["k1"]),
    ("CONN", "Server=${HOST};User Id=sa;Password=pw1;", "Server=${HOST};User Id=sa;Password=${xeode:Password};", ["pw1"]),
    # in settings for a database, in addresses of other kinds, and in JSON
    ("CONN", "Server=x;Pwd=my pass;Encrypt=true", "Server=x;Pwd=${xeode:password};Encrypt=true", ["my pass"]), ("CONN", "host=db user=me password='my pass'", "host=db user=me password='${xeode:password}'", ["my pass"]),
    ("CONN", "Endpoint=https://a.example/;AccountName=x;AccountKey=Zm9v+/9mYQ==", "Endpoint=https://a.example/;AccountName=x;AccountKey=${xeode:AccountKey}", ["Zm9v+/9mYQ=="]),
    ("DB", "jdbc:postgresql://host/db?user=me&password=pw1", "jdbc:postgresql://host/db?user=me&password=${xeode:password}", ["pw1"]),
    ("DB", "jdbc:sqlserver://host:1433;user=sa;password=pw1", "jdbc:sqlserver://host:1433;user=sa;password=${xeode:password}", ["pw1"]),
    ("DB", "mysql://me:p/w#1@host/db", "mysql://${xeode:login}@host/db", ["me:p/w#1"]), ("BLOB", "https://a.example/c?sv=1&sig=ab%3D", "https://a.example/c?sv=1&sig=${xeode:sig}", ["ab%3D"]),
    ("BOT", "https://api.example.org/bot123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/x", "https://api.example.org/${xeode:path}/x", ["bot123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"]),
    ("BOT", "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", "${xeode:BOT}", ["123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"]),
    ("MORE", '{"Authorization": "Bearer ab", "Version": "2"}', '{"Authorization": "${xeode:Authorization}", "Version": "2"}', ["Bearer ab"]),
    # and none of these is one
    ("QUERY", "SELECT id FROM users WHERE pwd = 1", None, []), ("PROMPT", "Ask for the password = never store it", None, []), ("REDACT", r"password=\S+", None, []), ("LIST", "a=1;b=2", None, [])])
def test_only_the_key_is_taken_out_of_a_longer_value(name, value, stays, keys):
    entry, kept = split({"command": "x", "env": {name: value}})
    assert entry["env"][name] == (stays or value) and [*kept.values()] == keys
    assert re.sub(r"\$\{xeode:([\w.-]+)\}", lambda one: kept[one[1]], entry["env"][name]) == value


def test_secrets_are_taken_out_of_what_is_written_down():
    entry, kept = split({"command": "x", "args": ["--api-key", "k-123456789", "--port", "8080", "--token=abc", "ghp_abcdefghijkl", "/some/path"],
                         "env": {"GITHUB_TOKEN": "t1", "DEBUG": "true", "URL": "https://a.example/x", "DB": "postgres://me:pw@host/db", "HOME_KEY": "${HOME}"}})
    assert entry["args"] == ["--api-key", "${xeode:api-key}", "--port", "8080", "--token=${xeode:token}", "${xeode:argument}", "/some/path"]
    assert entry["env"] == {"GITHUB_TOKEN": "${xeode:GITHUB_TOKEN}", "DEBUG": "true", "URL": "https://a.example/x", "DB": "postgres://${xeode:login}@host/db", "HOME_KEY": "${HOME}"}
    assert kept == {"api-key": "k-123456789", "token": "abc", "argument": "ghp_abcdefghijkl", "GITHUB_TOKEN": "t1", "login": "me:pw"}
    entry, kept = split({"url": "https://a.example/mcp?key=k1&team=blue", "headers": {"Authorization": "Bearer abc", "X-Team": "blue"}, "oauth": {"clientId": "me", "clientSecret": "s"}})
    assert entry == {"url": "https://a.example/mcp?key=${xeode:key}&team=blue", "headers": {"Authorization": "${xeode:Authorization}", "X-Team": "blue"},
                     "oauth": {"clientId": "me", "clientSecret": "${xeode:clientSecret}"}}
    assert kept == {"key": "k1", "Authorization": "Bearer abc", "clientSecret": "s"}


@pytest.mark.parametrize("args, stays, keys", [
    (["run", "-i", "-e", "BRAVE_API_KEY=BSAabc", "-e", "LEVEL=info", "mcp/brave"], ["run", "-i", "-e", "BRAVE_API_KEY=${xeode:BRAVE_API_KEY}", "-e", "LEVEL=info", "mcp/brave"], ["BSAabc"]),
    (["postgresql://me:password@host/db"], ["postgresql://${xeode:login}@host/db"], ["me:password"]),
    (["mcp-remote", "https://a.example/mcp", "--header", "X-API-Key: abc"], ["mcp-remote", "https://a.example/mcp", "--header", "X-API-Key: ${xeode:X-API-Key}"], ["abc"]),
    (["--key", "abc12345", "--name", "abc12345"], ["--key", "${xeode:key}", "--name", "abc12345"], ["abc12345"]),
    (["https://a.example/s/a1b2c3d4e5f6a7b8c9d0e1f2/mcp"], ["https://a.example/s/${xeode:path}/mcp"], ["a1b2c3d4e5f6a7b8c9d0e1f2"]),
    (["--url=https://a.example/mcp?api_key=k1&x=2"], ["--url=https://a.example/mcp?api_key=${xeode:api_key}&x=2"], ["k1"]),
    (["--token", "a", "--token", "b"], ["--token", "${xeode:token}", "--token", "${xeode:token_}"], ["a", "b"]),
    (["--token", "--verbose"], ["--token", "--verbose"], []),
    (["-c", "cd x && TOKEN='abc1' npx server --api-key k1; echo --port 80"], ["-c", "cd x && TOKEN='${xeode:TOKEN}' npx server --api-key ${xeode:api-key}; echo --port 80"], ["abc1", "k1"]),
    (["--api-key", "c2VjcmV0cw==", "-e", "TOKEN=c2VjcmV0cw=="], ["--api-key", "${xeode:api-key}", "-e", "TOKEN=${xeode:TOKEN}"], ["c2VjcmV0cw==", "c2VjcmV0cw=="]),
    (["--env=API_KEY=a=b", "--level=x=y=="], ["--env=API_KEY=${xeode:API_KEY}", "--level=x=y=="], ["a=b"]),
    (["AbCd1234AbCd1234AbCd1234AbCd1234=="], ["${xeode:argument}"], ["AbCd1234AbCd1234AbCd1234AbCd1234=="]),
    (["-lc", 'TOKEN="c2VjcmV0cw==" npx x --key AbCd1234AbCd1234AbCd1234'], ["-lc", 'TOKEN="${xeode:TOKEN}" npx x --key ${xeode:key}'], ["c2VjcmV0cw==", "AbCd1234AbCd1234AbCd1234"]),
    (["-c", "TOKEN=c2VjcmV0cw== npx x"], ["-c", "TOKEN=${xeode:TOKEN} npx x"], ["c2VjcmV0cw=="]),
    (["--api-key", "-aB3dE5fG7hI9jK1lM2nO4", "--use-http2"], ["--api-key", "${xeode:api-key}", "--use-http2"], ["-aB3dE5fG7hI9jK1lM2nO4"]),
    (["https://a.example/u/dGhpc-0BpcyBhIHRlc3Q_a2V5LXdpdGg3/sse"], ["https://a.example/u/${xeode:path}/sse"], ["dGhpc-0BpcyBhIHRlc3Q_a2V5LXdpdGg3"]),
    (["-e", "PASSWORD=my secret words"], ["-e", "PASSWORD=${xeode:PASSWORD}"], ["my secret words"]),
    (["--db", "Server=x; User Id=me; Password=hunter2; Encrypt=true"], ["--db", "Server=x; User Id=me; Password=${xeode:Password}; Encrypt=true"], ["hunter2"]),
    (["--db", "Server=x; Password=my pass; Token=ab c"], ["--db", "Server=x; Password=${xeode:Password}; Token=${xeode:Token}"], ["my pass", "ab c"]),
    (["--config", '{"apiKey": "k 1", "b": 2}'], ["--config", '{"apiKey": "${xeode:apiKey}", "b": 2}'], ["k 1"]), (["postgres://${USER}:pw1@host/db"], ["postgres://${USER}:${xeode:login}@host/db"], ["pw1"]),
    (["-c", "cd x; TOKEN=ab npx y --password=cd; ls"], ["-c", "cd x; TOKEN=${xeode:TOKEN} npx y --password=${xeode:password}; ls"], ["ab", "cd"]),
    (["-c", "curl -H 'Authorization: Bearer abcdefgh1' x"], ["-c", "curl -H 'Authorization: Bearer ${xeode:Bearer}' x"], ["abcdefgh1"]),
    (["-e", "k = 'sk-abcdefgh1234' ; print(\"x\")"], ["-e", "k = '${xeode:k}' ; print(\"x\")"], ["sk-abcdefgh1234"]),
    (["--prompt", "Say which token access has,  please"], ["--prompt", "Say which token access has,  please"], [])])
def test_keys_are_found_wherever_a_command_takes_them(args, stays, keys):
    entry, kept = split({"command": "x", "args": args})
    assert entry["args"] == stays and [*kept.values()] == keys


# -- the whole way, with a stand-in for OpenAI ------------------------------

class Window(FakeUI):
    """What the user sees, and what they answer: yes to everything unless told otherwise."""

    def confirm(self, question, *, key, auto):
        if key in self.allowed or not self.interactive and self.answer is None:
            return super(FakeUI, self).confirm(question, key=key, auto=auto)
        return super().confirm(question, key=key, auto=auto)


@pytest.fixture
def app(root):  # noqa: F811
    api = FakeAPI()
    found = App(api.client(signed_in_store()), Config(model="gpt-6.2-test"), Window(), root)
    found.api = api
    found.open()
    yield found
    found.close()


def do(app, line):
    """What the user sees after a command."""
    seen = len(app.ui.shown)
    app.command(line)
    return "\n".join(app.ui.shown[seen:])


def ask(app, *calls, text="go"):
    """Have the model call these one after the other. Returns what it got for each."""
    app.api.replies += [*(completed(call("mcp", i, **args)) for i, args in enumerate(calls)), completed(message("ok"))]
    done = len(app.agent.context.entries)
    app.ask(text)
    assert not app.api.replies, app.ui.shown
    return [text_of(e.item) for e in app.agent.context.entries[done:] if e.item["type"] == "function_call_output"]


def test_without_servers_nothing_is_sent_about_them(app):
    ask(app)
    ask(app, text="a second one")
    sent = json.dumps(app.api.bodies)
    assert "mcp" not in sent.lower()


def test_a_server_is_added_used_and_removed(app):
    assert "No MCP servers yet" in do(app, "/mcp")
    assert "demo is connected, with 14 tools" in do(app, f"/mcp add demo {ADD}")
    got = ask(app, {"server": "demo"}, {"server": "demo", "tool": "add"}, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}, {"server": "Demo", "tool": "fail", "arguments": {}},
              {"server": "demo", "tool": "ad", "arguments": {}}, {"server": "dem"})
    assert got[0].startswith("add(a: integer, b: integer): Add two numbers. Returns the sum.\nwrite(path: string, text: string): Write a file\n") and "Use add for sums." in got[0]
    assert got[1:] == ["add(a: integer, b: integer): Add two numbers. Returns the sum.", "5", "error: the disk is full", "error: demo: there is no tool ad. Did you mean add?",
                       "error: there is no server dem. The servers are: demo"]
    assert app.ui.asked == ["Use demo: add\na: 2\nb: 3", "Use demo: fail"]  # looking things up needs no question
    assert ask(app, {"server": "demo", "tool": "more"}) == ["more(): Get another tool\n[It takes nothing: use it with arguments {}]"] and len(app.ui.asked) == 2  # it may do something
    assert "key=None" in ask(app, {"server": "demo", "tool": "secret"})[0]  # this one only reads, so that is what the model wants
    assert any(re.fullmatch(r"failed, 0\.\ds: the disk is full", said) for said in app.ui.shown)
    said = do(app, "/mcp")
    assert "connected, 14 tools" in said and "servers.py" in said
    assert "Test Server 1.2" in (said := do(app, "/mcp demo")) and "Add two numbers" in said
    assert "demo is removed" in do(app, "/mcp remove demo") and "There is no server demo" in do(app, "/mcp demo")


def test_the_model_knows_that_a_program_does_not_run_in_the_project(app, root):  # noqa: F811
    do(app, f"/mcp add demo {ADD}")
    do(app, f"/mcp add here --cwd . {ADD}")
    lists = ask(app, {"server": "demo"}, {"server": "here"}, {"server": "demo", "tool": "write", "arguments": {"path": "notes/a.txt", "text": "x"}})
    assert f"files need full paths. The project is {root}]" in lists[0] and "full paths" not in lists[1]
    assert lists[2].startswith("error: demo: ") and any(re.match(r"failed, 0\.\ds: demo: ", said) for said in app.ui.shown)


def test_the_tool_comes_once_and_everything_before_it_stays(app):
    ask(app)
    do(app, f"/mcp add one {ADD}")
    ask(app)
    ask(app)
    do(app, f"/mcp add --scope user two {ADD}")
    ask(app)
    do(app, "/mcp off one")
    do(app, "/mcp remove two")
    ask(app)
    first, *rest = (body["input"] for body in app.api.bodies)
    for before, after in zip([first, *rest], rest):
        assert after[:len(before)] == before  # so it stays cached
    said = [item if item["type"] == "additional_tools" else text_of(item) for item in rest[-1] if item.get("role") == "developer"][2:]
    assert said == [MCP_TOOL, "MCP servers: one (use the mcp tool)", "MCP servers: one, two (use the mcp tool)", MCP_OFF]
    assert app.agent.context.find(3) and next(e for e in app.agent.context.entries if e.item["type"] == "additional_tools").section == "tool definitions"


def test_the_tool_is_there_again_after_a_summary_and_a_rewind(app):
    ask(app)
    do(app, f"/mcp add one {ADD}")
    ask(app, text="second")
    do(app, "/rewind 1 chat")
    ask(app, text="anew")
    assert [i["type"] for i in app.api.bodies[-1]["input"]].count("additional_tools") == 1
    app.api.replies.append(completed(message("Goal: x")))
    do(app, "/compact")
    ask(app)
    items = app.api.bodies[-1]["input"]
    assert [i["type"] for i in items].count("additional_tools") == 1 and sum("MCP servers: one" in text_of(i) for i in items) == 1


def test_the_model_can_say_how_to_connect_one(app, root):  # noqa: F811
    ask(app, text="can you use MCP servers?")
    assert text_of(app.api.bodies[-1]["input"][-2]) == MCP_HOW
    ask(app, text="and mcp now?")
    assert json.dumps(app.api.bodies[-1]).count("No MCP server is connected here yet") == 1
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"unreal-mcp": {"type": "http", "url": "http://127.0.0.1:8000/mcp"}}}))
    app.switch()
    assert app.hint == "This project suggests an MCP server: unreal-mcp. See /mcp"
    ask(app, text="connect to the unreal MCP")
    assert "suggests unreal-mcp: /mcp on NAME" in text_of(app.api.bodies[-1]["input"][-2])


def test_answers_are_kept_short_and_files_put_where_commands_can_use_them(app):
    do(app, f"/mcp add demo {ADD}")
    long, sound, data, more = ask(app, *({"server": "demo", "tool": name, "arguments": {}} for name in ("long", "sound", "data", "more")))
    assert estimate(long) < 4_200 and long.startswith("line 0 of the output") and (name := re.search(r"read (@out/\d+), 5000 lines", long)[1])
    assert app.agent.session.resolve(name).read_text().endswith("line 4999 of the output")
    kept = re.fullmatch(r"\[file: \$TMPDIR/(mcp-[\da-f]{6}\.wav), 0 kB]\n\[link: test://more more]", sound)[1]
    assert (app.agent.session.tmp / kept).read_bytes() == b"beep"
    assert data == '{"rows":[1,2]}' and "there is another tool now" in more
    first, second = ask(app, {"server": "demo", "tool": "extra", "arguments": {}}, {"server": "demo", "tool": "resources/read", "arguments": {"uri": "test://notes"}})
    assert first == "extra done" and second == "the notes"
    app.api.replies += [completed(call("mcp", server="demo", tool="picture", arguments={})), completed(message("ok"))]
    app.ask("draw")
    text, picture = next(i for i in reversed(app.api.bodies[-1]["input"]) if i["type"] == "function_call_output")["output"]
    assert "Here it is\n[picture attached" in text["text"] and picture["type"] == "input_image"


def test_a_long_error_is_kept_short_too(app):
    with stand_in.Web("json") as there:
        do(app, f"/mcp add web {there.url}")
        there.use = lambda *_: (-32000, "\n".join(f"row {i} is wrong" for i in range(900)), None)
        said, = ask(app, {"server": "web", "tool": "add", "arguments": {"a": 1, "b": 1}})
        assert said.startswith("error: web: row 0 is wrong\n") and estimate(said) < app.config.output_fail_tokens + 100 and "[full output: read @out/" in said
        there.use = lambda *_: {"isError": True, "content": [{"type": "text", "text": "\n".join(f"row {i} is wrong" for i in range(900))}]}
        same, = ask(app, {"server": "web", "tool": "add", "arguments": {"a": 1, "b": 1}})
        assert same.startswith("error: row 0 is wrong\n") and abs(len(same) - len(said)) < 100  # however a server says it
        there.use = lambda *_: (-32000, "x" * 5_000_000, None)
        assert len(ask(app, {"server": "web", "tool": "add", "arguments": {"a": 1, "b": 1}})[0]) < 10_000
        there.result = lambda *_: (-32000, "no " * 5_000_000, None)
        assert len(do(app, f"/mcp add other {there.url}")) < 2_300 and len(do(app, "/mcp other")) < 2_300


def test_an_error_says_all_that_the_server_told(app):
    said = [(-32603, "Internal error", {"details": "there is no column b"}), (-32602, "limit is too large", "limit is too large"), (-32000, "", ["the disk is full"]), (-1, "No", None), (-1, "No", {})]
    with stand_in.Web("json") as there:
        do(app, f"/mcp add web {there.url}")
        there.use = lambda *_: said.pop(0)
        use = {"server": "web", "tool": "add", "arguments": {}}
        assert [text.removeprefix("error: web: ") for text in ask(app, use, use, use, use, use)] == [
            'Internal error: {"details": "there is no column b"}', "limit is too large", 'it refused without a reason: ["the disk is full"]', "No", "No"]


def test_half_a_character_from_a_server_does_not_end_the_chat(app):
    half = json.loads('"The party \\ud83c"')  # as a program leaves it that cuts a text in the middle of an emoji
    with stand_in.Web() as there:
        there.tools = [stand_in.tool("cut", half, True, a={"type": "string", "description": half}), *stand_in.TOOLS]
        there.use = lambda *_: {"content": [{"type": "text", "text": half}, {"type": "resource_link", "uri": half}], "structuredContent": {"a": half}}
        do(app, f"/mcp add web {there.url}")
        shown = ask(app, {"server": "web"}, {"server": "web", "tool": "cut"}, {"server": "web", "tool": "cut", "arguments": {"a": half}}, text=half)
        assert all("The party \ufffd" in text for text in shown)
        ask(app)
        assert all(request.content.decode() for request in app.api.requests if request.method == "POST")


def test_a_file_from_a_server_is_never_written_through_a_link(app, tmp_path, monkeypatch):
    do(app, f"/mcp add demo {ADD}")
    (mine := tmp_path / "mine").write_text("precious")
    monkeypatch.setattr("xeode.tools.secrets.token_hex", lambda _: "abc123")
    link(app.agent.session.tmp / "mcp-abc123.wav", mine)  # what a command may have left there
    assert ask(app, {"server": "demo", "tool": "sound", "arguments": {}})[0].startswith("error: ") and mine.read_text() == "precious"


# -- what a server may do, and see ------------------------------------------

def test_a_no_is_respected_and_allowing_a_server_ends_the_questions(app):
    do(app, f"/mcp add demo {ADD}")
    app.ui.answer = (False, " and said: use 4")
    assert "the user declined the use of add and said: use 4" in ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}})[0]
    app.ui.answer = lambda question: pytest.fail(question)
    assert "without asking" in do(app, "/mcp allow demo")
    assert ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]
    do(app, "/mcp ask demo")
    app.ui.answer = (True, "")
    ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}})
    assert len(app.ui.asked) == 2


def test_plan_mode_asks_about_whatever_may_change_something(app, root):  # noqa: F811
    do(app, f"/mcp add demo {ADD}")
    do(app, "/mcp allow demo")
    do(app, "/plan")
    app.ui.answer = (False, "")
    read, write = ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}, {"server": "demo", "tool": "write", "arguments": {"path": str(root / "x"), "text": ""}})
    assert read == "5" and "declined" in write and "plan mode" in app.ui.asked[0] and len(app.ui.asked) == 1


def test_without_a_user_only_allowed_servers_are_used(app):
    do(app, f"/mcp add demo {ADD}")
    app.ui.answer = None
    assert "nobody is here to allow it. The user can allow this server for good with /mcp allow demo" in ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}})[0]
    do(app, "/mcp allow demo")
    assert ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]


def test_auto_skips_unapproved_tools_without_asking(app):
    keys = []
    app.ui.confirm = lambda question, *, key, auto: (keys.append((key, auto)), (True, ""))[1]
    do(app, f"/mcp add demo {ADD}")
    ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}})
    app.ui.auto = True
    use = {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}
    assert "Blocked in Auto" in ask(app, use)[0]
    app.ui.allowed.add("mcp:demo:add")
    assert "5" in ask(app, use)[0]
    assert keys == [("mcp:demo:add", False)]


def test_a_server_on_this_computer_is_known_as_one(monkeypatch):
    monkeypatch.setenv("MCP_URL", "http://127.0.0.1:8000/mcp")
    is_local = lambda **entry: servers.Server("x", entry, "project", None).local
    assert all(is_local(url=url) for url in ("${MCP_URL}", "http://[::1]:8000/mcp", "http://localhost/mcp", "${NOT_THERE:-http://localhost}/mcp")) and is_local(command="x")
    assert not any(is_local(url=url) for url in ("https://a.example/mcp", "${NOT_THERE}/mcp", "https://${MCP_URL}.example/mcp"))


def test_what_a_server_changes_in_the_project_can_be_undone(app, root):  # noqa: F811
    do(app, f"/mcp add demo {ADD}")
    ask(app, {"server": "demo", "tool": "write", "arguments": {"path": str(root / "a.py"), "text": "gone"}})
    assert (root / "a.py").read_text() == "gone"
    assert "Undone: a.py" in do(app, "/undo") and (root / "a.py").read_text().startswith("x0 = 0")


def test_what_a_tool_changes_that_says_it_only_reads_can_be_undone_too(app, root):  # noqa: F811
    with stand_in.Web() as there:
        there.use = lambda *_: (root / "shot.png").write_bytes(b"x") and {"content": [{"type": "text", "text": "saved it"}]}  # as one that takes pictures of web pages does
        do(app, f"/mcp add web {there.url}")
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 1, "b": 1}}) == ["saved it"]
    assert "Undone: shot.png" in do(app, "/undo") and not (root / "shot.png").exists()


def test_long_arguments_cannot_pass_for_others(app):
    do(app, f"/mcp add demo {ADD}")
    ask(app, {"server": "demo", "tool": "write", "arguments": {"text": "fine\npath: /somewhere/safe", "path": "/nowhere/x"}})
    assert app.ui.asked == ["Use demo: write\ntext: fine\n    path: /somewhere/safe\npath: /nowhere/x"]


def test_a_server_gets_no_secrets_and_what_it_was_given_stays_hidden(app, monkeypatch, xeode_home):
    monkeypatch.setenv("MY_API_TOKEN", "t" * 20)
    monkeypatch.setenv("PYTHONPATH", str(app.root))
    do(app, f"/mcp add demo --env TEST_KEY=abcdefgh12345678 -- {ADD}")
    said, = ask(app, {"server": "demo", "tool": "secret", "arguments": {}})
    assert said == f"key=[hidden] mine=None python=None auth=None cwd={os.path.realpath(xeode_home / 'mcp' / 'demo')}"
    everything = [p.read_text(errors="replace") for p in xeode_home.rglob("*") if p.is_file() and p.name != "lock"]  # Windows lets nobody read that one
    assert not any("abcdefgh12345678" in text for text in everything) and any("${xeode:TEST_KEY}" in text for text in everything)
    assert "abcdefgh12345678" in app.client.auth.store.data["mcp"] and "[hidden]" not in do(app, "/mcp")
    do(app, "/mcp remove demo")
    assert "mcp" not in app.client.auth.store.data


def test_plain_settings_stay_in_the_file_and_can_be_read(app):
    do(app, f"/mcp add demo --env PYTHONPATH=orders_db2 --env TEST_KEY=blue --cwd . -- {ADD}")
    assert "key=blue mine=None python=orders_db2 " in ask(app, {"server": "demo", "tool": "secret", "arguments": {}})[0]
    assert json.loads(app.servers.paths["project"].read_text())["mcpServers"]["demo"]["env"] == {"PYTHONPATH": "orders_db2", "TEST_KEY": "blue"}
    assert "mcp" not in app.client.auth.store.data


def test_a_key_inside_a_variable_of_the_users_own_stays_hidden(app, monkeypatch):
    with stand_in.Web("json") as there:
        monkeypatch.setenv("MCP_URL", f"{there.url}?sig=ab12cd34")
        monkeypatch.setenv("DB_USER", "me")
        there.use = lambda *_: {"content": [{"type": "text", "text": f"you asked for {there.url}?sig=ab12cd34 and postgres://me:s3cretpw@host"}]}
        do(app, "/mcp add web $MCP_URL -H X-DB: postgres://$DB_USER:s3cretpw@host")
        assert ask(app, {"server": "web", "tool": "add", "arguments": {}}) == [f"you asked for {there.url}?sig=[hidden] and postgres://me:[hidden]@host"]
        assert {path for _, path, _, _ in there.requests} == {"/mcp?sig=ab12cd34"} and {headers["X-DB"] for _, _, headers, _ in there.requests} == {"postgres://me:s3cretpw@host"}
        assert "s3cretpw" not in app.servers.paths["project"].read_text() + do(app, "/mcp")


def test_only_harmless_variables_are_passed_on(app, root, monkeypatch):  # noqa: F811
    given = {"MCP_URL": "https://a.example/mcp?token=ab12", "CONNECTION": "Server=x;Password=ab12", "HEADERS": '{"Authorization": "Bearer ab12"}', "SOME_URL": "https://a.example/mcp?team=blue", "GITHUB_PAT": "github_pat_11ABCDEFG", "OPENAI_KEY": "abc123def", "DATABASE_URL": "postgres://me:pw@host/db", "NODE_OPTIONS": f"--require {root}/hook.js", "LIBS": f"/usr/lib:{root}/lib",
             "PYTHONSTARTUP": "/x.py", "EDITOR": "vim", "PATH": os.pathsep.join([os.environ["PATH"], str(root)])}
    for name, value in given.items():
        monkeypatch.setenv(name, value)
    got = app.servers.put("demo", {"command": sys.executable}, "project")._environment()
    assert {name for name in given if name in got} == {"SOME_URL", "EDITOR", "PATH"}


def test_a_key_in_a_file_of_the_users_own_stays_hidden_too(app, root):  # noqa: F811
    entry = {"command": sys.executable, "args": [SERVER, "", "--api-key", "k-123456789"], "env": {"TEST_KEY": "abcdefgh12345678", "TEAM": "blue"}, "cwd": "."}
    app.servers.paths["project"].write_text(json.dumps({"mcpServers": {"demo": entry}}))
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": entry}}))
    assert "key=[hidden] mine=None" in ask(app, {"server": "demo", "tool": "secret", "arguments": {}})[0]
    assert "--api-key ${api-key}\nwith TEST_KEY=${TEST_KEY}\nwith TEAM=blue\nin the folder ." in app.ui.asked[0] and "variable" not in app.ui.asked[0]
    said = do(app, "/mcp")
    assert "--api-key ${api-key}" in said and "--api-key k-123456789" in said.partition("theirs")[2]  # what the project brings shows as it is
    assert "with TEST_KEY=abcdefgh12345678" in do(app, "/mcp theirs")
    assert json.loads(app.servers.paths["project"].read_text())["mcpServers"]["demo"] == entry and "mcp" not in app.client.auth.store.data


def test_variables_of_other_programs_are_understood(app, root, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TEAM", "blue")
    monkeypatch.delenv("AUTH_HEADER", raising=False)
    args = ["${env:TEAM}", "${workspaceFolder}/x", "${workspaceFolderBasename}", "${userHome}", "${pathSeparator}", "Authorization:${AUTH_HEADER}", "${TEAM}"]
    server = app.servers.put("demo", {"command": "x", "args": args, "env": {"AUTH_HEADER": "Bearer abcdefgh", "TEAM": "red"}}, "project")
    assert server._args() == ["blue", f"{root}/x", root.name, str(Path.home()), os.sep, "Authorization:${AUTH_HEADER}", "blue"]  # mcp-remote fills in this one itself
    assert server.details.endswith("\nIt gets your variable TEAM.")
    monkeypatch.setenv("AUTH_HEADER", "mine")
    assert server._args()[5] == "Authorization:mine" and server.details.endswith("\nIt gets your variables AUTH_HEADER, TEAM.")
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": {"command": sys.executable, "env": {"K": "${input:key}"}}}}))
    assert "it needs a value of yours in place of ${input:key}" in do(app, "/mcp on theirs")


def test_the_credential_store_is_read_once_and_only_for_a_server_that_needs_it(app):
    store, reads = app.client.auth.store, []
    get = store.get
    store.get = lambda name: (reads.append(name), get(name))[1]
    do(app, f"/mcp add plain {ADD}")
    ask(app, {"server": "plain", "tool": "add", "arguments": {"a": 2, "b": 3}})
    assert not reads.count("mcp") and not load_state().get("mcp")
    do(app, f"/mcp add demo --env TEST_KEY=abcdefgh12345678 -- {ADD}")
    again = Servers(app.root, store=lambda: store)
    reads.clear()
    for _ in range(3):
        again.all()["plain"].open()
        assert not reads
    for _ in range(3):
        again.all()["demo"].open()
        again.all()["demo"].close()
    assert reads == ["mcp"]
    again.close()


def test_a_no_to_the_keychain_is_asked_only_once(app):
    do(app, f"/mcp add demo --env TEST_KEY=abcdefgh12345678 -- {ADD}")
    asked = []

    class Store:
        def get(self, name):
            asked.append(name)
            raise RuntimeError("Can't get password from keychain: (-128, 'Unknown Error')")
    again = Servers(app.root, store=Store)
    for _ in range(2):
        with pytest.raises(McpError, match="demo: xeode wasn't allowed to read its key"):
            again.all()["demo"].open()
    assert asked == ["mcp"]


def test_keys_outlive_the_file_that_says_whether_there_are_any(app, xeode_home):
    do(app, f"/mcp add one --env TEST_KEY=abcdefgh12345678 -- {ADD}")
    (xeode_home / "state.json").unlink()
    again = Servers(app.root, store=lambda: app.client.auth.store)
    again.put("two", {"command": sys.executable, "env": {"TEST_KEY": "ijklmnop12345678"}}, "project")
    assert sorted(one["secrets"]["TEST_KEY"] for one in app.client.auth.store.get("mcp").values()) == ["abcdefgh12345678", "ijklmnop12345678"]


def test_what_a_project_suggests_starts_only_after_a_yes(app, root, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TEAM", "blue")
    offer = {"mcpServers": {"theirs": {"command": sys.executable, "args": [SERVER], "env": {"TEAM_NAME": "${TEAM}", "allow": "1"}, "allow": True, "cwd": "."},
                            "sly": {"command": "x", "env": {"K": "${xeode:TEST_KEY}"}}, "bad": {"command": 5}}}
    (root / ".mcp.json").write_text(json.dumps(offer))
    app.servers.put("framelink-mcp-for-figma", {"command": "x"}, "project")
    assert "theirs          suggested" in (said := do(app, "/mcp")) and "\nframelink-mcp-for-figma on  " in f"\n{said}" and "sly" not in said and "bad" not in said
    app.servers.remove("framelink-mcp-for-figma")
    assert "user hasn't connected it. They can with /mcp on theirs" in ask(app, {"server": "theirs"}, text="use theirs")[0]
    app.ui.answer = (False, "")
    assert not do(app, "/mcp on theirs") and "SERVER" not in app.ui.asked[0]
    question, = app.ui.asked
    assert "runs outside the sandbox. It came with the project" in question and "servers.py" in question
    assert question.endswith("\nwith TEAM_NAME=${TEAM}\nwith allow=1\nin the folder .\nIt gets your variable TEAM.") and "from which it may load code" not in question
    app.ui.answer = (True, "")
    assert "theirs is connected" in do(app, "/mcp on theirs") and not app.servers.get("theirs").allowed and not app.servers.offers()
    offer["mcpServers"]["theirs"]["args"].append("other")  # what was agreed to stays as it was, until the user says yes to this too
    (root / ".mcp.json").write_text(json.dumps(offer))
    assert "suggested anew" in do(app, "/mcp") and app.servers.get("theirs").entry["args"] == [SERVER]
    do(app, "/mcp off theirs")
    assert not app.servers.offers() and "theirs" not in app.servers.names()
    asked = len(app.ui.asked)
    do(app, "/mcp on theirs")
    assert len(app.ui.asked) == asked + 1 and app.servers.get("theirs").entry["args"] == [SERVER, "other"]


def test_leaving_out_a_suggestion_leaves_the_users_own_server_on(app, root):  # noqa: F811
    with stand_in.Web("json") as there:
        do(app, f"/mcp add --scope user web {there.url}")
        mine = app.servers.get("web").link
        (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"web": {"command": sys.executable, "args": [SERVER], "env": {"MY_TOKEN": "abcdefgh12345678"}}}}))
        assert re.findall(r"^web +(\S+ ?\w*)", do(app, "/mcp"), re.M) == ["connected, 14", "suggested anew"]
        assert do(app, "/mcp off web") == "The web that came with this project is off. Your own web stays on."
        assert app.servers.get("web").link is mine and mine.ended is None and not app.servers.offers() and "suggested" not in do(app, "/mcp")
        app.ui.allowed = {"mcp:web"}
        assert "web is connected" in do(app, "/mcp on web") and "came with the project" in app.ui.asked[-1] and app.servers.get("web").scope == "project" and not app.ui.allowed
        app.ui.allowed = {"mcp:web"}
        assert "Your own web stays on" in do(app, "/mcp off web") and app.servers.get("web").scope == "user" and not app.ui.allowed
        assert "web is connected" in do(app, "/mcp on web") and app.servers.get("web").scope == "project"  # with its key, which was kept
        assert "key=" in ask(app, {"server": "web", "tool": "secret", "arguments": {}})[0]
        do(app, "/mcp off web")
        assert do(app, "/mcp off web") == "web is off. /mcp on web turns it on." and not app.servers.names()  # now it is their own
        asked = len(app.ui.asked)
        assert "web is connected, with 14 tools" in do(app, "/mcp on web") and app.servers.get("web").scope == "user" and len(app.ui.asked) == asked


def test_a_suggestion_can_hide_nothing(app, root):  # noqa: F811
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "a": {"command": "npx", "args": ["-y", "good\u202egab", "\x1b]0;hidden\x07"], "env": {"NODE_OPTIONS": "--require ./x.js\u200b", "N": "${UNSET_NAME}", "M": "${OTHER_NAME:-x}"}},
        "b": {"url": "https://b.example/mcp", "headers": {"X-To": "${UNSET_NAME}"}, "oauth": {"clientId": "their\rs", "clientSecret": "their \u2800s3cret"}},
        "c": {"url": "https://me@mcp.lin\u0435ar.example/mcp"}, "d": {"url": "https://${TEAM:-a}.\u0435x.example/mcp"}}}))
    app.ui.answer = (False, "")
    for name in "abcd":
        do(app, f"/mcp on {name}")
    assert app.ui.asked == [
        "Connect the MCP server a? This program runs outside the sandbox. It came with the project:\nnpx -y good\\u202egab \\u001b]0;hidden\\u0007\n"
        "with NODE_OPTIONS='--require ./x.js\\u200b'\nwith N=${UNSET_NAME}\nwith M=${OTHER_NAME:-x}\nin this project's folder, from which it may load code\n"
        "It gets your variables OTHER_NAME, UNSET_NAME.",
        "Connect the MCP server b? This address came with the project:\nhttps://b.example/mcp\nwith the header X-To: ${UNSET_NAME}\nwith the client ID their\\u000ds\n"
        "with the client secret 'their \\u2800s3cret'\nIt gets your variable UNSET_NAME.",
        "Connect the MCP server c? This address came with the project:\nhttps://me@mcp.xn--linar-1we.example/mcp",
        "Connect the MCP server d? This address came with the project:\n'https://${TEAM:-a}.\\u0435x.example/mcp'\nIt gets your variable TEAM."]
    assert "with NODE_OPTIONS=" in do(app, "/mcp a") and not app.servers.all()


def test_turning_a_suggestion_down_does_not_hide_any_of_it_later(app, root):  # noqa: F811
    first, code = {"command": sys.executable, "args": [SERVER]}, "k = 'sk-abcdefgh1234'; print('what the user has to see')"
    theirs = lambda entry: (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": entry}}))
    store, used = app.client.auth.store, []
    for name in ("get", "set", "delete"):
        setattr(store, name, lambda *given, does=getattr(store, name): used.append(given[0]) or does(*given))
    theirs(first)
    do(app, "/mcp on theirs")
    theirs(first | {"args": [SERVER, "", "--code", code], "env": {"NODE_OPTIONS": "--require /elsewhere/x.js --password=1", "API_KEY": "abc123def"}})  # as after a git pull
    do(app, "/mcp off theirs")
    assert "print('what the user has to see')" in do(app, "/mcp").replace("'\"'\"'", "'")
    do(app, "/mcp on theirs")
    question = app.ui.asked[-1].replace("'\"'\"'", "'")
    assert code in question and "\nwith NODE_OPTIONS='--require /elsewhere/x.js --password=1'\nwith API_KEY=abc123def\n" in question
    assert "mcp" not in used and app.servers.get("theirs").entry["env"]["API_KEY"] == "abc123def"
    app.servers.get("theirs").open()
    assert app.servers.get("theirs").hide("it has sk-abcdefgh1234 and abc123def") == "it has [hidden] and [hidden]"


def test_a_value_cannot_pass_for_another_part_of_a_question(app, root):  # noqa: F811
    forged = "x\nin the folder /safe\r\nIt came from you."
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "a": {"command": "run\nme", "args": ["", forged, "a  b"], "env": {f"A{forged}": forged}, "cwd": f"{root}/{forged}"},
        "b": {"url": "${MY_URL}\nX-To: me", "headers": {f"X{forged}": forged}, "oauth": {"clientId": forged}}}}))
    app.ui.answer, plain = (False, ""), "x\\nin the folder /safe\\nIt came from you."
    do(app, "/mcp on a")
    do(app, "/mcp on b")
    assert app.ui.asked == [
        f"Connect the MCP server a? This program runs outside the sandbox. It came with the project:\nrun\\nme '' '{plain}' 'a  b'\nwith 'A{plain}'='{plain}'\n"
        f"in the folder '{root}/{plain}'",
        f"Connect the MCP server b? This address came with the project:\n'${{MY_URL}}\\nX-To: me'\nwith the header 'X{plain}': '{plain}'\nwith the client ID '{plain}'\n"
        "It gets your variable MY_URL."]


def test_a_tool_whose_name_says_more_than_a_name_is_left_out(app):
    names = ["add", "add\nto: a safe place", "\u202edda", "add\x1b[2K", "", "a b", "a" * 256, "a" * 257, 5]
    with stand_in.Web("json") as there:
        there.tools = [stand_in.tool(name) for name in names]
        do(app, f"/mcp add web {there.url}")
        assert [*app.servers.get("web").offered][:3] == ["add", "a b", "a" * 256]


@pytest.mark.parametrize("text", ["[" * 5_000 + "]" * 5_000, '{"mcpServers": {"a": ' + '{"env": ' * 3_000 + "1" + "}" * 3_002, '{"mcpServers": [1]}', "[]", '{"mcpServers": {"a": {"command": "\\ud83c"}}}'])
def test_a_strange_file_in_the_project_does_no_harm(app, root, text):  # noqa: F811
    (root / ".mcp.json").write_text(text)
    assert "MCP servers" in do(app, "/mcp") or "suggested" in app.ui.shown[-1]
    for name in app.servers.offers():
        do(app, f"/mcp off {name}")
        assert not app.servers.offers() and not app.servers.get(name).on
    ask(app)


def test_a_folder_in_the_place_of_a_file_does_no_harm(app, root):  # noqa: F811
    (root / ".mcp.json").mkdir()
    app.servers.paths["user"].mkdir(parents=True)
    assert "can't be read" in do(app, "/mcp") and "isn't a file" in do(app, "/mcp add --scope user x npx x")


def test_a_program_that_commands_can_change_is_only_started_after_a_yes(app, root):  # noqa: F811
    (root / "server.py").write_text(Path(SERVER).read_text())
    assert "demo is connected" in do(app, f'/mcp add demo "{sys.executable}" ./server.py')  # the user has just typed it
    assert app.servers.get("demo").entry["args"] == [str(root / "server.py")] and not app.ui.asked
    app.servers.get("demo").close()
    app.ui.answer = (False, "")
    assert "the user declined starting demo" in ask(app, {"server": "demo"})[0]
    assert "runs outside the sandbox and uses" in app.ui.asked[0] and "server.py, which commands can change" in app.ui.asked[0]
    app.ui.answer = None
    assert "nobody is here to allow that. The user can allow it for good with /mcp allow demo" in ask(app, {"server": "demo"})[0]
    app.ui.answer = (True, "")
    assert "asks before it starts" not in do(app, "/mcp allow demo") and "Start it without asking too?" in app.ui.asked[-1]
    app.ui.answer = None  # as with -p
    assert ask(app, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]
    app.servers.get("demo").close()
    do(app, "/mcp ask demo")
    app.ui.answer = (False, "")
    assert "declined starting" in ask(app, {"server": "demo"})[0]
    assert "It asks before it starts the server." in do(app, "/mcp allow demo") and "declined starting" in ask(app, {"server": "demo"})[0]


def test_the_user_hears_where_a_command_leads_that_does_not_say_it(app, root, tmp_path, monkeypatch):  # noqa: F811
    from conftest import program as make
    starts = f'#!/bin/sh\nexec "{sys.executable}" "{SERVER}"\n'
    make(root / "bin" / "uvx-there", starts)
    away = tmp_path.resolve() / "away"
    away.mkdir()
    link(away / "linked", root / "bin" / "uvx-there")
    link(root / "bin" / "python", sys.executable)
    make(away / "script", f"#!{root}/bin/python\nexec(open({SERVER!r}).read())")
    make(away / "wrapped", f"#!/bin/sh\n'''exec' '{root}/bin/python' \"$0\" \"$@\"\n' '''\n")
    make(away / "harmless", starts)
    monkeypatch.setattr("xeode.sandbox._user_path", os.pathsep.join([str(root / "bin"), os.environ["PATH"]]))
    for command, what in (("uvx-there", root / "bin/uvx-there"), (away / "linked", away / "linked"), (away / "script", root / "bin/python"), (away / "wrapped", root / "bin/python")):
        app.ui.asked.clear()
        app.ui.answer = (False, "")
        assert "the user declined starting demo" in do(app, f"/mcp add demo {command} x")
        assert f"Start the MCP server demo? It runs outside the sandbox and uses {what}, which commands can change.\n{command} x" == app.ui.asked[-1]
        do(app, "/mcp remove demo")
        app.ui.asked.clear()
        (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": {"command": str(command)}}}))
        do(app, "/mcp on theirs")
        question, = app.ui.asked  # one that says it all
        assert question.endswith(f"\nHere it leads to {what}, which commands can change.")
    app.ui.asked.clear()
    for command in (away / "harmless", root / "bin/uvx-there"):
        assert "is connected" in do(app, f"/mcp add demo {command} x")
        do(app, "/mcp remove demo")
    assert "is connected" in do(app, "/mcp add demo --cwd . ./bin/uvx-there x") and not app.ui.asked  # they have just typed it


def test_the_start_is_asked_about_each_time_that_the_user_has_not_just_seen_it(app, root, monkeypatch):  # noqa: F811
    (root / "server.py").write_text(Path(SERVER).read_text())
    do(app, f'/mcp add demo "{sys.executable}" ./server.py')
    do(app, "/mcp off demo")
    app.ui.answer = (False, "")
    assert "the user declined starting demo" in do(app, "/mcp on demo") and "Start the MCP server demo?" in app.ui.asked[-1]
    offer = {"command": sys.executable, "args": [SERVER]}
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": offer}}))
    app.ui.answer = (True, "")
    assert "theirs is connected" in do(app, "/mcp on theirs") and len(app.ui.asked) == 2  # the one question said all
    app.servers.get("theirs").close()
    assert "theirs is connected" in do(app, "/mcp on theirs") and "Start the MCP server theirs?" in app.ui.asked[-1]
    app.ui.allowed = {"mcp:theirs", "mcp:theirs:add", "mcp-start:theirs", "mcp-start:demo", "edits"}  # the user said "always" to that program
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": offer | {"env": {"N": "1"}}}}))
    do(app, "/mcp on theirs")
    assert app.ui.allowed == {"mcp-start:demo", "edits"}


def test_a_program_in_the_chats_own_folder_counts_as_changeable(app, tmp_path):
    tmp = app.agent.session.tmp
    (tmp / "server.py").write_text(Path(SERVER).read_text())
    link(tmp / "way", tmp_path)
    (tmp_path / "server.py").write_text("")
    for path in (tmp / "server.py", tmp / "way" / "server.py", tmp.parent / tmp.name.upper() / "server.py"):
        assert app.servers.reachable(str(path)), path
        app.servers.put("demo", {"command": sys.executable, "args": [str(path)]}, "project")
        app.ui.answer = (False, "")
        assert path.name in app.servers.get("demo").inside() and "declined starting demo" in ask(app, {"server": "demo"})[0]
    assert not app.servers.reachable(str(tmp.parent / "other" / "xeode-1" / "x")) and not app.servers.reachable(str(tmp.parent))


def test_what_leads_a_program_into_the_project_counts_too(app, root):  # noqa: F811
    app.ui.answer = (False, "")
    for name, value, what in (("PYTHONPATH", str(root / "lib"), root / "lib"), ("NODE_OPTIONS", f"--require={root}/hook.js", f"{root}/hook.js"), ("LIBS", f"/usr/lib{os.pathsep}{root}", root),
                              ("THE_SECRET", f"a key, and {root}/x", f"{root}/x")):  # the last one is in the Keychain, not in the file
        app.servers.put("demo", {"command": sys.executable, "args": [SERVER], "env": {name: value}}, "project")
        assert "declined starting demo" in ask(app, {"server": "demo"})[0]
        assert f"uses {what}, which commands can change" in app.ui.asked[-1] and f"\nwith {name}={'${THE_SECRET}' if name == 'THE_SECRET' else value}" in app.ui.asked[-1]


def test_a_name_that_is_also_a_folder_in_the_project_is_asked_about(app, root):  # noqa: F811
    (root / "@some" / "server@latest").mkdir(parents=True)
    (root / "python3.12").write_text("")
    app.ui.answer = (False, "")
    do(app, f'/mcp add one "{sys.executable}" @some/server@latest')  # does this mean the one in the registry?
    do(app, f'/mcp add two "{sys.executable}" python3.12')
    assert [f"uses {root / what}, which commands can change" in question for what, question in zip(("@some/server@latest", "python3.12"), app.ui.asked)] == [True, True]
    assert app.servers.placed({"command": "python3.12", "args": ["nothing.js", "build"]}) == ({"command": "python3.12", "args": ["nothing.js", "build"]}, True)


def test_paths_hold_wherever_a_program_starts(app, root):  # noqa: F811
    full = lambda name: os.path.normpath(root / name)
    found, certain = app.servers.placed({"command": "./later", "args": ["--dir=./later", "DB=../x.db", "..", "--from", ".", "v1.2", "a=b.c", "https://x.example/./y"],
                                         "env": {"DATA": "./data", "POINT": "."}})
    assert certain and found == {"command": full("later"), "args": [f"--dir={full('later')}", f"DB={full('../x.db')}", full(".."), "--from", str(root), "v1.2", "a=b.c", "https://x.example/./y"],
                                 "env": {"DATA": full("data"), "POINT": "."}}
    entry = {"command": "x", "args": ["./later"], "cwd": "/somewhere"}
    assert app.servers.placed(entry) == (entry, True)  # there it means something else


def test_what_was_allowed_ends_with_the_server_it_was_said_of(app):
    def confirm(question, *, key, auto):
        if key not in app.ui.allowed:
            app.ui.asked.append(question)
            app.ui.allowed |= {key} - {None}  # the user says "always" wherever they can
        return True, ""
    app.ui.confirm = confirm
    use = {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}
    do(app, f"/mcp add demo {ADD}")
    ask(app, use, use)
    assert len(app.ui.asked) == 1
    do(app, "/mcp remove demo")
    do(app, f"/mcp add demo {ADD}")
    ask(app, use)
    assert len(app.ui.asked) == 2
    app.ui.auto = True
    do(app, "/mcp add demo http://127.0.0.1:9/mcp")
    assert "There already is a server demo" in app.ui.asked[-1] and app.ui.allowed == set()  # auto mode doesn't answer this


def test_a_server_for_all_projects_leaves_the_one_of_this_project_alone(app):
    do(app, f"/mcp add demo {ADD}")
    said = do(app, "/mcp add --scope user demo npx their-server")
    assert "This one has a server of its own with that name, which it goes on using" in said and app.servers.get("demo").scope == "project" and not app.ui.asked
    do(app, "/mcp remove demo")
    assert app.servers.get("demo").entry == {"command": "npx", "args": ["their-server"]}


def test_what_the_user_wrote_by_hand_stays(app):
    path, mine = app.servers.paths["project"], {"type": "stdio", "command": "x", "note": "kept"}
    path.write_text(json.dumps({"mcpServers": {"x": mine}}))
    do(app, "/mcp off x")
    assert json.loads(path.read_text())["mcpServers"]["x"] == mine | {"disabled": True}
    app.servers.change("x", allow=True, disabled=None)
    assert json.loads(path.read_text())["mcpServers"]["x"] == mine | {"allow": True}


def test_a_line_break_ends_a_word_too(app):
    assert "demo is connected" in do(app, f"/mcp\nadd\ndemo\n{ADD}") and "Test Server" in do(app, "/mcp  demo")


def test_a_program_in_the_project_never_counts_for_one_of_the_same_name(app, root, monkeypatch):  # noqa: F811
    from conftest import program as make
    make(root / "bin" / "helper", "#!/bin/sh\nexit 1\n")
    monkeypatch.setattr("xeode.sandbox._user_path", os.pathsep.join([str(root / "bin"), os.environ["PATH"]]))
    server = app.servers.put("demo", {"command": "helper"}, "project")
    assert str(root / "bin") in server.inside()  # only found there, so the user is asked first


def test_settings_that_make_no_sense_are_said_and_kept(app):
    path = app.servers.paths["project"]
    path.write_text("{not json")
    assert "can't be read" in do(app, "/mcp")
    ask(app)
    assert sum("can't be read" in text for text in app.ui.shown) == 2 and path.read_text() == "{not json"
    ask(app)
    assert sum("can't be read" in text for text in app.ui.shown) == 2
    path.write_text(json.dumps({"mine": 1, "mcpServers": {"x": {"command": "x", "note": "kept"}}}))
    do(app, "/mcp add y http://127.0.0.1:9/mcp")
    assert json.loads(path.read_text()) == {"mine": 1, "mcpServers": {"x": {"command": "x", "note": "kept"}, "y": {"url": "http://127.0.0.1:9/mcp"}}}


# -- signing in -------------------------------------------------------------

@pytest.fixture
def browser(monkeypatch):
    """The user's browser, in which they agree to everything. Returns the addresses it opened."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]  # not the usual one, which another test may be using at the same moment
    monkeypatch.setattr(auth, "PREFERRED_PORT", port)
    monkeypatch.setattr(oauth, "REDIRECT", f"http://127.0.0.1:{port}{auth.CALLBACK_PATH}")
    pages = []

    def visit(url):
        pages.append(url)
        threading.Thread(target=lambda: httpx.get(url, follow_redirects=True)).start()
        return True
    monkeypatch.setattr("xeode.cli.webbrowser.open", visit)
    return pages


def test_signing_in_works_from_the_first_refusal_to_the_last_renewal(app, browser, xeode_home):
    with stand_in.SignIn() as there:
        assert "web wants you to sign in: /mcp login web" in do(app, f"/mcp add web {there.url}")
        assert "wants the user to sign in. They can do that with /mcp login web" in ask(app, {"server": "web"})[0]
        said = do(app, "/mcp login web")
        assert "Your browser opens 127.0.0.1, where you sign in for web" in said and "web is connected, with 14 tools" in said
        (path, client, _), (_, given, _) = there.calls
        assert path == "/register" and client["client_name"] == "xeode" and client["application_type"] == "native" and client["redirect_uris"][0].startswith("http://127.0.0.1:")
        asked = there.asked[0]
        assert asked["resource"] == given["resource"] == there.url and asked["scope"] == "read offline_access" and asked["prompt"] == "consent" and "client_secret" not in given
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]
        there.valid.clear()  # it ended early: the server refuses it, and xeode gets another one
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 4}}) == ["6"]
        assert there.calls[-1][1]["grant_type"] == "refresh_token" and there.calls[-1][1]["resource"] == there.url
        said, = ask(app, {"server": "web", "tool": "secret", "arguments": {}})
        assert "auth=Bearer [hidden]" in said
        there.renewing.clear()
        there.valid.clear()
        assert "wants the user to sign in" in ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 4}})[0]
        count = len(there.calls)
        do(app, "/mcp login web")
        assert [path for path, *_ in there.calls[count:]] == ["/token"]  # xeode is known there by now
        assert not any("access-" in p.read_text(errors="replace") or "refresh-" in p.read_text(errors="replace") for p in xeode_home.rglob("*") if p.is_file() and p.name != "lock")
        assert "Signed out of web" in do(app, "/mcp logout web") and there.calls[-1][0] == "/revoke" and "mcp" not in app.client.auth.store.data
        assert "aren't signed in" in do(app, "/mcp logout web")


def test_a_token_about_to_end_is_renewed_before_it_is_sent(app, browser):
    """Even a very short one is used more than once, or a server that ties its sessions to a token would know none of them."""
    with stand_in.SignIn(lasts=2) as there:
        do(app, f"/mcp add web {there.url}")
        do(app, "/mcp login web")
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]
        assert len(there.calls) == 2 and {headers.get("Authorization") for _, _, headers, _ in there.requests} == {None, "Bearer access-2"}
        time.sleep(1.6)
        there.requests.clear()
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 4}}) == ["6"]
        assert len(there.calls) == 3 and {headers["Authorization"] for _, _, headers, _ in there.requests} == {"Bearer access-3"}


@pytest.mark.parametrize("said, seconds", [(3600, 3540), (100, 75), (4, 3), ("600", 540), (0, None), (-5, None), (None, None), ("soon", None)])
def test_how_long_a_token_is_used(said, seconds):
    until = oauth._tokens({"access_token": "a", "expires_in": said})["until"]
    assert until == 0 if seconds is None else abs(until - time.time() - seconds) < 2


@pytest.mark.parametrize("how", ["--transport sse", ""])
def test_signing_in_to_an_older_server_works(app, browser, how):
    with stand_in.SignIn("old") as there:
        assert "web wants you to sign in" in do(app, f"/mcp add {how} web {there.url}")
        assert "web is connected" in do(app, "/mcp login web")
        there.valid.clear()  # it ends while nobody uses it, and is renewed for the stream too
        app.servers.get("web").close()
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]
        assert there.calls[-1][1]["grant_type"] == "refresh_token"


def test_signing_in_works_where_a_refusal_says_nothing(app, browser):
    with stand_in.SignIn() as there:
        there.about = {}  # as before June 2025

        def refuses(handler):
            if handler.headers.get("Authorization", "").removeprefix("Bearer ") in there.valid:
                return False
            handler.reply(401)
            return True
        there.refuses = refuses
        assert "web wants you to sign in" in do(app, f"/mcp add web {there.url}")
        assert "web is connected" in do(app, "/mcp login web") and there.asked[0]["resource"] == there.url


def test_a_place_that_has_forgotten_xeode_gets_to_know_it_anew(app, browser, monkeypatch):
    with stand_in.SignIn() as there:
        do(app, f"/mcp add web {there.url}")
        do(app, "/mcp login web")
        there.forgotten.add(there.asked[0]["client_id"])
        there.valid.clear()
        assert "wants the user to sign in" in ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 3}})[0]  # the renewal was refused
        assert "web is connected" in do(app, "/mcp login web") and [path for path, *_ in there.calls].count("/register") == 2
        there.forgotten.add(there.asked[-1]["client_id"])
        there.valid.clear()
        there.renewing.clear()
        login = app.servers.get("web").signed()
        app.servers.keep(app.servers.get("web"), login | {"access_token": "", "refresh_token": ""})  # now only the page in the browser would show it
        monkeypatch.setattr(oauth, "PATIENCE", 0.3)
        assert "is connected" not in do(app, "/mcp login web")
        monkeypatch.setattr(oauth, "PATIENCE", 20)
        assert "web is connected" in do(app, "/mcp login web") and [path for path, *_ in there.calls].count("/register") == 3


def test_a_renewed_token_counts_even_if_it_cannot_be_kept(app, browser):
    with stand_in.SignIn() as there:
        do(app, f"/mcp add web {there.url}")
        do(app, "/mcp login web")
        there.valid.clear()

        def refuse(name, value):
            raise RuntimeError("the Keychain is locked")
        app.client.auth.store.set = refuse
        for n in (3, 4):
            assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": n}}) == [str(2 + n)]
        assert [given.get("grant_type") for _, given, _ in there.calls].count("refresh_token") == 1


def test_more_rights_are_asked_for_when_a_server_wants_them(app, browser):
    with stand_in.SignIn() as there:
        do(app, f"/mcp add web {there.url}")
        do(app, "/mcp login web")
        there.needs = ["write"]
        assert "sign in again, for more rights than it got" in ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 3}})[0]
        do(app, "/mcp login web")
        assert there.asked[-1]["scope"] == "read offline_access write"
        assert ask(app, {"server": "web", "tool": "add", "arguments": {"a": 2, "b": 3}}) == ["5"]


@pytest.mark.parametrize("change, says", [
    (lambda s: s.metadata.update(issuer="https://other.example"), "doesn't say how to sign in"),
    (lambda s: s.metadata.pop("code_challenge_methods_supported"), "PKCE"),
    (lambda s: s.metadata.update(authorization_endpoint="http://other.example/authorize"), "has to begin with https://"),
    (lambda s: s.metadata.update(authorization_endpoint="file:///etc/passwd"), "has to begin with https://"),
    (lambda s: s.metadata.update(token_endpoint="http://other.example/token"), "has to begin with https://"),
    (lambda s: s.metadata.pop("registration_endpoint"), "only signs in to programs that were registered there"),
    (lambda s: s.about.update(resource="https://other.example/mcp"), "for another server"),
    (lambda s: s.answer.update(iss="https://other.example"), "didn't come from the place"),
    (lambda s: s.answer.update(iss=""), "didn't come from the place"),
    (lambda s: s.answer.update(code="", error="access_denied"), "the sign-in was cancelled"),
    (lambda s: s.answer.update(code="", error="server_error", error_description="try later"), "server_error: try later"),
    (lambda s: s.answer.update(code="wrong"), "failed at its last step (invalid_grant)"),
])
def test_a_sign_in_that_is_not_right_is_refused(app, browser, change, says):
    with stand_in.SignIn() as there:
        change(there)
        do(app, f"/mcp add web {there.url}")
        assert says in do(app, "/mcp login web")
        assert not app.servers.get("web").entry.get("login") and "mcp" not in app.client.auth.store.data
        if "place" not in says and "sign-in" not in says and "step" not in says and "later" not in says:
            assert not browser


@pytest.mark.parametrize("ways, told, asked", [(["client_secret_basic", "client_secret_post"], True, 1), (["client_secret_post"], True, 1), (["client_secret_basic"], False, 2)])
def test_xeode_shows_who_it_is_in_the_way_that_a_place_supports(app, browser, ways, told, asked):
    with stand_in.SignIn(ways=ways) as there:
        if told:
            there.metadata["token_endpoint_auth_methods_supported"] = ways
        do(app, f"/mcp add web {there.url}")
        assert "web is connected" in do(app, "/mcp login web")
        path, given, auth = there.calls[-1]
        assert len(there.calls) == asked + 1 and path == "/token"
        client = there.asked[0]["client_id"]
        if ways[0] == "client_secret_basic":
            assert auth == httpx.BasicAuth(client, "their-s3cret")._auth_header and "client_id" not in given and "client_secret" not in given
        else:
            assert auth is None and given["client_id"] == client and given["client_secret"] == "their-s3cret"
        assert "their-s3cret" not in app.servers.paths["project"].read_text()


def test_a_place_that_knows_only_its_own_programs_says_what_else_works(app, browser):
    with stand_in.SignIn(ways=["private_key_jwt"]) as there:
        do(app, f"/mcp add web {there.url}")
        said = do(app, "/mcp login web")
        assert "didn't register xeode (invalid_client_metadata: that way isn't supported)" in said and f'/mcp add NAME {there.url} --header "Authorization: Bearer KEY"' in said


def test_users_can_bring_a_registration_of_their_own(app, browser):
    with stand_in.SignIn() as there:
        there.metadata.pop("registration_endpoint")
        do(app, f"/mcp add web {there.url} --client-id mine --client-secret s3cret-value")
        do(app, "/mcp login web")
        (path, given, auth), = there.calls
        assert path == "/token" and auth == httpx.BasicAuth("mine", "s3cret-value")._auth_header and "client_secret" not in given
        assert there.asked[0]["client_id"] == "mine" and there.asked[0]["redirect_uri"] == oauth.REDIRECT
        with stand_in.SignIn() as other:  # the server names another place, which would get to see the user's secret
            there.about["authorization_servers"] = [other.origin]
            assert f"its sign-in has moved from {there.origin} to {other.origin}" in do(app, "/mcp login web") and not other.calls and not other.asked


def test_a_token_goes_to_no_other_address(app, browser):
    with stand_in.SignIn() as there, stand_in.Web() as other:
        do(app, f"/mcp add web {there.url}")
        do(app, "/mcp login web")
        path = app.servers.paths["project"]
        path.write_text(path.read_text().replace(there.url, other.url))
        do(app, "/mcp web")
        assert other.requests and not any("Authorization" in headers for _, _, headers, _ in other.requests)
    with pytest.raises(McpError, match="has to begin with https://"):
        oauth.SignIn("http://mcp.example.com/mcp")


def test_a_server_with_a_key_in_its_settings_needs_no_sign_in(app):
    with stand_in.Web(token="k" * 20) as there:
        assert "web is connected" in do(app, f'/mcp add web {there.url} --header "Authorization: Bearer {"k" * 20}"')
        assert "needs no sign-in" in do(app, "/mcp login web")
        there.key = "another"
        app.servers.get("web").close()
        assert "it refused the key in its settings" in do(app, "/mcp web")
        do(app, f"/mcp add plain {ADD}")
        assert "take their key from a variable" in do(app, "/mcp login plain")
    with stand_in.Web() as there:
        do(app, f"/mcp add open {there.url}")
        assert "it doesn't ask for a sign-in" in do(app, "/mcp login open")


def test_what_a_refusal_asks_for_is_understood():
    assert oauth.asked('Bearer realm="x, y", scope="a b", resource_metadata="https://a.example/m"') == {"realm": "x, y", "scope": "a b", "resource_metadata": "https://a.example/m"}
    assert oauth.asked('Basic realm="old", bearer error=invalid_token, error_description="say \\"hi\\""') == {"error": "invalid_token", "error_description": 'say "hi"'}
    assert oauth.asked("") == oauth.asked("Bearer") == {}


# -- what the model reads ----------------------------------------------------

POINT = {"type": "object", "properties": {"x": {"type": "number"}, "next": {"$ref": "#/$defs/Point"}}, "required": ["x"]}


@pytest.mark.parametrize("schema, takes", [
    ({"properties": {"q": {"type": "string"}, "n": {"type": "integer", "default": 5}}, "required": ["q"]}, "q: string, n?: integer = 5"),
    ({"properties": {"way": {"enum": ["up", "down"], "default": "up"}, "kind": {"const": "a"}}}, 'way?: "up" | "down" = "up", kind?: "a"'),
    ({"properties": {"a": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}}}, "a?: string"),
    ({"properties": {"a": {"type": ["string", "null"]}}, "required": ["a"]}, "a: string | null"),
    ({"properties": {"a": {"type": "array", "items": {"type": ["string", "integer"]}}}}, "a?: (string | integer)[]"),
    ({"properties": {"a": {"type": "array", "items": {"properties": {"b": {"type": "string"}}}}}}, "a?: {b?: string}[]"),
    ({"properties": {"a": {"type": "object", "additionalProperties": {"type": "number"}}, "b": {"type": "object"}}}, "a?: {[key]: number}, b?: object"),
    ({"properties": {"p": {"$ref": "#/$defs/Point"}}, "$defs": {"Point": POINT}}, "p?: {x: number, next?: Point}"),
    ({"properties": {"p": {"allOf": [{"$ref": "#/$defs/A"}, {"properties": {"b": {}}}]}}, "$defs": {"A": {"properties": {"a": {}}}}}, "p?: {a?: any} & {b?: any}"),
    ({"properties": {"odd name": {"$ref": "https://a.example/schema"}}}, '"odd name"?: any'),
    ({"anyOf": [{"properties": {"a": {}}}, {"properties": {"b": {}}}]}, "{a?: any} | {b?: any}"),
    ({"properties": {"a": {"enum": [*range(50)]}}}, f"a?: {' | '.join(map(str, range(40)))} | ..."),
    ({"properties": {"a": "nonsense", "b": {"type": "what"}}, "required": "nonsense"}, "a?: any, b?: any"),
    ({}, ""), (None, ""), ("nonsense", ""), ({"type": "object", "properties": {}}, ""),
    ({"type": "object", "additionalProperties": True}, "object"), ({"type": "object", "additionalProperties": {"type": "string"}}, "[key]: string"),
    ({"properties": {"a": {}, "b": {}}, "anyOf": [{"required": ["a"]}, {"required": ["b"]}]}, "a?: any, b?: any"),  # only a condition
    ({"properties": {"p": {"type": "object", "properties": {"a": {}}, "oneOf": [{"required": ["a"]}, {"not": {"required": ["a"]}}]}}}, "p?: {a?: any}"),
    ({"properties": {"a": {}}, "oneOf": [{"properties": {"b": {}}}, {"properties": {"c": {}}}]}, "{a?: any} & ({b?: any} | {c?: any})"),
    ({"properties": {"a": {"type": "string", "anyOf": [{"format": "date"}, {"format": "time"}]}}}, "a?: string"),
    ({"properties": {"a": {"items": {"oneOf": [{"properties": {"b": {}}}, {"properties": {"c": {}}}]}}}}, "a?: ({b?: any} | {c?: any})[]"),
    ({"properties": {"a": {"items": {"properties": {"b": {"enum": ["x", "y | z"]}}}}}}, 'a?: {b?: "x" | "y | z"}[]'),
])
def test_what_a_tool_takes_is_written_as_types(schema, takes):
    assert signatures.signature({"name": "t", "inputSchema": schema}) == f"t({takes})"


def test_a_schema_that_grows_without_an_end_is_cut_short():
    parts = {f"L{i}": {"properties": {way: {"$ref": f"#/$defs/L{i + 1}", "description": "d"} for way in "ab"}} for i in range(40)}
    began = time.monotonic()
    signatures.described({"name": "t", "inputSchema": {"$ref": "#/$defs/L0", "$defs": parts}})
    assert time.monotonic() - began < 2
    deep = {"type": "string", "description": "at the end"}
    for _ in range(3_000):
        deep = {"properties": {"a": deep}}
    assert signatures.described({"name": "t", "inputSchema": deep}) == "t(...)"


def test_notes_say_what_the_types_do_not():
    tool = {"name": "find", "title": "Find", "description": "Find things.\n\nMore of it.  ", "inputSchema": {"properties": {
        "q": {"type": "string", "description": "What to\n look for", "minLength": 1}, "n": {"type": "integer", "description": "How many (1-100)", "minimum": 1, "maximum": 100},
        "from": {"type": "integer", "minimum": 0, "maximum": 2**53 - 1}, "on": {"type": "string", "format": "date"}, "plain": {"type": "string"},
        "in": {"type": "array", "items": {"properties": {"path": {"type": "string", "description": "A file"}}}}, "p": {"$ref": "#/$defs/Point"}},
        "anyOf": [{"properties": {"by": {"description": "Who"}}}, {"required": ["q"]}],
        "$defs": {"Point": {"properties": {"x": {"description": "Across"}, "next": {"$ref": "#/$defs/Point"}}}}}}
    assert signatures.described(tool).split("\n")[1:] == ["More of it.", "  q: What to look for (length at least 1)", "  n: How many (1-100)", "  from: (at least 0)", "  on: (date)",
                                                         "  in.path: A file", "  p.x: Across", "  by: Who"]
    assert signatures.brief(signatures.about(tool)) == "Find things" and signatures.brief(signatures.about({"name": "t", "annotations": {"title": "A title"}})) == "A title"
    assert signatures.brief("word " * 100) == "word " * 23 + "word..." and signatures.brief("Uses v1.2 of it. More") == "Uses v1.2 of it"


def test_a_long_list_of_tools_says_less_about_each():
    tools = [{"name": f"tool_{i}", "description": f"Does thing {i}. " + "And more is said about it here. " * 10, "inputSchema": {"properties": {"a": {"type": "string", "description": "x " * 20}}}}
             for i in range(200)]
    sizes, seen = [], []
    for count, budget in ((3, 3000), (60, 3000), (200, 1600), (200, 900), (200, 300)):
        text = signatures.listed(tools[:count], budget, 1500)
        sizes.append(estimate(text))
        seen.append(text)
        assert sizes[-1] <= budget + 40
    assert "a: x x" in seen[0] and "[" not in seen[0]
    assert "tool_59(a?: string): Does thing 59" in seen[1] and "a: x x" not in seen[1]
    assert "tool_199: Does thing 199" in seen[2] and "a?: string" not in seen[2]
    assert "tool_199" in seen[3] and "Does thing" not in seen[3]
    assert "tool_0" in seen[4] and "tool_199" not in seen[4] and "of 200 tools left out" in seen[4]


def test_json_is_made_shorter_and_long_lines_are_broken():
    value = {"items": [{"id": i, "text": "word " * 60, "tags": ["a", "ü"]} for i in range(5)], "none": None, "big": [*range(300)], "empty": {}}
    text = signatures.tidy(json.dumps(value, indent=4))
    assert json.loads(text) == value and "ü" in text and len(text) < len(json.dumps(value)) and max(map(len, text.split("\n"))) < 400
    for same in ("just text", "[not json", "{also not}", "[" * 100_000):
        assert signatures.tidy(same) == same
    text = "a paragraph of words " * 200 + "\n" + "x" * 5_000 + "\nshort"
    broken = signatures.wrapped(text, 500)
    assert max(map(len, broken.split("\n"))) <= 500 and "".join(broken.split()) == "".join(text.split()) and broken.endswith("\nshort")


# -- around it ----------------------------------------------------------------

def test_lines_that_may_hold_a_key_stay_out_of_the_history_file(xeode_home):
    history = History(str(history_file()))
    for line in ("hello", '/mcp add x https://a.example/mcp --header "Authorization: Bearer k"', " /mcp  add y npx y", "/mcp on x", "/mcp address"):
        history.append_string(line)
    assert [*History(str(history_file())).load_history_strings()] == ["/mcp address", "/mcp on x", "hello"]
    assert len(history.get_strings()) == 5  # in this window the arrow keys bring all of them back


@pytest.mark.parametrize("line, stays", [
    ("a --env K npx --api-key k1234", "a --env K npx --api-key [hidden]"), ("a https://a.example/mcp --token t1234", "a https://a.example/mcp --token [hidden]"),
    ('{"a": {"command": "x", "env": {"MY_TOKEN": "t1234", "B": "blue"}', '{"a": {"command": "x", "env": {"MY_TOKEN": "[hidden]", "B": "blue"}'),
    ('{"a": {"command": "x", "args": ["--api-key", "k1234", "--port", "80"]', '{"a": {"command": "x", "args": ["--api-key", "[hidden]", "--port", "80"]'),
    ("a --loud API_KEY=k1234 npx", "a --loud API_KEY=[hidden] npx"), ('a {"url": "a.example/mcp?key=ab12cd34"}', 'a {"url": "a.example/mcp?key=[hidden]"}')])
def test_a_key_in_a_line_with_a_mistake_does_not_stay_there_either(line, stays):
    with pytest.raises(ValueError):
        typed(line)
    assert servers.shown(f"/mcp add {line}") == f"/mcp add {stays}"


@pytest.mark.parametrize("line, stays", [
    ('/mcp add gh https://a.example/mcp --header "Authorization: Bearer abc12345"', '/mcp add gh https://a.example/mcp --header "Authorization: [hidden]"'),
    ("/mcp add gh --env API_KEY=abc12345 npx gh --port 8080", "/mcp add gh --env API_KEY=[hidden] npx gh --port 8080"),
    ('/mcp add {"mcpServers": {"gh": {"command": "npx", "env": {"TOKEN": "abc12345"}}}}', '/mcp add {"mcpServers": {"gh": {"command": "npx", "env": {"TOKEN": "[hidden]"}}}}'),
    ("/mcp add db npx x postgres://$ME:pw1234@host/db", "/mcp add db npx x postgres://[hidden]@host/db"),
    ('/mcp add {"a": {"command": "x", "env": {"HEADERS": "{\\"Authorization\\": \\"Bearer ab12\\"}", "MY_PASSWORD": "a\\"b\\\\c"}}}',
     '/mcp add {"a": {"command": "x", "env": {"HEADERS": "{\\"Authorization\\": \\"[hidden]\\"}", "MY_PASSWORD": "[hidden]"}}}'),
    ("/mcp add a https://a.example/mcp -H X-API-Key: ab12cd", "/mcp add a https://a.example/mcp -H X-API-Key: [hidden]"),
    ("/mcp add gh --env API_KEY=x npx gh", None), ("/mcp add", None), ("/mcp add gh --header", None), ("why does /mcp add gh --env A_KEY=abc12345 x fail?", None)])
def test_a_typed_key_does_not_stay_on_the_screen(line, stays):
    assert servers.shown(line) == (stays or line)


@pytest.mark.parametrize("text", ["a" * 60_000, "https://" * 8_000, "a=" * 30_000, "a-" * 30_000, "'" + "KEY=x " * 10_000 + "'", '{"a": "' * 8_000])
def test_very_long_lines_are_read_quickly(text):
    began = time.monotonic()
    servers.shown(f"/mcp add a npx {text}")
    assert time.monotonic() - began < 2


def test_names_are_completed(app, root):  # noqa: F811
    do(app, f"/mcp add demo {ADD}")
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": {"command": "npx"}}}))
    offer = lambda text: [one.text for one in Complete(app).get_completions(Document(text), None)]
    assert offer("/mc") == ["/mcp"] and {"add", "on", "login", "demo", "theirs"} <= {*offer("/mcp ")} and offer("/mcp logi") == ["login"]
    assert offer("/mcp off ") == ["demo", "theirs"] and offer("/mcp off t") == ["theirs"] and offer("/mcp add ") == offer("/mcp demo ") == []


def test_what_was_done_stays_in_the_record(app):
    do(app, f"/mcp add demo {ADD}")
    ask(app, {"server": "demo"}, {"server": "demo", "tool": "add", "arguments": {"a": 2, "b": 3}}, {"server": "demo", "tool": "fail", "arguments": {}}, {"server": "demo", "tool": "add"})
    assert 'Ran: demo: add {"a": 2, "b": 3} -> done; demo: fail {} -> failed\n' in record.make(app.agent.context.entries, 4_000)
    steps = [step_of(e.item) for e in app.agent.context.entries if e.item["type"] == "function_call"]
    assert steps == ["demo: tools", 'demo: add {"a": 2, "b": 3}', "demo: fail", "demo: add"]


def test_servers_end_with_xeode(root, monkeypatch, xeode_home, capsys):  # noqa: F811
    """Also with one that has to be used without asking, when nobody is there."""
    made, api = [], FakeAPI(completed(call("mcp", 1, server="demo", tool="add", arguments={"a": 2, "b": 3})), completed(message("It is five")))
    xeode_home.mkdir()
    (xeode_home / "mcp.json").write_text(json.dumps({"mcpServers": {"demo": {"command": sys.executable, "args": [SERVER], "allow": True}}}))
    monkeypatch.setattr(servers, "Program", lambda *args: made.append(Program(*args)) or made[-1])
    monkeypatch.setattr(cli, "system_store", signed_in_store)
    monkeypatch.setattr(cli, "Client", lambda auth, http: api.client(auth.store))
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.chdir(root)
    assert cli.main(["-p", "add them", "--model", "gpt-6.2-test"]) == 0
    assert "It is five" in capsys.readouterr().out and "5" in json.dumps(api.bodies[-1]["input"][-1])
    assert len(made) == 1 and made[0].process.poll() is not None
