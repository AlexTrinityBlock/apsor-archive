"""DeepSeek, OpenAI, and OpenAI-compatible chat completions through the official SDK.

The same client implements the knowledge slice's small text/JSON protocol and the
agent slice's message-list chat protocol. Every request goes through
``openai.AsyncOpenAI.chat.completions`` exactly as the SDK README shows
(https://github.com/openai/openai-python); DeepSeek documents the same SDK with
its own ``base_url`` (https://api-docs.deepseek.com/). The SDK builds the
request, parses the SSE stream, and raises its typed exceptions; this module
maps those onto the archive's provider errors:

* ``openai.APIStatusError`` (any non-2xx status) becomes ``AiProviderError``, or
  ``AiContextWindowError`` when the provider says the prompt is too long;
* ``openai.APIConnectionError`` / ``APITimeoutError`` (transport failures,
  also raised while a stream is consumed) and the total/idle deadlines become a
  network ``AiProviderError``;
* a 2xx answer without a usable choice is a malformed response;
* ``finish_reason == "length"`` with no output is ``AiOutputLimitError``.

Streaming tool-call arguments are accumulated by index and only parsed after
the stream completes; partial JSON is never persisted. Each fragment is also
passed to the caller's ``ChatStreamListener`` (``on_tool_call_delta``) for
display.

The provider factory chooses the request dialect with constructor flags. The
``deepseek`` and ``openai-compatible`` kinds send ``temperature`` and the
legacy ``max_tokens`` cap. The ``openai`` kind (OpenAI's own API) sends the
cap as ``max_completion_tokens`` and no ``temperature``: OpenAI's reasoning
models reject ``max_tokens`` and every non-default temperature
(https://platform.openai.com/docs/api-reference/chat/create). On the
``openai-compatible`` kind a request that sends ``reasoning_effort`` sends no
``temperature`` either: reasoning models behind compatible gateways (Mistral,
for one) let the effort control sampling and reject a non-default temperature.
DeepSeek accepts both, so its kind keeps sending the temperature.
"""

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import httpx
import httpx2
import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionChunk, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_chunk import Choice as ChunkChoice
from openai.types.chat.chat_completion_chunk import ChoiceDelta

