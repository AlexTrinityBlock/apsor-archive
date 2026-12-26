"""Gemini API client built on the official ``google-genai`` SDK's Interactions API.

This adapter implements both surfaces the application consumes: the knowledge
slice's small text/JSON protocol and the agent slice's message-list chat
protocol. Every request, chat or not, is one ``client.aio.interactions.create``
call of the official SDK (https://github.com/googleapis/python-genai,
https://aistudio.google.com/docs/interactions-overview); the SDK owns request
building, the SSE parsing, the typed steps and stream events, and the error
types. This module only translates the application's OpenAI-shaped messages
into Interactions ``input`` steps, folds the SDK's typed results into a
``ChatResult``, maps the SDK's exceptions onto the domain errors that drive the
account's backup endpoint, and logs bounded metadata.

* Stateless: every request sends ``store=False`` and the whole conversation as
  ``input`` steps. ``previous_interaction_id`` and background mode are never
  used, so PostgreSQL stays the only transcript. The SDK's automatic
  continuation is off (one request per call); an interaction that stops at
  the decode limit (``incomplete`` / ``requires_continuation``) finishes with
  ``length``, which the agent already continues on its own.
* A fresh SDK client, on a fresh ``httpx2.AsyncClient`` that never follows a
  redirect, is opened and closed for every call.
* The SDK's own retries are off (``HttpRetryOptions(attempts=1)``): an
  account's chat slot has an explicit backup endpoint, and
  ``FallbackTextGenerator`` must switch to it immediately.
* Reasoning effort becomes ``generation_config.thinking_level`` (minimal, low,
  medium, high, xhigh; https://aistudio.google.com/docs/thinking). Chat asks
  for ``thinking_summaries: "auto"`` so thought summaries stream as
  reasoning. Interactions has no token ``thinking_budget``: a numeric effort
  or ``none`` is not expressible and is omitted with a warning.
* Streaming follows the Observer pattern of ``ChatStreamListener``: text
  deltas, thought-summary deltas, and function-call ``arguments_delta``
  fragments (``stream_function_call_arguments``) are passed to the listener
  as they arrive; the result is built from the whole stream.
* Thought signatures live on ``thought`` steps
  (https://aistudio.google.com/docs/thought-signatures). In stateless mode
  every thought step must be resent. A signature is kept on the output that
  follows its thought step, as ``extra_content = {"google":
  {"thought_signature": "<base64>"}}`` (the shape Google's OpenAI
  compatibility layer uses): on the tool call it precedes, or on the reply
  text. The next request turns it back into a ``thought`` step right before
  that call or text. Signatures stored by the earlier ``generate_content``
  adapter use the same shape and replay the same way.

It never logs a key, a prompt, or a response body.
"""

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2
import pydantic
from google import genai
from google.genai import _interactions as sdk_interactions
from google.genai import interactions as gi
from google.genai import types

from app.infrastructure.ai.http_deadline import non_stream_deadline, retry_after_seconds
from app.infrastructure.ai.probe_prompt import (
    PROBE_MAX_TOKENS,
    PROBE_SYSTEM_PROMPT,
    probe_user_prompt,
)
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatStreamListener,
    ChatToolCall,
    ToolCallDelta,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

logger = logging.getLogger(__name__)

PROVIDER = "gemini"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
# The API version the SDK targets by default; the Interactions API is served
# there.
_DEFAULT_API_VERSION = "v1beta"

# One attempt: the SDK's retries are off (``HttpRetryOptions.attempts``).
_SDK_RETRY_OPTIONS = types.HttpRetryOptions(attempts=1)

_ERROR_MESSAGE_LIMIT = 300
_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
# Transport failures worth retrying, as httpx2 classifies them. The SDK runs on
# the ``httpx2.AsyncClient`` this module hands it and reports them as the
# ``__cause__`` of its ``APIConnectionError``.
_RETRYABLE_TRANSPORT_ERRORS = (
    httpx2.TimeoutException,
    httpx2.NetworkError,
    httpx2.RemoteProtocolError,
)

# The Gemini API reports a prompt that does not fit as a 400
# ``INVALID_ARGUMENT`` whose message says so ("The input token count (N)
# exceeds the maximum number of tokens allowed (M)."); the SDK has no
# dedicated exception for it, so the message text is the only signal.
_CONTEXT_ERROR_MARKERS = (
    "input token count",
    "exceeds the maximum number of tokens",
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "too many tokens",
    "prompt is too long",
)

# Words in an interaction error that mean the provider withheld the answer
# (a safety, recitation, or policy block): a clear, non-retryable failure.
_BLOCKED_MARKERS = (
    "safety",
    "recitation",
    "blocklist",
    "prohibited",
    "spii",
    "blocked",
    "model_armor",
)
# Status codes of a stream ``error`` event that a fresh attempt will not fix.
_PERMANENT_EVENT_CODES = frozenset(
    {
        "invalid_argument",
        "permission_denied",
        "unauthenticated",
        "not_found",
        "failed_precondition",
        "out_of_range",
        "unimplemented",
    }
)

# Interaction statuses that end a request with nothing further to come.
_LENGTH_STATUSES = frozenset({"incomplete", "requires_continuation"})
_FAILED_STATUSES = frozenset({"failed", "cancelled", "budget_exceeded"})

# Prefix of a call id this adapter generates when Gemini returns none.
_GENERATED_CALL_PREFIX = "call_gm_"

# Gemini's documented placeholder signature for a function call the API did
# not generate (a conversation another endpoint answered, or a backup switch
# in the middle of a turn). It skips the signature check on Gemini 3 and
# later; Google calls it a last resort, so it is sent only where no real
# signature exists. It is already base64 text, so it reaches the wire as is.
_SKIP_SIGNATURE = "skip_thought_signature_validator"

# (endpoint host, model) pairs that rejected the output cap, the thinking
# configuration, or streamed function-call arguments with a 400. A retry
# without it follows, and later calls in this process omit it. Module level
# because clients are rebuilt for every run.
_CAP_UNSUPPORTED: set[tuple[str, str]] = set()
_THINKING_UNSUPPORTED: set[tuple[str, str]] = set()
_ARGUMENT_STREAM_UNSUPPORTED: set[tuple[str, str]] = set()

_THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high", "xhigh"})

# The SDK request header that describes this host (SDK and Python versions).
# Endpoint requests carry only what the adapter needs, so it is removed.
_TELEMETRY_HEADER = "x-goog-api-client"

