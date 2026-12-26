"""Anthropic Messages API client built on the official ``anthropic`` SDK.

This adapter implements both surfaces the application consumes: the knowledge
slice's small text/JSON protocol and the agent slice's message-list chat
protocol. Every request goes through ``AsyncAnthropic.messages.create``,
streaming or not (https://github.com/anthropics/anthropic-sdk-python); the
SDK owns request building, SSE parsing, typed events, and error types.
This module only translates the application's OpenAI-shaped messages into
Messages API parameters, maps the SDK's typed results and exceptions onto the
domain errors that drive the account's backup endpoint, and logs bounded
metadata.

A fresh SDK client is opened and closed for every call, so the adapter stays
stateless between calls. It never sends sampling controls (they were removed
in the API version it targets) and never logs a key, a prompt, or a response
body.
"""

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import anthropic
import httpx2
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient, Omit, omit

from app.infrastructure.ai.http_deadline import non_stream_deadline, retry_after_seconds
from app.infrastructure.ai.probe_prompt import (
    PROBE_MAX_TOKENS,
    PROBE_SYSTEM_PROMPT,
    probe_user_prompt,
)
from app.infrastructure.ai.token_counting import plain_messages_text
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatStreamListener,
    ChatToolCall,
    ToolCallDelta,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiOutputLimitError,
    AiProviderError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

logger = logging.getLogger(__name__)

# ``max_tokens`` is required by the Messages API. The database cap is the same
# value, so a row cannot request more than this adapter can send.
MAX_ANTHROPIC_OUTPUT_TOKENS = 131_072

# The chat cap for a model the catalog does not know: the maximum output of
# every current Claude model. A model with a lower limit answers 400 naming
# it; ``complete_chat`` then retries once at that limit and remembers it.
ANTHROPIC_UNKNOWN_MODEL_OUTPUT_TOKENS = 128_000

# When a cap rejection names no usable number, the retry uses the largest
# output every Claude model still served accepts.
_CAP_REJECTION_FALLBACK_TOKENS = 64_000

# A cap learned from a rejection is trusted for this long, then re-tried.
_LEARNED_CAP_TTL_SECONDS = 3600.0
# (endpoint host, model) -> (cap a 400 named, expiry on the monotonic clock).
# Module level because clients are rebuilt for every run; keyed by host so one
# gateway's limit never applies to another's. Only a parsed number is stored.
_LEARNED_CAPS: dict[tuple[str, str], tuple[int, float]] = {}

# The SDK's own retries are off. An account's chat slot has an explicit backup
# endpoint, and ``FallbackTextGenerator`` must switch to it immediately on a
# timeout, transport error, or non-2xx status; SDK retries would first spend
# up to ``timeout * (max_retries + 1)`` on the failing endpoint. Documented
# option: https://github.com/anthropics/anthropic-sdk-python#retries
_SDK_MAX_RETRIES = 0

# The token counting call runs before a step and must never hold it up: a
# slow or failing count falls back to the character estimate.
COUNT_TOKENS_TIMEOUT_SECONDS = 5.0
# (endpoint host, model) pairs whose endpoint answered the counting route with
# 404 or 405 (an Anthropic-compatible gateway without it). Module level like
# the learned caps, because clients are rebuilt for every run.
_COUNT_TOKENS_UNSUPPORTED: set[tuple[str, str]] = set()

_ERROR_MESSAGE_LIMIT = 300
# Transport failures worth retrying, as httpx2 classifies them; the SDK
# chains the one it caught as the ``APIConnectionError``'s ``__cause__``.
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx2.TimeoutException,
    httpx2.NetworkError,
    httpx2.RemoteProtocolError,
)
_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
_NON_RETRYABLE_STREAM_ERROR_TYPES = frozenset(
    {
        "invalid_request_error",
        "authentication_error",
        "permission_error",
        "not_found_error",
    }
)

# The Messages API reports a prompt that does not fit as a 400
# ``invalid_request_error`` whose message says so; the SDK has no dedicated
# exception class or error code for it, so the message text is the only
# signal. 413 (``ContentTooLargeError``) / ``request_too_large`` are typed.
_CONTEXT_ERROR_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "too many tokens",
    "prompt is too long",
    "input length and max_tokens exceed context limit",
)

_JSON_ONLY_INSTRUCTION = "Return only one valid JSON object and nothing else."

# Model families that always think (adaptive) and default ``thinking.display``
# to ``"omitted"``: their thinking blocks stream with empty text unless the
# request asks for a readable summary. Sending ``{"type": "adaptive",
# "display": "summarized"}`` to them changes visibility only, never whether or
# how much the model thinks. Older families are left untouched: on Opus/Sonnet
# 4.6-4.8 the same field would newly turn thinking on, and Haiku 4.5 rejects it.
_SUMMARIZED_THINKING_FAMILIES = (
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-5",
    "claude-fable-",
    "claude-mythos-",
)
_SUMMARIZED_THINKING = {"type": "adaptive", "display": "summarized"}

# Endpoint/model pairs that rejected the ``thinking`` field with a 400. A retry
# without it follows, and later calls in this process omit it, so a gateway or
# model that does not accept the field never fails a chat because of it.
_THINKING_UNSUPPORTED: set[tuple[str, str]] = set()


def _thinking_rejection(payload: dict[str, Any], exc: AiProviderError) -> bool:
    """Return whether a 400 rejected the optional ``thinking`` field."""
    if "thinking" not in payload or exc.status_code != 400:
        return False
    message = (exc.provider_error_message or str(exc)).lower()
    return "thinking" in message or "display" in message


# The model stopped because the conversation filled its context window
# (a documented ``StopReason`` value in the SDK's typed message).
_CONTEXT_STOP_REASON = "model_context_window_exceeded"


def _context_stop_error(request_id: str | None) -> AiContextWindowError:
    """The context-window stop, taken through the agent's context recovery."""
    return AiContextWindowError(
        "stop_reason model_context_window_exceeded",
        provider_request_id=request_id,
        provider_error_type=_CONTEXT_STOP_REASON,
        provider_error_message="The model stopped: the context window is full.",
    )


def _cap_from_rejection(payload: dict[str, Any], exc: AiProviderError) -> tuple[int, bool] | None:
    """Return the lower ``max_tokens`` a 400 asked for, or ``None``.

    The Messages API rejects a cap above the model's limit with a message such
    as ``max_tokens: 200000 > 64000, which is the maximum allowed ...``. The
    SDK raises a plain ``BadRequestError`` for it with no error code, so the
    largest number below the sent cap is read from the message; without one
    the retry uses ``_CAP_REJECTION_FALLBACK_TOKENS``. A context-window error
    is not a cap rejection. The flag says whether the cap was read from the
    message (only such a cap is remembered).
    """
    if isinstance(exc, AiContextWindowError) or exc.status_code != 400:
        return None
    message = exc.provider_error_message or str(exc)
    if "max_tokens" not in message.lower():
        return None
    sent = payload.get("max_tokens")
    if not isinstance(sent, int):
        return None
    numbers = [int(raw.replace(",", "")) for raw in re.findall(r"\d[\d,]*", message)]
    below = [value for value in numbers if 0 < value < sent]
    if below:
        return max(below), True
    if sent > _CAP_REJECTION_FALLBACK_TOKENS:
        return _CAP_REJECTION_FALLBACK_TOKENS, False
    return None


