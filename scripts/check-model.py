"""Small real-provider tool roundtrip; sends no workspace files or local commands."""

import asyncio

from zagugi.config import Settings
from zagugi.llm.base import Message, ProviderError, ProviderRequest, ToolDefinition
from zagugi.llm.compatible import CompatibleProvider


async def main():
    settings = Settings(provider_retries=0, output_token_budget=512)
    tool = ToolDefinition(
        name="connection_probe",
        description="Connectivity probe. Call with value pong.",
        parameters={
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    )
    messages = (Message(role="user", content="Call connection_probe with value pong."),)
    async with CompatibleProvider(settings) as provider:
        first = await provider.complete(ProviderRequest(messages=messages, tools=(tool,)))
        if len(first.tool_calls) != 1 or first.tool_calls[0].arguments != {"value": "pong"}:
            print("FAIL: endpoint responded, but expected tool call was not returned.")
            return 1
        second = await provider.complete(
            ProviderRequest(
                messages=(
                    *messages,
                    Message(role="assistant", content=first.content, tool_calls=first.tool_calls),
                    Message(
                        role="tool", tool_call_id=first.tool_calls[0].id, content='{"ok":true}'
                    ),
                    Message(
                        role="user",
                        content="The probe succeeded. Reply with OK; do not call tools.",
                    ),
                ),
                tools=(tool,),
            )
        )
        if second.tool_calls:
            print("FAIL: tool-result roundtrip did not finish with text.")
            return 1
        print("PASS: authentication, model response, tool call and tool-result roundtrip.")
        print("This is a connectivity check, not a coding-quality evaluation.")
        return 0


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    except ProviderError as error:
        print("FAIL:", error.code)
        code = 1
    except Exception:
        print("FAIL: local configuration or connection check failed; no secrets logged.")
        code = 1
    raise SystemExit(code)
