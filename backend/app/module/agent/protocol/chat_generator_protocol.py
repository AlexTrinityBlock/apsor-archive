"""Chat provider contract used by the agent loop.

Streaming follows the Observer pattern: the caller hands ``complete_chat`` one
``ChatStreamListener`` and every chat client (each vendor adapter and the
``FallbackTextGenerator`` wrapper) notifies it of the three kinds of streamed
output as they arrive: answer text, reasoning text, and tool-call argument
fragments. A listener overrides only the notifications it needs; the defaults
ignore the rest. Notifications are display-only: the returned ``ChatResult``
stays the single source of truth, and tool calls run only from its complete,
validated arguments.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ToolCallDelta:
    """One streamed fragment of a tool call's JSON arguments.

    ``index`` is the call's position within the model step (0-based), the
    same position the call has in ``ChatResult.tool_calls``. ``name`` is set
    on the first fragment of a call when the provider has named it, else
    ``None``. ``arguments`` is the raw JSON text fragment; concatenating the
    fragments of one index gives the arguments the provider sent.
    """

    index: int
    name: str | None
    arguments: str


class ChatStreamListener:
    """Observer of one streamed chat completion.

    Every method is a no-op here, so a listener overrides only what it uses.
    An exception a listener raises propagates to the ``complete_chat`` caller
    unchanged; it is never reported as a provider failure.
    """

    async def on_text(self, delta: str) -> None:
        """Receive a fragment of the visible answer."""

    async def on_reasoning(self, delta: str) -> None:
        """Receive a fragment of provider-reported reasoning."""

    async def on_tool_call_delta(self, delta: ToolCallDelta) -> None:
        """Receive a fragment of a tool call's arguments (display only)."""


class CallbackStreamListener(ChatStreamListener):
    """A listener built from plain async callbacks; an omitted one is ignored."""

    def __init__(
        self,
        *,
        on_text: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning: Callable[[str], Awaitable[None]] | None = None,
        on_tool_call_delta: Callable[[ToolCallDelta], Awaitable[None]] | None = None,
    ) -> None:
        self._on_text = on_text
        self._on_reasoning = on_reasoning
        self._on_tool_call_delta = on_tool_call_delta

    async def on_text(self, delta: str) -> None:
        if self._on_text is not None:
            await self._on_text(delta)

    async def on_reasoning(self, delta: str) -> None:
        if self._on_reasoning is not None:
            await self._on_reasoning(delta)

    async def on_tool_call_delta(self, delta: ToolCallDelta) -> None:
        if self._on_tool_call_delta is not None:
            await self._on_tool_call_delta(delta)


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
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        """Run one completion; stream when ``stream`` or a ``listener`` is given."""
        ...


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
