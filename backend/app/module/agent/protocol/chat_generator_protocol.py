"""Chat provider contract used by the agent loop."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

TextDeltaCallback = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class ChatToolCall:
    """One tool call requested by the model."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""
    parse_error: str | None = None
    # Opaque provider state that must travel back with this call on the next
    # request, in the shape Google's OpenAI compatibility layer uses:
    # ``{"google": {"thought_signature": "<base64>"}}`` (a Gemini thought
    # signature). ``None`` for every other provider.
    extra_content: dict[str, Any] | None = None


@dataclass(frozen=True)
class ChatResult:
    """One assistant completion plus provider metadata."""

    text: str
    tool_calls: list[ChatToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    raw_assistant_message: dict[str, Any] = field(default_factory=dict)
    # Provider-reported reasoning/thinking text for this completion. Empty when
    # the provider returned none; it is never synthesized or inferred.
    reasoning: str = ""
    # Which endpoint of a backup chain answered and the model it was asked
    # for; set by ``FallbackTextGenerator``. Empty from a single client, which
    # is always the slot's primary endpoint asked for the requested model.
    endpoint: str = ""
    endpoint_model: str = ""
    # Opaque provider state for the assistant message itself (a Gemini thought
    # signature on a reply without tool calls), replayed with the message.
    extra_content: dict[str, Any] | None = None


class ChatGeneratorProtocol(Protocol):
    """The provider surface required by the persistent agent.

    The knowledge slice keeps using its smaller ``TextGeneratorProtocol``.
    ``complete_text`` and ``complete_json`` stay available on the same concrete
    client, so summaries, query expansion, and settings are unaffected.
    """

    configured: bool
    model_name: str

    @property
    def max_output_tokens(self) -> int: ...

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        on_text_delta: TextDeltaCallback | None = None,
        on_reasoning_delta: TextDeltaCallback | None = None,
    ) -> ChatResult: ...


@runtime_checkable
class ContextTokenCounterProtocol(Protocol):
    """Optional official input-token counting on a chat client.

    A client implements this only when its provider publishes an official
    counter. Both methods return ``None`` when this endpoint and model have no
    official counter, so the caller keeps the character estimate; any other
    failure raises and the caller falls back to the estimate for that call.
    Counting never changes what a later ``complete_chat`` sends.
    """

    async def count_input_tokens(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        """Count a whole request: the messages ``complete_chat`` would receive."""
        ...

    async def count_appended_tokens(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        """Count messages appended to an already-counted request."""
        ...