def _wants_summarized_thinking(model: str) -> bool:
    """Return whether ``model`` defaults to hidden thinking that can be shown."""
    name = model.strip().lower()
    start = name.find("claude-")
    if start < 0:
        return False
    return name[start:].startswith(_SUMMARIZED_THINKING_FAMILIES)


_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "refusal",
}


def _x_api_key_auth(api_key: str) -> Callable[[httpx2.Request], httpx2.Request]:
    """Return an httpx2 ``auth`` hook that sends the key as ``X-Api-Key``.

    SDK 2.x sends ``api_key`` as ``Authorization: Bearer``. Custom
    Anthropic-compatible endpoints may read only ``X-Api-Key`` (the header
    this adapter always sent), and "the Claude API accepts a key in either
    header". This is the hook the API-version migration guide documents
    ("If a proxy or gateway reads X-Api-Key",
    https://platform.claude.com/docs/en/api/migration-2026-10-21): it moves
    the key out of ``Authorization``, so the bearer header is never sent.
    """

    def send_x_api_key(request: httpx2.Request) -> httpx2.Request:
        if request.headers.get("Authorization") == f"Bearer {api_key}":
            del request.headers["Authorization"]
            request.headers["X-Api-Key"] = api_key
        return request

    return send_x_api_key


def _http_client(api_key: str, **options: Any) -> DefaultAsyncHttpxClient:
    """Return the SDK's own httpx2 client: ``X-Api-Key`` auth, no redirects.

    ``DefaultAsyncHttpxClient`` keeps the SDK's connection limits (the README's
    custom HTTP client section). Redirects are not followed: a 3xx is a
    provider failure that fails over, and following it would send the
    ``X-Api-Key`` header to another host. ``options`` exist for tests, which
    pass an ``httpx2.MockTransport``.
    """
    return DefaultAsyncHttpxClient(
        follow_redirects=False,
        auth=_x_api_key_auth(api_key),
        **options,
    )


# SDK telemetry headers, dropped from every request with the documented
# ``extra_headers={...: omit}`` (anthropic-sdk-python MIGRATION.md, header
# names), so a third-party endpoint learns nothing about the host's OS, CPU,
# or Python runtime.
_OMITTED_SDK_HEADERS = (
    "X-Stainless-Lang",
    "X-Stainless-Package-Version",
    "X-Stainless-OS",
    "X-Stainless-Arch",
    "X-Stainless-Runtime",
    "X-Stainless-Runtime-Version",
    "X-Stainless-Async",
    "X-Stainless-Timeout",
    "X-Stainless-Read-Timeout",
    "X-Stainless-Retry-Count",
)

_NO_TELEMETRY_HEADERS: dict[str, Omit] = dict.fromkeys(_OMITTED_SDK_HEADERS, omit)

# The SDK constructor merges this environment variable into every request's
# headers. Endpoint requests carry only the headers this adapter chooses, so
# it is removed from the process environment once, when this module is
# imported (the API, the worker, and the CLI all import it at startup).
_CUSTOM_HEADERS_ENV = "ANTHROPIC_CUSTOM_HEADERS"


def _scrub_custom_headers_env() -> None:
    if os.environ.pop(_CUSTOM_HEADERS_ENV, None) is not None:
        logger.warning(
            "ignoring %s: provider requests send only the adapter's headers",
            _CUSTOM_HEADERS_ENV,
        )


_scrub_custom_headers_env()