# Process environment the SDK reads when a client is built: switches to the
# Gemini Enterprise / Vertex mode, the API version, base URL, the HTTP client,
# and the record/replay test modes. The archive never configures a provider
# through these names (an endpoint row supplies the key and URL), so they are
# removed from this process once, when the adapter is imported (the API, the
# worker, and the CLI all import it at startup), and again before each client.
_SDK_ENVIRONMENT = (
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_GENAI_USE_ENTERPRISE",
    "GOOGLE_GENAI_API_VERSION",
    "GOOGLE_GEMINI_BASE_URL",
    "GOOGLE_GENAI_HTTP_CLIENT",
    "GOOGLE_GENAI_CLIENT_MODE",
    "GOOGLE_GENAI_REPLAYS_DIRECTORY",
    "GOOGLE_GENAI_REPLAY_ID",
)


def clear_sdk_environment() -> list[str]:
    """Remove the SDK's ambient variables; return the names that were set."""
    removed = [name for name in _SDK_ENVIRONMENT if os.environ.pop(name, None) is not None]
    if removed:
        logger.warning(
            "ignoring google-genai SDK environment variables; endpoint rows "
            "configure every provider names=%s",
            ",".join(removed),
        )
    return removed


clear_sdk_environment()


async def _drop_telemetry_header(request: httpx2.Request) -> None:
    request.headers.pop(_TELEMETRY_HEADER, None)


def _http_client(**options: Any) -> httpx2.AsyncClient:
    """Return the HTTP client for one call: no redirects, no telemetry header.

    A 3xx is a provider failure that fails over; following it would resend
    the prompt and the ``x-goog-api-key`` header to another host. ``options``
    exist for tests, which pass an ``httpx2.MockTransport``.
    """
    return httpx2.AsyncClient(
        follow_redirects=False,
        event_hooks={"request": [_drop_telemetry_header]},
        **options,
    )


def _sdk_base_url(base_url: str) -> tuple[str, str]:
    """Return the root URL and API version the SDK builds requests from.

    Endpoint rows may store the root or a versioned prefix
    (``.../v1beta``, ``.../v1``); both resolve to the same request URL.
    """
    base = base_url.strip().rstrip("/") or DEFAULT_GEMINI_BASE_URL
    for version in ("v1beta", "v1alpha", "v1"):
        suffix = f"/{version}"
        if base.endswith(suffix):
            return base[: -len(suffix)], version
    return base, _DEFAULT_API_VERSION


def _model_id(model: str) -> str:
    """The bare, lower-case model id (``models/`` and gateway prefixes dropped)."""
    return model.strip().lower().rsplit("/", 1)[-1]


def _requires_signatures(model: str) -> bool:
    """Gemini 3 and later reject a current-turn function call without one."""
    name = _model_id(model)
    return name.startswith("gemini-") and re.match(r"gemini-(?:1|2)[.-]", name) is None


def _thinking_level(model: str, effort: str | None) -> str | None:
    """Map the endpoint's effort onto ``thinking_level``; ``None`` omits it.

    The documented levels pass through. Anything else (``none``, a token
    budget) has no Interactions equivalent and is omitted with a warning, so
    the model's default applies.
    """
    value = (effort or "").strip().lower()
    if not value:
        return None
    if value in _THINKING_LEVELS:
        return value
    logger.warning(
        "reasoning effort is not expressible for this model; omitting it "
        "provider=gemini model=%s effort=%s",
        model or "-",
        value[:32],
    )
    return None


@dataclass(frozen=True)
class _Request:
    """The body of one ``interactions.create`` call, minus ``stream``."""

    model: str
    input: list[dict[str, Any]]
    system_instruction: str | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    generation_config: dict[str, Any] = field(default_factory=dict)
    response_mime_type: str | None = None

    @property
    def max_output_tokens(self) -> int | None:
        value = self.generation_config.get("max_output_tokens")
        return value if isinstance(value, int) else None

    def options(self) -> dict[str, Any]:
        """The optional body fields that are set; an unset one is left out."""
        options: dict[str, Any] = {}
        if self.system_instruction:
            options["system_instruction"] = self.system_instruction
        if self.tools:
            options["tools"] = self.tools
        if self.generation_config:
            options["generation_config"] = self.generation_config
        if self.response_mime_type:
            options["response_mime_type"] = self.response_mime_type
        return options

    def without(self, *keys: str) -> "_Request":
        config = {k: v for k, v in self.generation_config.items() if k not in keys}
        return replace(self, generation_config=config)


