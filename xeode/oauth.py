"""Signing in to an MCP server on the web: OAuth 2.1 with PKCE, the way that MCP asks for it.

The server names who signs its users in, and that place names its pages. None of this is trusted. A sign-in only goes to HTTPS addresses, each document
has to be about the place that it came from, and the answer has to belong to the sign-in that was begun. A token goes to no other server than its own.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from urllib.parse import quote_plus

import httpx

from . import __version__
from .auth import CALLBACK_PATH, PREFERRED_PORT, Callback
from .config import home, lock
from .mcp import McpError, is_here, whole
from .output import clip_line, safe

PROTECTED, ISSUES, OPENID = "oauth-protected-resource", "oauth-authorization-server", "openid-configuration"
REDIRECT = f"http://127.0.0.1:{PREFERRED_PORT}{CALLBACK_PATH}"  # what users enter where they register xeode themselves
PATIENCE = 300  # seconds for the user to finish in the browser
SOON = 60  # seconds before its end, from which on a token isn't used any more, unless it is a very short one
WAYS = ("none", "client_secret_basic", "client_secret_post")  # how a program can show who it is, the simplest first
OVER = ("invalid_grant", "invalid_client", "unauthorized_client")  # answers that mean: the user has to sign in again


def asked(header: str) -> dict[str, str]:
    """What a WWW-Authenticate header says about the sign-in that a server wants."""
    found: dict[str, str] = {}
    for name, quoted, plain in re.findall(r'([\w-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,"]+))', re.split(r"\bbearer\b", header, maxsplit=1, flags=re.I)[-1]):
        found.setdefault(name.lower(), re.sub(r"\\(.)", r"\1", quoted) or plain)
    return found


def _words(value) -> list[str]:
    """Texts from a document that may hold anything."""
    return [one for one in value if isinstance(one, str)] if isinstance(value, list) else []


class SignIn:
    """What it takes to sign in to one server."""

    def __init__(self, url: str, asks: str | None = None, own: dict | None = None, before: dict | None = None):
        """asks: how the server refused, if it did. own: the client ID and secret that the user has for xeode there. before: the record of the last sign-in."""
        self.url, self.refused, self.asks, self.own, self.before = httpx.URL(url), asks is not None, asked(asks or ""), own or {}, before or {}
        self.http = httpx.Client(timeout=30, trust_env=not is_here(self.url.host), headers={"User-Agent": f"xeode/{__version__}", "Accept": "application/json"})
        self.origin = f"{self.url.scheme}://{self.url.netloc.decode()}"
        self._safe(url, "the server")

    # -- finding out ------------------------------------------------------

    def _safe(self, address, what: str) -> httpx.URL:
        """An address that a sign-in may go to: over HTTPS, or to this computer if the server is here too."""
        try:
            url = httpx.URL(address)
        except (httpx.InvalidURL, TypeError):
            url = httpx.URL("")
        if not url.host or url.scheme != "https" and not (url.scheme == "http" and is_here(url.host) and is_here(self.url.host)):
            raise McpError(f"signing in isn't safe here: the address of {what} has to begin with https://, and it is {str(address)[:200]}")
        return url

    def _send(self, method: str, url: httpx.URL, **more) -> tuple[int, dict]:
        """A request to one of the places involved. Returns its status and the JSON object it answered with, if it did."""
        try:
            with self.http.stream(method, url, **more) as response:
                status, text = response.status_code, whole(response)
        except httpx.HTTPError as e:
            raise McpError(f"{url.host} can't be reached for the sign-in ({type(e).__name__})") from None
        with contextlib.suppress(ValueError, RecursionError):
            if isinstance(found := json.loads(text), dict):
                return status, found
        return status, {}

    def _document(self, url: httpx.URL) -> dict:
        status, found = self._send("GET", url)
        return found if status == 200 else {}

    def about(self) -> dict:
        """What the server says about its sign-in. Nothing if it doesn't."""
        path = self.url.path.rstrip("/")
        for address in dict.fromkeys([*filter(None, [self.asks.get("resource_metadata")]), f"{self.origin}/.well-known/{PROTECTED}{path}", f"{self.origin}/.well-known/{PROTECTED}"]):
            if found := self._document(self._safe(address, "its metadata")):
                about = self._safe(found.get("resource") or "", "what the metadata is about")
                if (about.scheme, about.host, about.port) != (self.url.scheme, self.url.host, self.url.port) or not f"{path}/".startswith(about.path.rstrip("/") + "/"):
                    raise McpError(f"what it says about its sign-in is for another server, {about}")
                return found
        return {}

    def pages(self, issuer: str) -> dict:
        """The addresses of the place that signs users in, from its own metadata."""
        at = self._safe(issuer, "its sign-in")
        origin, path = f"{at.scheme}://{at.netloc.decode()}", at.path.rstrip("/")
        for address in dict.fromkeys([f"{origin}/.well-known/{ISSUES}{path}", f"{origin}/.well-known/{OPENID}{path}", f"{origin}{path}/.well-known/{OPENID}"]):
            found = self._document(httpx.URL(address))
            if str(found.get("issuer", "")).removesuffix("/") == issuer.removesuffix("/"):  # some write a slash in only one of the two places
                break
        else:
            raise McpError(f"{at.host} doesn't say how to sign in there")
        for key in ("authorization_endpoint", "token_endpoint"):
            self._safe(found.get(key) or "", f"the {key.replace('_', ' ')}")
        if "S256" not in _words(found.get("code_challenge_methods_supported")):
            raise McpError(f"{at.host} doesn't protect sign-ins with PKCE, which MCP asks for")
        return found

    # -- who xeode is there -----------------------------------------------

    def _client(self, pages: dict, redirect: str, scopes: list[str]) -> dict:
        """How xeode is known at the place that signs users in. If it isn't yet, it introduces itself."""
        host, address = httpx.URL(pages["issuer"]).host, f"{self.origin}{self.url.path}"
        there = _words(pages.get("token_endpoint_auth_methods_supported"))
        if self.own:
            if (was := self.before.get("issuer", pages["issuer"])) != pages["issuer"]:
                raise McpError(f"its sign-in has moved from {was} to {pages['issuer']}, and your client ID was made for the first. If that is right, add the server again")
            client = {"client_id": self.own["clientId"], "client_secret": self.own.get("clientSecret", "")}
        elif self.before.get("issuer") == pages["issuer"] and (known := self.before.get("client", {})).get("redirect") == redirect:
            return known
        elif not pages.get("registration_endpoint"):
            raise McpError(f"{host} only signs in to programs that were registered there. If it gives out keys, that is easier: "
                           f'/mcp add NAME {address} --header "Authorization: Bearer KEY". Otherwise register xeode there, with the redirect address {REDIRECT}, '
                           f"and type /mcp add NAME {address} --client-id ID, and --client-secret SECRET if you got one")
        else:
            about = {"client_name": "xeode", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                     "application_type": "native"} | ({"scope": " ".join(scopes)} if scopes else {})
            for way in [one for one in WAYS if one in there] or WAYS:  # xeode needs no secret, but not every place can do without
                status, client = self._send("POST", self._safe(pages["registration_endpoint"], "the registration endpoint"), json=about | {"token_endpoint_auth_method": way})
                if status != 400:
                    break
            if status not in (200, 201) or not isinstance(client.get("client_id"), str):
                raise McpError(f"{host} didn't register xeode ({_reason(status, client)}). If it gives out keys, one of those may work: "
                               f'/mcp add NAME {address} --header "Authorization: Bearer KEY"')
        way = client.get("token_endpoint_auth_method") if client.get("client_secret") else "none"
        if way not in WAYS:
            way = "client_secret_post" if "client_secret_post" in there and "client_secret_basic" not in there else "client_secret_basic"
        return {"client_id": client["client_id"], "client_secret": client.get("client_secret") or "", "way": way, "redirect": redirect}

    # -- signing in -------------------------------------------------------

    def run(self, browse: Callable[[str, str], None]) -> dict:
        """Have the user sign in. browse gets the address to open and the name of the place. Returns a record for Login."""
        about = self.about()
        if not about and not self.refused and not self.before and not self.own:
            raise McpError("it doesn't ask for a sign-in")
        issuers = _words(about.get("authorization_servers")) or [self.origin]  # the second is how it was before June 2025
        pages = self.pages(self.before["issued_by"] if self.before.get("issued_by") in issuers else issuers[0])
        wanted = self.asks["scope"].split() if "scope" in self.asks else _words(about.get("scopes_supported"))
        if self.before.get("issuer") == pages["issuer"]:  # what was allowed before has to stay so
            wanted = self.before.get("scopes", []) + wanted
        if "offline_access" in _words(pages.get("scopes_supported")):  # without it, some places have the user sign in again each hour
            wanted = [*wanted, "offline_access"]
        scopes, resource = [*dict.fromkeys(wanted)], about.get("resource") or f"{self.origin}{self.url.path.rstrip('/')}"
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        with Callback(state, fixed=bool(self.own)) as callback:
            client = self._client(pages, callback.uri, scopes)
            query = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": callback.uri, "state": state, "resource": resource,
                     "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256"}
            if scopes:
                query["scope"] = " ".join(scopes)
            if "offline_access" in scopes:
                query["prompt"] = "consent"  # OpenID Connect asks for this
            page = httpx.URL(pages["authorization_endpoint"])
            browse(str(page.copy_merge_params(query)), page.raw_host.decode())
            came = callback.wait(PATIENCE)
        said = came.get("iss")
        if said != pages["issuer"] if said is not None else pages.get("authorization_response_iss_parameter_supported") is True:
            raise McpError("the answer didn't come from the place where the sign-in was begun, so it wasn't used")
        if came.get("error") == "access_denied":
            raise McpError("the sign-in was cancelled")
        if not came.get("code"):
            raise McpError(f"the sign-in failed ({_reason(0, came)})")
        record = {"url": str(self.url), "resource": resource, "issuer": pages["issuer"], "issued_by": self._listed(issuers, pages["issuer"]), "client": client, "scopes": scopes,
                  "token_endpoint": pages["token_endpoint"], "revocation_endpoint": pages.get("revocation_endpoint") or ""}
        status, found = self.post(record, "token_endpoint", {"grant_type": "authorization_code", "code": came["code"], "redirect_uri": callback.uri,
                                                             "code_verifier": verifier, "resource": resource})
        if status != 200 or not _usable(found):
            raise McpError(f"the sign-in failed at its last step ({_reason(status, found)})")
        return record | _tokens(found)

    @staticmethod
    def _listed(issuers: Iterable[str], issuer: str) -> str:
        return next((one for one in issuers if one.removesuffix("/") == issuer.removesuffix("/")), issuer)

    def post(self, record: dict, page: str, data: dict) -> tuple[int, dict]:
        """A request to the place that signs users in, which has to know that it is xeode that asks."""
        client, auth = record["client"], None
        if client["way"] == "client_secret_basic":
            auth = httpx.BasicAuth(quote_plus(client["client_id"]), quote_plus(client["client_secret"]))
        else:
            data = data | {"client_id": client["client_id"]} | ({"client_secret": client["client_secret"]} if client["way"] == "client_secret_post" else {})
        return self._send("POST", self._safe(record[page], page.replace("_", " ")), data=data, auth=auth)