def _sdk_base_url(base_url: str) -> str:
    """Return the root URL the SDK appends ``/v1/messages`` to.

    Endpoint rows may store the root, the ``/v1`` prefix, or the full
    Messages URL; all three resolve to the same request URL.
    """
    base = base_url.strip().rstrip("/")
    for suffix in ("/v1/messages", "/v1"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


class AnthropicClient:
    """The only place that knows the Anthropic Messages API contract."""

    configured = True
    provider = "anthropic"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float,
        max_tokens: int,
        chat_max_tokens: int | None = None,
        anthropic_version: str = "2026-10-21",
        reasoning_effort: str | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.timeout_seconds = timeout_seconds
        # The shared background cap (text/JSON/vision) and the agent chat cap,
        # which the provider factory resolves to the endpoint's explicit cap or
        # the model's maximum output. This API cannot omit max_tokens, so an
        # absent chat cap falls back to the shared cap.
        self.max_tokens = _clamp_tokens(max_tokens)
        self.chat_max_tokens = _clamp_tokens(chat_max_tokens or max_tokens)
        self.anthropic_version = anthropic_version
        self.reasoning_effort = reasoning_effort

    @property
    def max_output_tokens(self) -> int:
        """The completion-token cap for one agent chat call."""
        return self._chat_cap(self.model_name)

    def _sdk_client(self) -> AsyncAnthropic:
        """Open one SDK client for one call; the caller closes it.

        Every argument is a documented ``AsyncAnthropic`` option. The explicit
        ``api_key`` stops the SDK from reading credentials from the
        environment or a profile on disk. ``timeout`` (seconds) applies to
        connect, read, write, and pool like the previous per-read timeout.
        ``default_headers`` pins ``anthropic-version`` to the deployment
        setting, which defaults to the version this SDK release sends.
        """
        return AsyncAnthropic(
            api_key=self.api_key,
            base_url=_sdk_base_url(self.base_url),
            timeout=self.timeout_seconds,
            max_retries=_SDK_MAX_RETRIES,
            default_headers={"anthropic-version": self.anthropic_version},
            http_client=_http_client(self.api_key),
        )

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete_textual(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
        )

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete_textual(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
        )

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        """Run a capped completion at the lowest effort.

        Current Claude models think adaptively and several reject
        ``thinking: {"type": "disabled"}``, so the textual request sends no
        ``thinking`` field and ``output_config.effort = "low"``, the lowest
        level they accept. Thinking still counts against ``max_tokens``; a
        reply that comes back empty raises and the caller falls back.
        """
        return await self._complete_textual(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
            max_tokens=_clamp_tokens(max(1, max_tokens)),
            reasoning_effort="low",
        )

    async def probe(
        self,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_tokens: int = PROBE_MAX_TOKENS,
        prompt: str | None = None,
    ) -> AiCompletion:
        """Run one tiny non-streaming generation to validate a connection."""
        return await self._complete_textual(
            system_prompt=PROBE_SYSTEM_PROMPT,
            user_prompt=probe_user_prompt(prompt),
            json_mode=False,
            model=model,
            max_tokens=_clamp_tokens(max_tokens),
            reasoning_effort=reasoning_effort,
        )

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        """Run one chat completion, optionally streaming to ``listener``."""
        system_blocks, translated_messages, translated_tools = _translate_request(messages, tools)
        should_stream = stream or listener is not None
        request_model = model or self.model_name
        payload: dict[str, Any] = {
            "model": request_model,
            "max_tokens": self._chat_cap(request_model),
            "messages": translated_messages,
        }
        if system_blocks:
            payload["system"] = system_blocks
        if translated_tools:
            payload["tools"] = translated_tools
            # Prompt caching is only worth its breakpoints when a stable tool
            # prefix exists. ``complete_text``/``complete_json`` send none.
            _apply_cache_breakpoints(payload)
        payload.update(self._chat_reasoning_params(request_model))
        # A 400 arrives before any stream event, so retrying cannot duplicate
        # visible output. Each recovery runs at most once and is remembered
        # for this endpoint and model.
        cap_retried = False
        while True:
            try:
                return await self._send_chat(payload, should_stream, listener)
            except AiProviderError as exc:
                rejection = None if cap_retried else _cap_from_rejection(payload, exc)
                if rejection is not None:
                    lower_cap, parsed = rejection
                    cap_retried = True
                    if parsed:
                        # Remembered for this endpoint host and model for an hour.
                        _LEARNED_CAPS[self._cap_key(request_model)] = (
                            lower_cap,
                            time.monotonic() + _LEARNED_CAP_TTL_SECONDS,
                        )
                    logger.warning(
                        "provider rejected chat max_tokens; retrying at %d "
                        "provider=anthropic model=%s status=400",
                        lower_cap,
                        request_model or "-",
                    )
                    payload = {**payload, "max_tokens": lower_cap}
                    continue
                if not _thinking_rejection(payload, exc):
                    raise
            _THINKING_UNSUPPORTED.add((self.base_url.rstrip("/"), request_model))
            logger.warning(
                "provider rejected thinking display; retrying without it "
                "provider=anthropic model=%s status=400",
                request_model or "-",
            )
            payload = dict(payload)
            payload.pop("thinking", None)

    async def count_input_tokens(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        """Count a whole chat request with the official token counting endpoint.

        The messages are translated exactly as ``complete_chat`` translates
        them (system hoisted, same-role turns merged, the same tools, the same
        ``thinking`` and ``output_config``), so the count describes the
        request that would be sent. A request that would
        end on an assistant turn gets a one-character user turn, because the
        endpoint rejects a trailing assistant turn on current models.
        """
        system_blocks, translated, translated_tools = _translate_request_for_count(messages, tools)
        request_model = model or self.model_name
        params: dict[str, Any] = {"messages": translated}
        if system_blocks:
            params["system"] = system_blocks
        if translated_tools:
            params["tools"] = translated_tools
        params.update(self._chat_reasoning_params(request_model))
        return await self._count_tokens(params, model=request_model)

    def _chat_reasoning_params(self, request_model: str) -> dict[str, Any]:
        """The ``output_config`` and ``thinking`` fields ``complete_chat`` sends.

        Shared with the whole-request count, so the count includes exactly the
        fields the chat request carries.
        """
        params: dict[str, Any] = {}
        effort = self._effective_effort(None)
        if effort is not None:
            params["output_config"] = {"effort": effort}
        if (
            _wants_summarized_thinking(request_model)
            and (self.base_url.rstrip("/"), request_model) not in _THINKING_UNSUPPORTED
        ):
            params["thinking"] = dict(_SUMMARIZED_THINKING)
        return params

    async def count_appended_tokens(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        """Count messages appended to an already-counted request.

        An appended slice is not a valid request on its own (its tool results
        answer tool calls in the counted prefix), so its readable content is
        counted as one user turn: text, tool-call names and arguments, and
        tool results. The few framing tokens per block are not reproduced.
        """
        text = plain_messages_text(messages)
        if not text:
            return 0
        return await self._count_tokens(
            {"messages": [{"role": "user", "content": [{"type": "text", "text": text}]}]},
            model=model or self.model_name,
        )

    async def _count_tokens(self, params: dict[str, Any], *, model: str) -> int | None:
        """Call ``messages.count_tokens`` once with a short deadline.

        The same SDK client as every chat call (``X-Api-Key`` auth hook, no
        redirects, SDK retries off) and the same omitted telemetry headers.
        An endpoint that does not serve the counting route (404 or 405, as an
        Anthropic-compatible gateway may) is remembered for this process and
        answers ``None`` afterwards, so it is not asked again. Any other
        failure raises; the caller falls back to the estimate.
        """
        key = self._cap_key(model)
        if key in _COUNT_TOKENS_UNSUPPORTED:
            return None
        try:
            async with (
                asyncio.timeout(COUNT_TOKENS_TIMEOUT_SECONDS),
                self._sdk_client() as client,
            ):
                # SDK ``messages.count_tokens`` (POST /v1/messages/count_tokens),
                # https://platform.claude.com/docs/en/build-with-claude/token-counting
                result = await client.messages.count_tokens(
                    **params,
                    model=model,
                    extra_headers=_NO_TELEMETRY_HEADERS,
                    timeout=COUNT_TOKENS_TIMEOUT_SECONDS,
                )
        except anthropic.APIStatusError as exc:
            if exc.status_code in {404, 405}:
                _COUNT_TOKENS_UNSUPPORTED.add(key)
                return None
            raise
        tokens = getattr(result, "input_tokens", None)
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise AiProviderError("malformed token count response", retryable=True)
        return tokens

    def _chat_cap(self, model: str) -> int:
        """Return the chat cap, lowered to a limit a 400 already named."""
        key = self._cap_key(model)
        learned = _LEARNED_CAPS.get(key)
        if learned is not None:
            cap, expires = learned
            if time.monotonic() < expires:
                return min(self.chat_max_tokens, cap)
            _LEARNED_CAPS.pop(key, None)
        return self.chat_max_tokens

    def _cap_key(self, model: str) -> tuple[str, str]:
        """The learned-cap key: the endpoint's host and the model."""
        return (urlsplit(self.base_url).netloc.lower(), model)

    async def _send_chat(
        self,
        payload: dict[str, Any],
        should_stream: bool,
        listener: ChatStreamListener | None,
    ) -> ChatResult:
        if should_stream:
            return await self._stream_chat(payload, listener or ChatStreamListener())
        return await self._chat_once(payload)

    def _effective_effort(self, override: str | None) -> str | None:
        """Return the effort to send, or None when the field must be omitted."""
        value = self.reasoning_effort if override is None else override
        if isinstance(value, str) and value.strip():
            return value
        return None

    async def _create(
        self,
        payload: dict[str, Any],
        *,
        operation: str,
        call_id: str,
        model: str,
        started: float,
    ) -> anthropic.types.Message:
        """Send one non-streaming ``messages.create`` within the total deadline.

        The SDK's per-phase ``timeout`` bounds a silent connection; the
        ``asyncio.timeout`` bounds an endpoint that keeps a queued request
        alive without answering (see ``http_deadline.py``).
        """
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                self._sdk_client() as client,
            ):
                # https://docs.anthropic.com/en/api/messages (non-streaming).
                message = await client.messages.create(
                    **payload, stream=False, extra_headers=_NO_TELEMETRY_HEADERS
                )
        except TimeoutError as exc:
            raise _connection_error(
                None,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
                detail="total request deadline exceeded",
            ) from exc
        except anthropic.APIStatusError as exc:
            raise _status_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
            ) from None
        except anthropic.APIConnectionError as exc:
            raise _connection_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
            ) from exc
        except (anthropic.APIResponseValidationError, ValueError):
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                status_code=None,
                request_id=None,
                started=started,
                reason="malformed_response",
            )
            # The exception text can quote the body: neither logged nor chained.
            raise AiProviderError(
                "malformed completion response",
                retryable=True,
            ) from None
        if not isinstance(message, anthropic.types.Message):
            # A 2xx body that is not JSON (a proxy's page) comes back as text.
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                status_code=200,
                request_id=None,
                started=started,
                reason="malformed_response",
            )
            raise AiProviderError(
                "malformed completion response",
                status_code=200,
                retryable=True,
            )
        return message

    async def _complete_textual(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool,
        model: str | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> AiCompletion:
        operation = "complete_json" if json_mode else "complete_text"
        call_id = _call_id()
        request_model = model or self.model_name
        started = time.monotonic()
        system_text = _with_json_instruction(system_prompt) if json_mode else system_prompt
        payload: dict[str, Any] = {
            "model": request_model,
            "max_tokens": max_tokens or self.max_tokens,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        if system_text.strip():
            payload["system"] = system_text
        effort = self._effective_effort(reasoning_effort)
        if effort is not None:
            payload["output_config"] = {"effort": effort}
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            messages=1,
            tools=0,
            max_tokens=payload["max_tokens"],
            effort=effort,
            timeout_seconds=self.timeout_seconds,
        )
        message = await self._create(
            payload,
            operation=operation,
            call_id=call_id,
            model=request_model,
            started=started,
        )
        request_id = message._request_id
        content = getattr(message, "content", None)
        if not isinstance(content, list):
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                status_code=200,
                request_id=request_id,
                started=started,
                reason="malformed_content",
            )
            raise AiProviderError(
                "malformed completion response",
                status_code=200,
                provider_request_id=request_id,
            )
        text, _tool_calls, _reasoning = _parse_content_blocks(content)
        if not text.strip() and getattr(message, "stop_reason", None) == "max_tokens":
            # Thinking used the whole output budget: not an outage, and the
            # connection probe counts it as a working endpoint.
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                status_code=200,
                request_id=request_id,
                started=started,
                reason="output_limit",
            )
            raise AiOutputLimitError(
                reasoning_chars=len(_reasoning),
                max_tokens=payload["max_tokens"],
            )
        if not text.strip():
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                status_code=200,
                request_id=request_id,
                started=started,
                reason="empty_completion",
            )
            raise AiProviderError(
                "empty completion",
                status_code=200,
                retryable=True,
                provider_request_id=request_id,
            )
        if json_mode:
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                raise AiProviderError(
                    "invalid JSON completion",
                    status_code=200,
                    provider_request_id=request_id,
                    provider_error_message=_clip_error_text(exc.msg),
                ) from exc

        usage = _normalize_anthropic_usage(getattr(message, "usage", None))
        response_model = getattr(message, "model", None) or payload["model"]
        result = AiCompletion(
            text=text.strip(),
            model=str(response_model),
            usage=usage,
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            status_code=200,
            request_id=request_id,
            started=started,
            finish_reason="complete",
            response_model=result.model,
            text_chars=len(result.text),
            tool_names=[],
            chunks=None,
            first_chunk_ms=None,
            usage=result.usage,
        )
        return result

    async def _chat_once(self, payload: dict[str, Any]) -> ChatResult:
        operation = "chat"
        call_id = _call_id()
        request_model = str(payload.get("model") or self.model_name)
        started = time.monotonic()
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            messages=len(payload.get("messages") or []),
            tools=len(payload.get("tools") or []),
            max_tokens=payload.get("max_tokens"),
            effort=_payload_effort(payload),
            timeout_seconds=self.timeout_seconds,
        )
        message = await self._create(
            payload,
            operation=operation,
            call_id=call_id,
            model=request_model,
            started=started,
        )
        request_id = message._request_id
        content = getattr(message, "content", None)
        if not isinstance(content, list):
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                status_code=200,
                request_id=request_id,
                started=started,
                reason="malformed_content",
            )
            raise AiProviderError(
                "malformed chat response",
                status_code=200,
                provider_request_id=request_id,
            )
        stop_reason = getattr(message, "stop_reason", None)
        text, tool_calls, reasoning = _parse_content_blocks(content)
        return self._chat_result(
            text=text,
            tool_calls=tool_calls,
            reasoning=reasoning,
            stop_reason=stop_reason,
            usage=getattr(message, "usage", None),
            response_model=getattr(message, "model", None),
            payload=payload,
            operation=operation,
            call_id=call_id,
            request_model=request_model,
            stream=False,
            status_code=200,
            request_id=request_id,
            started=started,
            chunks=None,
            first_chunk_ms=None,
        )

    async def _stream_chat(
        self,
        payload: dict[str, Any],
        listener: ChatStreamListener,
    ) -> ChatResult:
        """Stream one chat turn through ``messages.create(stream=True)``.

        The SDK parses the SSE stream into typed ``RawMessageStreamEvent``
        objects (the streaming docs' low-level form, which does no
        accumulation); this method collects them into the result. Collecting
        here, not in the ``messages.stream()`` helper, keeps a tool input that
        is not valid JSON as a per-call ``parse_error`` the agent can correct,
        and keeps each tool input's exact bytes for replay.

        Only the SDK's own work (opening the stream and reading the next
        event) is translated into provider errors. An exception raised by the
        listener propagates unchanged. A client ``tool_use`` block's name (at
        its start) and each ``input_json_delta`` also reach
        ``listener.on_tool_call_delta``. The SDK drops ``ping`` events, so the
        idle deadline around each read is not reset by keep-alives and a
        stalled stream fails over.
        """
        operation = "chat"
        call_id = _call_id()
        request_model = str(payload.get("model") or self.model_name)
        started = time.monotonic()
        state = _StreamState()
        idle_limit = max(1.0, float(self.timeout_seconds))
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=True,
            messages=len(payload.get("messages") or []),
            tools=len(payload.get("tools") or []),
            max_tokens=payload.get("max_tokens"),
            effort=_payload_effort(payload),
            timeout_seconds=self.timeout_seconds,
        )

        def failure(exc: BaseException) -> AiProviderError:
            return _stream_failure(
                exc,
                operation=operation,
                call_id=call_id,
                model=request_model,
                started=started,
                state=state,
            )

        async with self._sdk_client() as client:
            try:
                async with asyncio.timeout(idle_limit):
                    # https://docs.anthropic.com/en/api/messages-streaming
                    stream = await client.messages.create(
                        **payload, stream=True, extra_headers=_NO_TELEMETRY_HEADERS
                    )
            except _SDK_STREAM_ERRORS as exc:
                raise failure(exc) from None
            state.status_code = stream.response.status_code
            state.request_id = stream.response.headers.get("request-id")
            async with stream:
                events: AsyncIterator[anthropic.types.RawMessageStreamEvent] = stream.__aiter__()
                while True:
                    try:
                        async with asyncio.timeout(idle_limit):
                            event = await anext(events)
                    except StopAsyncIteration:
                        break
                    except _SDK_STREAM_ERRORS as exc:
                        raise failure(exc) from None
                    text, thinking, call_delta = state.consume(event, started)
                    # The listener runs outside the translation above: its own
                    # exceptions reach the agent unchanged.
                    if text:
                        await listener.on_text(text)
                    if thinking:
                        await listener.on_reasoning(thinking)
                    if call_delta is not None:
                        await listener.on_tool_call_delta(call_delta)

        state.finalize_open_blocks()
        if not state.saw_stop:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=True,
                status_code=state.status_code,
                request_id=state.request_id,
                started=started,
                reason="truncated_stream",
                events=state.event_count,
            )
            raise AiProviderError(
                "truncated stream",
                status_code=state.status_code,
                retryable=True,
                provider_request_id=state.request_id,
            )
        return self._chat_result(
            text="".join(state.text_parts),
            tool_calls=state.tool_calls,
            reasoning="".join(state.reasoning_parts),
            stop_reason=state.stop_reason,
            usage=state.usage,
            response_model=state.model,
            payload=payload,
            operation=operation,
            call_id=call_id,
            request_model=request_model,
            stream=True,
            status_code=state.status_code or 200,
            request_id=state.request_id,
            started=started,
            chunks=state.event_count,
            first_chunk_ms=state.first_chunk_ms,
        )

    def _chat_result(
        self,
        *,
        text: str,
        tool_calls: list[ChatToolCall],
        reasoning: str,
        stop_reason: object,
        usage: object,
        response_model: object,
        payload: dict[str, Any],
        operation: str,
        call_id: str,
        request_model: str,
        stream: bool,
        status_code: int,
        request_id: str | None,
        started: float,
        chunks: int | None,
        first_chunk_ms: int | None,
    ) -> ChatResult:
        """Turn a finished response into a ``ChatResult`` or a domain error."""
        if stop_reason == _CONTEXT_STOP_REASON:
            raise _context_stop_error(request_id)
        if not text.strip() and not tool_calls and stop_reason == "max_tokens":
            # Thinking used the whole output budget: not an outage.
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=stream,
                status_code=status_code,
                request_id=request_id,
                started=started,
                reason="output_limit",
                events=chunks,
            )
            raise AiOutputLimitError(
                reasoning_chars=len(reasoning),
                max_tokens=payload.get("max_tokens"),
            )
        if not text.strip() and not tool_calls:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=stream,
                status_code=status_code,
                request_id=request_id,
                started=started,
                reason="empty_completion",
                events=chunks,
            )
            raise AiProviderError(
                "empty completion",
                status_code=status_code,
                retryable=True,
                provider_request_id=request_id,
            )
        finish_reason = _finish_reason(stop_reason, tool_calls)
        result = ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            model=str(response_model or request_model),
            usage=_normalize_anthropic_usage(usage),
            raw_assistant_message=_raw_assistant_message(text, tool_calls),
            reasoning=reasoning,
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=stream,
            status_code=status_code,
            request_id=request_id,
            started=started,
            finish_reason=finish_reason,
            response_model=result.model,
            text_chars=len(text),
            tool_names=[call.name for call in tool_calls],
            chunks=chunks,
            first_chunk_ms=first_chunk_ms,
            usage=result.usage,
        )
        return result