class GeminiClient:
    """The only place that knows the Gemini API contract."""

    configured = True
    provider = PROVIDER

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float,
        max_tokens: int,
        chat_max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        brief_reasoning_effort: str = "",
    ) -> None:
        self.api_key = api_key
        self.base_url = (base_url or DEFAULT_GEMINI_BASE_URL).rstrip("/")
        self.model_name = model
        self.timeout_seconds = timeout_seconds
        # The shared background cap (text/JSON/vision) and the agent chat cap.
        # A chat cap of 0 or None omits ``max_output_tokens``: Gemini then
        # applies the model's own maximum.
        self.max_tokens = max(1, int(max_tokens))
        self.chat_max_tokens = chat_max_tokens or 0
        # Free-text effort from the endpoint; empty omits ``thinking_level``.
        self.reasoning_effort = reasoning_effort
        # The model's lowest documented effort, for ``complete_brief``.
        self.brief_reasoning_effort = brief_reasoning_effort

    @property
    def max_output_tokens(self) -> int:
        """The completion-token cap for one agent chat call; 0 means the model's."""
        if self._cap_key(self.model_name) in _CAP_UNSUPPORTED:
            return 0
        return self.chat_max_tokens

    def _sdk_client(self, http: httpx2.AsyncClient) -> genai.Client:
        """Build one SDK client on ``http`` for a single call.

        Every argument is a documented ``genai.Client`` / ``HttpOptions``
        option; ``client.aio.interactions`` takes its URL, key, HTTP client,
        timeout, and retry options from them. ``vertexai=False`` and the
        explicit ``api_key`` keep the SDK from switching to another mode or
        credential from the environment; ``timeout`` is in milliseconds.
        """
        clear_sdk_environment()
        base, version = _sdk_base_url(self.base_url)
        return genai.Client(
            vertexai=False,
            api_key=self.api_key,
            http_options=types.HttpOptions(
                base_url=base,
                api_version=version,
                timeout=max(1, int(self.timeout_seconds * 1000)),
                retry_options=_SDK_RETRY_OPTIONS,
                httpx_async_client=http,
            ),
        )

    def _cap_key(self, model: str) -> tuple[str, str]:
        return (urlsplit(self.base_url).netloc.lower(), model)

    def _effective_effort(self, override: str | None) -> str | None:
        value = self.reasoning_effort if override is None else override
        if isinstance(value, str) and value.strip():
            return value
        return None

    def _generation_config(
        self,
        *,
        model: str,
        max_tokens: int | None,
        effort: str | None,
        thought_summaries: bool,
        stream_arguments: bool = False,
    ) -> dict[str, Any]:
        key = self._cap_key(model)
        config: dict[str, Any] = {}
        if max_tokens and key not in _CAP_UNSUPPORTED:
            config["max_output_tokens"] = max_tokens
        if key not in _THINKING_UNSUPPORTED:
            level = _thinking_level(model, effort)
            if level is not None:
                config["thinking_level"] = level
            if thought_summaries:
                config["thinking_summaries"] = "auto"
        if stream_arguments and key not in _ARGUMENT_STREAM_UNSUPPORTED:
            config["stream_function_call_arguments"] = True
        return config

    def _retry_request(self, request: _Request, exc: AiProviderError) -> _Request | None:
        """Return the request to resend after a 400, or ``None`` to fail.

        A 400 naming the output cap is resent without it; one naming thinking
        without ``thinking_level`` and ``thinking_summaries``; one naming the
        streamed function-call arguments without that switch. Each is
        remembered for this endpoint and model, and each can be removed only
        once.
        """
        if isinstance(exc, AiContextWindowError) or exc.status_code != 400:
            return None
        message = (exc.provider_error_message or str(exc)).lower()
        key = self._cap_key(request.model)
        config = request.generation_config
        if "stream_function_call_arguments" in config and "stream_function_call" in message:
            _ARGUMENT_STREAM_UNSUPPORTED.add(key)
            setting = "stream_function_call_arguments"
            retry = request.without("stream_function_call_arguments")
        elif "max_output_tokens" in config and (
            "max_output_tokens" in message or "maxoutputtokens" in message
        ):
            _CAP_UNSUPPORTED.add(key)
            setting = "max_output_tokens"
            retry = request.without("max_output_tokens")
        elif ("thinking_level" in config or "thinking_summaries" in config) and (
            "thinking" in message
        ):
            _THINKING_UNSUPPORTED.add(key)
            setting = "thinking"
            retry = request.without("thinking_level", "thinking_summaries")
        else:
            return None
        logger.warning(
            "provider rejected %s; retrying without it provider=gemini model=%s status=400",
            setting,
            request.model or "-",
        )
        return retry

    # ------------------------------------------------------------------
    # Knowledge text protocol
    # ------------------------------------------------------------------

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete_textual(
            system_prompt=system_prompt, user_prompt=user_prompt, json_mode=False
        )

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete_textual(
            system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True
        )

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        """Run a capped completion at the model's lowest documented effort.

        Gemini 3 and later cannot turn thinking off (``minimal`` is the lowest
        level some models accept); thinking counts against the cap, and a reply
        that comes back empty raises so the caller falls back.
        """
        return await self._complete_textual(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
            max_tokens=max(1, max_tokens),
            reasoning_effort=self.brief_reasoning_effort,
        )

    async def probe(
        self,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_tokens: int = PROBE_MAX_TOKENS,
        prompt: str | None = None,
    ) -> AiCompletion:
        """Run one tiny non-streaming interaction to validate a connection.

        Thinking counts against the cap, so the probe may stop at the limit
        before any text: the endpoint, key, model, and effort have all
        answered, which is what the probe checks.
        """
        return await self._complete_textual(
            system_prompt=PROBE_SYSTEM_PROMPT,
            user_prompt=probe_user_prompt(prompt),
            json_mode=False,
            model=model,
            max_tokens=max(1, max_tokens),
            reasoning_effort=reasoning_effort,
            allow_truncated=True,
        )

    async def complete_image_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        data: bytes,
        mime_type: str,
        max_tokens: int,
    ) -> AiCompletion:
        """Run one JSON-mode completion over an inline image (document vision)."""
        return await self._complete_textual(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            max_tokens=max(1, max_tokens),
            image=(data, mime_type),
        )

    async def _complete_textual(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool,
        model: str | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        allow_truncated: bool = False,
        image: tuple[bytes, str] | None = None,
    ) -> AiCompletion:
        operation = "complete_json" if json_mode else "complete_text"
        call_id = _call_id()
        request_model = model or self.model_name
        started = time.monotonic()
        effort = self._effective_effort(reasoning_effort)
        content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        if image is not None:
            data, mime_type = image
            content.append({"type": "image", "data": data, "mime_type": mime_type})
        request = _Request(
            model=request_model,
            input=[{"type": "user_input", "content": content}],
            system_instruction=system_prompt if system_prompt.strip() else None,
            generation_config=self._generation_config(
                model=request_model,
                max_tokens=max_tokens or self.max_tokens,
                effort=effort,
                thought_summaries=False,
            ),
            response_mime_type="application/json" if json_mode else None,
        )
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            messages=1,
            tools=0,
            max_tokens=request.max_output_tokens,
            effort=effort,
            timeout_seconds=self.timeout_seconds,
        )
        while True:
            try:
                state = await self._create_once(
                    request, operation=operation, call_id=call_id, started=started
                )
                break
            except AiProviderError as exc:
                retry = self._retry_request(request, exc)
                if retry is None:
                    raise
                request = retry
        text = "".join(state.text_parts)
        if not text.strip():
            if not (allow_truncated and state.status in _LENGTH_STATUSES):
                raise _empty_output_error(
                    state,
                    operation=operation,
                    call_id=call_id,
                    model=request_model,
                    stream=False,
                    started=started,
                    max_tokens=request.max_output_tokens,
                )
            text = ""
        if json_mode:
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                raise AiProviderError(
                    "invalid JSON completion",
                    status_code=200,
                    provider_request_id=state.response_id,
                    provider_error_message=_clip_error_text(exc.msg),
                ) from exc
        result = AiCompletion(
            text=text.strip(),
            model=str(state.model or request_model),
            usage=_normalize_usage(state.usage),
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            request_id=state.response_id,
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

    async def _create_once(
        self,
        request: _Request,
        *,
        operation: str,
        call_id: str,
        started: float,
    ) -> "_ResponseState":
        """Send one non-streaming interaction within the total deadline.

        The per-request ``timeout`` bounds a silent connection; the
        ``asyncio.timeout`` bounds an endpoint that keeps a request alive
        without answering (see ``http_deadline.py``).
        """
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                _http_client() as http,
            ):
                client = self._sdk_client(http)
                interaction = await client.aio.interactions.create(
                    model=request.model,
                    input=request.input,
                    **request.options(),
                    store=False,
                    automatic_continuation=False,
                )
        except _SDK_ERRORS as exc:
            raise _sdk_failure(
                exc,
                operation=operation,
                call_id=call_id,
                model=request.model,
                stream=False,
                started=started,
                state=None,
            ) from None
        if not isinstance(interaction, gi.Interaction):
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request.model,
                stream=False,
                request_id=None,
                started=started,
                reason="malformed_response",
            )
            raise AiProviderError("malformed completion response", status_code=200, retryable=True)
        state = _ResponseState()
        state.consume_interaction(interaction, started)
        return state

    # ------------------------------------------------------------------
    # Agent chat protocol
    # ------------------------------------------------------------------

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        """Run one chat interaction, optionally streaming to ``listener``."""
        request_model = model or self.model_name
        system_instruction, steps = translate_messages(messages, model=request_model)
        translated_tools = translate_tools(tools)
        should_stream = stream or listener is not None
        request = _Request(
            model=request_model,
            input=steps,
            system_instruction=system_instruction,
            tools=translated_tools,
            generation_config=self._generation_config(
                model=request_model,
                max_tokens=self.chat_max_tokens or None,
                effort=self._effective_effort(None),
                thought_summaries=True,
                stream_arguments=should_stream and bool(translated_tools),
            ),
        )
        # A 400 arrives before any output, so a retry cannot duplicate
        # visible output. Each recovery runs at most once.
        while True:
            try:
                if should_stream:
                    return await self._stream_chat(request, listener or ChatStreamListener())
                return await self._chat_once(request)
            except AiProviderError as exc:
                retry = self._retry_request(request, exc)
                if retry is None:
                    raise
                request = retry

    async def _chat_once(self, request: _Request) -> ChatResult:
        operation = "chat"
        call_id = _call_id()
        started = time.monotonic()
        self._log_chat_started(request, call_id=call_id, stream=False)
        state = await self._create_once(
            request, operation=operation, call_id=call_id, started=started
        )
        return self._chat_result(
            state, request=request, call_id=call_id, stream=False, started=started
        )

    def _log_chat_started(self, request: _Request, *, call_id: str, stream: bool) -> None:
        _log_request_started(
            operation="chat",
            call_id=call_id,
            model=request.model,
            stream=stream,
            messages=len(request.input),
            tools=len(request.tools),
            max_tokens=request.max_output_tokens,
            effort=self._effective_effort(None),
            timeout_seconds=self.timeout_seconds,
        )

    async def _stream_chat(self, request: _Request, listener: ChatStreamListener) -> ChatResult:
        """Stream one chat interaction (``stream=True``).

        The SDK yields typed SSE events (``interaction.created``,
        ``step.start`` / ``step.delta`` / ``step.stop``,
        ``interaction.completed``, ``error``). Only the SDK's own work (opening
        the stream and reading the next event) is translated into provider
        errors; an exception the listener raises propagates unchanged. An
        event must arrive within ``timeout_seconds`` of the last one, so a
        stalled stream fails over.
        """
        operation = "chat"
        call_id = _call_id()
        started = time.monotonic()
        state = _ResponseState()
        idle_limit = max(1.0, float(self.timeout_seconds))
        self._log_chat_started(request, call_id=call_id, stream=True)

        def failure(exc: BaseException) -> AiProviderError:
            return _sdk_failure(
                exc,
                operation=operation,
                call_id=call_id,
                model=request.model,
                stream=True,
                started=started,
                state=state,
            )

        async with _http_client() as http:
            client = self._sdk_client(http)
            try:
                async with asyncio.timeout(idle_limit):
                    stream = await client.aio.interactions.create(
                        model=request.model,
                        input=request.input,
                        **request.options(),
                        store=False,
                        stream=True,
                        automatic_continuation=False,
                    )
            except _SDK_ERRORS as exc:
                raise failure(exc) from None
            if not isinstance(stream, sdk_interactions.AsyncStream):
                raise failure(ValueError("not an event stream"))
            events: AsyncIterator[object] = aiter(stream)
            try:
                while True:
                    try:
                        async with asyncio.timeout(idle_limit):
                            event = await anext(events)
                    except StopAsyncIteration:
                        break
                    except _SDK_ERRORS as exc:
                        raise failure(exc) from None
                    outputs = state.consume_event(event, started)
                    if state.stream_error is not None:
                        raise _event_error(
                            state.stream_error,
                            operation=operation,
                            call_id=call_id,
                            model=request.model,
                            started=started,
                            state=state,
                        )
                    if state.malformed:
                        raise failure(ValueError("malformed stream event"))
                    # The listener runs outside the translation above: its
                    # own exceptions reach the agent unchanged.
                    for output in outputs:
                        if isinstance(output, ToolCallDelta):
                            await listener.on_tool_call_delta(output)
                        elif output[0] == "text":
                            await listener.on_text(output[1])
                        else:
                            await listener.on_reasoning(output[1])
            finally:
                await stream.close()

        if state.status is None:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request.model,
                stream=True,
                request_id=state.response_id,
                started=started,
                reason="truncated_stream",
                events=state.event_count,
            )
            raise AiProviderError(
                "truncated stream",
                retryable=True,
                provider_request_id=state.response_id,
            )
        return self._chat_result(
            state, request=request, call_id=call_id, stream=True, started=started
        )

    def _chat_result(
        self,
        state: "_ResponseState",
        *,
        request: _Request,
        call_id: str,
        stream: bool,
        started: float,
    ) -> ChatResult:
        """Turn a finished interaction into a ``ChatResult`` or a domain error."""
        operation = "chat"
        text = "".join(state.text_parts)
        reasoning = "".join(state.reasoning_parts)
        tool_calls = state.tool_calls()
        if not text.strip() and not tool_calls:
            raise _empty_output_error(
                state,
                operation=operation,
                call_id=call_id,
                model=request.model,
                stream=stream,
                started=started,
                max_tokens=request.max_output_tokens,
            )
        finish_reason = _finish_reason(state, tool_calls)
        extra_content = _signature_extra(state.text_signature)
        result = ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            model=str(state.model or request.model),
            usage=_normalize_usage(state.usage),
            raw_assistant_message=_raw_assistant_message(text, tool_calls, extra_content),
            reasoning=reasoning,
            extra_content=extra_content,
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=request.model,
            stream=stream,
            request_id=state.response_id,
            started=started,
            finish_reason=finish_reason,
            response_model=result.model,
            text_chars=len(text),
            tool_names=[call.name for call in tool_calls],
            chunks=state.event_count if stream else None,
            first_chunk_ms=state.first_chunk_ms if stream else None,
            usage=result.usage,
        )
        return result