def _reason(status: int, said: dict) -> str:
    """What a refusal says, without what it may repeat of the request."""
    text = ": ".join(str(said[key]) for key in ("error", "error_description") if isinstance(said.get(key), str))
    return re.sub(r"[\w.~+/=-]{40,}", "[hidden]", clip_line(" ".join(safe(text).split()), 300)) or (f"HTTP {status}" if status else "it gave no reason")


def _usable(found: dict) -> bool:
    return bool(found.get("access_token")) and isinstance(found["access_token"], str) and str(found.get("token_type", "bearer")).lower() == "bearer"


def _tokens(found: dict) -> dict:
    scope, until = found.get("scope"), 0  # 0: it doesn't say, so the token is used until the server refuses it
    with contextlib.suppress(TypeError, ValueError):
        if (lasts := float(found.get("expires_in"))) > 0:
            until = time.time() + max(lasts - SOON, lasts * 3 / 4)
    return {"access_token": found["access_token"], "until": until} | ({"refresh_token": found["refresh_token"]} if isinstance(found.get("refresh_token"), str) else {}) \
        | ({"scopes": scope.split()} if isinstance(scope, str) and scope else {})


def sign_out(record: dict) -> None:
    """Tell the place that signed the user in that the tokens are no longer needed, if it wants to know."""
    token = record.get("refresh_token") or record.get("access_token")
    if token and record.get("revocation_endpoint"):
        with contextlib.suppress(McpError):
            SignIn(record["url"]).post(record, "revocation_endpoint", {"token": token})