# What the SDK raises while it opens or reads a stream: its API errors
# (status, connection, timeout, response validation), the ``ValueError`` of an
# event whose data is not JSON, and the ``TimeoutError`` of the idle deadline.
_SDK_STREAM_ERRORS = (TimeoutError, anthropic.APIError, ValueError)


class _StreamState:
    """The result collected from the SDK's typed raw stream events."""

    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.tool_slots: dict[int, dict[str, Any]] = {}
        self.tool_calls: list[ChatToolCall] = []
        self.tool_count = 0
        self.usage: dict[str, int] = {}
        self.stop_reason: str | None = None
        self.saw_stop = False
        self.model: str | None = None
        self.event_count = 0
        self.first_chunk_ms: int | None = None
        self.status_code: int | None = None
        self.request_id: str | None = None

    def consume(
        self, event: anthropic.types.RawMessageStreamEvent, started: float
    ) -> tuple[str, str, ToolCallDelta | None]:
        """Apply one event; return the text, thinking, and tool-call fragment it adds.

        A tool call's position is the order its ``tool_use`` block started in,
        the order the finished calls take in the result.
        """
        self.event_count += 1
        if self.first_chunk_ms is None:
            self.first_chunk_ms = _elapsed_ms(started)
        if event.type == "message_start":
            self.model = event.message.model or None
            self._take_usage(event.message.usage)
        elif event.type == "content_block_start":
            block = event.content_block
            if block.type == "text" and block.text:
                self.text_parts.append(block.text)
                return block.text, "", None
            if block.type == "thinking" and block.thinking:
                self.reasoning_parts.append(block.thinking)
                return "", block.thinking, None
            if block.type == "tool_use":
                position = self.tool_count
                self.tool_count += 1
                self.tool_slots[event.index] = {
                    "id": block.id,
                    "name": block.name,
                    "json": "",
                    "initial": block.input if isinstance(block.input, dict) else None,
                    "position": position,
                }
                # The call's name, announced as soon as the block starts.
                return "", "", ToolCallDelta(position, block.name or None, "")
        elif event.type == "content_block_delta":
            delta = event.delta
            if delta.type == "text_delta" and delta.text:
                self.text_parts.append(delta.text)
                return delta.text, "", None
            if delta.type == "thinking_delta" and delta.thinking:
                self.reasoning_parts.append(delta.thinking)
                return "", delta.thinking, None
            if delta.type == "input_json_delta" and event.index in self.tool_slots:
                # Only client ``tool_use`` blocks become calls; the input of a
                # server tool (``server_tool_use``) runs on the provider.
                slot = self.tool_slots[event.index]
                slot["json"] += delta.partial_json
                if delta.partial_json:
                    return "", "", ToolCallDelta(slot["position"], None, delta.partial_json)
            # signature_delta and citations_delta carry no display text.
        elif event.type == "content_block_stop":
            if event.index in self.tool_slots:
                slot = self.tool_slots.pop(event.index)
                self.tool_calls.append(_slot_tool_call(slot, event.index))
        elif event.type == "message_delta":
            if event.delta.stop_reason:
                self.stop_reason = event.delta.stop_reason
            self._take_usage(event.usage)
        elif event.type == "message_stop":
            self.saw_stop = True
        return "", "", None

    def _take_usage(self, usage: object) -> None:
        # ``message_delta`` counts are cumulative and optional ones are left
        # out, so a present value replaces and an absent one keeps the start's.
        for key in (
            "input_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
            "output_tokens",
        ):
            value = getattr(usage, key, None)
            if isinstance(value, int) and not isinstance(value, bool):
                self.usage[key] = value

    def finalize_open_blocks(self) -> None:
        """Close tool blocks a gateway left open before ``message_stop``."""
        for index in sorted(self.tool_slots):
            self.tool_calls.append(_slot_tool_call(self.tool_slots[index], index))
        self.tool_slots.clear()