# What the SDK raises while it sends a request or reads a stream: its
# Interactions API errors (status, connection, timeout, response validation),
# httpx2 errors of the client it runs on, the ``ValueError`` of a body it
# cannot parse, and the ``TimeoutError`` of a deadline.
_SDK_ERRORS = (TimeoutError, sdk_interactions.APIError, httpx2.HTTPError, ValueError)

# One streamed output for the listener: answer text, reasoning text, or a
# tool-call argument fragment.
_Output = tuple[Literal["text", "reasoning"], str] | ToolCallDelta


@dataclass
class _CallSlot:
    """One function call being collected from its step."""

    position: int
    call_id: str
    name: str
    initial: dict[str, Any] | None
    signature: str | None
    arguments: str = ""


class _ResponseState:
    """The result collected from one interaction or a stream of its events.

    Steps arrive in order. A ``thought`` step's signature is held until the
    next step: a ``function_call`` takes it, or the first reply text does
    (``text_signature``). A signature nothing follows stays on the reply.
    """

    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.calls: list[_CallSlot] = []
        self.open_calls: dict[int, _CallSlot] = {}
        self.thoughts: dict[int, str | None] = {}
        self.pending_signature: str | None = None
        self.text_signature: str | None = None
        self.usage: gi.Usage | None = None
        self.status: str | None = None
        self.errors: list[tuple[str | None, str | None]] = []
        self.stream_error: gi.ErrorEvent | None = None
        self.malformed = False
        self.model: str | None = None
        self.response_id: str | None = None
        self.event_count = 0
        self.first_chunk_ms: int | None = None

    # -- whole interaction ------------------------------------------------

    def consume_interaction(self, interaction: gi.Interaction, started: float) -> None:
        """Apply a non-streaming ``Interaction``."""
        self._lifecycle(interaction, started)
        for index, step in enumerate(interaction.steps or []):
            self._start(index, step)
            self._stop(index)
        self._finish()
        self.errors.extend((error.code, error.message) for error in interaction.errors or [])

    # -- stream events ----------------------------------------------------

    def consume_event(self, event: object, started: float) -> list[_Output]:
        """Apply one SSE event; return the outputs it adds for the listener."""
        self.event_count += 1
        if self.first_chunk_ms is None:
            self.first_chunk_ms = _elapsed_ms(started)
        if isinstance(event, gi.StepDelta):
            return self._delta(event.index, event.delta)
        if isinstance(event, gi.StepStart):
            return self._start(event.index, event.step)
        if isinstance(event, gi.StepStop):
            if event.usage is not None:
                self.usage = event.usage
            self._stop(event.index)
        elif isinstance(event, gi.InteractionCreatedEvent):
            self._lifecycle(event.interaction, started, final=False)
        elif isinstance(event, gi.InteractionCompletedEvent):
            self._lifecycle(event.interaction, started)
            self._finish()
        elif isinstance(event, gi.InteractionStatusUpdate):
            if event.usage is not None:
                self.usage = event.usage
        elif isinstance(event, gi.ErrorEvent):
            self.stream_error = event
        elif not isinstance(event, pydantic.BaseModel):
            # A ``data:`` line the SDK could not decode reaches the caller
            # as its raw text.
            self.malformed = True
        return []

    # -- shared -----------------------------------------------------------

    def _lifecycle(
        self,
        interaction: gi.Interaction | gi.InteractionSseEventInteraction,
        started: float,
        *,
        final: bool = True,
    ) -> None:
        if self.first_chunk_ms is None:
            self.first_chunk_ms = _elapsed_ms(started)
        if isinstance(interaction.model, str) and interaction.model:
            self.model = interaction.model
        if interaction.id:
            self.response_id = interaction.id
        if interaction.usage is not None:
            self.usage = interaction.usage
        if final:
            self.status = str(interaction.status)

    def _start(self, index: int, step: object) -> list[_Output]:
        outputs: list[_Output] = []
        if isinstance(step, gi.ThoughtStep):
            self.thoughts[index] = step.signature
            for summary in step.summary or []:
                text = getattr(summary, "text", None)
                if isinstance(text, str) and text:
                    self.reasoning_parts.append(text)
                    outputs.append(("reasoning", text))
        elif isinstance(step, gi.FunctionCallStep):
            slot = _CallSlot(
                position=len(self.calls),
                call_id=step.id,
                name=step.name,
                initial=dict(step.arguments) if isinstance(step.arguments, dict) else None,
                signature=self._take_signature(),
            )
            self.calls.append(slot)
            self.open_calls[index] = slot
            # The call's name, announced as soon as the step starts.
            outputs.append(ToolCallDelta(slot.position, slot.name or None, ""))
        elif isinstance(step, gi.ModelOutputStep):
            for content in step.content or []:
                if isinstance(content, gi.TextContent) and content.text:
                    outputs.append(self._text(content.text))
            if step.error is not None:
                self.errors.append((str(step.error.code or ""), step.error.message))
        return outputs

    def _delta(self, index: int, delta: object) -> list[_Output]:
        if isinstance(delta, gi.TextDelta):
            return [self._text(delta.text)] if delta.text else []
        if isinstance(delta, gi.ThoughtSummaryDelta):
            text = getattr(delta.content, "text", None)
            if isinstance(text, str) and text:
                self.reasoning_parts.append(text)
                return [("reasoning", text)]
        elif isinstance(delta, gi.ThoughtSignatureDelta):
            if delta.signature:
                self.thoughts[index] = delta.signature
        elif isinstance(delta, gi.ArgumentsDelta):
            slot = self.open_calls.get(index)
            if slot is not None and delta.arguments:
                slot.arguments += delta.arguments
                return [ToolCallDelta(slot.position, None, delta.arguments)]
        return []

    def _stop(self, index: int) -> None:
        self.open_calls.pop(index, None)
        if index in self.thoughts:
            signature = self.thoughts.pop(index)
            if signature:
                self.pending_signature = signature

    def _finish(self) -> None:
        for index in list(self.thoughts):
            self._stop(index)
        if self.pending_signature and self.text_signature is None:
            self.text_signature = self._take_signature()

    def _take_signature(self) -> str | None:
        signature, self.pending_signature = self.pending_signature, None
        return signature

    def _text(self, text: str) -> _Output:
        if not self.text_parts and self.text_signature is None:
            self.text_signature = self._take_signature()
        self.text_parts.append(text)
        return ("text", text)

    def tool_calls(self) -> list[ChatToolCall]:
        return [_tool_call(slot) for slot in self.calls]

    def failure(self) -> tuple[str, str | None] | None:
        """The first recorded error as (code, message), if any."""
        for code, message in self.errors:
            if code or message:
                return (code or "", message)
        return None

    def blocked(self) -> bool:
        """Whether the provider withheld the answer (safety or policy)."""
        failure = self.failure()
        if failure is None:
            return False
        text = f"{failure[0]} {failure[1] or ''}".lower()
        return any(marker in text for marker in _BLOCKED_MARKERS)


