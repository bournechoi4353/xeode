import httpx
import pytest
from conftest import FakeAPI, completed, message, signed_in_store, sse

from xeode import usage
from xeode.api import ApiError, Interrupted, encoded

BODY = {"model": "m", "input": [{"role": "developer", "content": [
    {"type": "input_text", "text": "x", "prompt_cache_breakpoint": {"mode": "explicit"}}]}],
    "text": {"verbosity": "low"}}


def error(status, code, param=None):
    return httpx.Response(status, json={"error": {"code": code, "message": "msg", "param": param}},
                          headers={"x-request-id": "req_1"})


def test_streamed_reply_and_usage():
    api, seen = FakeAPI(completed(message("hello"))), []
    reply = api.client().complete(BODY, seen.append)
    assert reply.text == "hello" and seen == ["hello", ""]  # "" marks the end
    assert (reply.usage.input, reply.usage.cached, reply.usage.output, reply.usage.reasoning) == (100, 40, 10, 4)
    assert reply.usage.fresh == 70
    assert api.bodies[0]["store"] is False and api.bodies[0]["stream"] is True
    assert api.requests[0].headers["authorization"] == "Bearer ACCESS1"


def test_models_are_filtered():
    assert [m["slug"] for m in FakeAPI().client().models()] == ["gpt-6.2-test"]


def test_stream_without_completed_is_an_error():
    partial = sse({"type": "response.output_text.delta", "delta": "hi"})
    api = FakeAPI(partial, partial)
    with pytest.raises(Interrupted):
        api.client().complete(BODY)
    assert len(api.bodies) == 2


def test_limit_after_stream_start_is_not_retried():
    failed = sse({"type": "response.failed", "response": {
        "error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "x"}}})
    api = FakeAPI(failed)
    with pytest.raises(ApiError, match="chatgpt.com/settings/usage"):
        api.client().complete(BODY)
    assert len(api.bodies) == 1


def test_transient_errors_retry_then_succeed():
    api = FakeAPI(error(503, "subscription_sharing_usage_unavailable"), completed(message("ok")))
    assert api.client().complete(BODY).text == "ok"


def test_optional_fields_dropped_once_refused_and_remembered():
    refusal = error(400, "subscription_sharing_unsupported_capability", "input[0].content[0].prompt_cache_breakpoint")
    api = FakeAPI(refusal, completed(message("ok")), completed(message("ok")))
    client = api.client()
    client.complete(BODY)
    client.complete(BODY)
    assert ["prompt_cache_breakpoint" in str(b) for b in api.bodies] == [True, False, False]


def test_other_400s_are_not_retried():
    api = FakeAPI(error(400, "invalid_request_error", "input[3]"))
    with pytest.raises(ApiError, match="req_1"):
        api.client().complete(BODY)


def test_401_refreshes_once():
    store = signed_in_store()

    def refresh(request):
        return httpx.Response(200, json={"access_token": "ACCESS2", "refresh_token": "R2", "expires_in": 3600})
    api = FakeAPI(httpx.Response(401, json={"detail": "no"}), completed(message("ok")))
    client = api.client(store)
    client.auth.http = httpx.Client(transport=httpx.MockTransport(refresh))
    assert client.complete(BODY).text == "ok"
    assert api.requests[-1].headers["authorization"] == "Bearer ACCESS2"


def test_usage_log_totals():
    u = usage.Usage(100, 40, 5, 10, 4, 1)
    for session in ("a", "a", "b"):
        usage.log(u, session=session, project="p", model="m", kind="turn")
    assert usage.total(usage.read(session="a")) == u + u


def test_half_a_character_does_not_stop_a_message():
    plain = {"x": "é 😀", "n": 1.5, "none": None}
    assert encoded(plain) == httpx.Request("POST", "https://a.example", json=plain).content
    api = FakeAPI(completed(message("ok")))
    said = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "cut \ud83c here, é, 😀"}]}
    assert api.client().complete(BODY | {"input": [*BODY["input"], said]}).text == "ok"
    assert api.bodies[0]["input"][-1]["content"][0]["text"] == "cut ? here, é, 😀" and api.requests[0].headers["Content-Type"] == "application/json"
