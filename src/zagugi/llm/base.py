"""Vendor-independent text and tool calling contracts."""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class ToolCall(Contract):
    id: str = Field(min_length=1, max_length=256)
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    arguments: dict[str, JsonValue]


class ToolDefinition(Contract):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    description: str
    parameters: dict[str, JsonValue]

    @model_validator(mode="after")
    def object_schema(self) -> "ToolDefinition":
        if self.parameters.get("type") != "object":
            raise ValueError("tool parameters must be an object schema")
        return self


class Message(Contract):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None

    @model_validator(mode="after")
    def role_fields(self) -> "Message":
        if self.role != "assistant" and self.tool_calls:
            raise ValueError("only assistant messages can contain tool calls")
        if self.role == "tool":
            if not self.tool_call_id or self.content is None:
                raise ValueError("tool results require content and a call ID")
        elif self.tool_call_id is not None:
            raise ValueError("only tool results can contain a call ID")
        if self.content is None and not self.tool_calls:
            raise ValueError("message requires content or tool calls")
        return self


class TokenUsage(Contract):
    # None means the provider did not report this counter, never zero by inference.
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class AssistantTurn(Contract):
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: Literal["stop", "tool_calls"]
    usage: TokenUsage = Field(default_factory=TokenUsage)
    provider_request_id: str | None = None
    attempts: int = Field(default=1, ge=1)
    simulated: bool = False

    @model_validator(mode="after")
    def valid_turn(self) -> "AssistantTurn":
        if (self.finish_reason == "tool_calls") != bool(self.tool_calls):
            raise ValueError("finish reason and tool calls disagree")
        if not self.tool_calls and not self.content:
            raise ValueError("empty assistant turn")
        ids = [call.id for call in self.tool_calls]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate tool call IDs")
        return self


class ProviderRequest(Contract):
    messages: tuple[Message, ...] = Field(min_length=1)
    tools: tuple[ToolDefinition, ...] = ()
    timeout_seconds: float = Field(default=60.0, gt=0, le=3600, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_history(self) -> "ProviderRequest":
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("duplicate tool definitions")
        pending: set[str] = set()
        seen: set[str] = set()
        for message in self.messages:
            if message.role == "tool":
                if message.tool_call_id not in pending:
                    raise ValueError("tool result does not match a pending call")
                pending.remove(message.tool_call_id)
            else:
                if pending:
                    raise ValueError("missing tool results before next message")
                for call in message.tool_calls:
                    if call.id in seen:
                        raise ValueError("duplicate historical tool call ID")
                    seen.add(call.id)
                    pending.add(call.id)
        if pending:
            raise ValueError("complete all tool results before requesting a new turn")
        return self


class ProviderError(Exception):
    """Safe diagnostic with no response body, URL, request headers or credentials."""

    def __init__(self, code: str, *, retryable: bool = False, attempts: int = 0):
        super().__init__(f"Provider operation failed: {code}")
        self.code = code
        self.retryable = retryable
        self.attempts = attempts


class LLMProvider(Protocol):
    async def complete(self, request: ProviderRequest) -> AssistantTurn: ...

    async def aclose(self) -> None: ...