def _tool_call(slot: _CallSlot) -> ChatToolCall:
    """Build a tool call from its streamed or complete arguments."""
    parse_error: str | None = None
    if slot.arguments.strip():
        try:
            parsed = json.loads(slot.arguments)
        except json.JSONDecodeError:
            parsed = None
            parse_error = "Tool arguments are not valid JSON."
        if parsed is not None and not isinstance(parsed, dict):
            parse_error = "Tool arguments must be a JSON object."
        arguments = parsed if isinstance(parsed, dict) else {}
        raw_arguments = _json_arguments(arguments) if parse_error is None else slot.arguments
    else:
        arguments = slot.initial or {}
        raw_arguments = _json_arguments(arguments)
    return ChatToolCall(
        call_id=slot.call_id or f"{_GENERATED_CALL_PREFIX}{uuid4().hex[:16]}",
        name=slot.name or "unknown",
        arguments=arguments,
        raw_arguments=raw_arguments,
        parse_error=parse_error,
        extra_content=_signature_extra(slot.signature),
    )


def _signature_extra(signature: str | None) -> dict[str, Any] | None:
    """Store a thought signature the way Google's OpenAI compatibility layer does.

    The API sends the signature as base64 text; it is stored as standard
    base64 so it matches what the ``generate_content`` adapter stored.
    """
    if not signature:
        return None
    raw = _decode_signature(signature)
    encoded = base64.b64encode(raw).decode("ascii") if raw is not None else signature
    return {"google": {"thought_signature": encoded}}


