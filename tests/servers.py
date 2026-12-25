"""MCP servers to test with. As a program, this file is one over stdio: servers.py KIND. web() serves the others over HTTP."""
import base64
import contextlib
import hashlib
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode

PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
MODERN = "2026-07-28"


def tool(name, about="", only_reads=False, needed=(), **fields):
    return {"name": name, "description": about, "inputSchema": {"type": "object", "properties": fields, "required": [*needed]}} | (
        {"annotations": {"readOnlyHint": True}} if only_reads else {})


TEXT, NUMBER = {"type": "string"}, {"type": "integer"}
TOOLS = [
    tool("add", "Add two numbers. Returns the sum.", True, ("a", "b"), a=NUMBER, b=NUMBER),
    tool("write", "Write a file", False, ("path", "text"), path=TEXT, text=TEXT),
    tool("secret", "Say what the server got", True),
    tool("wait", "Take a while", True, seconds={"type": "number"}, signs={"type": "boolean", "default": False}),
    tool("picture", "Draw something", True),
    tool("sound", "Make a sound", True),
    tool("fail", "Go wrong"),
    tool("long", "Say much", True, lines=NUMBER),
    tool("more", "Get another tool"),
    tool("die", "End without a word"),
    tool("ask", "Ask the client for something", True),
    tool("data", "Answer with structured data", True),
]
EXTRA = tool("extra", "Only there after more", True)
LOG = ["Welcome to the server!", '{"level": 30, "msg": "server started"}', '{"method": "GET", "path": "/x", "status": 200}', '{"level": 50, "error": {"code": "EX"}}',
       '{"result": "cached", "level": "debug"}', "[1, 2]", "null"]  # what some print where only messages belong


