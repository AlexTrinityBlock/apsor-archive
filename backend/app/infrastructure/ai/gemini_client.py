"""Gemini API client built on the official ``google-genai`` SDK.

This adapter implements both surfaces the application consumes: the knowledge
slice's small text/JSON protocol and the agent slice's message-list chat
protocol. Every request goes through ``client.aio.models.generate_content`` or
``generate_content_stream`` of the official SDK
(https://github.com/googleapis/python-genai); the SDK owns request building,
the streamed-response parsing, typed results, and error types. This module
only translates the application's OpenAI-shaped messages into Gemini
``contents``, maps the SDK's typed results and exceptions onto the domain
errors that drive the account's backup endpoint, and logs bounded metadata.

* A fresh SDK client, on a fresh ``httpx2.AsyncClient`` that never follows a
  redirect, is opened and closed for every call, so the adapter stays
  stateless between calls.
* The SDK's own retries are off (``HttpRetryOptions(attempts=1)``): an
  account's chat slot has an explicit backup endpoint, and
  ``FallbackTextGenerator`` must switch to it immediately.
* Reasoning effort becomes ``thinking_config``: a ``thinking_level`` on Gemini
  3 and later, a ``thinking_budget`` on Gemini 2.5
  (https://aistudio.google.com/docs/thinking?generate-content=true).
* Gemini returns an opaque ``thought_signature`` with function calls (and on
  the last part of a reply that thought). Gemini 3 and later reject the next
  request unless the first function call of each step in the current turn
  carries it back
  (https://aistudio.google.com/docs/thought-signatures?generate-content=true).
  The signature is kept on the tool call (and on the reply) as
  ``extra_content = {"google": {"thought_signature": "<base64>"}}``, the shape
  Google's OpenAI compatibility layer uses, so the agent stores it with the
  transcript and the next request turns it back into the part's signature.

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
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.infrastructure.ai.http_deadline import non_stream_deadline, retry_after_seconds
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatToolCall,
    TextDeltaCallback,
)
from app.module.knowledge.domain.effort_preset_domain import GEMINI_25_BUDGETS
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
# The API version the SDK targets by default; thinking, thought signatures, and
# ``parameters_json_schema`` are served there.
_DEFAULT_API_VERSION = "v1beta"

# One attempt: the SDK's retries are off (``HttpRetryOptions.attempts``). An
# explicit ``retry_options`` also turns off the SDK's implicit transport retry.
_SDK_RETRY_OPTIONS = types.HttpRetryOptions(attempts=1)

_ERROR_MESSAGE_LIMIT = 300
_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
# Transport failures worth retrying, as httpx2 classifies them. The SDK runs on
# the ``httpx2.AsyncClient`` this module hands it and re-raises them unchanged.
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

# Finish reasons that mean the provider withheld the answer.
_BLOCKED_FINISH_REASONS = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
        "MODEL_ARMOR",
    }
)
# Finish reasons where the model failed to produce a usable call: a glitch a
# fresh attempt usually does not repeat.
_RETRYABLE_FINISH_REASONS = frozenset(
    {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "MALFORMED_RESPONSE", "OTHER"}
)

# Prefix of a call id this adapter generates when Gemini returns none. Such an
# id is never sent back to Gemini as a ``FunctionCall.id``.
_GENERATED_CALL_PREFIX = "call_gm_"

# Gemini's documented placeholder for a function call the API did not
# generate (a conversation another endpoint answered, or a backup switch in
# the middle of a turn). It skips the signature check on Gemini 3 and later;
# Google calls it a last resort, so it is sent only where no real signature
# exists. The SDK serializes ``bytes`` with URL-safe base64, so these bytes
# reach the wire as exactly this string.
_SKIP_SIGNATURE_TEXT = "skip_thought_signature_validator"
_SKIP_SIGNATURE = base64.urlsafe_b64decode(_SKIP_SIGNATURE_TEXT)

# (endpoint host, model) pairs that rejected the output cap or the thinking
# configuration with a 400. A retry without it follows, and later calls in this
# process omit it. Module level because clients are rebuilt for every run.
_CAP_UNSUPPORTED: set[tuple[str, str]] = set()
_THINKING_UNSUPPORTED: set[tuple[str, str]] = set()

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


def _uses_thinking_budget(model: str) -> bool:
    """Gemini 2.5 and older take a token budget; later models take a level."""
    return re.match(r"gemini-(?:1|2)[.-]", _model_id(model)) is not None


def _requires_signatures(model: str) -> bool:
    """Gemini 3 and later reject a current-turn function call without one."""
    name = _model_id(model)
    return name.startswith("gemini-") and not _uses_thinking_budget(name)


_THINKING_LEVELS = frozenset(types.ThinkingLevel.__members__)


def _thinking_config(
    model: str,
    effort: str | None,
    *,
    include_thoughts: bool,
) -> types.ThinkingConfig | None:
    """Map the endpoint's effort onto ``thinking_config``; ``None`` omits it.

    Gemini 3 and later take ``thinking_level`` (minimal, low, medium, high,
    xhigh, depending on the model); Gemini 2.5 takes ``thinking_budget``, and
    the preset effort names map onto ``GEMINI_25_BUDGETS``. A whole number is
    sent as a raw budget on either family. Any other value is not
    expressible and is omitted with a warning, so the provider default
    applies.
    """
    level: types.ThinkingLevel | None = None
    budget: int | None = None
    value = (effort or "").strip().lower()
    if value:
        if re.fullmatch(r"-?\d+", value):
            budget = int(value)
        elif _uses_thinking_budget(model):
            budget = GEMINI_25_BUDGETS.get(value)
        elif value != "thinking_level_unspecified" and value.upper() in _THINKING_LEVELS:
            level = types.ThinkingLevel[value.upper()]
        if level is None and budget is None:
            logger.warning(
                "reasoning effort is not expressible for this model; omitting it "
                "provider=gemini model=%s effort=%s",
                model or "-",
                value[:32],
            )
    if level is None and budget is None and not include_thoughts:
        return None
    return types.ThinkingConfig(
        include_thoughts=True if include_thoughts else None,
        thinking_level=level,
        thinking_budget=budget,
    )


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
        # Free-text effort from the endpoint; empty omits ``thinking_config``.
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
        option. ``vertexai=False`` and the explicit ``api_key`` keep the SDK
        from switching to another mode or credential from the environment;
        ``timeout`` is in milliseconds.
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

    def _config(
        self,
        *,
        model: str,
        system_instruction: str | None,
        max_tokens: int | None,
        effort: str | None,
        include_thoughts: bool,
        json_mode: bool = False,
        tools: list[types.Tool] | None = None,
    ) -> types.GenerateContentConfig:
        key = self._cap_key(model)
        options: dict[str, Any] = {}
        if system_instruction:
            options["system_instruction"] = system_instruction
        if max_tokens and key not in _CAP_UNSUPPORTED:
            options["max_output_tokens"] = max_tokens
        if key not in _THINKING_UNSUPPORTED:
            thinking = _thinking_config(model, effort, include_thoughts=include_thoughts)
            if thinking is not None:
                options["thinking_config"] = thinking
        if json_mode:
            options["response_mime_type"] = "application/json"
        if tools:
            options["tools"] = tools
            # Tools are declarations the agent runs itself; the SDK's
            # automatic function calling applies only to Python callables.
            options["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(
                disable=True
            )
        return types.GenerateContentConfig(**options)

    def _retry_config(
        self,
        config: types.GenerateContentConfig,
        exc: AiProviderError,
        model: str,
    ) -> types.GenerateContentConfig | None:
        """Return the config to resend after a 400, or ``None`` to fail.

        A 400 naming the output cap is resent without it; one naming thinking
        is resent without ``thinking_config``. Each is remembered for this
        endpoint and model, and each can be removed only once.
        """
        if isinstance(exc, AiContextWindowError) or exc.status_code != 400:
            return None
        message = (exc.provider_error_message or str(exc)).lower()
        key = self._cap_key(model)
        if config.max_output_tokens is not None and (
            "max_output_tokens" in message or "maxoutputtokens" in message
        ):
            _CAP_UNSUPPORTED.add(key)
            logger.warning(
                "provider rejected max_output_tokens; retrying without it "
                "provider=gemini model=%s status=400",
                model or "-",
            )
            return config.model_copy(update={"max_output_tokens": None})
        if config.thinking_config is not None and "thinking" in message:
            _THINKING_UNSUPPORTED.add(key)
            logger.warning(
                "provider rejected thinking_config; retrying without it "
                "provider=gemini model=%s status=400",
                model or "-",
            )
            return config.model_copy(update={"thinking_config": None})
        return None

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
        max_tokens: int = 16,
    ) -> AiCompletion:
        """Run one tiny non-streaming generation to validate a connection.

        Thinking counts against the cap, so a 16-token probe may stop at the
        limit before any text: the endpoint, key, model, and effort have all
        answered, which is what the probe checks.
        """
        return await self._complete_textual(
            system_prompt="You are a connection test.",
            user_prompt="Reply with the single word OK.",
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
        config = self._config(
            model=request_model,
            system_instruction=system_prompt if system_prompt.strip() else None,
            max_tokens=max_tokens or self.max_tokens,
            effort=effort,
            include_thoughts=False,
            json_mode=json_mode,
        )
        parts = [types.Part(text=user_prompt)]
        if image is not None:
            data, mime_type = image
            parts.append(types.Part(inline_data=types.Blob(mime_type=mime_type, data=data)))
        contents = [types.Content(role="user", parts=parts)]
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            messages=1,
            tools=0,
            max_tokens=config.max_output_tokens,
            effort=effort,
            timeout_seconds=self.timeout_seconds,
        )
        response, config = await self._generate(
            request_model,
            contents,
            config,
            operation=operation,
            call_id=call_id,
            started=started,
        )
        state = _ResponseState()
        state.consume(response, started)
        _raise_for_blocked_prompt(state, operation, call_id, request_model, started)
        text = "".join(state.text_parts)
        if not text.strip():
            if allow_truncated and state.finish_reason == "MAX_TOKENS":
                text = ""
            else:
                raise _empty_output_error(
                    state,
                    operation=operation,
                    call_id=call_id,
                    model=request_model,
                    stream=False,
                    started=started,
                    max_tokens=config.max_output_tokens,
                )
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
        usage = _normalize_usage(state.usage)
        result = AiCompletion(
            text=text.strip(),
            model=str(state.model or request_model),
            usage=usage,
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

    async def _generate(
        self,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
        *,
        operation: str,
        call_id: str,
        started: float,
    ) -> tuple[types.GenerateContentResponse, types.GenerateContentConfig]:
        """Send one non-streaming ``generate_content`` within the total deadline.

        The per-request ``timeout`` bounds a silent connection; the
        ``asyncio.timeout`` bounds an endpoint that keeps a request alive
        without answering (see ``http_deadline.py``). A 400 naming the cap or
        the thinking configuration is resent once without it.
        """
        while True:
            try:
                return (
                    await self._generate_once(
                        model,
                        contents,
                        config,
                        operation=operation,
                        call_id=call_id,
                        started=started,
                    ),
                    config,
                )
            except AiProviderError as exc:
                retry = self._retry_config(config, exc, model)
                if retry is None:
                    raise
                config = retry

    async def _generate_once(
        self,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
        *,
        operation: str,
        call_id: str,
        started: float,
    ) -> types.GenerateContentResponse:
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                _http_client() as http,
            ):
                client = self._sdk_client(http)
                response = await client.aio.models.generate_content(
                    model=model, contents=contents, config=config
                )
        except genai_errors.APIError as exc:
            raise _status_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
            ) from None
        except httpx2.HTTPError as exc:
            raise _connection_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
            ) from exc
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
        except ValueError:
            # A 2xx body the SDK could not parse. The exception text can
            # quote the body: neither logged nor chained.
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                request_id=None,
                started=started,
                reason="malformed_response",
            )
            raise AiProviderError("malformed completion response", retryable=True) from None
        if not isinstance(response, types.GenerateContentResponse):
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                request_id=None,
                started=started,
                reason="malformed_response",
            )
            raise AiProviderError("malformed completion response", status_code=200, retryable=True)
        return response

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
        on_text_delta: TextDeltaCallback | None = None,
        on_reasoning_delta: TextDeltaCallback | None = None,
    ) -> ChatResult:
        """Run one chat completion, optionally streaming text and thought deltas."""
        request_model = model or self.model_name
        system_instruction, contents = translate_messages(messages, model=request_model)
        translated_tools = translate_tools(tools)
        config = self._config(
            model=request_model,
            system_instruction=system_instruction,
            max_tokens=self.chat_max_tokens or None,
            effort=self._effective_effort(None),
            include_thoughts=True,
            tools=translated_tools,
        )
        should_stream = stream or on_text_delta is not None or on_reasoning_delta is not None
        # A 400 arrives before any output, so a retry cannot duplicate
        # visible text. Each recovery runs at most once.
        while True:
            try:
                if should_stream:
                    return await self._stream_chat(
                        request_model,
                        contents,
                        config,
                        tool_count=len(translated_tools),
                        on_text_delta=on_text_delta,
                        on_reasoning_delta=on_reasoning_delta,
                    )
                return await self._chat_once(
                    request_model, contents, config, tool_count=len(translated_tools)
                )
            except AiProviderError as exc:
                retry = self._retry_config(config, exc, request_model)
                if retry is None:
                    raise
                config = retry

    async def _chat_once(
        self,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
        *,
        tool_count: int,
    ) -> ChatResult:
        operation = "chat"
        call_id = _call_id()
        started = time.monotonic()
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=model,
            stream=False,
            messages=len(contents),
            tools=tool_count,
            max_tokens=config.max_output_tokens,
            effort=self._effective_effort(None),
            timeout_seconds=self.timeout_seconds,
        )
        response = await self._generate_once(
            model, contents, config, operation=operation, call_id=call_id, started=started
        )
        state = _ResponseState()
        state.consume(response, started)
        return self._chat_result(
            state,
            config=config,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=False,
            started=started,
        )

    async def _stream_chat(
        self,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
        *,
        tool_count: int,
        on_text_delta: TextDeltaCallback | None,
        on_reasoning_delta: TextDeltaCallback | None,
    ) -> ChatResult:
        """Stream one chat turn through ``generate_content_stream``.

        Each streamed ``GenerateContentResponse`` carries whole parts (text,
        thought summaries, complete function calls). Only the SDK's own work
        (opening the stream and reading the next chunk) is translated into
        provider errors; an exception raised by a delta callback propagates
        unchanged. A chunk must arrive within ``timeout_seconds`` of the last
        one, so a stalled stream fails over.
        """
        operation = "chat"
        call_id = _call_id()
        started = time.monotonic()
        state = _ResponseState()
        idle_limit = max(1.0, float(self.timeout_seconds))
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=model,
            stream=True,
            messages=len(contents),
            tools=tool_count,
            max_tokens=config.max_output_tokens,
            effort=self._effective_effort(None),
            timeout_seconds=self.timeout_seconds,
        )

        def failure(exc: BaseException) -> AiProviderError:
            return _stream_failure(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                started=started,
                state=state,
            )

        async with _http_client() as http:
            client = self._sdk_client(http)
            try:
                async with asyncio.timeout(idle_limit):
                    stream = await client.aio.models.generate_content_stream(
                        model=model, contents=contents, config=config
                    )
            except _SDK_STREAM_ERRORS as exc:
                raise failure(exc) from None
            chunks: AsyncIterator[types.GenerateContentResponse] = aiter(stream)
            try:
                while True:
                    try:
                        async with asyncio.timeout(idle_limit):
                            chunk = await anext(chunks)
                    except StopAsyncIteration:
                        break
                    except _SDK_STREAM_ERRORS as exc:
                        raise failure(exc) from None
                    text, thinking = state.consume(chunk, started)
                    # Callbacks run outside the translation above: their own
                    # exceptions reach the agent unchanged.
                    if text and on_text_delta is not None:
                        await on_text_delta(text)
                    if thinking and on_reasoning_delta is not None:
                        await on_reasoning_delta(thinking)
            finally:
                close = getattr(chunks, "aclose", None)
                if close is not None:
                    await close()

        _raise_for_blocked_prompt(state, operation, call_id, model, started, stream=True)
        if state.finish_reason is None:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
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
            state,
            config=config,
            operation=operation,
            call_id=call_id,
            model=model,
            stream=True,
            started=started,
        )

    def _chat_result(
        self,
        state: "_ResponseState",
        *,
        config: types.GenerateContentConfig,
        operation: str,
        call_id: str,
        model: str,
        stream: bool,
        started: float,
    ) -> ChatResult:
        """Turn a finished response into a ``ChatResult`` or a domain error."""
        _raise_for_blocked_prompt(state, operation, call_id, model, started, stream=stream)
        text = "".join(state.text_parts)
        reasoning = "".join(state.reasoning_parts)
        tool_calls = state.tool_calls
        if not text.strip() and not tool_calls:
            raise _empty_output_error(
                state,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                started=started,
                max_tokens=config.max_output_tokens,
            )
        finish_reason = _finish_reason(state.finish_reason, tool_calls)
        extra_content = _signature_extra(state.text_signature) if not tool_calls else None
        result = ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            model=str(state.model or model),
            usage=_normalize_usage(state.usage),
            raw_assistant_message=_raw_assistant_message(text, tool_calls, extra_content),
            reasoning=reasoning,
            extra_content=extra_content,
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=model,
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


# What the SDK raises while it opens or reads a stream: its API errors, the
# httpx2 transport errors of the client it runs on, the ``ValueError`` of a
# chunk it cannot parse, and the ``TimeoutError`` of the idle deadline.
_SDK_STREAM_ERRORS = (TimeoutError, genai_errors.APIError, httpx2.HTTPError, ValueError)


class _ResponseState:
    """The result collected from one response or a stream of chunks."""

    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.tool_calls: list[ChatToolCall] = []
        self.text_signature: bytes | None = None
        self.usage: types.GenerateContentResponseUsageMetadata | None = None
        self.finish_reason: str | None = None
        self.block_reason: str | None = None
        self.model: str | None = None
        self.response_id: str | None = None
        self.event_count = 0
        self.first_chunk_ms: int | None = None

    def consume(self, response: types.GenerateContentResponse, started: float) -> tuple[str, str]:
        """Apply one response (or streamed chunk); return the text and thought it adds."""
        self.event_count += 1
        if self.first_chunk_ms is None:
            self.first_chunk_ms = _elapsed_ms(started)
        if response.model_version:
            self.model = response.model_version
        if response.response_id:
            self.response_id = response.response_id
        if response.usage_metadata is not None:
            # Streamed counts are cumulative: the latest replaces the earlier.
            self.usage = response.usage_metadata
        feedback = response.prompt_feedback
        if feedback is not None and feedback.block_reason is not None:
            self.block_reason = _enum_name(feedback.block_reason)
        candidates = response.candidates or []
        if not candidates:
            return "", ""
        candidate = candidates[0]
        if candidate.finish_reason is not None:
            self.finish_reason = _enum_name(candidate.finish_reason)
        content = candidate.content
        parts = content.parts if content is not None and content.parts else []
        text_added: list[str] = []
        thought_added: list[str] = []
        for part in parts:
            if part.function_call is not None:
                self.tool_calls.append(
                    _tool_call(part.function_call, part.thought_signature, len(self.tool_calls))
                )
                continue
            if part.thought_signature:
                # The signature of a reply without function calls (it may come
                # on a part whose text is empty); the last one wins.
                self.text_signature = part.thought_signature
            if not part.text:
                continue
            if part.thought:
                self.reasoning_parts.append(part.text)
                thought_added.append(part.text)
            else:
                self.text_parts.append(part.text)
                text_added.append(part.text)
        return "".join(text_added), "".join(thought_added)


def _enum_name(value: object) -> str:
    """Return an SDK enum's name (``"STOP"``), or the raw string."""
    name = getattr(value, "value", value)
    return str(name)


