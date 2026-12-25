import multiprocessing
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from conftest import JWK, id_token, signed_in_store
from cryptography.hazmat.primitives.asymmetric import rsa

from xeode import auth
from xeode.auth import PLAN_SCOPE, SCOPES, Auth, AuthError
from xeode.credentials import MemoryStore


def make(handler, store=None):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return Auth(store or MemoryStore(), http, jwks=jwt.PyJWKSet.from_dict({"keys": [JWK]}))


def tokens(**changes):
    return {"access_token": "ACCESS2", "refresh_token": "REFRESH2", "expires_in": 3600,
            "scope": SCOPES, "id_token": id_token()} | changes


def test_full_login_through_loopback():
    seen = {}

    def handler(request):
        seen.update({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        return httpx.Response(200, json=tokens(id_token=id_token(nonce=seen["_nonce"])))

    def browser(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "xeode"
        assert q["ext_agent_host_id"].startswith("urn:uuid:")
        assert set(q["scope"].split()) == set(SCOPES.split())
        assert q["resource"] == "https://api.openai.com/v1" and q["code_challenge_method"] == "S256"
        seen["_nonce"] = q["nonce"]

        def visit():
            bad = httpx.get(q["redirect_uri"], params={"code": "evil", "state": "wrong"})
            assert bad.status_code == 400
            httpx.get(q["redirect_uri"], params={"code": "C", "state": q["state"], "client_id": "oaiapp_1"})
        threading.Thread(target=visit).start()
        return True

    auth = make(handler)
    record = auth.login(open_browser=browser, notify=lambda _: None, timeout=10)
    assert record["client_id"] == "oaiapp_1" and seen["client_id"] == "oaiapp_1"
    assert seen["code"] == "C" and seen["code_verifier"] and "client_secret" not in seen
    assert auth.access_token() == "ACCESS2"


def test_a_silent_connection_does_not_hold_up_the_sign_in(monkeypatch):
    """Browsers open some in advance, and say nothing on them until they need one."""
    monkeypatch.setattr(auth, "PREFERRED_PORT", 0)
    with auth.Callback("s") as callback, socket.create_connection(("127.0.0.1", urlsplit(callback.uri).port)):
        time.sleep(0.1)
        assert httpx.get(callback.uri, params={"state": "s", "code": "c"}, timeout=3).status_code == 200
        assert callback.wait(1)["code"] == "c"


@pytest.mark.parametrize("bad", [
    id_token(nonce="other"), id_token(client_id="someone-else"), id_token(iss="https://evil.example"),
    id_token(exp=int(time.time()) - 999), id_token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048)),
    "garbage", ""])
def test_bad_id_tokens_are_rejected(bad):
    auth = make(lambda r: httpx.Response(200, json=tokens(id_token=bad)))
    with pytest.raises(AuthError):
        auth.finish({"code": "c", "client_id": "oaiapp_1"}, "uri", "n", "v")
    assert auth.account() is None


def test_missing_issued_client_id_and_denied():
    auth = make(lambda r: pytest.fail("must not exchange"))
    for params in ({"code": "c"}, {"code": "c", "client_id": "dynamic_agent_client"}, {"error": "access_denied"}):
        with pytest.raises(AuthError):
            auth.finish(params, "uri", "n", "v")


def test_reauth_uses_issued_client_and_rejects_another_account():
    auth = make(lambda r: httpx.Response(200, json=tokens(id_token=id_token(sub="user-2"))), signed_in_store())
    q = parse_qs(urlsplit(auth.authorize_url("u", "s", "n", "v", auth.account())).query)
    assert q["client_id"] == ["oaiapp_1"] and q["id_token_hint"] == ["IDTOK"] and "agent_name_hint" not in q
    with pytest.raises(AuthError, match="different account"):
        auth.finish({"code": "c"}, "uri", "n", "v", auth.account())
    assert auth.account()["access_token"] == "ACCESS1"


def test_plan_scope_is_required():
    auth = make(lambda r: None, signed_in_store(scopes=["openid"]))
    with pytest.raises(AuthError, match="plan use isn't enabled"):
        auth.access_token()


def test_refresh_rotates_and_dead_token_clears():
    store = signed_in_store(expires_at=0)
    auth = make(lambda r: httpx.Response(200, json=tokens()), store)
    assert auth.access_token() == "ACCESS2" and auth.account()["refresh_token"] == "REFRESH2"
    store = signed_in_store(expires_at=0)
    auth = make(lambda r: httpx.Response(400, json={"error": "invalid_grant"}), store)
    with pytest.raises(AuthError, match="xeode login"):
        auth.access_token()
    assert "refresh_token" not in auth.account() and auth.account()["client_id"] == "oaiapp_1"


def test_temporary_refresh_failure_keeps_tokens():
    auth = make(lambda r: httpx.Response(503), signed_in_store(expires_at=0))
    with pytest.raises(AuthError, match="was kept"):
        auth.access_token()
    assert auth.account()["refresh_token"] == "REFRESH1"


class SharedStore:
    def __init__(self, shared):
        self.shared = shared

    def get(self, name):
        return self.shared.get(name)

    def set(self, name, value):
        self.shared[name] = value


def _refresh_worker(shared, count, out):
    def handler(request):
        with count.get_lock():
            count.value += 1
        time.sleep(0.3)
        return httpx.Response(200, json=tokens())
    out.put(make(handler, SharedStore(shared)).access_token())


def test_processes_share_one_refresh():
    ctx = multiprocessing.get_context("spawn")  # a fork of a program with threads can hang
    with ctx.Manager() as manager:
        source = signed_in_store(expires_at=0)
        shared = manager.dict({k: source.get(k) for k in source.data})
        count, out = ctx.Value("i", 0), ctx.Queue()
        workers = [ctx.Process(target=_refresh_worker, args=(shared, count, out)) for _ in range(2)]
        [w.start() for w in workers]
        assert [out.get(timeout=20) for _ in workers] == ["ACCESS2", "ACCESS2"]
        [w.join() for w in workers]
        assert count.value == 1


def test_logout_revokes_and_keeps_registration():
    def handler(request):
        if request.url.path.startswith("/.well-known"):
            return httpx.Response(200, json={"revocation_endpoint": "https://auth.openai.com/revoke"})
        assert b"REFRESH1" in request.content
        return httpx.Response(200)
    auth = make(handler, signed_in_store())
    assert auth.logout() is True
    assert auth.account()["client_id"] == "oaiapp_1" and "id_token" not in auth.account()


def test_the_sign_in_is_read_again_only_when_it_has_changed():
    """macOS may ask the user for their password at each read."""
    store, reads = signed_in_store(), []
    get = store.get
    store.get = lambda name: reads.append(name) or get(name)
    here, there = (make(lambda r: httpx.Response(200, json=tokens()), store) for _ in range(2))
    assert here.account() and [here.access_token() for _ in range(5)] == ["ACCESS1"] * 5
    assert reads == ["active", "account:oaiapp_1"]
    assert there.access_token(rejected="ACCESS1") == "ACCESS2"  # another window renews it
    reads.clear()
    assert [here.access_token() for _ in range(5)] == ["ACCESS2"] * 5 and len(reads) == 2
    there.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"revocation_endpoint": "https://auth.openai.com/revoke"})))
    there.logout()
    with pytest.raises(AuthError, match="Not signed in"):
        here.access_token()


def test_tokens_never_reach_disk_or_errors(xeode_home):
    auth = make(lambda r: httpx.Response(500, text="ACCESS1 REFRESH1"), signed_in_store(expires_at=0))
    with pytest.raises(AuthError) as e:
        auth.access_token()
    assert "REFRESH1" not in str(e.value) and "ACCESS1" not in str(e.value)
    for path in xeode_home.rglob("*"):
        assert path.is_dir() or b"REFRESH1" not in path.read_bytes()


def test_plan_scope_constant():
    assert PLAN_SCOPE in SCOPES
