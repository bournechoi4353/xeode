"""The Responses API over HTTP streaming, using a ChatGPT plan token."""
from __future__ import annotations

import codecs
import json
import re
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass

import httpx

from .auth import Auth
from .config import WINDOWS, load_state, save_state
from .usage import USAGE_URL, Usage
from .windows import waiting

BASE_URL = "https://api.openai.com/v1"
MAX_EVENT = 50_000_000  # characters
TRANSIENT_CODES = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable",
                   "server_error", "server_is_overloaded"}
MESSAGES = {
    "subscription_sharing_usage_limit_exceeded":
        f"Usage limit reached for your plan or for this app. Manage usage: {USAGE_URL}",
    "subscription_sharing_user_not_eligible":
        "ChatGPT plan use isn't available for this account or workspace.",
}


class ApiError(Exception):
    def __init__(self, message: str, *, code="", status=0, param="", request_id=""):
        self.code, self.status, self.param, self.request_id = code, status, param or "", request_id
        self.detail = message
        text = MESSAGES.get(code) or message or "Request failed"
        extra = ", ".join(x for x in (code, f"HTTP {status}" if status else "", request_id) if x)
        super().__init__(f"{text} [{extra}]" if extra else text)

    @property
    def transient(self) -> bool:
        return self.code in TRANSIENT_CODES or self.status in (500, 502, 503, 504)


class Interrupted(ApiError):
    """The connection failed, or the stream ended without a final event."""


@dataclass
class Reply:
    items: list[dict]
    usage: Usage

    @property
    def text(self) -> str:
        return "".join(part.get("text", "") for item in self.items if item.get("type") == "message"
                       for part in item.get("content") or [] if part.get("type") == "output_text")


def events(chunks: Iterable[bytes]) -> Iterator[dict[str, str]]:
    """Server-sent events, each as its fields. A line ends only where the standard says so: httpx also ends one at marks that JSON may hold as they
    are, such as U+2028."""
    decode, held, line, event, size = codecs.getincrementaldecoder("utf-8")("replace").decode, "", [], {}, 0
    for chunk in chunks:
        text = held + decode(chunk)
        held = "\r" * text.endswith("\r")  # the \n that belongs to it may come next
        first, *rest = re.split(r"\r\n|\n|\r", text.removesuffix("\r"))
        line.append(first)
        if (size := size + len(first)) > MAX_EVENT:
            raise httpx.DecodingError("too much at once")
        for more in rest:
            whole, line, size = "".join(line), [more], size + len(more)
            name, _, value = whole.partition(":")
            if name:
                value = value.removeprefix(" ")
                event[name] = f"{event[name]}\n{value}" if name == "data" and name in event else value
            elif not whole:  # the end of an event. A line that begins with a colon is a comment
                if event:
                    yield event
                event, size = {}, len(more)


def _sse(chunks: Iterable[bytes]) -> Iterator[dict]:
    for event in events(chunks):
        if (data := event.get("data", "[DONE]")) != "[DONE]":
            yield json.loads(data)


def encoded(body: dict) -> bytes:
    """JSON as httpx would write it, but half a character somewhere in the chat doesn't make it fail: that would be so for every message after it."""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8", "replace")


def _sleep(seconds: float) -> None:
    """In short steps, because on Windows the main thread can't be stopped in one."""
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0:
        time.sleep(min(left, 0.05))