def _tool_call(
    function_call: types.FunctionCall,
    signature: bytes | None,
    index: int,
) -> ChatToolCall:
    raw_args = function_call.args
    arguments = dict(raw_args) if isinstance(raw_args, dict) else {}
    parse_error = (
        None
        if raw_args is None or isinstance(raw_args, dict)
        else "Tool arguments must be a JSON object."
    )
    call_id = function_call.id or f"{_GENERATED_CALL_PREFIX}{uuid4().hex[:16]}"
    return ChatToolCall(
        call_id=call_id,
        name=function_call.name or "unknown",
        arguments=arguments,
        raw_arguments=_json_arguments(arguments),
        parse_error=parse_error,
        extra_content=_signature_extra(signature),
    )


def _signature_extra(signature: bytes | None) -> dict[str, Any] | None:
    """Store a thought signature the way Google's OpenAI compatibility layer does."""
    if not signature:
        return None
    encoded = base64.b64encode(signature).decode("ascii")
    return {"google": {"thought_signature": encoded}}


def _stored_signature(holder: object) -> bytes | None:
    """Read a signature stored by ``_signature_extra`` (standard or URL-safe base64)."""
    if not isinstance(holder, dict):
        return None
    extra = holder.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    value = google.get("thought_signature") if isinstance(google, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("+", "-").replace("/", "_")
    text += "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text)
    except (binascii.Error, ValueError):
        return None


def _finish_reason(finish: str | None, tool_calls: list[ChatToolCall]) -> str:
    if tool_calls and finish in {None, "STOP"}:
        return "tool_calls"
    if finish == "MAX_TOKENS":
        return "length"
    if finish in _BLOCKED_FINISH_REASONS:
        return "content_filter"
    if tool_calls:
        return "tool_calls"
    return "stop"


def _raise_for_blocked_prompt(
    state: _ResponseState,
    operation: str,
    call_id: str,
    model: str,
    started: float,
    *,
    stream: bool = False,
) -> None:
    """A prompt Gemini refused to answer is a clear, non-retryable failure."""
    if state.block_reason is None or state.text_parts or state.tool_calls:
        return
    _log_invalid_response(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=stream,
        request_id=state.response_id,
        started=started,
        reason="prompt_blocked",
    )
    raise AiProviderError(
        f"Gemini blocked the prompt ({state.block_reason})",
        status_code=200,
        retryable=False,
        provider_request_id=state.response_id,
        provider_error_code=state.block_reason,
        provider_error_type="prompt_blocked",
        provider_error_message=f"The prompt was blocked: {state.block_reason}.",
    )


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
    """Classify a response with neither text nor a function call."""
    finish = state.finish_reason
    reasoning_chars = sum(len(part) for part in state.reasoning_parts)
    if finish == "MAX_TOKENS":
        reason = "output_limit"
    elif finish in _BLOCKED_FINISH_REASONS:
        reason = "response_blocked"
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
    if finish == "MAX_TOKENS":
        # Thinking used the whole output budget: not an outage.
        return AiOutputLimitError(reasoning_chars=reasoning_chars, max_tokens=max_tokens)
    if finish in _BLOCKED_FINISH_REASONS:
        return AiProviderError(
            f"Gemini withheld the response ({finish})",
            status_code=200,
            retryable=False,
            provider_request_id=state.response_id,
            provider_error_code=finish,
            provider_error_type="content_filter",
            provider_error_message=f"The response was blocked: {finish}.",
        )
    if finish in _RETRYABLE_FINISH_REASONS:
        return AiProviderError(
            f"the model finished ({finish}) without a usable answer",
            status_code=200,
            retryable=True,
            provider_request_id=state.response_id,
            provider_error_code=finish,
        )
    if finish is not None and finish not in {"STOP", "FINISH_REASON_UNSPECIFIED"}:
        return AiProviderError(
            f"the model finished ({finish}) without an answer",
            status_code=200,
            retryable=False,
            provider_request_id=state.response_id,
            provider_error_code=finish,
        )
    return AiEmptyResponseError(
        finish_reason=finish.lower() if finish else None,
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
) -> tuple[str | None, list[types.Content]]:
    """Translate OpenAI-shaped messages into ``system_instruction`` and ``contents``.

    * Leading ``system`` messages become ``system_instruction``. A later
      ``system`` message (the agent's per-step status) becomes a user text
      part in place, so the earlier contents stay a stable prefix for
      Gemini's implicit cache.
    * ``user`` text and ``data:`` image URLs become text and ``inline_data``
      parts.
    * ``assistant`` text and ``tool_calls`` become a ``model`` turn of text
      and ``function_call`` parts, each call with its stored thought
      signature. On Gemini 3 and later, the first call of a step without one
      gets Google's documented skip value.
    * ``tool`` results become ``function_response`` parts of a user turn; the
      images a tool returned follow every response of that run, each labelled
      with its call id, so responses are never interleaved with other parts.
    * Consecutive turns of one role are merged; the conversation must end on
      a user turn.
    """
    system_parts: list[str] = []
    contents: list[types.Content] = []
    call_names: dict[str, str] = {}
    pending_images: list[types.Part] = []
    needs_signature = _requires_signatures(model)
    seen_turn = False

    def append(role: str, parts: list[types.Part]) -> None:
        if not parts:
            return
        last = contents[-1] if contents else None
        if last is not None and last.role == role and last.parts is not None:
            last.parts.extend(parts)
        else:
            contents.append(types.Content(role=role, parts=list(parts)))

    def flush_images() -> None:
        if pending_images:
            append("user", list(pending_images))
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
                append("user", [types.Part(text=text)])
            else:
                system_parts.append(text)
            continue
        if role == "user":
            seen_turn = True
            append("user", _user_parts(message.get("content")))
        elif role == "assistant":
            seen_turn = True
            append(
                "model",
                _assistant_parts(message, call_names, needs_signature=needs_signature),
            )
        elif role == "tool":
            seen_turn = True
            response, images = _tool_parts(message, call_names)
            if response is not None:
                append("user", [response])
            pending_images.extend(images)
    flush_images()
    if not contents:
        raise AiProviderError("empty conversation", retryable=False)
    if contents[-1].role == "model":
        raise AiProviderError("assistant prefill is not supported", retryable=False)
    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, contents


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


def _user_parts(content: object) -> list[types.Part]:
    if isinstance(content, str):
        return [types.Part(text=content)] if content else []
    if not isinstance(content, list):
        return []
    parts: list[types.Part] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            text = item.get("text")
            if isinstance(text, str) and text:
                parts.append(types.Part(text=text))
        elif kind == "image_url":
            image = item.get("image_url")
            url = image.get("url") if isinstance(image, dict) else None
            part = _image_part(url)
            if part is not None:
                parts.append(part)
        elif kind == "image":
            source = item.get("source")
            if isinstance(source, dict) and source.get("type") == "base64":
                part = _base64_image_part(source.get("media_type"), source.get("data"))
                if part is not None:
                    parts.append(part)
    return parts


def _image_part(url: object) -> types.Part | None:
    """Convert one ``data:<mime>;base64,...`` URL into an ``inline_data`` part."""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    header, separator, payload = url.partition(",")
    if not separator or not payload:
        return None
    metadata = header[len("data:") :]
    if ";base64" not in metadata:
        return None
    return _base64_image_part(metadata.split(";", 1)[0], payload)


def _base64_image_part(media_type: object, data: object) -> types.Part | None:
    if not isinstance(data, str):
        return None
    try:
        raw = base64.b64decode("".join(data.split()), validate=True)
    except (binascii.Error, ValueError):
        return None
    if not raw:
        return None
    mime = media_type if isinstance(media_type, str) and media_type else "application/octet-stream"
    return types.Part(inline_data=types.Blob(mime_type=mime, data=raw))


def _assistant_parts(
    message: dict[str, Any],
    call_names: dict[str, str],
    *,
    needs_signature: bool,
) -> list[types.Part]:
    parts: list[types.Part] = []
    text = _content_text(message.get("content"))
    raw_calls = message.get("tool_calls")
    calls = (
        [call for call in raw_calls if isinstance(call, dict)]
        if isinstance(raw_calls, list)
        else []
    )
    if text:
        # Without calls, the reply's own signature goes back on its last part.
        signature = _stored_signature(message) if not calls else None
        parts.append(types.Part(text=text, thought_signature=signature))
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
        signature = _stored_signature(call)
        if signature is None and first and needs_signature:
            signature = _SKIP_SIGNATURE
        first = False
        parts.append(
            types.Part(
                function_call=types.FunctionCall(
                    id=None if call_id.startswith(_GENERATED_CALL_PREFIX) else call_id,
                    name=name,
                    args=_parse_arguments(arguments),
                ),
                thought_signature=signature,
            )
        )
    return parts


def _tool_parts(
    message: dict[str, Any],
    call_names: dict[str, str],
) -> tuple[types.Part | None, list[types.Part]]:
    """Return one ``function_response`` part and the images the tool returned."""
    raw_id = message.get("tool_call_id")
    if not isinstance(raw_id, str) or not raw_id:
        return None, []
    name = message.get("name")
    if not isinstance(name, str) or not name:
        name = call_names.get(raw_id, "unknown")
    content = message.get("content")
    images: list[types.Part] = []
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
                part = _image_part(image.get("url") if isinstance(image, dict) else None)
                if part is not None:
                    images.append(types.Part(text=f'<tool_image call_id="{label}" />'))
                    images.append(part)
        output = "\n\n".join(texts)
    elif isinstance(content, str):
        output = content
    elif content is None:
        output = ""
    else:
        output = str(content)
    response = types.Part(
        function_response=types.FunctionResponse(
            id=None if raw_id.startswith(_GENERATED_CALL_PREFIX) else raw_id,
            name=name,
            response={"output": output},
        )
    )
    return response, images


def translate_tools(tools: list[dict[str, Any]]) -> list[types.Tool]:
    """Translate OpenAI-shaped tool definitions into function declarations.

    ``parameters_json_schema`` carries the tool's JSON Schema unchanged, so
    any schema an MCP server or the agent's catalog declares passes through.
    """
    declarations: list[types.FunctionDeclaration] = []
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
            types.FunctionDeclaration(
                name=name,
                description=description if isinstance(description, str) else "",
                parameters_json_schema=(
                    parameters
                    if isinstance(parameters, dict)
                    else {"type": "object", "properties": {}}
                ),
            )
        )
    if not declarations:
        return []
    return [types.Tool(function_declarations=declarations)]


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


