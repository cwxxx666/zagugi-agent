import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from zagugi.config import Settings
from zagugi.llm.base import (
    AssistantTurn,
    Message,
    ProviderError,
    ProviderRequest,
    ToolCall,
    ToolDefinition,
)
from zagugi.llm.compatible import CompatibleProvider
from zagugi.llm.scripted import ScriptedProvider

TOOL = ToolDefinition(name="read_file", description="Read a file", parameters={"type": "object"})
REQUEST = ProviderRequest(messages=(Message(role="user", content="Read main.py"),), tools=(TOOL,))


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com:7890",
        "http://user:pass@127.0.0.1:7890",
        "socks5://127.0.0.1:7890",
        "http://127.0.0.1",
        "http://127.0.0.1:7890/path",
    ],
)
def test_proxy_rejects_nonlocal_or_unsupported_urls(url):
    with pytest.raises(ValidationError):
        Settings(llm_proxy_url=url)


def test_explicit_proxy_is_passed_without_environment_proxy_trust(monkeypatch):
    captured = {}

    def client(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(httpx, "AsyncClient", client)
    settings = Settings(
        llm_base_url="https://model.example/v1",
        llm_model="test",
        llm_proxy_url="http://127.0.0.1:7890",
    )
    CompatibleProvider(settings)
    assert captured["proxy"] == "http://127.0.0.1:7890"
    assert captured["trust_env"] is False
    assert "llm_proxy_url" not in settings.model_dump()


def body(content="hello", reason="stop", calls=None):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return {"id": "request-1", "choices": [{"finish_reason": reason, "message": message}]}


def wire_call(arguments='{"path":"main.py"}', name="read_file", id="call-1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}


def run(handler, request=REQUEST, retries=0):
    async def execute():
        settings = Settings(
            llm_base_url="https://model.example/v1",
            llm_model="test",
            llm_api_key="private-key",
            provider_retries=retries,
        )
        async with CompatibleProvider(settings, transport=httpx.MockTransport(handler)) as provider:
            return await provider.complete(request)

    return asyncio.run(execute())


def test_tool_call_and_result_roundtrip():
    captured = []

    def handler(request):
        captured.append(json.loads(request.content))
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer private-key"
        return httpx.Response(200, json=body(None, "tool_calls", [wire_call()]))

    turn = run(handler)
    assert turn.tool_calls[0].arguments == {"path": "main.py"}
    history = ProviderRequest(
        messages=REQUEST.messages
        + (
            Message(role="assistant", tool_calls=turn.tool_calls),
            Message(role="tool", tool_call_id="call-1", content='{"text":"print(1)"}'),
        ),
        tools=(TOOL,),
    )
    run(handler, history)
    assert (
        captured[1]["messages"][1]["tool_calls"][0]["function"]["arguments"]
        == '{"path": "main.py"}'
    )
    assert captured[1]["messages"][2]["tool_call_id"] == "call-1"
    assert turn.usage.total_tokens is None
    assert not turn.simulated


def test_usage_reported_without_estimation():
    data = body()
    data["usage"] = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
    assert run(lambda _: httpx.Response(200, json=data)).usage.total_tokens == 12


@pytest.mark.parametrize("status", [301, 302, 307, 400, 401, 403, 404, 422])
def test_permanent_errors_never_retry_or_echo_secrets(status):
    count = 0

    def handler(_):
        nonlocal count
        count += 1
        return httpx.Response(status, text="private-key", headers={"Location": "https://evil.test"})

    with pytest.raises(ProviderError) as caught:
        run(handler, retries=2)
    assert count == 1
    assert "private-key" not in str(caught.value)
    assert caught.value.attempts == 1


def test_rate_limit_recovery():
    count = 0

    def handler(_):
        nonlocal count
        count += 1
        return (
            httpx.Response(429, headers={"Retry-After": "0"})
            if count == 1
            else httpx.Response(200, json=body())
        )

    assert run(handler, retries=2).attempts == 2


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retry_budget_is_bounded(status):
    count = 0

    def handler(_):
        nonlocal count
        count += 1
        return httpx.Response(status, headers={"Retry-After": "0"})

    with pytest.raises(ProviderError) as caught:
        run(handler, retries=2)
    assert count == 3
    assert caught.value.retryable


def test_long_retry_after_does_not_retry_early():
    with pytest.raises(ProviderError) as caught:
        run(lambda _: httpx.Response(429, headers={"Retry-After": "60"}), retries=2)
    assert caught.value.attempts == 1


def test_transport_error_is_sanitized():
    def handler(_):
        raise httpx.ReadTimeout("private-key")

    with pytest.raises(ProviderError) as caught:
        run(handler)
    assert caught.value.code == "transport_error"
    assert "private-key" not in str(caught.value)


def test_deadline_includes_backoff():
    request = REQUEST.model_copy(update={"timeout_seconds": 0.01})
    with pytest.raises(ProviderError) as caught:
        run(lambda _: httpx.Response(503), request, retries=2)
    assert caught.value.code == "deadline_exceeded"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"choices": []},
        body("partial", "length"),
        body("", "stop"),
        body(None, "tool_calls", [wire_call("broken")]),
        body(None, "tool_calls", [wire_call("[]")]),
        body(None, "tool_calls", [wire_call('{"x":NaN}')]),
        body(None, "tool_calls", [wire_call('{"x":1,"x":2}')]),
        body(None, "tool_calls", [wire_call(name="delete_everything")]),
        body(None, "tool_calls", [wire_call(), wire_call()]),
        body(None, "stop", [wire_call()]),
    ],
)
def test_invalid_responses_never_become_actions(data):
    with pytest.raises(ProviderError):
        run(lambda _: httpx.Response(200, json=data))


