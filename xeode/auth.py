"""Sign in with ChatGPT, following developers.openai.com/siwc/token-sharing-open-source.

Records in the credential store:
  "active"               {"client_id": ...}
  "account:<client_id>"  identity, tokens, scopes and expiry
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import secrets
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .config import WINDOWS, home, load_state, lock, save_state
from .credentials import CredentialStore

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
FIRST_CLIENT_ID = "dynamic_agent_client"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
APP_NAME = "xeode"
CALLBACK_PATH = "/auth/callback"
PREFERRED_PORT = 1455

DEAD_REFRESH_CODES = {
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused",
}


class AuthError(Exception):
    """Messages are safe to show: they never contain tokens or codes."""


def host_id() -> str:
    state = load_state()
    if "host_id" not in state:
        save_state(host_id=f"urn:uuid:{uuid.uuid4()}")
        state = load_state()
    return state["host_id"]


@contextlib.contextmanager
def _refresh_lock():
    """Refresh tokens rotate, so only one process may refresh at a time."""
    with open(home() / "refresh.lock", "a") as f:
        lock(f, wait=True)
        yield


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"http_{response.status_code}"
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        error = error.get("code") or error.get("type")
    return str(error or f"http_{response.status_code}")


class Auth:
    def __init__(self, store: CredentialStore, http: httpx.Client, *, jwks=None):
        self.store = store
        self.http = http
        self._jwks = jwks  # tests supply their own key set
        self._known: tuple[str | None, dict | None] | None = None  # the sign-in as last read, and the mark it had

    # -- accounts ---------------------------------------------------------

    def account(self) -> dict | None:
        """The sign-in in use. macOS may ask for the user's password each time its Keychain is read, so that is done only when it has changed."""
        mark = load_state().get("sign_in")
        if not self._known or self._known[0] != mark:
            active = self.store.get("active")
            self._known = mark, self.store.get(f"account:{active['client_id']}") if active else None
        return self._known[1]

    def _save(self, record: dict, *, active: bool = False) -> None:
        self.store.set(f"account:{record['client_id']}", record)
        if active:
            self.store.set("active", {"client_id": record["client_id"]})
        save_state(sign_in=secrets.token_hex(8))  # every window reads it again. Last, or one could miss what was still to be written
        self._known = None

    # -- sign-in ----------------------------------------------------------

    def login(self, *, new_account: bool = False, open_browser=webbrowser.open,
              notify=print, timeout: float = 300) -> dict:
        existing = None if new_account else self.account()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        with Callback(state) as callback:
            url = self.authorize_url(callback.uri, state, nonce, verifier, existing)
            notify("Opening your browser to continue with ChatGPT...")
            if not open_browser(url):
                # The hint contains an ID token, so never print a URL that has it.
                plain = self.authorize_url(callback.uri, state, nonce, verifier, existing, hint=False)
                notify(f"Open this address to sign in:\n{plain}")
            params = callback.wait(timeout)
        return self.finish(params, callback.uri, nonce, verifier, existing)

    def authorize_url(self, redirect_uri, state, nonce, verifier, existing=None, hint=True) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = {
            "client_id": existing["client_id"] if existing else FIRST_CLIENT_ID,
            "ext_agent_host_id": host_id(),
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge.rstrip(b"=").decode(),
        }
        if not existing:
            query["agent_name_hint"] = APP_NAME
        elif hint:
            if existing.get("id_token"):
                query["id_token_hint"] = existing["id_token"]
            if existing.get("email"):
                query["login_hint"] = existing["email"]
            if existing.get("subject") and PLAN_SCOPE not in existing.get("scopes", []):
                query["prompt"] = "consent"  # plan use was declined before
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    def finish(self, params: dict, redirect_uri, nonce, verifier, existing=None) -> dict:
        if "error" in params:
            if params["error"] == "access_denied":
                raise AuthError("Sign-in was cancelled. Nothing was changed.")
            raise AuthError(f"Sign-in failed: {params['error']}")
        if params.get("iss", ISSUER) != ISSUER:
            raise AuthError("Sign-in response came from an unexpected issuer.")
        returned = params.get("client_id")
        if existing:
            client_id = existing["client_id"]
            if returned and returned != client_id:
                raise AuthError("Sign-in returned a different registration. Nothing was changed.")
        else:
            client_id = returned
            if not client_id or client_id == FIRST_CLIENT_ID:
                raise AuthError("Registration is incomplete: no client ID was issued. Try again.")
        if not params.get("code"):
            raise AuthError("Sign-in response had no authorization code. Try again.")
        response = self._post(TOKEN_URL, {
            "grant_type": "authorization_code", "client_id": client_id,
            "code": params["code"], "code_verifier": verifier,
            "redirect_uri": redirect_uri, "resource": RESOURCE,
        })
        if response.status_code != 200:
            raise AuthError(f"Code exchange failed ({_error_code(response)}). Try signing in again.")
        tokens = response.json()
        claims = self._verify_id_token(tokens.get("id_token") or "", client_id, nonce)
        if existing and existing.get("subject") not in (None, claims["sub"]):
            raise AuthError("You signed in to a different account. Use `xeode login --new` to add it.")
        record = {
            "issuer": ISSUER, "subject": claims["sub"], "email": claims.get("email"),
            "client_id": client_id, "ext_agent_host_id": host_id(), "id_token": tokens["id_token"],
        } | self._token_fields(tokens)
        self._save(record, active=True)
        return record

    @staticmethod
    def _token_fields(tokens: dict, previous: dict | None = None) -> dict:
        previous = previous or {}
        scope = tokens.get("scope")
        return {
            "access_token": tokens["access_token"],
            "refresh_token": tokens.get("refresh_token") or previous.get("refresh_token"),
            "scopes": scope.split() if scope is not None else previous.get("scopes", []),
            "expires_at": time.time() + float(tokens.get("expires_in", 3600)),
        }

    def _verify_id_token(self, token: str, client_id: str, nonce: str) -> dict:
        import jwt  # a quarter of the time that xeode needs to start, and only for this
        try:
            if self._jwks is None:
                self._jwks = jwt.PyJWKSet.from_dict(
                    self.http.get(self._discover("jwks_uri")).raise_for_status().json())
            kid = jwt.get_unverified_header(token).get("kid")
            key = next((k for k in self._jwks.keys if k.key_id == kid), None)
            if key is None:
                raise AuthError("The ID token was signed with an unknown key.")
            claims = jwt.decode(
                token, key.key, algorithms=["RS256"], audience=client_id, issuer=ISSUER, leeway=60,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except (jwt.PyJWTError, httpx.HTTPError) as e:
            raise AuthError(f"The ID token could not be verified ({type(e).__name__}).") from None
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise AuthError("The ID token doesn't match this sign-in attempt.")
        return claims

    def _discover(self, key: str) -> str:
        url = self.http.get(DISCOVERY_URL).raise_for_status().json()[key]
        if not url.startswith(ISSUER + "/"):
            raise AuthError("OpenAI's sign-in configuration has an unexpected address.")
        return url

    def _post(self, url: str, data: dict) -> httpx.Response:
        try:
            return self.http.post(url, data=data)
        except httpx.HTTPError as e:
            raise AuthError(f"Could not reach OpenAI ({type(e).__name__}). Try again.") from None

    # -- tokens -----------------------------------------------------------

    def access_token(self, *, rejected: str | None = None) -> str:
        """Return a usable token. `rejected` is one the API just refused."""
        record = self._usable()
        if self._fresh(record, rejected):
            return record["access_token"]
        with _refresh_lock():
            self._known = None
            record = self._usable()  # another process may have refreshed meanwhile
            if self._fresh(record, rejected):
                return record["access_token"]
            return self._refresh(record)["access_token"]

    @staticmethod
    def _fresh(record: dict, rejected: str | None) -> bool:
        return record["expires_at"] - time.time() > 120 and record["access_token"] != rejected

    def _usable(self) -> dict:
        record = self.account()
        if not record or not record.get("access_token"):
            raise AuthError("Not signed in. Run `xeode login`.")
        if PLAN_SCOPE not in record["scopes"]:
            raise AuthError("Signed in, but ChatGPT plan use isn't enabled. "
                            "Run `xeode login` and allow it.")
        return record

    def _refresh(self, record: dict) -> dict:
        if not record.get("refresh_token"):
            raise AuthError("Your sign-in expired. Run `xeode login`.")
        response = self._post(TOKEN_URL, {
            "grant_type": "refresh_token", "client_id": record["client_id"],
            "refresh_token": record["refresh_token"], "resource": RESOURCE,
        })
        if response.status_code == 200:
            record = record | self._token_fields(response.json(), record)
            self._save(record)
            return record
        code = _error_code(response)
        if code in DEAD_REFRESH_CODES:
            self._clear(record)
            raise AuthError("Your sign-in is no longer valid. Run `xeode login`.")
        raise AuthError(f"Could not renew your sign-in ({code}). Your sign-in was kept; try again.")

    def _clear(self, record: dict) -> None:
        """Drop tokens but keep the registration for the next sign-in."""
        keep = ("issuer", "subject", "email", "client_id", "ext_agent_host_id")
        self._save({k: record.get(k) for k in keep})

    def logout(self) -> bool:
        """Sign out. Returns whether OpenAI confirmed the session was revoked."""
        with _refresh_lock():
            self._known = None
            record = self.account()
            if not record or not record.get("access_token"):
                raise AuthError("Not signed in.")
            confirmed = False
            if record.get("refresh_token"):
                with contextlib.suppress(httpx.HTTPError):
                    url = self._discover("revocation_endpoint")
                    for delay in (1, 2, 0):
                        response = self.http.post(url, data={
                            "token": record["refresh_token"], "token_type_hint": "refresh_token",
                            "client_id": record["client_id"]})
                        confirmed = response.status_code == 200
                        if response.status_code < 500:
                            break
                        time.sleep(delay)
            self._clear(record)
            return confirmed


class Callback:
    """One-shot loopback listener. Requests with the wrong state are ignored. fixed: only this address will do, so it can't be on another port."""

    def __init__(self, state: str, fixed: bool = False):
        self.params: dict | None = None
        self._done = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 30

            def do_GET(self):
                parts = urlsplit(self.path)
                params = {k: v[0] for k, v in parse_qs(parts.query).items()}
                valid = parts.path == CALLBACK_PATH and hmac.compare_digest(
                    params.get("state", "").encode(), state.encode())
                body = (b"Sign-in received. You can close this tab and return to xeode." if valid
                        else b"Not a valid sign-in response.")
                self.send_response(200 if valid else 400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                if valid and not outer._done.is_set():
                    outer.params = params
                    outer._done.set()

            def log_message(self, *args):  # the request line contains the code
                pass

        class Server(ThreadingHTTPServer):  # browsers open connections in advance, and may say nothing on them
            allow_reuse_address = not WINDOWS  # there it would let another program listen on the same port

        try:
            self._server = Server(("127.0.0.1", PREFERRED_PORT), Handler)
        except OSError:
            if fixed:
                raise AuthError(f"Another program uses port {PREFERRED_PORT}, which this sign-in needs. Close it and try again.") from None
            self._server = Server(("127.0.0.1", 0), Handler)
        self.uri = f"http://127.0.0.1:{self._server.server_port}{CALLBACK_PATH}"

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def wait(self, timeout: float) -> dict:
        until = time.monotonic() + timeout
        while not self._done.wait(0.1):  # in short steps, or Ctrl-C would have to wait for it on Windows
            if time.monotonic() > until:
                raise AuthError("Nobody finished the sign-in in time. Try again.")
        return self.params