def _normalize_usage(usage: types.GenerateContentResponseUsageMetadata | None) -> dict[str, int]:
    """Map Gemini's usage metadata onto the repository's OpenAI-shaped keys.

    ``prompt_token_count`` includes the cached tokens; thinking tokens are
    output tokens, also reported on their own as ``reasoning_tokens``.
    """
    if usage is None:
        return {}
    prompt = _usage_int(usage.prompt_token_count) + _usage_int(usage.tool_use_prompt_token_count)
    cached = _usage_int(usage.cached_content_token_count)
    thoughts = _usage_int(usage.thoughts_token_count)
    output = _usage_int(usage.candidates_token_count) + thoughts
    total = _usage_int(usage.total_token_count) or prompt + output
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


def _error_reason(details: object) -> str | None:
    """Return the ``ErrorInfo.reason`` of a Google API error body, if any."""
    error = details.get("error") if isinstance(details, dict) else None
    items = error.get("details") if isinstance(error, dict) else None
    if not isinstance(items, list):
        return None
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("reason"), str):
            return item["reason"]
    return None


def _status_error(
    exc: genai_errors.APIError,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
) -> AiProviderError:
    """Classify an SDK ``APIError`` (``ClientError`` 4xx, ``ServerError`` 5xx).

    The typed ``code``, ``status``, and ``message`` fields replace body
    parsing; the body itself is never logged. Google reports a bad key as a
    400 ``INVALID_ARGUMENT`` with the reason ``API_KEY_INVALID``, which is
    mapped to the ``invalid_api_key`` code the failure categories know.
    """
    status_code = exc.code if isinstance(exc.code, int) else 0
    error_type = _clip_error_text(exc.status)
    error_message = _clip_error_text(exc.message)
    reason = _clip_error_text(_error_reason(exc.details))
    error_code = "invalid_api_key" if reason == "API_KEY_INVALID" else reason
    context_window = status_code in {400, 413} and any(
        marker in (error_message or "").lower() for marker in _CONTEXT_ERROR_MARKERS
    )
    retryable = status_code in _RETRYABLE_STATUS_CODES
    response = exc.response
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


def _stream_failure(
    exc: BaseException,
    *,
    operation: str,
    call_id: str,
    model: str,
    started: float,
    state: _ResponseState,
) -> AiProviderError:
    """Translate an error the SDK raised while opening or reading a stream."""
    if isinstance(exc, genai_errors.APIError):
        return _status_error(
            exc, operation=operation, call_id=call_id, model=model, stream=True, started=started
        )
    if isinstance(exc, httpx2.HTTPError):
        return _connection_error(
            exc, operation=operation, call_id=call_id, model=model, stream=True, started=started
        )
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
    # A chunk the SDK could not parse. The exception text can quote the
    # stream, so it is neither logged nor chained.
    _log_invalid_response(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=True,
        request_id=state.response_id,
        started=started,
        reason="malformed_stream",
        events=state.event_count,
    )
    return AiProviderError(
        "malformed stream", retryable=True, provider_request_id=state.response_id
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