def _slot_tool_call(slot: dict[str, Any], index: int) -> ChatToolCall:
    """Build a tool call from its streamed JSON, keeping the exact bytes.

    Invalid JSON is not a stream failure: the call carries a ``parse_error``
    the agent reports back to the model, which can correct its arguments.
    """
    buffered = slot.get("json")
    raw = buffered if isinstance(buffered, str) else ""
    initial = slot.get("initial")
    if raw.strip():
        arguments, parse_error = _parse_arguments(raw)
        raw_arguments = raw
    elif isinstance(initial, dict) and initial:
        arguments, parse_error = initial, None
        raw_arguments = _json_arguments(initial)
    else:
        arguments, parse_error = {}, None
        raw_arguments = "{}"
    call_id = slot.get("id")
    name = slot.get("name")
    return ChatToolCall(
        call_id=call_id if isinstance(call_id, str) and call_id else f"call_{index}",
        name=name if isinstance(name, str) and name else "unknown",
        arguments=arguments,
        raw_arguments=raw_arguments,
        parse_error=parse_error,
    )


def _stream_failure(
    exc: BaseException,
    *,
    operation: str,
    call_id: str,
    model: str,
    started: float,
    state: _StreamState,
) -> AiProviderError:
    """Translate an error the SDK raised while opening or reading a stream."""
    if isinstance(exc, TimeoutError):
        return _connection_error(
            None,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=True,
            started=started,
            detail="stream made no progress within the timeout",
        )
    if isinstance(exc, anthropic.APIStatusError):
        return _status_error(
            exc,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=True,
            started=started,
        )
    if isinstance(exc, anthropic.APIConnectionError):
        return _connection_error(
            exc,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=True,
            started=started,
        )
    # Response validation, or event data that is not JSON. The exception text
    # can quote the stream, so it is neither logged nor chained.
    _log_invalid_response(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=True,
        status_code=state.status_code,
        request_id=state.request_id,
        started=started,
        reason="malformed_stream",
        events=state.event_count,
    )
    return AiProviderError(
        "malformed stream",
        status_code=state.status_code,
        retryable=True,
        provider_request_id=state.request_id,
    )