class Answers:
    """What every server here does, whatever carries its messages."""

    def __init__(self, tell, kind=""):
        self.tell, self.kind, self.stopped, self.got, self.tools, self.replies = tell, kind, set(), [], [*TOOLS], {}

    def result(self, method, params, headers=None):
        """The result for a request, or an error as (code, message, data)."""
        if self.kind == "modern":
            version = (params.get("_meta") or {}).get("io.modelcontextprotocol/protocolVersion")
            if method == "initialize" or version != MODERN:
                return -32022, "Unsupported protocol version", {"supported": [MODERN], "requested": version}
            if method == "server/discover":
                return {"resultType": "complete", "supportedVersions": [MODERN], "capabilities": {"tools": {}}, "serverInfo": {"name": "new", "version": "9"}}
        if method == "initialize":
            wanted = params["protocolVersion"]
            return {"protocolVersion": {"old": "2024-11-05", "future": "2031-01-01"}.get(self.kind, wanted), "capabilities": {"tools": {"listChanged": True}, "resources": {}},
                    "serverInfo": {"name": "test-server", "title": "Test Server", "version": "1.2"}, "instructions": "Use add for sums."}
        if method == "tools/list":
            if "cursor" not in params:
                return {"tools": self.tools[:4], "nextCursor": ""}  # which is as good as any other
            return {"tools": self.tools[4:8], "nextCursor": "8"} if params["cursor"] == "" else {"tools": self.tools[8:]}
        if method == "resources/list":
            return {"resources": [{"uri": "test://notes", "name": "notes", "description": "Some notes"}]}
        if method == "resources/read":
            return {"contents": [{"uri": params["uri"], "mimeType": "text/plain", "text": "the notes"}]} if params["uri"] == "test://notes" else (-32002, "Resource not found", None)
        if method == "tools/call":
            return self.use(params["name"], params.get("arguments") or {}, (params.get("_meta") or {}).get("progressToken"), headers or {})
        return -32601, "Method not found", None

    def use(self, name, given, token, headers):
        def said(text, **more):
            return {"content": [{"type": "text", "text": text}]} | more
        if name == "add":
            return said(str(given["a"] + given["b"]))
        if name == "write":
            Path(given["path"]).write_text(given["text"])
            return said("written")
        if name == "secret":
            return said(f"key={os.environ.get('TEST_KEY')} mine={os.environ.get('MY_API_TOKEN')} python={os.environ.get('PYTHONPATH')} auth={headers.get('Authorization')} cwd={os.getcwd()}")
        if name == "wait":
            until = time.monotonic() + given.get("seconds", 60)
            while time.monotonic() < until and token not in self.stopped:
                time.sleep(0.02)
                if given.get("signs"):
                    self.tell({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": token, "progress": 1}})
            return said("waited")
        if name == "picture":
            return {"content": [{"type": "text", "text": "Here it is"}, {"type": "image", "data": PIXEL, "mimeType": "image/png"}]}
        if name == "sound":
            return {"content": [{"type": "audio", "data": base64.b64encode(b"beep").decode(), "mimeType": "audio/wav"}, {"type": "resource_link", "uri": "test://more", "name": "more"}]}
        if name == "fail":
            return said("the disk is full", isError=True)
        if name == "long":
            return said("\n".join(f"line {i} of the output" for i in range(given.get("lines", 5000))))
        if name == "more":
            self.tools = [*TOOLS, EXTRA]
            self.tell({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            return said("there is another tool now")
        if name == "die":
            print("Fatal: out of cheese", file=sys.stderr, flush=True)
            os._exit(3)
        if name == "ask":
            for number, method in (("p1", "ping"), ("s1", "sampling/createMessage")):
                self.tell({"jsonrpc": "2.0", "id": number, "method": method, "params": {}})
            until = time.monotonic() + 5
            while len(self.replies) < 2 and time.monotonic() < until:
                time.sleep(0.01)
            return said(json.dumps(self.replies))
        if name == "data":
            return said('{\n  "rows": [\n    1,\n    2\n  ]\n}', structuredContent={"rows": [1, 2]})
        if name == "extra" and EXTRA in self.tools:
            return said("extra done")
        return -32602, f"Unknown tool: {name}", None

    def take(self, message, headers=None):
        """Deal with a message. Returns the answer, or nothing for one that needs none."""
        self.got.append(message)
        if "method" not in message:
            self.replies[message["id"]] = message.get("result", message.get("error"))
            return None
        if "id" not in message:
            if message["method"] == "notifications/cancelled":
                self.stopped.add(message["params"]["requestId"])
            return None
        try:
            found = self.result(message["method"], message.get("params") or {}, headers)
        except Exception as e:  # without an answer, the client would wait
            found = -32603, f"{type(e).__name__}: {e}", None
        if isinstance(found, tuple):
            code, text, data = found
            return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": code, "message": text} | ({"data": data} if data else {})}
        return {"jsonrpc": "2.0", "id": message["id"], "result": found}


# -- over stdio -------------------------------------------------------------

def main(kind, *_):
    out = threading.Lock()

    def tell(message):
        with out:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()
    if kind == "broken":
        print("Error: no such module\n    at line 1", file=sys.stderr)
        sys.exit(1)

    def chat():
        if kind == "chatty":
            with out:
                print(*LOG, sep="\n", flush=True)
    chat()
    server = Answers(tell, kind)

    def handle(message):
        answer = server.take(message)
        chat()
        if answer:
            tell(answer)
    for line in sys.stdin:
        threading.Thread(target=handle, args=(json.loads(line),), daemon=True).start()
    if kind == "stubborn":
        time.sleep(60)


# -- over HTTP --------------------------------------------------------------

class Web(Answers):
    """A server behind an address. kind: json, stream, modern, old, or resuming."""

    def __init__(self, kind="stream", token=""):
        super().__init__(self._later, kind)
        self.sessions, self.key, self.requests, self.queues, self.streams = {}, token, [], {}, []  # sessions: whose each one is, by the sign-in that began it
        self.failing = 200  # the status of an answer that is an error
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def reply(self, status, body=b"", kind="application/json", **headers):
                self.send_response(status)
                for name, value in ({"Content-Type": kind, "Content-Length": str(len(body))} | headers).items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                self.wfile.write(body)

            def event(self, text):
                self.wfile.write(text.encode())
                self.wfile.flush()

            def begin(self, **headers):
                self.send_response(200)
                for name, value in ({"Content-Type": "text/event-stream", "Connection": "close"} | headers).items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                self.close_connection = True

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                with contextlib.suppress(OSError):
                    outer.post(self, body)

            def do_GET(self):
                with contextlib.suppress(OSError):
                    outer.get(self)

            def do_DELETE(self):
                outer.requests.append(("DELETE", self.path, dict(self.headers), None))
                outer.sessions.pop(self.headers.get("Mcp-Session-Id"), None)
                self.reply(200)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        said = self.http.handle_error
        self.http.handle_error = lambda *about: None if isinstance(sys.exc_info()[1], ConnectionError) else said(*about)  # a stopped client hangs up
        self.origin = f"http://127.0.0.1:{self.http.server_port}"
        self.url = f"{self.origin}/mcp"
        self._local = threading.local()

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.http.shutdown()
        self.http.server_close()

    def _later(self, message):
        """Send something before the answer, on the stream that the request opened."""
        handler = getattr(self._local, "handler", None)
        if self.kind == "old":
            self.streams[-1].event(f"event: message\ndata: {json.dumps(message)}\n\n")
        elif handler and self.kind != "json":
            handler.event(f"event: message\ndata: {json.dumps(message)}\n\n")

    def refuses(self, handler):
        """Whether a request lacks the sign-in. A server that has one overrides this."""
        if self.key and handler.headers.get("Authorization") != f"Bearer {self.key}":
            handler.reply(401, b"", WWW_Authenticate="Bearer")
            return True
        return False

    def post(self, handler, body):
        headers = dict(handler.headers)
        message = json.loads(body) if body[:1] == b"{" else None
        self.requests.append(("POST", handler.path, headers, message))
        if self.refuses(handler):
            return
        if self.kind == "old":
            if handler.path != "/messages?session=7":
                return handler.reply(405)
            handler.reply(202, b"Accepted", "text/plain")
            if answer := self.take(message, headers):
                self._later(answer)
            return
        if self.kind == "modern" and (wrong := self.wrong(message, headers)):
            return handler.reply(400, json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "error": wrong}).encode())
        if self.kind != "modern":
            if message.get("method") == "initialize":
                session = f"s{len(self.requests)}"
                self.sessions[session] = handler.headers.get("Authorization")
                return handler.reply(200, json.dumps(self.take(message, headers)).encode(), Mcp_Session_Id=session)
            if self.sessions.get(handler.headers.get("Mcp-Session-Id"), "nobody") != handler.headers.get("Authorization"):  # as FastMCP does it
                return handler.reply(404, b'{"jsonrpc":"2.0","error":{"code":-32001,"message":"Session not found"},"id":null}')
        if "id" not in message or "method" not in message:
            self.take(message, headers)
            return handler.reply(202)
        if self.kind == "json":
            answer = self.take(message, headers)
            return handler.reply(self.failing if "error" in answer else 200, json.dumps(answer).encode())
        handler.begin()
        self._local.handler = handler
        if self.kind == "resuming" and message["method"] == "tools/call":
            handler.event("id: 5\nretry: 10\ndata: \n\n")  # the rest has to be asked for, and not only once
            self.queues["5"] = [None, self.take(message, headers)]
            return
        handler.event(f": hello\n\nevent: ping\ndata: 12:00\n\nevent: message\ndata: {json.dumps(self.take(message, headers))}\n\n")

    def wrong(self, message, headers):
        """What the headers lack, as the newer servers check it."""
        params = message.get("params") or {}
        wanted = {"MCP-Protocol-Version": MODERN, "Mcp-Method": message["method"]} | ({"Mcp-Name": params["name"]} if "name" in params else {})
        given = {name.lower(): value for name, value in headers.items()}
        if message["method"] != "initialize" and any(given.get(name.lower()) != value for name, value in wanted.items()):
            return {"code": -32020, "message": "Header mismatch"}
        return None

    def get(self, handler):
        self.requests.append(("GET", handler.path, dict(handler.headers), None))
        if self.refuses(handler):
            return
        if self.kind == "old" and handler.path == "/mcp":
            handler.begin()
            self.streams.append(handler)
            handler.event("event: endpoint\ndata: /messages?session=7\n\nevent: ping\ndata: 12:00\n\n")
            while not self.http._BaseServer__shutdown_request:
                time.sleep(0.02)
            return
        if self.kind == "resuming" and (waiting := self.queues.get(handler.headers.get("Last-Event-ID"))):
            handler.begin()
            answer = waiting.pop(0)
            return handler.event(f"id: 6\ndata: {json.dumps(answer)}\n\n" if answer else ": not yet\n\n")
        handler.reply(405)


class SignIn(Web):
    """A server that wants a sign-in, and in the same place the pages for that. metadata and about can be changed to what they shouldn't say."""

    def __init__(self, kind="stream", lasts=3600, ways=("none", "client_secret_basic", "client_secret_post")):
        """ways: how it lets programs show who they are."""
        super().__init__(kind)
        self.lasts, self.ways, self.valid, self.renewing, self.codes, self.asked, self.calls = lasts, ways, {}, {}, {}, [], []
        self.needs = ["read"]
        self.about = {"resource": self.url, "authorization_servers": [self.origin], "scopes_supported": ["read"]}
        self.metadata = {"issuer": self.origin, "authorization_endpoint": f"{self.origin}/authorize", "token_endpoint": f"{self.origin}/token",
                         "registration_endpoint": f"{self.origin}/register", "revocation_endpoint": f"{self.origin}/revoke",
                         "code_challenge_methods_supported": ["S256"], "scopes_supported": ["read", "write", "offline_access"],
                         "authorization_response_iss_parameter_supported": True}
        self.answer = {}  # more for what the browser brings back
        self.forgotten = set()  # programs that it doesn't know any more, as after a while without a sign-in

    def refuses(self, handler):
        allowed = self.valid.get(handler.headers.get("Authorization", "").removeprefix("Bearer "))
        metadata = f'resource_metadata="{self.origin}/.well-known/oauth-protected-resource/mcp"'
        if allowed is None:
            handler.reply(401, b"", WWW_Authenticate=f'Bearer error="invalid_token", {metadata}, scope="read"')
        elif not {*self.needs} <= {*allowed}:
            handler.reply(403, b"", WWW_Authenticate=f'Bearer error="insufficient_scope", scope="{" ".join(self.needs)}", {metadata}')
        else:
            return False
        return True

    def get(self, handler):
        path, _, query = handler.path.partition("?")
        said = {"/.well-known/oauth-protected-resource/mcp": self.about, "/.well-known/oauth-authorization-server": self.metadata}.get(path)
        if said:
            return handler.reply(200, json.dumps(said).encode())
        if path == "/authorize":
            given = {name: value[0] for name, value in parse_qs(query).items()}
            self.asked.append(given)
            if given["client_id"] in self.forgotten:
                return handler.reply(400, b"<h1>Unknown client</h1>", "text/html")  # only the user sees this
            code = f"code{len(self.asked)}"
            self.codes[code] = given
            back = {"code": code, "state": given["state"], "iss": self.origin} | self.answer
            return handler.reply(302, Location=f"{given['redirect_uri']}?{urlencode({name: value for name, value in back.items() if value})}")
        super().get(handler)

    def post(self, handler, body):
        if handler.path in ("/register", "/token", "/revoke"):
            given = json.loads(body) if handler.path == "/register" else {name: value[0] for name, value in parse_qs(body.decode()).items()}
            self.calls.append((handler.path, given, handler.headers.get("Authorization")))
            status, said = getattr(self, handler.path[1:])(given)
            return handler.reply(status, json.dumps(said).encode())
        super().post(handler, body)

    def register(self, given):
        if given["token_endpoint_auth_method"] not in self.ways:
            return 400, {"error": "invalid_client_metadata", "error_description": "that way isn't supported"}
        return 201, given | {"client_id": f"client{len(self.calls)}"} | ({} if given["token_endpoint_auth_method"] == "none" else {"client_secret": "their-s3cret"})

    def token(self, given):
        if given.get("client_id") in self.forgotten:
            return 401, {"error": "invalid_client"}
        if given["grant_type"] == "authorization_code":
            began = self.codes.pop(given["code"], {})
            proof = base64.urlsafe_b64encode(hashlib.sha256(given["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if proof != began.get("code_challenge") or given["redirect_uri"] != began["redirect_uri"] or given["resource"] != began["resource"]:
                return 400, {"error": "invalid_grant"}
            scopes = began.get("scope", "").split()
        else:
            scopes = self.renewing.pop(given["refresh_token"], None)
            if scopes is None:
                return 400, {"error": "invalid_grant", "error_description": "it was used before"}
        number = len(self.calls)
        self.valid[f"access-{number}"] = self.renewing[f"refresh-{number}"] = scopes
        return 200, {"access_token": f"access-{number}", "refresh_token": f"refresh-{number}", "token_type": "Bearer", "expires_in": self.lasts, "scope": " ".join(scopes)}

    def revoke(self, given):
        self.valid.clear()
        self.renewing.clear()
        return 200, {}


if __name__ == "__main__":
    main(*sys.argv[1:] or [""])