def _decode_signature(value: str) -> bytes | None:
    """Decode standard or URL-safe base64; ``None`` when it is neither."""
    text = value.strip().replace("+", "-").replace("/", "_")
    text += "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text)
    except (binascii.Error, ValueError):
        return None


def _stored_signature(holder: object) -> bytes | None:
    """Read a signature stored by ``_signature_extra``."""
    if not isinstance(holder, dict):
        return None
    extra = holder.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    value = google.get("thought_signature") if isinstance(google, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    return _decode_signature(value)


def _finish_reason(state: _ResponseState, tool_calls: list[ChatToolCall]) -> str:
    if state.status in _LENGTH_STATUSES:
        return "length"
    if state.blocked():
        return "content_filter"
    if tool_calls:
        return "tool_calls"
    return "stop"


def _empty_output_error(
    state: _ResponseState,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
    max_tokens: int | None,
) -> AiProviderError:
    """Classify an interaction with neither text nor a function call."""
    status = state.status or ""
    failure = state.failure()
    reasoning_chars = sum(len(part) for part in state.reasoning_parts)
    if status in _LENGTH_STATUSES:
        reason = "output_limit"
    elif state.blocked():
        reason = "response_blocked"
    elif failure is not None or status in _FAILED_STATUSES:
        reason = "interaction_failed"
    else:
        reason = "empty_completion"
    _log_invalid_response(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=stream,
        request_id=state.response_id,
        started=started,
        reason=reason,
        events=state.event_count if stream else None,
    )
    if reason == "output_limit":
        # Thinking used the whole output budget: not an outage.
        return AiOutputLimitError(reasoning_chars=reasoning_chars, max_tokens=max_tokens)
    code = _clip_error_text(failure[0]) if failure is not None else None
    message = _clip_error_text(failure[1]) if failure is not None else None
    if reason == "response_blocked":
        return AiProviderError(
            f"Gemini withheld the response ({code or status})",
            status_code=200,
            retryable=False,
            provider_request_id=state.response_id,
            provider_error_code=code,
            provider_error_type="content_filter",
            provider_error_message=message or "The response was blocked.",
        )
    if reason == "interaction_failed":
        # A failed interaction (a malformed call, an internal fault) is a
        # glitch a fresh attempt usually does not repeat; a cancelled one or
        # an exhausted budget is not.
        return AiProviderError(
            f"the interaction ended ({status or 'failed'}) without an answer",
            status_code=200,
            retryable=status not in {"cancelled", "budget_exceeded"},
            provider_request_id=state.response_id,
            provider_error_code=code or status or None,
            provider_error_message=message,
        )
    return AiEmptyResponseError(
        finish_reason=status or None,
        reasoning_chars=reasoning_chars,
        status_code=200,
        provider_request_id=state.response_id,
    )


# ----------------------------------------------------------------------
# Request translation
# ----------------------------------------------------------------------


def translate_messages(
    messages: list[dict[str, Any]],
    *,
    model: str,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Translate OpenAI-shaped messages into ``system_instruction`` and ``input`` steps.

    * Leading ``system`` messages become ``system_instruction``. A later
      ``system`` message (the agent's per-step status) becomes user text in
      place, so the earlier steps stay a stable prefix for Gemini's implicit
      cache.
    * ``user`` text and ``data:`` image URLs become a ``user_input`` step of
      ``text`` and ``image`` content.
    * ``assistant`` text becomes a ``model_output`` step and each tool call a
      ``function_call`` step. A stored thought signature becomes a
      ``thought`` step right before the text or call it was kept on. On
      Gemini 3 and later, the first call of a step without one gets Google's
      documented skip value.
    * ``tool`` results become ``function_result`` steps; the images a tool
      returned follow every result of that run in one ``user_input`` step,
      each labelled with its call id, so results are never interleaved with
      other steps.
    * Consecutive user content is merged into one ``user_input`` step; the
      conversation must end on user content or a tool result.
    """
    system_parts: list[str] = []
    steps: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}
    pending_images: list[dict[str, Any]] = []
    needs_signature = _requires_signatures(model)
    seen_turn = False

    def append_user(content: list[dict[str, Any]]) -> None:
        if not content:
            return
        last = steps[-1] if steps else None
        if last is not None and last["type"] == "user_input":
            last["content"].extend(content)
        else:
            steps.append({"type": "user_input", "content": list(content)})

    def flush_images() -> None:
        if pending_images:
            append_user(list(pending_images))
            pending_images.clear()

    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role != "tool":
            flush_images()
        if role == "system":
            text = _content_text(message.get("content"))
            if not text:
                continue
            if seen_turn:
                append_user([{"type": "text", "text": text}])
            else:
                system_parts.append(text)
            continue
        if role == "user":
            seen_turn = True
            append_user(_user_content(message.get("content")))
        elif role == "assistant":
            seen_turn = True
            steps.extend(_assistant_steps(message, call_names, needs_signature=needs_signature))
        elif role == "tool":
            seen_turn = True
            result, images = _tool_steps(message, call_names)
            if result is not None:
                steps.append(result)
            pending_images.extend(images)
    flush_images()
    if not steps:
        raise AiProviderError("empty conversation", retryable=False)
    if steps[-1]["type"] not in {"user_input", "function_result"}:
        raise AiProviderError("assistant prefill is not supported", retryable=False)
    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, steps


def _content_text(content: object) -> str:
    """Flatten a string or text-part list into one string."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    return "\n".join(parts)


def _user_content(content: object) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        return []
    parts: list[dict[str, Any]] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            text = item.get("text")
            if isinstance(text, str) and text:
                parts.append({"type": "text", "text": text})
        elif kind == "image_url":
            image = item.get("image_url")
            url = image.get("url") if isinstance(image, dict) else None
            part = _image_content(url)
            if part is not None:
                parts.append(part)
        elif kind == "image":
            source = item.get("source")
            if isinstance(source, dict) and source.get("type") == "base64":
                part = _base64_image(source.get("media_type"), source.get("data"))
                if part is not None:
                    parts.append(part)
    return parts


def _image_content(url: object) -> dict[str, Any] | None:
    """Convert one ``data:<mime>;base64,...`` URL into ``image`` content."""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    header, separator, payload = url.partition(",")
    if not separator or not payload:
        return None
    metadata = header[len("data:") :]
    if ";base64" not in metadata:
        return None
    return _base64_image(metadata.split(";", 1)[0], payload)


def _base64_image(media_type: object, data: object) -> dict[str, Any] | None:
    if not isinstance(data, str):
        return None
    try:
        raw = base64.b64decode("".join(data.split()), validate=True)
    except (binascii.Error, ValueError):
        return None
    if not raw:
        return None
    mime = media_type if isinstance(media_type, str) and media_type else "application/octet-stream"
    return {"type": "image", "data": raw, "mime_type": mime}


def _assistant_steps(
    message: dict[str, Any],
    call_names: dict[str, str],
    *,
    needs_signature: bool,
) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    text = _content_text(message.get("content"))
    raw_calls = message.get("tool_calls")
    calls = (
        [call for call in raw_calls if isinstance(call, dict)]
        if isinstance(raw_calls, list)
        else []
    )
    if text:
        reply_signature = _stored_signature(message)
        if reply_signature is not None:
            steps.append({"type": "thought", "signature": reply_signature})
        steps.append({"type": "model_output", "content": [{"type": "text", "text": text}]})
    first = True
    for index, call in enumerate(calls):
        function = call.get("function")
        if isinstance(function, dict):
            name = function.get("name")
            arguments = function.get("arguments")
        else:
            name = call.get("name")
            arguments = call.get("arguments")
        if not isinstance(name, str) or not name:
            continue
        raw_id = call.get("id")
        call_id = raw_id if isinstance(raw_id, str) and raw_id else f"call_{index}"
        call_names[call_id] = name
        signature: bytes | str | None = _stored_signature(call)
        if signature is None and first and needs_signature:
            signature = _SKIP_SIGNATURE
        first = False
        if signature is not None:
            steps.append({"type": "thought", "signature": signature})
        steps.append(
            {
                "type": "function_call",
                "id": call_id,
                "name": name,
                "arguments": _parse_arguments(arguments),
            }
        )
    return steps


def _tool_steps(
    message: dict[str, Any],
    call_names: dict[str, str],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return one ``function_result`` step and the images the tool returned."""
    raw_id = message.get("tool_call_id")
    if not isinstance(raw_id, str) or not raw_id:
        return None, []
    name = message.get("name")
    if not isinstance(name, str) or not name:
        name = call_names.get(raw_id, "unknown")
    content = message.get("content")
    images: list[dict[str, Any]] = []
    if isinstance(content, list):
        texts: list[str] = []
        label = re.sub(r"[^A-Za-z0-9_.:-]", "", raw_id)
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                texts.append(item["text"])
            elif item.get("type") == "image_url":
                image = item.get("image_url")
                part = _image_content(image.get("url") if isinstance(image, dict) else None)
                if part is not None:
                    images.append({"type": "text", "text": f'<tool_image call_id="{label}" />'})
                    images.append(part)
        output = "\n\n".join(texts)
    elif isinstance(content, str):
        output = content
    elif content is None:
        output = ""
    else:
        output = str(content)
    result = {"type": "function_result", "call_id": raw_id, "name": name, "result": output}
    return result, images


def translate_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate OpenAI-shaped tool definitions into Interactions ``function`` tools.

    ``parameters`` carries the tool's JSON Schema unchanged, so any schema an
    MCP server or the agent's catalog declares passes through.
    """
    declarations: list[dict[str, Any]] = []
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
        declarations.append(
            {
                "type": "function",
                "name": name,
                "description": description if isinstance(description, str) else "",
                "parameters": (
                    parameters
                    if isinstance(parameters, dict)
                    else {"type": "object", "properties": {}}
                ),
            }
        )
    return declarations


def _parse_arguments(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_arguments(value: object) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return "{}"


def _raw_assistant_message(
    text: str,
    tool_calls: list[ChatToolCall],
    extra_content: dict[str, Any] | None,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        message["tool_calls"] = [
            {
                "id": call.call_id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.raw_arguments},
                **({"extra_content": call.extra_content} if call.extra_content else {}),
            }
            for call in tool_calls
        ]
    if extra_content:
        message["extra_content"] = extra_content
    return message


def _normalize_usage(usage: gi.Usage | None) -> dict[str, int]:
    """Map Interactions ``usage`` onto the repository's OpenAI-shaped keys.

    ``total_input_tokens`` includes the cached tokens; thought tokens are
    output tokens, also reported on their own as ``reasoning_tokens``.
    """
    if usage is None:
        return {}
    prompt = _usage_int(usage.total_input_tokens) + _usage_int(usage.total_tool_use_tokens)
    cached = _usage_int(usage.total_cached_tokens)
    thoughts = _usage_int(usage.total_thought_tokens)
    output = _usage_int(usage.total_output_tokens) + thoughts
    total = _usage_int(usage.total_tokens) or prompt + output
    result = {
        "input_tokens": max(0, prompt - cached),
        "cache_read_input_tokens": cached,
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "total_tokens": total,
        "prompt_cache_hit_tokens": cached,
        "cached_tokens": cached,
    }
    if thoughts > 0:
        result["reasoning_tokens"] = thoughts
    return result


def _usage_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


# ----------------------------------------------------------------------
# Error mapping and logging
# ----------------------------------------------------------------------


def _clip_error_text(value: object, limit: int = _ERROR_MESSAGE_LIMIT) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text[:limit]


def _error_fields(body: object) -> tuple[str | None, str | None, str | None]:
    """Return the ``status``, ``message``, and ``ErrorInfo.reason`` of an error body."""
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None, _clip_error_text(body), None
    reason: str | None = None
    items = error.get("details")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reason = item["reason"]
                break
    return (
        _clip_error_text(error.get("status")),
        _clip_error_text(error.get("message")),
        _clip_error_text(reason),
    )


def _status_error(
    exc: sdk_interactions.APIError,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
) -> AiProviderError:
    """Classify an SDK ``APIError`` that carries an HTTP status.

    The parsed error body replaces message parsing; the body itself is never
    logged. Google reports a bad key as a 400 ``INVALID_ARGUMENT`` with the
    reason ``API_KEY_INVALID``, which is mapped to the ``invalid_api_key``
    code the failure categories know. A redirect (never followed) arrives
    here too, as an ``APIError`` with its 3xx status.
    """
    status_code = exc.status_code if isinstance(exc.status_code, int) else 0
    error_type, error_message, reason = _error_fields(exc.body)
    error_code = "invalid_api_key" if reason == "API_KEY_INVALID" else reason
    context_window = status_code in {400, 413} and any(
        marker in (error_message or "").lower() for marker in _CONTEXT_ERROR_MARKERS
    )
    retryable = status_code in _RETRYABLE_STATUS_CODES
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    retry_after = headers.get("retry-after") if headers is not None else None
    logger.warning(
        "provider request failed provider=gemini operation=%s call_id=%s "
        "model=%s stream=%s status=%d duration_ms=%d error_code=%s "
        "error_type=%s error_message=%r classification=%s retryable=%s",
        operation,
        call_id,
        model or "-",
        stream,
        status_code,
        _elapsed_ms(started),
        error_code or "-",
        error_type or "-",
        error_message or "-",
        "context_window" if context_window else "http_error",
        retryable,
    )
    if context_window:
        return AiContextWindowError(
            f"HTTP {status_code}: context window exceeded",
            status_code=status_code,
            provider_error_code=error_code,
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
        status_code=status_code or None,
        retryable=retryable,
        provider_error_code=error_code,
        provider_error_type=error_type,
        provider_error_message=error_message,
        retry_after_seconds=retry_after_seconds(retry_after),
    )


def _connection_error(
    exc: httpx2.HTTPError | None,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
    detail: str | None = None,
) -> AiProviderError:
    """Map a transport failure, or an expired deadline, to a domain error.

    The httpx2 class name (``ReadTimeout``, ``ConnectError``) is the error
    type. A timeout, network error, or protocol error is retryable; any other
    cause (an invalid URL, an unsupported protocol) is not.
    """
    if exc is None:
        error_name = "TimeoutError"
        message = _clip_error_text(detail)
        timeout = True
        retryable = True
    else:
        error_name = type(exc).__name__
        message = _clip_error_text(str(exc)) or _clip_error_text(detail)
        timeout = isinstance(exc, httpx2.TimeoutException)
        retryable = isinstance(exc, _RETRYABLE_TRANSPORT_ERRORS)
    logger.warning(
        "provider request failed provider=gemini operation=%s call_id=%s "
        "model=%s stream=%s status=network_error duration_ms=%d "
        "error_type=%s error_message=%r classification=%s retryable=%s",
        operation,
        call_id,
        model or "-",
        stream,
        _elapsed_ms(started),
        error_name,
        message or "-",
        "timeout" if timeout else "network_error",
        retryable,
    )
    return AiProviderError(
        f"network error ({error_name}): {message or 'no detail'}",
        retryable=retryable,
        provider_error_type=error_name,
        provider_error_message=message,
    )


def _sdk_failure(
    exc: BaseException,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
    state: _ResponseState | None,
) -> AiProviderError:
    """Translate an error the SDK raised while sending a request or reading a stream."""
    if isinstance(exc, sdk_interactions.APIConnectionError):
        # The SDK wraps the httpx2 transport error it ran into; a client-side
        # timeout is its ``APITimeoutError`` around an httpx2 timeout.
        cause = exc.__cause__
        return _connection_error(
            cause if isinstance(cause, httpx2.HTTPError) else None,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=stream,
            started=started,
            detail=exc.message,
        )
    if isinstance(exc, sdk_interactions.APIError) and not isinstance(
        exc, sdk_interactions.APIResponseValidationError
    ):
        return _status_error(
            exc, operation=operation, call_id=call_id, model=model, stream=stream, started=started
        )
    if isinstance(exc, httpx2.HTTPError):
        return _connection_error(
            exc, operation=operation, call_id=call_id, model=model, stream=stream, started=started
        )
    if isinstance(exc, TimeoutError):
        return _connection_error(
            None,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=stream,
            started=started,
            detail=(
                "stream made no progress within the timeout"
                if stream
                else "total request deadline exceeded"
            ),
        )
    # A body or event the SDK could not parse. The exception text can quote
    # it, so it is neither logged nor chained.
    request_id = state.response_id if state is not None else None
    _log_invalid_response(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=stream,
        request_id=request_id,
        started=started,
        reason="malformed_stream" if stream else "malformed_response",
        events=state.event_count if state is not None and stream else None,
    )
    if stream:
        return AiProviderError("malformed stream", retryable=True, provider_request_id=request_id)
    return AiProviderError("malformed completion response", status_code=200, retryable=True)


def _event_error(
    event: gi.ErrorEvent,
    *,
    operation: str,
    call_id: str,
    model: str,
    started: float,
    state: _ResponseState,
) -> AiProviderError:
    """Map an ``error`` event inside a stream onto a domain error."""
    error = event.error
    code = _clip_error_text(error.code if error is not None else None)
    message = _clip_error_text(error.message if error is not None else None)
    lowered = (message or "").lower()
    context_window = any(marker in lowered for marker in _CONTEXT_ERROR_MARKERS)
    retryable = (code or "").lower() not in _PERMANENT_EVENT_CODES and not context_window
    logger.warning(
        "provider stream error provider=gemini operation=%s call_id=%s model=%s "
        "duration_ms=%d request_id=%s events=%d error_code=%s error_message=%r retryable=%s",
        operation,
        call_id,
        model or "-",
        _elapsed_ms(started),
        state.response_id or "-",
        state.event_count,
        code or "-",
        message or "-",
        retryable,
    )
    if context_window:
        return AiContextWindowError(
            "stream error: context window exceeded",
            status_code=200,
            provider_error_code=code,
            provider_error_message=message,
        )
    return AiProviderError(
        f"stream error ({code or 'unknown'}): {message or 'no detail'}",
        status_code=200,
        retryable=retryable,
        provider_request_id=state.response_id,
        provider_error_code=code,
        provider_error_type="stream_error",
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
        "provider request started provider=gemini operation=%s call_id=%s "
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
        "provider request completed provider=gemini operation=%s call_id=%s "
        "model=%s stream=%s duration_ms=%d request_id=%s finish_reason=%s "
        "response_model=%s text_chars=%d tool_calls=%d tool_names=%s chunks=%s "
        "first_chunk_ms=%s prompt_tokens=%d completion_tokens=%d total_tokens=%d "
        "cached_tokens=%d",
        operation,
        call_id,
        model or "-",
        stream,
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
    )


def _log_invalid_response(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    request_id: str | None,
    started: float,
    reason: str,
    events: int | None = None,
) -> None:
    logger.warning(
        "provider response invalid provider=gemini operation=%s call_id=%s "
        "model=%s stream=%s duration_ms=%d request_id=%s events=%s reason=%s",
        operation,
        call_id,
        model or "-",
        stream,
        _elapsed_ms(started),
        request_id or "-",
        events if events is not None else "-",
        reason,
    )


def _call_id() -> str:
    return uuid4().hex[:12]


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


__all__ = [
    "DEFAULT_GEMINI_BASE_URL",
    "GeminiClient",
    "clear_sdk_environment",
    "translate_messages",
    "translate_tools",
]