def _translate_request(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Hoist system messages, translate blocks, and merge same-role turns."""
    system_parts: list[str] = []
    translated: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "system":
            text = _content_text(message.get("content"))
            if text:
                system_parts.append(text)
            continue
        target_role, blocks = _translate_message(message)
        if not target_role or not blocks:
            continue
        if translated and translated[-1]["role"] == target_role:
            translated[-1]["content"].extend(blocks)
        else:
            translated.append({"role": target_role, "content": blocks})
    if translated and translated[-1]["role"] == "assistant":
        raise AiProviderError(
            "assistant prefill is not supported",
            retryable=False,
        )
    if not translated:
        raise AiProviderError("empty conversation", retryable=False)
    system_blocks = [{"type": "text", "text": "\n\n".join(system_parts)}] if system_parts else []
    return system_blocks, translated, _translate_tools(tools)


def _translate_request_for_count(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """``_translate_request`` for counting: never ends on an assistant turn.

    A count may describe a context that ends with a reply (the next user
    turn is not written yet). One ``"."`` user turn makes it countable; it
    costs a token or two and is never sent anywhere but the counting route.
    """
    counted = [message for message in messages if isinstance(message, dict)]
    last = next(
        (message.get("role") for message in reversed(counted) if message.get("role") != "system"),
        None,
    )
    if last in {None, "assistant"}:
        counted.append({"role": "user", "content": "."})
    return _translate_request(counted, tools)


def _translate_message(
    message: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    role = message.get("role")
    if role == "assistant":
        blocks: list[dict[str, Any]] = []
        text = _content_text(message.get("content"))
        if text:
            blocks.append({"type": "text", "text": text})
        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, list):
            for index, raw_call in enumerate(raw_calls):
                block = _tool_use_block(raw_call, index)
                if block is not None:
                    blocks.append(block)
        return "assistant", blocks
    if role == "tool":
        block = _tool_result_block(message)
        return "user", [block] if block is not None else []
    if role == "user":
        return "user", _translate_content(message.get("content"))
    return "", []


def _content_text(content: object) -> str:
    """Flatten a string or text-block list into one string."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") != "text":
            continue
        text = part.get("text")
        if isinstance(text, str) and text:
            parts.append(text)
    return "\n".join(parts)


def _translate_content(content: object) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        return []
    blocks: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        if part_type == "text":
            text = part.get("text")
            if isinstance(text, str) and text:
                blocks.append({"type": "text", "text": text})
        elif part_type == "image_url":
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else None
            block = _image_block(url)
            if block is not None:
                blocks.append(block)
        elif part_type == "image":
            source = part.get("source")
            if isinstance(source, dict):
                blocks.append({"type": "image", "source": dict(source)})
    return blocks


def _image_block(url: object) -> dict[str, Any] | None:
    """Convert one ``data:<mime>;base64,...`` URL into an Anthropic image block."""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    header, separator, payload = url.partition(",")
    if not separator or not payload:
        return None
    metadata = header[len("data:") :]
    if ";base64" not in metadata:
        return None
    media_type = metadata.split(";", 1)[0] or "application/octet-stream"
    data = "".join(payload.split())
    if not data:
        return None
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": data,
        },
    }


def _tool_result_block(message: dict[str, Any]) -> dict[str, Any] | None:
    call_id = message.get("tool_call_id")
    if not isinstance(call_id, str) or not call_id:
        return None
    content = message.get("content")
    if isinstance(content, list):
        blocks = _translate_content(content)
        value: str | list[dict[str, Any]] = blocks if blocks else ""
    elif isinstance(content, str):
        value = content
    elif content is None:
        value = ""
    else:
        value = str(content)
    return {
        "type": "tool_result",
        "tool_use_id": call_id,
        "content": value,
    }


