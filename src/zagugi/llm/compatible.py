"""Bounded, non-streaming Chat Completions compatible HTTP adapter."""

import asyncio
import json
import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from pydantic import ValidationError

from zagugi.config import Settings

from .base import AssistantTurn, ProviderError, ProviderRequest, TokenUsage, ToolCall


def _invalid_constant(value: str) -> None:
    raise ValueError("non-finite JSON number")


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json(value: str | bytes):
    return json.loads(value, parse_constant=_invalid_constant, object_pairs_hook=_unique_object)


class CompatibleProvider:
    MAX_RESPONSE_BYTES = 2 * 1024 * 1024
    MAX_REQUEST_BYTES = 2 * 1024 * 1024

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        settings.require_provider()
        self._settings = settings
        self._url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = "Bearer " + settings.llm_api_key.get_secret_value()
        self._client = httpx.AsyncClient(
            headers=headers,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            proxy=settings.llm_proxy_url,
            timeout=httpx.Timeout(
                connect=settings.connect_timeout_seconds,
                read=settings.read_timeout_seconds,
                write=settings.write_timeout_seconds,
                pool=settings.pool_timeout_seconds,
            ),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "CompatibleProvider":
        return self

    async def __aexit__(self, *_args) -> None:
        await self.aclose()

    def _payload(self, request: ProviderRequest) -> bytes:
        messages = []
        for message in request.messages:
            item = {"role": message.role, "content": message.content}
            if message.tool_call_id:
                item["tool_call_id"] = message.tool_call_id
            if message.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, allow_nan=False),
                        },
                    }
                    for call in message.tool_calls
                ]
            messages.append(item)
        payload = {
            "model": self._settings.llm_model,
            "messages": messages,
            "stream": False,
            "max_tokens": self._settings.output_token_budget,
        }
        if request.tools:
            payload["tools"] = [
                {"type": "function", "function": tool.model_dump()} for tool in request.tools
            ]
        try:
            encoded = json.dumps(payload, allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise ProviderError("invalid_request") from None
        if len(encoded) > self.MAX_REQUEST_BYTES:
            raise ProviderError("request_too_large")
        return encoded

    @staticmethod
    def _retry_delay(header: str | None, attempt: int) -> float:
        if header:
            try:
                value = float(header)
                if math.isfinite(value):
                    return max(0.0, value)
            except ValueError:
                try:
                    date = parsedate_to_datetime(header)
                    return max(0.0, (date - datetime.now(UTC)).total_seconds())
                except (ValueError, TypeError, OverflowError):
                    pass
        return min(2.0 ** (attempt - 1), 10.0)

    def _parse(self, raw: bytes, request: ProviderRequest, attempts: int) -> AssistantTurn:
        try:
            data = _json(raw)
            choices = data["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError("expected one choice")
            choice = choices[0]
            reason = choice["finish_reason"]
            if reason not in ("stop", "tool_calls"):
                raise ProviderError("incomplete_response", attempts=attempts)
            message = choice["message"]
            if message["role"] != "assistant":
                raise ValueError("unexpected role")
            calls = []
            allowed = {tool.name for tool in request.tools}
            for call in message.get("tool_calls") or []:
                if call["type"] != "function":
                    raise ValueError("unexpected tool type")
                function = call["function"]
                if function["name"] not in allowed:
                    raise ValueError("unknown tool")
                calls.append(
                    ToolCall(
                        id=call["id"], name=function["name"], arguments=_json(function["arguments"])
                    )
                )
            usage = data.get("usage") or {}
            return AssistantTurn(
                content=message.get("content"),
                tool_calls=tuple(calls),
                finish_reason=reason,
                usage=TokenUsage(
                    input_tokens=usage.get("prompt_tokens"),
                    output_tokens=usage.get("completion_tokens"),
                    total_tokens=usage.get("total_tokens"),
                ),
                provider_request_id=data.get("id"),
                attempts=attempts,
            )
        except ProviderError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, ValidationError):
            raise ProviderError("invalid_response", attempts=attempts) from None

    async def complete(self, request: ProviderRequest) -> AssistantTurn:
        if self._client.is_closed:
            raise ProviderError("closed")
        try:
            payload = self._payload(request)
        except (ValueError, TypeError, RecursionError):
            raise ProviderError("invalid_request") from None
        attempts = 0
        try:
            async with asyncio.timeout(request.timeout_seconds):
                for attempts in range(1, self._settings.provider_retries + 2):
                    delay = min(2.0 ** (attempts - 1), 10.0)
                    try:
                        async with self._client.stream(
                            "POST", self._url, content=payload
                        ) as response:
                            status = response.status_code
                            if status == 429 or status in (500, 502, 503, 504):
                                delay = self._retry_delay(
                                    response.headers.get("retry-after"), attempts
                                )
                                error = ProviderError(
                                    "rate_limit" if status == 429 else "service_error",
                                    retryable=True,
                                    attempts=attempts,
                                )
                            elif status != 200:
                                code = "authentication" if status in (401, 403) else "http_error"
                                raise ProviderError(code, attempts=attempts)
                            else:
                                raw = bytearray()
                                async for chunk in response.aiter_bytes(chunk_size=65536):
                                    raw.extend(chunk)
                                    if len(raw) > self.MAX_RESPONSE_BYTES:
                                        raise ProviderError("response_too_large", attempts=attempts)
                                return self._parse(bytes(raw), request, attempts)
                    except httpx.TransportError:
                        error = ProviderError("transport_error", retryable=True, attempts=attempts)
                    if attempts > self._settings.provider_retries or delay > 10:
                        # Long Retry-After is surfaced, never retried before the server permits.
                        raise error from None
                    await asyncio.sleep(delay)
        except TimeoutError:
            raise ProviderError("deadline_exceeded", retryable=True, attempts=attempts) from None
        raise ProviderError("internal_error", attempts=attempts)