class Client:
    def __init__(self, auth: Auth, http: httpx.Client, sleep: Callable[[float], None] = _sleep):
        self.auth, self.http, self.sleep = auth, http, sleep

    def _headers(self, token: str, session: str = "") -> dict:
        """OpenAI doesn't document session-id, but on the plan route the cache almost never hits without it."""
        return {"Authorization": f"Bearer {token}"} | ({"session-id": session} if session else {})

    def models(self) -> list[dict]:
        token = self.auth.access_token()
        try:
            response = self.http.get(f"{BASE_URL}/models", headers=self._headers(token))
        except httpx.HTTPError as e:
            raise Interrupted(f"Could not reach OpenAI ({type(e).__name__})") from None
        if response.status_code != 200:
            raise self._http_error(response)
        return [m for m in response.json().get("models", []) if m.get("visibility") == "list"]

    def complete(self, body: dict, on_text: Callable[[str], None] = lambda _: None,
                 on_retry: Callable[[str], None] = lambda _: None, session: str = "") -> Reply:
        """Run one request. Returns only when the API reports it completed.

        Requests with the same `session` share a cache.
        """
        refused = set(load_state().get("refused", []))
        rejected_token, attempt = None, 0
        while True:
            token = self.auth.access_token(rejected=rejected_token)
            try:
                return self._once(self.payload(body, refused), token, on_text, session)
            except ApiError as e:
                if e.status == 401 and rejected_token is None:
                    rejected_token = token
                    continue
                option = self._refused_option(e)
                if option and option not in refused:
                    refused.add(option)
                    save_state(refused=sorted(refused))  # left out from now on; all of them are optional
                    continue
                # A dropped stream may already have used tokens, so retry it only once.
                limit = 1 if isinstance(e, Interrupted) else 3
                if not (e.transient or isinstance(e, Interrupted)) or attempt >= limit:
                    raise
                attempt += 1
                on_retry(f"{e}; retrying")
                self.sleep(2 ** attempt)

    @staticmethod
    def _refused_option(e: ApiError) -> str | None:
        """Options that only save tokens, so they can be dropped if refused."""
        if e.status != 400:
            return None
        where = f"{e.param} {e.detail}"
        return next((o for o in ("prompt_cache", "verbosity") if o in where), None)

    @staticmethod
    def payload(body: dict, refused: set[str]) -> dict:
        """Exactly what is sent, which leaves out options that OpenAI refused before."""
        body = body | {"store": False, "stream": True}
        if "verbosity" in refused:
            body = {k: v for k, v in body.items() if k != "text"}
        if "prompt_cache" in refused:
            def strip(value):
                if isinstance(value, dict):
                    return {k: strip(v) for k, v in value.items()
                            if k not in ("prompt_cache_breakpoint", "prompt_cache_options")}
                return [strip(v) for v in value] if isinstance(value, list) else value
            body = strip(body)
        return body

    def _events(self, body: dict, token: str, session: str, opened: list[httpx.Response]) -> Iterator[tuple[str, dict]]:
        """What OpenAI sends, each with the id of the request. opened: gets the response, to close it from outside."""
        with self.http.stream("POST", f"{BASE_URL}/responses", content=encoded(body), headers=self._headers(token, session) | {"Content-Type": "application/json"}) as response:
            opened.append(response)
            if response.status_code != 200:
                response.read()
                raise self._http_error(response)
            for event in _sse(response.iter_bytes()):
                yield response.headers.get("x-request-id", ""), event

    def _once(self, body: dict, token: str, on_text, session: str = "") -> Reply:
        items: dict[int, dict] = {}
        opened: list[httpx.Response] = []
        events, request_id = self._events(body, token, session, opened), ""
        try:
            with closing(waiting(events, lambda: [response.close() for response in opened]) if WINDOWS else events) as events:
                for request_id, event in events:
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        on_text(event["delta"])
                    elif kind == "response.output_item.done":
                        items[event["output_index"]] = event["item"]
                        if event["item"].get("type") == "message":
                            on_text("")  # the message is finished; tool calls may follow
                    elif kind == "response.completed":
                        final = event["response"]
                        ordered = [items[i] for i in sorted(items)] or final.get("output") or []
                        return Reply(ordered, Usage.from_response(final.get("usage")))
                    elif kind == "response.failed":
                        raise self._error(event["response"].get("error"), 0, request_id)
                    elif kind == "response.incomplete":
                        details = event["response"].get("incomplete_details") or {}
                        raise ApiError(f"The response was cut short ({details.get('reason', 'unknown')})",
                                       code="incomplete", request_id=request_id)
                    elif kind == "error":
                        raise self._error(event.get("error") or event, 0, request_id)
        except (httpx.HTTPError, json.JSONDecodeError) as e:
            raise Interrupted(f"Connection to OpenAI failed ({type(e).__name__})") from None
        raise Interrupted("The response ended early", request_id=request_id)

    @staticmethod
    def _error(error: dict | None, status: int, request_id: str) -> ApiError:
        error = error or {}
        return ApiError(error.get("message") or "", code=error.get("code") or "", status=status,
                        param=error.get("param") or "", request_id=request_id)

    def _http_error(self, response: httpx.Response) -> ApiError:
        request_id = response.headers.get("x-request-id", "")
        try:
            body = response.json()
        except ValueError:
            body = {}
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            return self._error(body["error"], response.status_code, request_id)
        detail = body.get("detail") if isinstance(body, dict) else None
        return ApiError(str(detail or "OpenAI refused the request")[:500],
                        status=response.status_code, request_id=request_id)