def _tool_use_block(raw_call: object, index: int) -> dict[str, Any] | None:
    if not isinstance(raw_call, dict):
        return None
    function = raw_call.get("function")
    if isinstance(function, dict):
        name = function.get("name")
        arguments = function.get("arguments")
    else:
        name = raw_call.get("name")
        arguments = raw_call.get("arguments")
    if not isinstance(name, str) or not name:
        return None
    call_id = raw_call.get("id")
    parsed, _error = _parse_arguments(arguments)
    return {
        "type": "tool_use",
        "id": call_id if isinstance(call_id, str) and call_id else f"call_{index}",
        "name": name,
        "input": parsed,
    }


def _translate_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    translated: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if isinstance(function, dict):
            name = function.get("name")
            description = function.get("description")
            parameters = function.get("parameters")
        else:
            name = tool.get("name")
            description = tool.get("description")
            parameters = tool.get("input_schema")
        if not isinstance(name, str) or not name.strip():
            continue
        translated.append(
            {
                "name": name,
                "description": description if isinstance(description, str) else "",
                "input_schema": (
                    parameters
                    if isinstance(parameters, dict)
                    else {"type": "object", "properties": {}}
                ),
            }
        )
    return translated


def _apply_cache_breakpoints(payload: dict[str, Any]) -> None:
    """Mark the stable tool prefix, system block, and newest turn for caching."""
    tools = payload.get("tools")
    if isinstance(tools, list) and tools and isinstance(tools[-1], dict):
        tools[-1].setdefault("cache_control", {"type": "ephemeral"})
    system = payload.get("system")
    if isinstance(system, list) and system and isinstance(system[-1], dict):
        system[-1].setdefault("cache_control", {"type": "ephemeral"})
    messages = payload.get("messages")
    if isinstance(messages, list) and messages and isinstance(messages[-1], dict):
        content = messages[-1].get("content")
        if isinstance(content, list) and content and isinstance(content[-1], dict):
            content[-1].setdefault("cache_control", {"type": "ephemeral"})


def _parse_content_blocks(content: list[Any]) -> tuple[str, list[ChatToolCall], str]:
    """Read text, thinking, and tool calls from a message's typed blocks."""
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[ChatToolCall] = []
    for index, block in enumerate(content):
        block_type = getattr(block, "type", None)
        if block_type == "text":
            text = getattr(block, "text", None)
            if isinstance(text, str):
                text_parts.append(text)
        elif block_type == "thinking":
            thinking = getattr(block, "thinking", None)
            if isinstance(thinking, str) and thinking:
                reasoning_parts.append(thinking)
        elif block_type == "tool_use":
            tool_calls.append(_tool_call_from_block(block, index))
    return "".join(text_parts), tool_calls, "".join(reasoning_parts)


def _tool_call_from_block(block: Any, index: int) -> ChatToolCall:
    call_id = getattr(block, "id", None)
    name = getattr(block, "name", None)
    raw_input = getattr(block, "input", None)
    if isinstance(raw_input, dict):
        arguments = raw_input
        parse_error = None
        raw_arguments = _json_arguments(raw_input)
    else:
        arguments = {}
        parse_error = "Tool arguments must be a JSON object."
        raw_arguments = _json_arguments(raw_input) if raw_input is not None else "{}"
    return ChatToolCall(
        call_id=call_id if isinstance(call_id, str) and call_id else f"call_{index}",
        name=name if isinstance(name, str) and name else "unknown",
        arguments=arguments,
        raw_arguments=raw_arguments,
        parse_error=parse_error,
    )


def _parse_arguments(value: object) -> tuple[dict[str, Any], str | None]:
    if isinstance(value, dict):
        return value, None
    if value is None:
        return {}, None
    if not isinstance(value, str):
        return {}, "Tool arguments must be a JSON object."
    if not value.strip():
        return {}, None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        return {}, _bounded_argument_detail(
            f"Tool arguments are not valid JSON: {error.msg} at line "
            f"{error.lineno} column {error.colno}."
        )
    if not isinstance(parsed, dict):
        return {}, "Tool arguments must be a JSON object."
    return parsed, None


def _bounded_argument_detail(detail: str) -> str:
    return " ".join(detail.split())[:_ERROR_MESSAGE_LIMIT]


def _json_arguments(value: object) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        return "{}"


def _finish_reason(stop_reason: object, tool_calls: list[ChatToolCall]) -> str:
    if isinstance(stop_reason, str) and stop_reason:
        return _STOP_REASON_MAP.get(stop_reason, "stop")
    return "tool_calls" if tool_calls else "stop"


def _raw_assistant_message(
    text: str,
    tool_calls: list[ChatToolCall],
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        message["tool_calls"] = [
            {
                "id": call.call_id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": call.raw_arguments,
                },
            }
            for call in tool_calls
        ]
    return message


def _normalize_anthropic_usage(usage: object) -> dict[str, int]:
    """Map the cache buckets of an SDK ``Usage`` (or the streamed counts)
    onto the repository's OpenAI-shaped keys."""
    if usage is None:
        return {}

    def read(key: str) -> int:
        value = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        return _usage_int(value)

    uncached = read("input_tokens")
    write = read("cache_creation_input_tokens")
    cache_read = read("cache_read_input_tokens")
    output = read("output_tokens")
    total_input = uncached + write + cache_read
    return {
        "input_tokens": uncached,
        "cache_creation_input_tokens": write,
        "cache_read_input_tokens": cache_read,
        "prompt_tokens": total_input,
        "completion_tokens": output,
        "total_tokens": total_input + output,
        "prompt_cache_hit_tokens": cache_read,
        "cached_tokens": cache_read,
    }


def _usage_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _clamp_tokens(value: int) -> int:
    return max(1, min(int(value), MAX_ANTHROPIC_OUTPUT_TOKENS))


def _with_json_instruction(system_prompt: str) -> str:
    if not system_prompt.strip():
        return _JSON_ONLY_INSTRUCTION
    return f"{system_prompt.rstrip()}\n\n{_JSON_ONLY_INSTRUCTION}"


def _payload_effort(payload: dict[str, Any]) -> str | None:
    output_config = payload.get("output_config")
    if not isinstance(output_config, dict):
        return None
    effort = output_config.get("effort")
    return effort if isinstance(effort, str) else None


def _call_id() -> str:
    return uuid4().hex[:12]


def _clip_error_text(value: object, limit: int = _ERROR_MESSAGE_LIMIT) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text[:limit]


def _is_context_window_error(text: str | None) -> bool:
    if not text:
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in _CONTEXT_ERROR_MARKERS)


