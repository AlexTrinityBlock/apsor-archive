"""Deterministic chat-generator seam for agent integration tests.

This module contains no tests. The test agent can import it and inject an
instance through ``app.state.agent_chat_generator`` or by overriding
``get_agent_chat_generator``.
"""

import json
import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from app.module.agent.protocol.chat_generator_protocol import (
    ChatGeneratorProtocol,
    ChatResult,
    ChatStreamListener,
    ChatToolCall,
    ToolCallDelta,
)


@dataclass(frozen=True)
class FakeChatRequest:
    """One recorded provider request."""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    model: str | None


class FakeChatGenerator:
    """Return scripted results and stream text in deterministic chunks."""

    configured = True
    model_name = "fake-chat"
    max_output_tokens = 10_000
    # When set, every result reports the request's size as its input tokens
    # (serialized characters / ``REQUEST_CHARS_PER_TOKEN``), as a real provider
    # would. The context measure trusts the newest reported input count, so a
    # test that grows a long history needs a provider whose usage grows too.
    report_request_tokens = False
    REQUEST_CHARS_PER_TOKEN = 3.0
    # When set, each tool call's raw arguments also stream to the listener in
    # ``chunk_size`` fragments (the name on the first), after the text.
    stream_tool_arguments = False

    def __init__(
        self,
        results: Sequence[ChatResult] | None = None,
        *,
        chunk_size: int = 24,
    ) -> None:
        self._results: deque[ChatResult] = deque(results or [])
        self.chunk_size = max(1, chunk_size)
        self.requests: list[FakeChatRequest] = []
        self.streamed_text: list[str] = []
        self.streamed_reasoning: list[str] = []

    def enqueue(self, result: ChatResult) -> None:
        """Append one scripted completion."""
        self._results.append(result)

    @property
    def remaining(self) -> int:
        """Number of scripted completions still waiting."""
        return len(self._results)

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        del stream
        self.requests.append(
            FakeChatRequest(
                messages=[dict(message) for message in messages],
                tools=[dict(tool) for tool in tools],
                model=model,
            )
        )
        if not self._results:
            raise RuntimeError("FakeChatGenerator has no scripted completion left.")
        result = self._results.popleft()
        if self.report_request_tokens:
            serialized = json.dumps(
                {"messages": messages, "tools": tools},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            prompt = math.ceil(len(serialized) / self.REQUEST_CHARS_PER_TOKEN)
            completion = int(result.usage.get("completion_tokens", 0))
            result = replace(
                result,
                usage={
                    **result.usage,
                    "prompt_tokens": prompt,
                    "total_tokens": prompt + completion,
                },
            )
        if listener is None:
            return result
        for chunk in self._chunks(result.reasoning):
            self.streamed_reasoning.append(chunk)
            await listener.on_reasoning(chunk)
        for chunk in self._chunks(result.text):
            self.streamed_text.append(chunk)
            await listener.on_text(chunk)
        if self.stream_tool_arguments:
            for index, call in enumerate(result.tool_calls):
                name: str | None = call.name
                for chunk in self._chunks(call.raw_arguments) or [""]:
                    await listener.on_tool_call_delta(ToolCallDelta(index, name, chunk))
                    name = None
        return result

    def _chunks(self, text: str) -> list[str]:
        return [
            text[start : start + self.chunk_size] for start in range(0, len(text), self.chunk_size)
        ]

    @classmethod
    def from_texts(
        cls,
        *texts: str,
        usage: dict[str, int] | None = None,
    ) -> "FakeChatGenerator":
        """Build a generator from plain final answers."""
        return cls([text_result(text, usage=usage) for text in texts])


def text_result(
    text: str,
    *,
    usage: dict[str, int] | None = None,
    finish_reason: str = "stop",
    reasoning: str = "",
) -> ChatResult:
    """Build a normal assistant text result."""
    resolved_usage = usage or {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "prompt_cache_hit_tokens": 6,
        "prompt_cache_miss_tokens": 4,
    }
    return ChatResult(
        text=text,
        finish_reason=finish_reason,
        model="fake-chat",
        usage=resolved_usage,
        raw_assistant_message={"role": "assistant", "content": text},
        reasoning=reasoning,
    )


def tool_call_result(
    name: str,
    arguments: dict[str, Any],
    *,
    call_id: str = "call_1",
    text: str = "",
    usage: dict[str, int] | None = None,
    reasoning: str = "",
) -> ChatResult:
    """Build a tool-call-only assistant result."""
    return tool_calls_result(
        [(name, arguments)],
        call_ids=[call_id],
        text=text,
        usage=usage,
        reasoning=reasoning,
    )


def tool_calls_result(
    calls: Sequence[tuple[str, dict[str, Any]]],
    *,
    call_ids: Sequence[str] | None = None,
    text: str = "",
    usage: dict[str, int] | None = None,
    reasoning: str = "",
) -> ChatResult:
    """Build one assistant result that requests multiple tools in order."""
    resolved_ids = list(call_ids or [f"call_{index}" for index in range(1, len(calls) + 1)])
    if len(resolved_ids) != len(calls):
        raise ValueError("call_ids must match the number of tool calls.")
    tool_calls: list[ChatToolCall] = []
    raw_tool_calls: list[dict[str, Any]] = []
    for call_id, (name, arguments) in zip(resolved_ids, calls, strict=True):
        raw_arguments = json.dumps(
            arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        tool_calls.append(
            ChatToolCall(
                call_id=call_id,
                name=name,
                arguments=arguments,
                raw_arguments=raw_arguments,
            )
        )
        raw_tool_calls.append(
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": raw_arguments,
                },
            }
        )
    return ChatResult(
        text=text,
        tool_calls=tool_calls,
        finish_reason="tool_calls",
        model="fake-chat",
        usage=usage
        or {
            "prompt_tokens": 12,
            "completion_tokens": 6,
            "total_tokens": 18,
            "prompt_cache_hit_tokens": 8,
            "prompt_cache_miss_tokens": 4,
        },
        raw_assistant_message={
            "role": "assistant",
            "content": text,
            "tool_calls": raw_tool_calls,
        },
        reasoning=reasoning,
    )


__all__ = [
    "ChatGeneratorProtocol",
    "FakeChatGenerator",
    "FakeChatRequest",
    "text_result",
    "tool_call_result",
    "tool_calls_result",
]