class Login:
    """The sign-in of one server, for its connection. It is renewed when it runs out, by one window at a time: each renewal may use up the one before."""

    def __init__(self, url: str, load: Callable[[], dict], save: Callable[[dict], None]):
        self._url, self._load, self._save, self._lock = str(httpx.URL(url)), load, save, threading.Lock()

    def _record(self) -> dict:
        record = self._load()
        return record if record.get("url") == self._url else {}  # it was made for that address, and goes to no other

    def _good(self, rejected: str) -> str:
        record = self._record()
        token, until = record.get("access_token", ""), record.get("until", 0)
        return token if token != rejected and (not until or time.time() < until) else ""

    def token(self, rejected: str = "") -> str:
        """A token that should work, or nothing if the user has to sign in. rejected: one that the server has just refused."""
        if token := self._good(rejected):
            return token
        with self._lock, open(home() / "mcp-login.lock", "a") as alone:
            lock(alone, wait=True)
            if token := self._good(rejected):  # it has been renewed while this one waited
                return token
            record = self._record()
            if not record.get("refresh_token"):
                return ""
            status, found = SignIn(self._url).post(record, "token_endpoint", {
                "grant_type": "refresh_token", "refresh_token": record["refresh_token"], "resource": record["resource"]})
            if status == 200 and _usable(found):
                record |= _tokens(found)
            elif found.get("error") in OVER:
                record |= {"access_token": "", "refresh_token": ""} | ({} if found["error"] == "invalid_grant" else {"client": {}})  # or it has forgotten xeode
            else:
                raise McpError(f"its sign-in couldn't be renewed ({_reason(status, found)}). Try again")
            with contextlib.suppress(McpError):  # where it can't be kept, it still holds for this window
                self._save(record)
            return record["access_token"]