def _status_error(
    exc: anthropic.APIStatusError,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
) -> AiProviderError:
    """Classify an SDK ``APIStatusError`` and log bounded metadata.

    The SDK raises ``APIStatusError`` (or a subclass such as
    ``ContentTooLargeError``) for every non-2xx answer, including a 3xx it was
    told not to follow, and also for an ``error`` event inside a 200 stream.
    Its typed ``type``, ``api_message``, and ``request_id`` fields replace the
    old body parsing; the body itself is never logged.
    """
    status_code = exc.status_code
    error_type = _clip_error_text(exc.type)
    error_message = _clip_error_text(exc.api_message)
    if error_message is None and isinstance(exc.body, str):
        # A non-JSON body (a proxy's HTML page): its text, bounded.
        error_message = _clip_error_text(exc.body)
    request_id = _clip_error_text(exc.request_id)
    if request_id is None and isinstance(exc.body, dict):
        # A stream ``error`` event carries its id in the event body.
        request_id = _clip_error_text(exc.body.get("request_id"))
    in_stream_event = status_code < 300
    context_window = (
        isinstance(exc, anthropic.ContentTooLargeError)
        or error_type == "request_too_large"
        or _is_context_window_error(error_message)
    )
    if in_stream_event:
        retryable = error_type not in _NON_RETRYABLE_STREAM_ERROR_TYPES
    else:
        retryable = status_code in _RETRYABLE_STATUS_CODES
    logger.warning(
        "provider request failed provider=anthropic operation=%s call_id=%s "
        "model=%s stream=%s status=%d duration_ms=%d request_id=%s "
        "error_code=%s error_type=%s error_message=%r "
        "classification=%s retryable=%s",
        operation,
        call_id,
        model or "-",
        stream,
        status_code,
        _elapsed_ms(started),
        request_id or "-",
        _clip_error_text(exc.error_code) or error_type or "-",
        error_type or "-",
        error_message or "-",
        "context_window" if context_window else "http_error",
        retryable,
    )
    if in_stream_event:
        if context_window:
            return AiContextWindowError(
                "stream error: context window exceeded",
                provider_request_id=request_id,
                provider_error_code=error_type,
                provider_error_type=error_type,
                provider_error_message=error_message,
            )
        return AiProviderError(
            error_message or error_type or "stream error",
            retryable=retryable,
            provider_request_id=request_id,
            provider_error_code=error_type,
            provider_error_type=error_type,
            provider_error_message=error_message,
        )
    if context_window:
        return AiContextWindowError(
            f"HTTP {status_code}: context window exceeded",
            status_code=status_code,
            provider_request_id=request_id,
            provider_error_code=error_type,
            provider_error_type=error_type,
            provider_error_message=error_message,
        )
    detail = f"HTTP {status_code}"
    if error_type:
        detail += f" ({error_type})"
    if error_message:
        detail += f": {error_message}"
    return AiProviderError(
        detail,
        status_code=status_code,
        retryable=retryable,
        provider_request_id=request_id,
        provider_error_code=error_type,
        provider_error_type=error_type,
        provider_error_message=error_message,
        retry_after_seconds=retry_after_seconds(exc.response.headers.get("retry-after")),
    )


def _connection_error(
    exc: anthropic.APIConnectionError | None,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
    detail: str | None = None,
) -> AiProviderError:
    """Map an SDK transport failure, or an expired deadline, to a domain error.

    ``APITimeoutError`` (a subclass of ``APIConnectionError``) and the
    deadlines this module adds are timeouts; every other
    ``APIConnectionError`` is a network error. The SDK chains the httpx2
    exception as ``__cause__``; its name (``ReadTimeout``, ``ConnectError``)
    is the error type, and, as before the SDK, a timeout, network error, or
    protocol error is retryable while any other cause (an invalid URL, an
    unsupported protocol) is not.
    """
    cause = exc.__cause__ if exc is not None else None
    if cause is not None:
        error_name = type(cause).__name__
        message = _clip_error_text(str(cause)) or _clip_error_text(exc.message if exc else None)
    elif exc is not None:
        error_name = type(exc).__name__
        message = _clip_error_text(exc.message)
    else:
        error_name = "TimeoutError"
        message = _clip_error_text(detail)
    timeout = exc is None or isinstance(exc, anthropic.APITimeoutError)
    classification = "timeout" if timeout else "network_error"
    retryable = timeout or isinstance(cause, _RETRYABLE_TRANSPORT_ERRORS)
    logger.warning(
        "provider request failed provider=anthropic operation=%s call_id=%s "
        "model=%s stream=%s status=network_error duration_ms=%d "
        "error_type=%s error_message=%r classification=%s retryable=%s",
        operation,
        call_id,
        model or "-",
        stream,
        _elapsed_ms(started),
        error_name,
        message or "-",
        classification,
        retryable,
    )
    return AiProviderError(
        f"network error ({error_name}): {message or 'no detail'}",
        retryable=retryable,
        provider_error_type=error_name,
        provider_error_message=message,
    )


def _log_request_started(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    messages: int,
    tools: int,
    max_tokens: object,
    effort: str | None,
    timeout_seconds: float,
) -> None:
    logger.info(
        "provider request started provider=anthropic operation=%s call_id=%s "
        "model=%s stream=%s messages=%d tools=%d max_tokens=%s effort=%s "
        "timeout_s=%s",
        operation,
        call_id,
        model or "-",
        stream,
        messages,
        tools,
        max_tokens if max_tokens is not None else "-",
        effort or "-",
        timeout_seconds,
    )


def _log_request_completed(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    status_code: int,
    request_id: str | None,
    started: float,
    finish_reason: str,
    response_model: str,
    text_chars: int,
    tool_names: list[str],
    chunks: int | None,
    first_chunk_ms: int | None,
    usage: dict[str, int],
) -> None:
    logger.info(
        "provider request completed provider=anthropic operation=%s call_id=%s "
        "model=%s stream=%s status=%d duration_ms=%d request_id=%s "
        "finish_reason=%s response_model=%s text_chars=%d tool_calls=%d "
        "tool_names=%s chunks=%s first_chunk_ms=%s prompt_tokens=%d "
        "completion_tokens=%d total_tokens=%d cached_tokens=%d "
        "cache_creation_tokens=%d",
        operation,
        call_id,
        model or "-",
        stream,
        status_code,
        _elapsed_ms(started),
        request_id or "-",
        finish_reason or "-",
        response_model or "-",
        text_chars,
        len(tool_names),
        ",".join(tool_names) if tool_names else "-",
        chunks if chunks is not None else "-",
        first_chunk_ms if first_chunk_ms is not None else "-",
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
        usage.get("total_tokens", 0),
        usage.get("cached_tokens", 0),
        usage.get("cache_creation_input_tokens", 0),
    )


def _log_invalid_response(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    status_code: int | None,
    request_id: str | None,
    started: float,
    reason: str,
    events: int | None = None,
) -> None:
    logger.warning(
        "provider response invalid provider=anthropic operation=%s call_id=%s "
        "model=%s stream=%s status=%s duration_ms=%d request_id=%s "
        "events=%s reason=%s",
        operation,
        call_id,
        model or "-",
        stream,
        status_code if status_code is not None else "-",
        _elapsed_ms(started),
        request_id or "-",
        events if events is not None else "-",
        reason,
    )


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


__all__ = [
    "ANTHROPIC_UNKNOWN_MODEL_OUTPUT_TOKENS",
    "MAX_ANTHROPIC_OUTPUT_TOKENS",
    "AnthropicClient",
]