from app.infrastructure.ai.http_deadline import (
    deadline_timeout,
    non_stream_deadline,
    retry_after_seconds,
)
from app.infrastructure.ai.openai_sdk import OMIT_SDK_HEADERS, async_openai
from app.infrastructure.ai.probe_prompt import (
    PROBE_MAX_TOKENS,
    PROBE_SYSTEM_PROMPT,
    probe_user_prompt,
)
from app.infrastructure.ai.token_counting import (
    DEEPSEEK_TOKENIZER_PATH,
    count_tokenizer_tokens,
    deepseek_request_text,
    is_deepseek_tokenizer_model,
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
    AiNotConfiguredError,
    AiOutputLimitError,
    AiProviderError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

logger = logging.getLogger(__name__)

# The request field that carries the output cap: ``max_tokens`` for DeepSeek
# and OpenAI-compatible servers, ``max_completion_tokens`` for OpenAI's own API.
OutputCapField = Literal["max_tokens", "max_completion_tokens"]

# Status codes where the provider itself declares a temporary condition. A
# request can be retried without changing the payload.
_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
_ERROR_MESSAGE_LIMIT = 300


# Endpoint/model pairs that rejected ``reasoning_effort`` with a 400. Once a
# retry without the field succeeds, every later call in this process omits it,
# so a model without reasoning support never fails because of an assignment.
_EFFORT_UNSUPPORTED: set[tuple[str, str]] = set()


def effort_unsupported(base_url: str, model: str) -> bool:
    """Return whether ``model`` at ``base_url`` rejected ``reasoning_effort``."""
    return (base_url.rstrip("/"), model) in _EFFORT_UNSUPPORTED


def _split_content(value: object) -> tuple[str | None, str]:
    """Return ``(text, reasoning)`` from a message or delta ``content``.

    Most servers send ``content`` as a string. Mistral's reasoning models send
    a list of chunks instead: ``{"type": "text", "text": ...}`` for the answer
    and ``{"type": "thinking", "thinking": [{"type": "text", "text": ...}]}``
    for the reasoning (https://docs.mistral.ai/capabilities/reasoning/). Text
    is ``None`` when the content is neither a string nor such a list.
    """
    if value is None:
        return "", ""
    if isinstance(value, str):
        return value, ""
    if not isinstance(value, list):
        return None, ""
    text: list[str] = []
    reasoning: list[str] = []
    for chunk in value:
        if not isinstance(chunk, dict):
            continue
        kind = chunk.get("type")
        if kind == "text" and isinstance(chunk.get("text"), str):
            text.append(chunk["text"])
        elif kind == "thinking":
            thinking = chunk.get("thinking")
            if isinstance(thinking, str):
                reasoning.append(thinking)
            elif isinstance(thinking, list):
                reasoning.extend(
                    part["text"]
                    for part in thinking
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                )
    return "".join(text), "".join(reasoning)


def _reasoning_field(message: dict[str, Any]) -> str:
    """Return reasoning text from a message or delta, or ``""``.

    DeepSeek and most OpenAI-compatible servers name the field
    ``reasoning_content``; several gateways (OpenRouter, vLLM, Ollama) name it
    ``reasoning``. The first non-empty string wins. Neither is an OpenAI field,
    so the SDK keeps it in ``model_extra`` (README "Undocumented response
    properties"); DeepSeek reads ``delta.reasoning_content`` the same way
    (https://api-docs.deepseek.com/guides/thinking_mode).
    """
    for key in ("reasoning_content", "reasoning"):
        value = message.get(key)
        if isinstance(value, str) and value:
            return value
    return _split_content(message.get("content"))[1]


def _create_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    """Turn one request payload into ``chat.completions.create`` arguments.

    Every key except ``thinking`` is a documented ``create`` parameter
    (``model``, ``messages``, ``temperature``, ``max_tokens``,
    ``reasoning_effort``, ``response_format``, ``tools``, ``tool_choice``,
    ``stream``, ``stream_options``). ``thinking`` is DeepSeek's switch, which its
    documentation passes through the SDK as ``extra_body={"thinking": ...}``
    (https://api-docs.deepseek.com/guides/thinking_mode). The payload dict
    stays the single description of the request, so the retry paths below
    edit it exactly as before and the provider sees the same JSON body.
    ``extra_headers`` removes the SDK's fingerprint headers (``openai_sdk``).
    """
    arguments = dict(payload)
    arguments["extra_headers"] = OMIT_SDK_HEADERS
    thinking = arguments.pop("thinking", None)
    if thinking is not None:
        arguments["extra_body"] = {"thinking": thinking}
    return arguments


def _to_dict(value: object) -> dict[str, Any] | None:
    """Return an SDK model as the dict the provider sent (``to_dict()``).

    ``to_dict`` keeps only the fields present in the response and every extra
    field, so DeepSeek's ``reasoning_content`` and ``prompt_cache_hit_tokens``
    survive. Serialization warnings are off: the SDK does not validate
    responses, and a wrongly typed field is reported by the callers' checks.
    """
    if isinstance(value, openai.BaseModel):
        return value.to_dict(warnings=False)
    return None


class DeepSeekClient:
    """The only place that knows the OpenAI-compatible chat contract."""

    configured = True

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float,
        max_tokens: int,
        chat_max_tokens: int | None = None,
        temperature: float,
        supports_thinking: bool = True,
        reasoning_effort: str | None = None,
        official_tokenizer: bool = False,
        tokenizer_path: Path = DEEPSEEK_TOKENIZER_PATH,
        send_temperature: bool = True,
        output_cap_field: OutputCapField = "max_tokens",
        brief_reasoning_effort: str = "",
    ) -> None:
        self.api_key = api_key
        # The request dialect (see the module docstring). The defaults are the
        # DeepSeek / OpenAI-compatible request, unchanged.
        self.send_temperature = send_temperature
        self.cap_field: OutputCapField = output_cap_field
        # The effort ``complete_brief`` sends: empty on DeepSeek (thinking
        # off); the model's lowest documented effort on OpenAI's own API,
        # where an omitted effort means the model's default, not "off".
        self.brief_reasoning_effort = brief_reasoning_effort
        # DeepSeek's published tokenizer (see ``token_counting``). The factory
        # turns it on only for a ``deepseek`` endpoint; it then counts only a
        # ``deepseek-*`` model.
        self.official_tokenizer = official_tokenizer
        self.tokenizer_path = tokenizer_path
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens
        # The chat cap is resolved by the provider factory: the endpoint's
        # explicit cap, else the model catalog's maximum output. Summaries and
        # JSON extraction keep the smaller extraction budget. A chat cap of 0 or
        # None (unknown model) omits max_tokens and the provider's limit applies.
        self.chat_max_tokens = chat_max_tokens or 0
        # Some OpenAI-compatible providers reject a max_tokens value above their
        # own limit. Once a retry without the field succeeds, every later chat
        # call in this process omits it.
        self._chat_cap_rejected = False
        self._chat_cap_warning_logged = False
        self.temperature = temperature
        self.supports_thinking = supports_thinking
        # Free-text effort from the account assignment. Empty means "omit the
        # field and let the provider default apply"; it is never validated here.
        self.reasoning_effort = reasoning_effort

    def _client(self) -> AsyncOpenAI:
        """Build the SDK client for one call (see ``openai_sdk``)."""
        return async_openai(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout_seconds=self.timeout_seconds,
        )

    def _counts_with_tokenizer(self, model: str | None) -> bool:
        """Only DeepSeek's own endpoint serving a ``deepseek-*`` model has an
        official tokenizer here; an OpenAI-compatible gateway or another model
        keeps the character estimate."""
        return self.official_tokenizer and is_deepseek_tokenizer_model(model or self.model_name)

    async def count_input_tokens(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        """Count a whole request with DeepSeek's published tokenizer, or ``None``."""
        if not self._counts_with_tokenizer(model):
            return None
        text = deepseek_request_text(messages, tools, whole_request=True)
        return await count_tokenizer_tokens(self.tokenizer_path, text)

    async def count_appended_tokens(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
    ) -> int | None:
        """Count an appended slice with DeepSeek's published tokenizer, or ``None``."""
        if not self._counts_with_tokenizer(model):
            return None
        text = deepseek_request_text(messages, whole_request=False)
        return await count_tokenizer_tokens(self.tokenizer_path, text)

    @property
    def max_output_tokens(self) -> int:
        """The completion-token cap for one agent chat call; 0 means unlimited."""
        if self._chat_cap_rejected:
            return 0
        return self.chat_max_tokens

    def _effective_effort(
        self,
        override: str | None,
        model: str | None = None,
    ) -> str | None:
        """Return the effort to send, or ``None`` when the field must be omitted."""
        if effort_unsupported(self.base_url, model or self.model_name):
            return None
        value = self.reasoning_effort if override is None else override
        if isinstance(value, str) and value.strip():
            return value
        return None

    def _effort_rejection(
        self,
        payload: dict[str, Any],
        status_code: int,
        body: bytes,
    ) -> bool:
        """Return whether a 400 rejected ``reasoning_effort``, not something else."""
        return status_code == 400 and "reasoning_effort" in payload and b"reasoning" in body.lower()

    def _without_effort(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Remember the rejection and return the payload without the effort."""
        model = str(payload.get("model") or self.model_name)
        _EFFORT_UNSUPPORTED.add((self.base_url, model))
        logger.warning(
            "provider rejected reasoning_effort; retrying without it "
            "provider=deepseek model=%s status=400",
            model or "-",
        )
        trimmed = dict(payload)
        trimmed.pop("reasoning_effort", None)
        if self.supports_thinking:
            trimmed["thinking"] = {"type": "disabled"}
        return trimmed

    def _base_payload(
        self,
        model: str | None,
        *,
        chat: bool = False,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model or self.model_name}
        effort = self._effective_effort(reasoning_effort, model or self.model_name)
        if self.send_temperature and (effort is None or self.supports_thinking):
            payload["temperature"] = self.temperature
        cap = (
            max_tokens
            if max_tokens is not None
            else (self.chat_max_tokens if chat else self.max_tokens)
        )
        if cap and not (chat and self._chat_cap_rejected):
            payload[self.cap_field] = cap
        if effort is not None:
            # The modern OpenAI-style field replaces the legacy switch: sending
            # both would make some gateways reject the request. DeepSeek accepts
            # ``reasoning_effort`` as an ordinary SDK argument.
            payload["reasoning_effort"] = effort
        elif self.supports_thinking:
            # On a ``deepseek`` endpoint an empty effort turns thinking off;
            # DeepSeek's thinking is on by default.
            payload["thinking"] = {"type": "disabled"}
        return payload

    def _chat_cap_rejection(
        self,
        payload: dict[str, Any],
        status_code: int,
        body: bytes,
    ) -> bool:
        """Return whether a 400 rejected the chat output cap, not something else."""
        return (
            status_code == 400
            and self.cap_field in payload
            and self.cap_field.encode("ascii") in body.lower()
        )

    def _note_chat_cap_fallback(self, model: str) -> None:
        """Log the one fallback warning without the request body or credentials."""
        if self._chat_cap_warning_logged:
            return
        self._chat_cap_warning_logged = True
        logger.warning(
            "provider rejected chat %s; retrying once without the cap "
            "provider=deepseek model=%s status=400",
            self.cap_field,
            model or "-",
        )

    def _retry_payload(
        self,
        payload: dict[str, Any],
        exc: openai.BadRequestError,
        *,
        allow_cap_drop: bool,
    ) -> dict[str, Any] | None:
        """Return the payload to resend after a 400, or ``None`` to fail.

        A 400 naming ``reasoning_effort`` is resent without it; on a chat call
        a 400 naming ``max_tokens`` is resent without the cap. Each field can
        only be removed once, so a call sends at most three requests.
        """
        body = exc.response.content
        if self._effort_rejection(payload, exc.status_code, body):
            return self._without_effort(payload)
        if allow_cap_drop and self._chat_cap_rejection(payload, exc.status_code, body):
            self._note_chat_cap_fallback(str(payload.get("model") or self.model_name))
            return _payload_without_cap(payload, self.cap_field)
        return None

    async def _create(
        self,
        client: AsyncOpenAI,
        payload: dict[str, Any],
        *,
        allow_cap_drop: bool,
    ) -> tuple[Any, dict[str, Any]]:
        """Send one non-streaming request; return the raw response and payload.

        ``with_raw_response`` (README "Accessing raw response data") keeps the
        response headers for the request id logged with every call.
        """
        while True:
            try:
                raw = await client.chat.completions.with_raw_response.create(
                    **_create_arguments(payload)
                )
            except openai.BadRequestError as exc:
                retry = self._retry_payload(payload, exc, allow_cap_drop=allow_cap_drop)
                if retry is None:
                    raise
                payload = retry
                continue
            return raw, payload

    async def _complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool,
        model: str | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        allow_truncated: bool = False,
    ) -> AiCompletion:
        operation = "complete_json" if json_mode else "complete_text"
        call_id = uuid4().hex[:12]
        request_model = model or self.model_name
        started = time.monotonic()
        payload = self._base_payload(
            model,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
        )
        payload["messages"] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload["stream"] = False
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            messages=2,
            tools=0,
            max_tokens=payload.get(self.cap_field),
            temperature=payload.get("temperature"),
            timeout_seconds=self.timeout_seconds,
        )

        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                self._client() as client,
            ):
                raw, payload = await self._create(client, payload, allow_cap_drop=False)
        except openai.APIStatusError as exc:
            raise _status_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                started=started,
            ) from None
        except (openai.APIConnectionError, TimeoutError) as exc:
            raise _network_error(
                exc if isinstance(exc, openai.APIConnectionError) else deadline_timeout(),
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                started=started,
            ) from exc

        response = raw.http_response
        request_id = _response_request_id(response)
        completion = _parse_completion(raw)
        choice = _first_choice(completion)
        message = getattr(choice, "message", None)
        raw_message = _to_dict(message) if isinstance(message, ChatCompletionMessage) else None
        if completion is None or choice is None or raw_message is None:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                response=response,
                started=started,
                reason="malformed_response",
            )
            raise AiProviderError(
                "malformed completion response",
                status_code=response.status_code,
                provider_request_id=request_id,
            )
        text = _split_content(raw_message.get("content"))[0]
        if allow_truncated and choice.finish_reason == "length" and not text:
            # A connection probe on a reasoning model: the tiny cap went to
            # reasoning, yet the endpoint, key, model, and effort all answered.
            text = ""
        elif not isinstance(text, str) or not text.strip():
            output_limit = choice.finish_reason == "length"
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=False,
                response=response,
                started=started,
                reason="output_limit" if output_limit else "empty_completion",
            )
            if output_limit:
                raise AiOutputLimitError(max_tokens=payload.get(self.cap_field))
            raise AiProviderError(
                "empty completion",
                status_code=response.status_code,
                retryable=True,
                provider_request_id=request_id,
            )

        usage = _normalize_usage(_to_dict(completion.usage))
        result = AiCompletion(
            text=text.strip(),
            model=str(_response_model(completion) or request_model),
            usage=usage,
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=False,
            status_code=response.status_code,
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

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
        )

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete(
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
        """Run a capped completion with reasoning switched off.

        An empty effort override omits ``reasoning_effort`` and, on endpoints
        that accept it, sends ``thinking: disabled``: the lowest reasoning
        setting this adapter can express, so hidden reasoning does not spend
        the small output cap.
        """
        return await self._complete(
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
        """Run one tiny non-streaming generation to validate a connection."""
        return await self._complete(
            system_prompt=PROBE_SYSTEM_PROMPT,
            user_prompt=probe_user_prompt(prompt),
            json_mode=False,
            model=model,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            # A reasoning model whose thinking cannot be turned off may spend
            # the whole budget thinking: the endpoint still answered.
            allow_truncated=True,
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
        payload = self._base_payload(model, chat=True)
        payload["messages"] = _without_extra_content(openai_tool_image_messages(messages))
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        should_stream = stream or listener is not None
        payload["stream"] = should_stream
        if should_stream:
            payload["stream_options"] = {"include_usage": True}
            return await self._stream_chat(payload, listener or ChatStreamListener())
        return await self._chat_once(payload)

    async def _chat_once(self, payload: dict[str, Any]) -> ChatResult:
        operation = "chat"
        call_id = uuid4().hex[:12]
        model = str(payload.get("model") or self.model_name)
        stream = False
        started = time.monotonic()
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=model,
            stream=stream,
            messages=len(payload.get("messages") or []),
            tools=len(payload.get("tools") or []),
            max_tokens=payload.get(self.cap_field),
            temperature=payload.get("temperature"),
            timeout_seconds=self.timeout_seconds,
        )
        had_cap = self.cap_field in payload
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                self._client() as client,
            ):
                raw, payload = await self._create(client, payload, allow_cap_drop=True)
        except openai.APIStatusError as exc:
            raise _status_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                started=started,
            ) from None
        except (openai.APIConnectionError, TimeoutError) as exc:
            raise _network_error(
                exc if isinstance(exc, openai.APIConnectionError) else deadline_timeout(),
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                started=started,
            ) from exc
        response = raw.http_response
        request_id = _response_request_id(response)
        if had_cap and self.cap_field not in payload:
            self._chat_cap_rejected = True
        completion = _parse_completion(raw)
        choice = _first_choice(completion)
        if completion is None or choice is None:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                response=response,
                started=started,
                reason="malformed_response",
            )
            raise AiProviderError(
                "malformed chat response",
                status_code=response.status_code,
                provider_request_id=request_id,
            )
        raw_message = {} if choice.message is None else _to_dict(choice.message)
        if raw_message is None:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                response=response,
                started=started,
                reason="malformed_message",
            )
            raise AiProviderError(
                "malformed chat response",
                status_code=response.status_code,
                provider_request_id=request_id,
            )
        message = raw_message

        text, chunk_reasoning = _split_content(message.get("content"))
        if text is not None and isinstance(message.get("content"), list):
            # Keep the stored assistant message in the plain string form every
            # provider accepts. The thinking chunks travel only as the result's
            # reasoning: a field Mistral does not define is never replayed.
            message = {**message, "content": text}
        if text is None:
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                response=response,
                started=started,
                reason="malformed_content",
            )
            raise AiProviderError(
                "malformed chat response",
                status_code=response.status_code,
                provider_request_id=request_id,
            )
        tool_calls = _parse_tool_calls(message.get("tool_calls"))
        provider_finish = choice.finish_reason
        if not text.strip() and not tool_calls:
            reasoning_text = _reasoning_field(message) or chunk_reasoning
            # Only a ``length`` stop is the output limit. Reasoning followed
            # by a normal stop and nothing else is a glitch: retried.
            output_limit = provider_finish == "length"
            _log_invalid_response(
                operation=operation,
                call_id=call_id,
                model=model,
                stream=stream,
                response=response,
                started=started,
                reason="output_limit" if output_limit else "empty_completion",
            )
            if output_limit:
                # The model finished normally but spent its budget on
                # reasoning: not an outage, so not retryable.
                raise AiOutputLimitError(
                    reasoning_chars=len(reasoning_text),
                    max_tokens=payload.get(self.cap_field),
                )
            raise AiEmptyResponseError(
                finish_reason=str(provider_finish or "") or None,
                reasoning_chars=len(reasoning_text),
                status_code=response.status_code,
                provider_request_id=request_id,
            )
        finish_reason = str(provider_finish or ("tool_calls" if tool_calls else "stop"))
        usage = _normalize_usage(_to_dict(completion.usage))
        reasoning = _reasoning_field(message) or chunk_reasoning
        response_model = _response_model(completion) or payload.get("model") or self.model_name
        result = ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            model=str(response_model),
            usage=usage,
            raw_assistant_message=message,
            reasoning=reasoning,
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=model,
            stream=stream,
            status_code=response.status_code,
            request_id=request_id,
            started=started,
            finish_reason=finish_reason,
            response_model=result.model,
            text_chars=len(result.text),
            tool_names=[call.name for call in result.tool_calls],
            chunks=None,
            first_chunk_ms=None,
            usage=result.usage,
        )
        return result

    async def _stream_chat(
        self,
        payload: dict[str, Any],
        listener: ChatStreamListener,
    ) -> ChatResult:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        call_slots: dict[int, dict[str, str]] = {}
        finish_reason = ""
        usage: dict[str, int] = {}
        model_name = str(payload.get("model") or self.model_name)
        operation = "chat"
        call_id = uuid4().hex[:12]
        request_model = model_name
        started = time.monotonic()
        chunk_count = 0
        first_chunk_ms: int | None = None
        response_status: int | None = None
        response_request_id: str | None = None
        response_content_type: str | None = None
        _log_request_started(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=True,
            messages=len(payload.get("messages") or []),
            tools=len(payload.get("tools") or []),
            max_tokens=payload.get(self.cap_field),
            temperature=payload.get("temperature"),
            timeout_seconds=self.timeout_seconds,
        )

        had_cap = self.cap_field in payload
        # The SDK's per-read timeout restarts on every byte, and DeepSeek keeps
        # a queued stream open with ``: keep-alive`` comments, which the SDK's
        # SSE decoder skips. A stream must therefore also deliver a chunk
        # within ``timeout_seconds`` of the last one (or of the request), even
        # while keep-alives continue, so a queued request still fails over.
        idle_limit = max(1.0, float(self.timeout_seconds))
        last_progress = time.monotonic()
        try:
            async with self._client() as client:
                while True:
                    try:
                        # ``with_streaming_response`` (README) exposes the
                        # response headers; ``parse()`` returns the SDK's
                        # ``AsyncStream`` of typed ``ChatCompletionChunk``.
                        async with client.chat.completions.with_streaming_response.create(
                            **_create_arguments(payload)
                        ) as response:
                            response_status = response.status_code
                            response_request_id = _response_request_id(response.http_response)
                            response_content_type = response.headers.get("content-type")
                            chunks = aiter(await response.parse())
                            while True:
                                remaining = idle_limit - (time.monotonic() - last_progress)
                                try:
                                    async with asyncio.timeout(max(0.0, remaining)):
                                        chunk = await anext(chunks)
                                except StopAsyncIteration:
                                    break
                                except TimeoutError as exc:
                                    raise _network_error(
                                        httpx.ReadTimeout(
                                            "stream made no progress within the timeout"
                                        ),
                                        operation=operation,
                                        call_id=call_id,
                                        model=request_model,
                                        stream=True,
                                        started=started,
                                    ) from exc
                                except (openai.APIStatusError, openai.APIConnectionError):
                                    raise
                                except openai.APIError as exc:
                                    # An ``error`` object inside the stream.
                                    raise _stream_error_event(
                                        exc,
                                        operation=operation,
                                        call_id=call_id,
                                        model=request_model,
                                        status_code=response_status,
                                        request_id=response_request_id,
                                        started=started,
                                    ) from exc
                                except ValueError as exc:
                                    # A ``data:`` line that is not JSON. The
                                    # SDK's iterator ends with the error, so
                                    # the stream cannot be resumed; an event
                                    # without data (``event: ping``) is
                                    # reported under its own reason.
                                    raise _malformed_stream(
                                        operation=operation,
                                        call_id=call_id,
                                        model=request_model,
                                        status_code=response_status,
                                        request_id=response_request_id,
                                        chunks=chunk_count,
                                        started=started,
                                        empty_event=_is_empty_event_error(exc),
                                    ) from exc
                                last_progress = time.monotonic()
                                if not isinstance(chunk, ChatCompletionChunk):
                                    continue
                                chunk_count += 1
                                if first_chunk_ms is None:
                                    first_chunk_ms = _elapsed_ms(started)
                                chunk_usage = _to_dict(chunk.usage)
                                if chunk_usage is not None:
                                    usage = _normalize_usage(chunk_usage)
                                chunk_model = chunk.model
                                if isinstance(chunk_model, str) and chunk_model:
                                    model_name = chunk_model
                                choices = chunk.choices
                                if not isinstance(choices, list) or not choices:
                                    continue
                                choice = choices[0]
                                if not isinstance(choice, ChunkChoice):
                                    continue
                                delta = choice.delta
                                if isinstance(delta, ChoiceDelta):
                                    reasoning_piece = _reasoning_field(delta.model_extra or {})
                                    if reasoning_piece:
                                        reasoning_parts.append(reasoning_piece)
                                        await listener.on_reasoning(reasoning_piece)
                                    # The SDK does not validate responses, so
                                    # a chunk-list content arrives untouched.
                                    # ``model_dump`` would warn on it.
                                    piece, chunk_reasoning = _split_content(delta.content)
                                    if chunk_reasoning and not reasoning_piece:
                                        reasoning_parts.append(chunk_reasoning)
                                        await listener.on_reasoning(chunk_reasoning)
                                    if isinstance(piece, str) and piece:
                                        content_parts.append(piece)
                                        await listener.on_text(piece)
                                    raw_calls = delta.tool_calls
                                    if isinstance(raw_calls, list):
                                        for call_delta in _accumulate_tool_calls(
                                            call_slots,
                                            [_to_dict(call) or call for call in raw_calls],
                                        ):
                                            await listener.on_tool_call_delta(call_delta)
                                reason = choice.finish_reason
                                if isinstance(reason, str) and reason:
                                    finish_reason = reason
                        break
                    except openai.BadRequestError as exc:
                        retry = self._retry_payload(payload, exc, allow_cap_drop=True)
                        if retry is None:
                            raise
                        payload = retry
        except openai.APIStatusError as exc:
            raise _status_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=True,
                started=started,
            ) from None
        except openai.APIConnectionError as exc:
            raise _network_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=True,
                started=started,
            ) from exc
        if had_cap and self.cap_field not in payload:
            self._chat_cap_rejected = True

        text = "".join(content_parts)
        if (
            call_slots
            and not finish_reason
            and not content_parts
            and not reasoning_parts
            and not _streamed_tool_calls_complete(call_slots)
        ):
            # The connection closed before the provider finished and before any
            # output reached the caller: partial tool-call arguments are not a
            # normal answer, so the call fails (and may switch to a backup).
            # The SDK consumes ``data: [DONE]`` itself, so a clean end cannot
            # be told apart from a closed connection; tool calls that all
            # carry a name and a complete JSON object are a tool-call finish.
            logger.warning(
                "provider response invalid provider=deepseek operation=%s "
                "call_id=%s model=%s stream=true status=%s duration_ms=%d "
                "request_id=%s chunks=%d reason=truncated_stream retryable=true",
                operation,
                call_id,
                request_model,
                response_status,
                _elapsed_ms(started),
                response_request_id or "-",
                chunk_count,
            )
            raise AiProviderError(
                "truncated stream",
                status_code=response_status,
                retryable=True,
                provider_request_id=response_request_id,
            )
        tool_calls = _build_streamed_tool_calls(call_slots)
        if not text.strip() and not tool_calls:
            output_limit = finish_reason == "length"
            logger.warning(
                "provider response invalid provider=deepseek operation=%s "
                "call_id=%s model=%s stream=true status=%s duration_ms=%d "
                "request_id=%s content_type=%s chunks=%d finish_reason=%s "
                "reasoning_chars=%d reason=%s retryable=%s",
                operation,
                call_id,
                request_model,
                response_status,
                _elapsed_ms(started),
                response_request_id or "-",
                response_content_type or "-",
                chunk_count,
                finish_reason or "-",
                sum(len(part) for part in reasoning_parts),
                "output_limit" if output_limit else "empty_completion",
                not output_limit,
            )
            if output_limit:
                # The stream ended normally after reasoning alone (usually at
                # the output cap): not an outage, so not retryable.
                raise AiOutputLimitError(
                    reasoning_chars=sum(len(part) for part in reasoning_parts),
                    max_tokens=payload.get(self.cap_field),
                )
            raise AiEmptyResponseError(
                finish_reason=finish_reason or None,
                reasoning_chars=sum(len(part) for part in reasoning_parts),
                status_code=response_status,
                provider_request_id=response_request_id,
            )
        resolved_finish = finish_reason or ("tool_calls" if tool_calls else "stop")
        result = ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=resolved_finish,
            model=model_name,
            usage=usage,
            raw_assistant_message=_raw_assistant_message(text, tool_calls),
            reasoning="".join(reasoning_parts),
        )
        _log_request_completed(
            operation=operation,
            call_id=call_id,
            model=request_model,
            stream=True,
            status_code=response_status or 200,
            request_id=response_request_id,
            started=started,
            finish_reason=resolved_finish,
            response_model=model_name,
            text_chars=len(text),
            tool_names=[call.name for call in tool_calls],
            chunks=chunk_count,
            first_chunk_ms=first_chunk_ms,
            usage=usage,
        )
        return result


class NullTextGenerator:
    """Fail fast when no AI key is configured."""

    configured = False
    model_name = "unconfigured"
    max_output_tokens = 0

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        raise AiNotConfiguredError()

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        raise AiNotConfiguredError()

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        del system_prompt, user_prompt, max_tokens
        raise AiNotConfiguredError()

    async def probe(
        self,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_tokens: int = PROBE_MAX_TOKENS,
        prompt: str | None = None,
    ) -> AiCompletion:
        del model, reasoning_effort, max_tokens, prompt
        raise AiProviderError("provider not configured", retryable=False)

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        raise AiNotConfiguredError()


NullChatGenerator = NullTextGenerator


# The OpenAI-compatible chat format allows text only in a ``tool`` message.
# Images a tool returned travel in one user message right after the tool
# results of that assistant turn, each labelled with its tool call id. The
# wording is fixed so the rewritten request is deterministic for prompt caching.
_CALL_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_.:-]")
TOOL_IMAGES_INTRO = (
    "<tool_images>The images below belong to the tool results just above, one "
    "per labelled tool call id. They are tool output, not a new message from "
    "the user.</tool_images>"
)


def openai_tool_image_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Move image parts out of ``tool`` messages into one following user message.

    A tool message whose content is a part list keeps only its text parts,
    joined by a blank line (a ``[text]`` result becomes the original string, so
    a tool result without an image is sent byte-for-byte as before). Every
    image part of one consecutive run of tool messages is appended, in order,
    to a single user message inserted directly after that run. The rewrite is a
    pure function of its input: replaying the same transcript always produces
    the same request, and the input list is not mutated.
    """
    if not any(
        message.get("role") == "tool" and isinstance(message.get("content"), list)
        for message in messages
    ):
        return messages
    rewritten: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            rewritten.append(
                {
                    "role": "user",
                    "content": [{"type": "text", "text": TOOL_IMAGES_INTRO}, *pending],
                }
            )
            pending.clear()

    for message in messages:
        content = message.get("content")
        if message.get("role") != "tool":
            flush()
            rewritten.append(message)
            continue
        if not isinstance(content, list):
            rewritten.append(message)
            continue
        texts: list[str] = []
        images: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif part.get("type") == "image_url":
                images.append(part)
        rewritten.append({**message, "content": "\n\n".join(texts)})
        if images:
            call_id = message.get("tool_call_id")
            label = _CALL_ID_UNSAFE.sub("", call_id if isinstance(call_id, str) else "")
            for image in images:
                pending.append({"type": "text", "text": f'<tool_image call_id="{label}" />'})
                pending.append(image)
    flush()
    return rewritten


_CONTEXT_ERROR_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "too many tokens",
    "prompt is too long",
)


def _log_request_started(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    messages: int,
    tools: int,
    max_tokens: int | None,
    temperature: float | None,
    timeout_seconds: float,
) -> None:
    logger.info(
        "provider request started provider=deepseek operation=%s call_id=%s "
        "model=%s stream=%s messages=%d tools=%d max_tokens=%s "
        "temperature=%s timeout_s=%s",
        operation,
        call_id,
        model or "-",
        stream,
        messages,
        tools,
        max_tokens if max_tokens is not None else "-",
        temperature if temperature is not None else "-",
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
        "provider request completed provider=deepseek operation=%s call_id=%s "
        "model=%s stream=%s status=%d duration_ms=%d request_id=%s "
        "finish_reason=%s response_model=%s text_chars=%d tool_calls=%d "
        "tool_names=%s chunks=%s first_chunk_ms=%s prompt_tokens=%d "
        "completion_tokens=%d total_tokens=%d cached_tokens=%d",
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
        usage.get("prompt_cache_hit_tokens", 0),
    )


def _log_invalid_response(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    response: httpx2.Response,
    started: float,
    reason: str,
) -> None:
    logger.warning(
        "provider response invalid provider=deepseek operation=%s call_id=%s "
        "model=%s stream=%s status=%d duration_ms=%d request_id=%s "
        "content_type=%s body_bytes=%d reason=%s",
        operation,
        call_id,
        model or "-",
        stream,
        response.status_code,
        _elapsed_ms(started),
        _response_request_id(response) or "-",
        response.headers.get("content-type", "-"),
        len(response.content),
        reason,
    )


def _parse_completion(raw: Any) -> ChatCompletion | None:
    """Return the SDK's parsed completion, or ``None`` for a malformed body.

    ``parse()`` raises ``ValueError`` for a JSON content type whose body is
    not JSON, and returns the body text for a non-JSON content type.
    """
    try:
        completion = raw.parse()
    except ValueError:
        return None
    return completion if isinstance(completion, ChatCompletion) else None


def _first_choice(completion: ChatCompletion | None) -> Choice | None:
    """Return the first typed choice, or ``None`` when there is none."""
    if completion is None:
        return None
    choices = completion.choices
    if not isinstance(choices, list) or not choices:
        return None
    choice = choices[0]
    return choice if isinstance(choice, Choice) else None


def _response_model(completion: ChatCompletion) -> str | None:
    model = completion.model
    return model if isinstance(model, str) and model else None


def _status_error(
    exc: openai.APIStatusError,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
    provider: str = "deepseek",
) -> AiProviderError:
    """Classify the SDK's non-2xx exception; the SDK has read the body."""
    response = exc.response
    return _http_error(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=stream,
        status_code=exc.status_code,
        request_id=_response_request_id(response),
        body=response.content,
        retry_after=response.headers.get("retry-after"),
        started=started,
        provider=provider,
    )


def _stream_error_event(
    exc: openai.APIError,
    *,
    operation: str,
    call_id: str,
    model: str,
    status_code: int | None,
    request_id: str | None,
    started: float,
    provider: str = "deepseek",
) -> AiProviderError:
    """Classify an ``error`` object the provider sent inside a 2xx stream."""
    error = exc.body if isinstance(exc.body, dict) else {"message": exc.message}
    return _http_error(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=True,
        status_code=status_code or 200,
        request_id=request_id,
        body=json.dumps({"error": error}, ensure_ascii=False).encode("utf-8"),
        started=started,
        provider=provider,
    )


def _is_empty_event_error(exc: ValueError) -> bool:
    """Return whether the SDK failed on an SSE event that carried no data."""
    return isinstance(exc, json.JSONDecodeError) and not exc.doc.strip()


def _malformed_stream(
    *,
    operation: str,
    call_id: str,
    model: str,
    status_code: int | None,
    request_id: str | None,
    chunks: int,
    started: float,
    empty_event: bool = False,
    provider: str = "deepseek",
) -> AiProviderError:
    """Fail a stream whose ``data:`` line is not JSON."""
    reason = "empty_stream_event" if empty_event else "malformed_stream"
    logger.warning(
        "provider response invalid provider=%s operation=%s "
        "call_id=%s model=%s stream=true status=%s duration_ms=%d "
        "request_id=%s chunks=%d reason=%s retryable=true",
        provider,
        operation,
        call_id,
        model or "-",
        status_code,
        _elapsed_ms(started),
        request_id or "-",
        chunks,
        reason,
    )
    return AiProviderError(
        "malformed stream (an event without data)" if empty_event else "malformed stream",
        status_code=status_code,
        retryable=True,
        provider_request_id=request_id,
    )


def _http_error(
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    status_code: int,
    request_id: str | None,
    body: bytes,
    started: float,
    retry_after: str | None = None,
    provider: str = "deepseek",
) -> AiProviderError:
    """Classify an HTTP failure and log bounded provider error metadata.

    The raw response body is deliberately never logged: it can echo request
    metadata. Only the provider's own error code/type/message, clipped to a
    fixed length, is recorded for diagnosis.
    """
    error_code, error_type, error_message = _error_metadata(body)
    context_window = _is_context_window_error(body)
    retryable = _is_retryable_status(status_code)
    logger.warning(
        "provider request failed provider=%s operation=%s call_id=%s "
        "model=%s stream=%s status=%d duration_ms=%d request_id=%s "
        "error_code=%s error_type=%s error_message=%r body_bytes=%d "
        "classification=%s retryable=%s",
        provider,
        operation,
        call_id,
        model or "-",
        stream,
        status_code,
        _elapsed_ms(started),
        request_id or "-",
        error_code or "-",
        error_type or "-",
        error_message or "-",
        len(body),
        "context_window" if context_window else "http_error",
        retryable,
    )
    if context_window:
        return AiContextWindowError(
            f"HTTP {status_code}: context window exceeded",
            status_code=status_code,
            provider_request_id=request_id,
            provider_error_code=error_code,
            provider_error_type=error_type,
            provider_error_message=error_message,
        )
    detail = f"HTTP {status_code}"
    if error_code:
        detail += f" ({error_code})"
    if error_message:
        detail += f": {error_message}"
    return AiProviderError(
        detail,
        status_code=status_code,
        retryable=retryable,
        provider_request_id=request_id,
        provider_error_code=error_code,
        provider_error_type=error_type,
        provider_error_message=error_message,
        retry_after_seconds=retry_after_seconds(retry_after),
    )


_RETRYABLE_TRANSPORT_ERRORS = (
    httpx2.TimeoutException,
    httpx2.NetworkError,
    httpx2.RemoteProtocolError,
    httpx.TimeoutException,
)
_TIMEOUT_ERRORS = (httpx2.TimeoutException, httpx.TimeoutException)


def _network_error(
    exc: BaseException,
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    started: float,
    provider: str = "deepseek",
) -> AiProviderError:
    """Classify a transport failure or an expired total/idle deadline.

    The SDK raises ``APIConnectionError`` (``APITimeoutError`` for a timeout)
    with the underlying HTTPX2 exception as ``__cause__`` (README "Handling
    errors"); the cause names the failure exactly as before. A deadline is
    passed in as an ``httpx.ReadTimeout`` (``http_deadline``).
    """
    source: BaseException = exc
    if isinstance(exc, openai.APIConnectionError) and isinstance(
        exc.__cause__, (httpx2.HTTPError, httpx.HTTPError)
    ):
        source = exc.__cause__
    if source is exc and isinstance(exc, openai.APIConnectionError):
        timeout = isinstance(exc, openai.APITimeoutError)
        retryable = timeout
    else:
        timeout = isinstance(source, _TIMEOUT_ERRORS)
        retryable = isinstance(source, _RETRYABLE_TRANSPORT_ERRORS)
    classification = "timeout" if timeout else "network_error"
    message = _clip_error_text(str(source))
    logger.warning(
        "provider request failed provider=%s operation=%s call_id=%s "
        "model=%s stream=%s status=network_error duration_ms=%d "
        "error_type=%s error_message=%r classification=%s retryable=%s",
        provider,
        operation,
        call_id,
        model or "-",
        stream,
        _elapsed_ms(started),
        type(source).__name__,
        message or "-",
        classification,
        retryable,
    )
    return AiProviderError(
        f"network error ({type(source).__name__}): {message or 'no detail'}",
        retryable=retryable,
        provider_error_type=type(source).__name__,
        provider_error_message=message,
    )


def _response_request_id(response: httpx2.Response) -> str | None:
    for header in ("x-request-id", "x-ds-request-id", "cf-ray"):
        value = response.headers.get(header)
        if value:
            return value
    return None


def _error_metadata(body: bytes) -> tuple[str | None, str | None, str | None]:
    """Extract the provider's bounded error fields, never the raw body."""
    try:
        payload = json.loads(body[:8192].decode("utf-8", "ignore"))
    except ValueError:
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    error = payload.get("error")
    if isinstance(error, dict):
        return (
            _clip_error_text(error.get("code")),
            _clip_error_text(error.get("type")),
            _clip_error_text(error.get("message")),
        )
    return None, None, _clip_error_text(payload.get("message"))


def _clip_error_text(value: object, limit: int = _ERROR_MESSAGE_LIMIT) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text[:limit]


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _is_retryable_status(status_code: int) -> bool:
    return status_code in _RETRYABLE_STATUS_CODES


def _is_context_window_error(body: bytes) -> bool:
    text = body[:8192].decode("utf-8", "ignore").lower()
    return any(marker in text for marker in _CONTEXT_ERROR_MARKERS)


def _payload_without_cap(payload: dict[str, Any], cap_field: str) -> dict[str, Any]:
    trimmed = dict(payload)
    trimmed.pop(cap_field, None)
    return trimmed


def _without_extra_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop Gemini's stored ``extra_content`` before an OpenAI-format request.

    A conversation that a native Gemini endpoint answered keeps each thought
    signature in ``extra_content`` on its assistant message or tool call (see
    ``ChatToolCall``). It is not an OpenAI Chat Completions field, so it is
    removed when another endpoint replays that conversation. Messages without
    it are returned as the same objects, so such a request is unchanged.
    """

    def has_extra(message: dict[str, Any]) -> bool:
        if "extra_content" in message:
            return True
        calls = message.get("tool_calls")
        return isinstance(calls, list) and any(
            isinstance(call, dict) and "extra_content" in call for call in calls
        )

    if not any(has_extra(message) for message in messages):
        return messages
    cleaned: list[dict[str, Any]] = []
    for message in messages:
        if not has_extra(message):
            cleaned.append(message)
            continue
        copy = {key: value for key, value in message.items() if key != "extra_content"}
        calls = copy.get("tool_calls")
        if isinstance(calls, list):
            copy["tool_calls"] = [
                {key: value for key, value in call.items() if key != "extra_content"}
                if isinstance(call, dict)
                else call
                for call in calls
            ]
        cleaned.append(copy)
    return cleaned


def _normalize_usage(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    usage = {
        str(key): value
        for key, value in raw.items()
        if isinstance(value, int) and not isinstance(value, bool)
    }
    details = raw.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = details.get("cached_tokens")
        if isinstance(cached, int) and not isinstance(cached, bool):
            usage.setdefault("prompt_cache_hit_tokens", cached)
    completion_details = raw.get("completion_tokens_details")
    if isinstance(completion_details, dict):
        reasoning_tokens = completion_details.get("reasoning_tokens")
        if isinstance(reasoning_tokens, int) and not isinstance(reasoning_tokens, bool):
            usage["reasoning_tokens"] = reasoning_tokens
    return usage


def _parse_tool_calls(raw: object) -> list[ChatToolCall]:
    if not isinstance(raw, list):
        return []
    calls: list[ChatToolCall] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        arguments = function.get("arguments")
        raw_arguments = (
            arguments
            if isinstance(arguments, str)
            else json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True)
        )
        parsed, parse_error = _parse_arguments(raw_arguments)
        calls.append(
            ChatToolCall(
                call_id=str(item.get("id") or f"call_{index}"),
                name=str(name or "unknown"),
                arguments=parsed,
                raw_arguments=raw_arguments,
                parse_error=parse_error,
            )
        )
    return calls


_TRAILING_STRUCTURE_CHARS = frozenset("}] \t\r\n\f\v")


def _parse_arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """Parse one tool-call argument string.

    Some providers emit a complete JSON object followed by extra closing
    braces. That is not truncation: the object is whole and only the tail is
    junk, so a bounded prefix parse is safe. The leftover may contain nothing
    but whitespace and closing brackets, and the prefix must itself be a JSON
    object. Every other failure, including truncated JSON, stays an error.
    """
    if not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        if error.msg == "Extra data":
            repaired = _parse_object_before_trailing_junk(raw, error.pos)
            if repaired is not None:
                return repaired, None
        return {}, _invalid_json_detail(error)
    if not isinstance(parsed, dict):
        return {}, _json_type_detail(parsed)
    return parsed, None


def _invalid_json_detail(error: json.JSONDecodeError) -> str:
    """Describe a JSON failure without echoing the offending argument text."""
    return _bounded_argument_detail(
        f"Tool arguments are not valid JSON: {error.msg} at line "
        f"{error.lineno} column {error.colno}."
    )


def _json_type_detail(value: object) -> str:
    """Name the observed JSON type of a non-object argument document."""
    if value is None:
        kind = "null"
    elif isinstance(value, bool):
        kind = "boolean"
    elif isinstance(value, list):
        kind = "array"
    elif isinstance(value, str):
        kind = "string"
    elif isinstance(value, (int, float)):
        kind = "number"
    else:
        kind = type(value).__name__
    return _bounded_argument_detail(f"Tool arguments must be a JSON object, got {kind}.")


def _bounded_argument_detail(detail: str) -> str:
    """Collapse whitespace and cap one model-facing parse error at 300 chars."""
    return " ".join(detail.split())[:300]


def _parse_object_before_trailing_junk(raw: str, position: int) -> dict[str, Any] | None:
    """Return the complete object before provider-appended closing brackets."""
    remainder = raw[position:]
    if any(character not in _TRAILING_STRUCTURE_CHARS for character in remainder):
        return None
    try:
        parsed = json.loads(raw[:position])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _accumulate_tool_calls(
    slots: dict[int, dict[str, str]],
    raw_calls: list[object],
) -> list[ToolCallDelta]:
    """Fold one chunk's tool-call deltas into ``slots``; return the display deltas.

    A display delta is returned for every argument fragment, and once when a
    call is first named, with the name on the call's first delta.
    """
    deltas: list[ToolCallDelta] = []
    for position, raw in enumerate(raw_calls):
        if not isinstance(raw, dict):
            continue
        index_value = raw.get("index", position)
        index = index_value if isinstance(index_value, int) else position
        slot = slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
        call_id = raw.get("id")
        if isinstance(call_id, str) and call_id:
            slot["id"] = call_id
        function = raw.get("function")
        if not isinstance(function, dict):
            continue
        name_piece = function.get("name")
        first_name: str | None = None
        if isinstance(name_piece, str) and name_piece:
            if not slot["name"]:
                slot["name"] = name_piece
                first_name = name_piece
            elif name_piece.startswith(slot["name"]):
                slot["name"] = name_piece
            elif not slot["name"].startswith(name_piece):
                slot["name"] += name_piece
        arguments_piece = function.get("arguments")
        if isinstance(arguments_piece, str):
            slot["arguments"] += arguments_piece
        else:
            arguments_piece = ""
        if arguments_piece or first_name is not None:
            deltas.append(ToolCallDelta(index=index, name=first_name, arguments=arguments_piece))
    return deltas


def _streamed_tool_calls_complete(slots: dict[int, dict[str, str]]) -> bool:
    """Return whether every streamed tool call has a name and whole arguments."""
    for slot in slots.values():
        # Empty arguments mean the arguments never arrived: a provider sends
        # ``"{}"`` explicitly for a tool without parameters.
        if not slot["name"] or not slot["arguments"].strip():
            return False
        _, parse_error = _parse_arguments(slot["arguments"])
        if parse_error is not None:
            return False
    return True


def _build_streamed_tool_calls(slots: dict[int, dict[str, str]]) -> list[ChatToolCall]:
    calls: list[ChatToolCall] = []
    for index in sorted(slots):
        slot = slots[index]
        raw_arguments = slot["arguments"] or "{}"
        parsed, parse_error = _parse_arguments(raw_arguments)
        calls.append(
            ChatToolCall(
                call_id=slot["id"] or f"call_{index}",
                name=slot["name"] or "unknown",
                arguments=parsed,
                raw_arguments=raw_arguments,
                parse_error=parse_error,
            )
        )
    return calls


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


__all__ = [
    "DeepSeekClient",
    "NullChatGenerator",
    "NullTextGenerator",
]