def test_invalid_json_and_response_limit(monkeypatch):
    with pytest.raises(ProviderError):
        run(lambda _: httpx.Response(200, content=b"not json"))
    monkeypatch.setattr(CompatibleProvider, "MAX_RESPONSE_BYTES", 10)
    with pytest.raises(ProviderError) as caught:
        run(lambda _: httpx.Response(200, content=b"x" * 100))
    assert caught.value.code == "response_too_large"


def test_request_limit_prevents_network(monkeypatch):
    monkeypatch.setattr(CompatibleProvider, "MAX_REQUEST_BYTES", 10)

    def handler(_):
        pytest.fail("oversized request must not be sent")

    with pytest.raises(ProviderError) as caught:
        run(handler)
    assert caught.value.code == "request_too_large"


def test_history_requires_matching_results():
    with pytest.raises(ValidationError):
        ProviderRequest(messages=(Message(role="tool", content="ok", tool_call_id="missing"),))
    call = ToolCall(id="one", name="read_file", arguments={})
    with pytest.raises(ValidationError):
        ProviderRequest(messages=(Message(role="assistant", tool_calls=(call,)),))


def test_scripted_provider_is_explicit_and_exhausts():
    async def execute():
        provider = ScriptedProvider([AssistantTurn(content="simulated", finish_reason="stop")])
        assert (await provider.complete(REQUEST)).simulated
        with pytest.raises(ProviderError, match="script_exhausted"):
            await provider.complete(REQUEST)
        await provider.aclose()
        with pytest.raises(ProviderError, match="closed"):
            await provider.complete(REQUEST)

    asyncio.run(execute())


def test_cancellation_is_not_swallowed():
    async def handler(_):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        run(handler, retries=2)


def test_nonfinite_history_argument_returns_safe_error():
    call = ToolCall(id="one", name="read_file", arguments={"bad": float("inf")})
    request = ProviderRequest(
        messages=(
            Message(role="assistant", tool_calls=(call,)),
            Message(role="tool", tool_call_id="one", content="invalid argument"),
        )
    )
    with pytest.raises(ProviderError) as caught:
        run(lambda _: pytest.fail("must not send invalid JSON"), request)
    assert caught.value.code == "invalid_request"


def test_transport_failure_can_recover(monkeypatch):
    monkeypatch.setattr(CompatibleProvider, "_retry_delay", staticmethod(lambda *_: 0))
    count = 0

    def handler(_):
        nonlocal count
        count += 1
        if count == 1:
            raise httpx.ConnectError("unreachable")
        return httpx.Response(200, json=body())

    assert run(handler, retries=1).attempts == 2


def test_http_date_retry_after_and_invalid_value():
    assert CompatibleProvider._retry_delay("Wed, 21 Oct 2015 07:28:00 GMT", 1) == 0
    assert CompatibleProvider._retry_delay("invalid", 2) == 2


def test_scripted_error_is_not_replaced_by_success():
    async def execute():
        provider = ScriptedProvider([ProviderError("rate_limit")])
        with pytest.raises(ProviderError, match="rate_limit"):
            await provider.complete(REQUEST)

    asyncio.run(execute())
