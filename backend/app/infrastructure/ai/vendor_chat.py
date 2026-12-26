"""The shared request flow of the native Mistral and Z.ai (GLM) chat clients.

Both vendors serve a Chat Completions dialect, each through its own official
Python SDK (``mistralai`` for Mistral, ``zai-sdk`` for Z.ai). The two adapters
in ``mistral_client.py`` and ``zai_client.py`` own everything the SDK decides:
building the SDK client with its retries off, sending one request, iterating
one stream, turning SDK models into plain dicts, mapping SDK exceptions, and
the vendor's reasoning switch. This module owns what the archive decides,
identically for both:

* the knowledge slice's ``complete_text`` / ``complete_json`` /
  ``complete_brief`` / ``probe`` and the agent's ``complete_chat`` (streaming
  to one ``ChatStreamListener`` or not);
* the total deadline of a non-streaming call and the idle deadline of a
  stream (``http_deadline``), so a queued request still fails over;
* the provider-error classification ``FallbackTextGenerator`` relies on: a
  non-2xx status, a transport failure, or a malformed body is an
  ``AiProviderError`` raised before any output; a too-long prompt is an
  ``AiContextWindowError``; a reply cut at the output cap with nothing but
  reasoning is an ``AiOutputLimitError``;
* bounded log lines that never carry a key, a prompt, or a response body.

Reasoning replay stays inside the provider boundary. The stored assistant
message keeps the plain ``content`` string every provider accepts; the
vendor's own reasoning form travels in ``extra_content[<provider kind>]``
(the field Gemini thought signatures already use), and only the client of
that kind turns it back into the vendor's wire form when the transcript is
replayed. Every other client drops ``extra_content``. The conversion is a pure
function of the stored message, so a replayed prefix is byte-identical on
every request and the provider's prompt cache holds.
"""

import asyncio
import contextlib
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from app.infrastructure.ai.deepseek_client import (
    _accumulate_tool_calls,
    _build_streamed_tool_calls,
    _clip_error_text,
    _is_context_window_error,
    _is_retryable_status,
    _normalize_usage,
    _parse_tool_calls,
    _raw_assistant_message,
    _reasoning_field,
    _split_content,
    _streamed_tool_calls_complete,
    _without_extra_content,
    openai_tool_image_messages,
)
from app.infrastructure.ai.http_deadline import non_stream_deadline, retry_after_seconds
from app.infrastructure.ai.probe_prompt import (
    PROBE_MAX_TOKENS,
    PROBE_SYSTEM_PROMPT,
    probe_user_prompt,
)
from app.module.agent.protocol.chat_generator_protocol import (
    ChatResult,
    ChatStreamListener,
)
from app.module.knowledge.exception.domain_error import (
    AiContextWindowError,
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

logger = logging.getLogger(__name__)

# Finish reasons that mean "the output cap was reached".
_LENGTH_FINISH = frozenset({"length"})
# Finish reasons that mean "the context window filled while generating":
# Mistral's ``model_length`` and Z.ai's ``model_context_window_exceeded``.
_CONTEXT_FINISH = frozenset({"model_length", "model_context_window_exceeded"})


@dataclass(frozen=True)
class SdkReply:
    """One non-streaming answer, already turned into plain dicts.

    ``message`` is the first choice's assistant message as the vendor sent it
    (``content`` may be a string or a chunk list), or ``None`` when the body
    had no usable choice.
    """

    message: dict[str, Any] | None
    finish_reason: str | None
    usage: dict[str, Any] | None
    model: str | None
    status_code: int
    request_id: str | None


@dataclass(frozen=True)
class SdkChunk:
    """One streamed event of the first choice, as plain dicts."""

    delta: dict[str, Any]
    finish_reason: str | None
    usage: dict[str, Any] | None
    model: str | None


@dataclass(frozen=True)
class SdkStream:
    """An open stream: its response metadata and its chunk iterator."""

    status_code: int | None
    request_id: str | None
    chunks: AsyncIterator[SdkChunk]


@dataclass(frozen=True)
class HttpFailure:
    """The vendor answered with a non-2xx status (or an error event)."""

    status_code: int
    body: bytes
    request_id: str | None = None
    retry_after: str | None = None


@dataclass(frozen=True)
class TransportFailure:
    """No answer arrived: a connection, TLS, or timeout failure."""

    error_type: str
    message: str
    timeout: bool
    retryable: bool


@dataclass(frozen=True)
class MalformedFailure:
    """A 2xx answer whose body or stream the SDK could not read."""

    reason: str
    status_code: int | None = None
    request_id: str | None = None


Failure = HttpFailure | TransportFailure | MalformedFailure


class _CallLog:
    """The identifiers every log line of one provider call carries."""

    def __init__(self, provider: str, operation: str, model: str, *, stream: bool) -> None:
        self.provider = provider
        self.operation = operation
        self.model = model or "-"
        self.stream = stream
        self.call_id = uuid4().hex[:12]
        self.started = time.monotonic()

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def started_line(self, payload: dict[str, Any], timeout_seconds: float) -> None:
        logger.info(
            "provider request started provider=%s operation=%s call_id=%s model=%s "
            "stream=%s messages=%d tools=%d max_tokens=%s temperature=%s "
            "reasoning_effort=%s timeout_s=%s",
            self.provider,
            self.operation,
            self.call_id,
            self.model,
            self.stream,
            len(payload.get("messages") or []),
            len(payload.get("tools") or []),
            payload.get("max_tokens", "-"),
            payload.get("temperature", "-"),
            payload.get("reasoning_effort", "-"),
            timeout_seconds,
        )

    def completed_line(
        self,
        *,
        status_code: int | None,
        request_id: str | None,
        finish_reason: str,
        response_model: str,
        text_chars: int,
        reasoning_chars: int,
        tool_names: list[str],
        chunks: int | None,
        usage: dict[str, int],
    ) -> None:
        logger.info(
            "provider request completed provider=%s operation=%s call_id=%s model=%s "
            "stream=%s status=%s duration_ms=%d request_id=%s finish_reason=%s "
            "response_model=%s text_chars=%d reasoning_chars=%d tool_calls=%d "
            "tool_names=%s chunks=%s prompt_tokens=%d completion_tokens=%d "
            "cached_tokens=%d",
            self.provider,
            self.operation,
            self.call_id,
            self.model,
            self.stream,
            status_code if status_code is not None else "-",
            self.elapsed_ms(),
            request_id or "-",
            finish_reason or "-",
            response_model or "-",
            text_chars,
            reasoning_chars,
            len(tool_names),
            ",".join(tool_names) if tool_names else "-",
            chunks if chunks is not None else "-",
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", 0),
            usage.get("prompt_cache_hit_tokens", 0),
        )

    def invalid_line(
        self,
        *,
        reason: str,
        status_code: int | None,
        request_id: str | None,
        finish_reason: str | None = None,
        reasoning_chars: int = 0,
    ) -> None:
        logger.warning(
            "provider response invalid provider=%s operation=%s call_id=%s model=%s "
            "stream=%s status=%s duration_ms=%d request_id=%s finish_reason=%s "
            "reasoning_chars=%d reason=%s",
            self.provider,
            self.operation,
            self.call_id,
            self.model,
            self.stream,
            status_code if status_code is not None else "-",
            self.elapsed_ms(),
            request_id or "-",
            finish_reason or "-",
            reasoning_chars,
            reason,
        )


def _error_fields(body: bytes) -> tuple[str | None, str | None, str | None]:
    """Return the vendor's bounded ``(code, type, message)``, never the raw body.

    Z.ai nests them under ``error``; Mistral sends them at the top level
    (``{"object": "error", "message": ..., "type": ..., "code": ...}``).
    """
    try:
        payload = json.loads(body[:8192].decode("utf-8", "ignore"))
    except ValueError:
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    error = payload.get("error")
    source = error if isinstance(error, dict) else payload
    message = source.get("message")
    if not isinstance(message, str) and isinstance(payload.get("detail"), str):
        message = payload["detail"]
    code = source.get("code")
    return (
        _clip_error_text(str(code) if isinstance(code, (int, str)) else None),
        _clip_error_text(source.get("type")),
        _clip_error_text(message),
    )


class VendorChatClient(ABC):
    """A chat client on one vendor SDK; subclasses supply the SDK calls."""

    configured = True
    # The provider kind, also the ``extra_content`` namespace this client owns.
    provider: str = ""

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
        reasoning_effort: str | None = None,
        brief_reasoning_effort: str = "",
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.timeout_seconds = timeout_seconds
        # The shared background cap (text, JSON, brief) and the agent chat cap
        # the provider factory resolved: the endpoint's explicit cap, else the
        # catalog's maximum output. 0 omits ``max_tokens`` on a chat call, so
        # an unknown model gets the vendor's own limit.
        self.max_tokens = max_tokens
        self.chat_max_tokens = chat_max_tokens or 0
        self.temperature = temperature
        # The endpoint's effort, sent through the vendor's reasoning switch.
        # Empty means "omit": the vendor's default applies.
        self.reasoning_effort = reasoning_effort
        # The effort ``complete_brief`` sends: the model's lowest documented
        # effort, or empty (the vendor default) for an unknown model.
        self.brief_reasoning_effort = brief_reasoning_effort

    @property
    def max_output_tokens(self) -> int:
        """The completion-token cap for one agent chat call; 0 means unlimited."""
        return self.chat_max_tokens

    # -- what a vendor adapter supplies ------------------------------------

    @abstractmethod
    def _reasoning_fields(self, effort: str | None) -> tuple[dict[str, Any], bool]:
        """Return the vendor's reasoning request fields and whether reasoning is on.

        ``effort`` is the trimmed effort, or ``None`` to omit it. While
        reasoning is (or may be) on, no ``temperature`` is sent.
        """

    @abstractmethod
    async def _send(self, payload: dict[str, Any]) -> SdkReply:
        """Send one non-streaming request through the SDK."""

    @abstractmethod
    def _open_stream(self, payload: dict[str, Any]) -> AbstractAsyncContextManager[SdkStream]:
        """Open one streaming request through the SDK; closing it ends the stream."""

    @abstractmethod
    def _classify(self, exc: BaseException) -> Failure | None:
        """Map an SDK or transport exception; ``None`` re-raises it unchanged."""

    @abstractmethod
    def _replay_assistant(self, message: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
        """Return a stored assistant message in the vendor's wire form.

        ``own`` is the message's ``extra_content[self.provider]`` this client
        stored. The result must depend on ``message`` alone.
        """

    @abstractmethod
    def _reasoning_extra(self, reasoning: str, signature: str | None) -> dict[str, Any] | None:
        """Return the ``extra_content`` value that lets a reply's reasoning replay."""

    def _reasoning_signature(self, content: object) -> str | None:
        """Return a reasoning signature carried in ``content``, if any."""
        del content
        return None

    # -- request building ---------------------------------------------------

    def _payload(
        self,
        *,
        model: str | None,
        reasoning_effort: str | None,
        max_tokens: int | None,
        chat: bool,
    ) -> dict[str, Any]:
        value = self.reasoning_effort if reasoning_effort is None else reasoning_effort
        effort = value.strip() if isinstance(value, str) and value.strip() else None
        fields, reasoning_on = self._reasoning_fields(effort)
        payload: dict[str, Any] = {"model": model or self.model_name}
        if not reasoning_on:
            payload["temperature"] = self.temperature
        if max_tokens is not None:
            cap = max_tokens
        elif chat:
            cap = self.chat_max_tokens
        else:
            cap = self.max_tokens
        if cap:
            payload["max_tokens"] = cap
        payload.update(fields)
        return payload

    def _request_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return the transcript in this vendor's wire form.

        Images a tool returned move into a user message (the Chat Completions
        ``tool`` message carries text only); this client's stored reasoning is
        restored on its own assistant messages; every ``extra_content`` is then
        removed, so another provider's state never reaches this vendor.
        """
        prepared: list[dict[str, Any]] = []
        for message in openai_tool_image_messages(messages):
            extra = message.get("extra_content")
            own = extra.get(self.provider) if isinstance(extra, dict) else None
            if message.get("role") == "assistant" and isinstance(own, dict):
                message = self._replay_assistant(message, own)
            prepared.append(message)
        return _without_extra_content(prepared)

    # -- knowledge-slice completions ------------------------------------------

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete(system_prompt, user_prompt, operation="complete_text")

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete(
            system_prompt, user_prompt, operation="complete_json", json_mode=True
        )

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        """Run a capped completion at the model's lowest reasoning setting."""
        return await self._complete(
            system_prompt,
            user_prompt,
            operation="complete_brief",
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
        """Run one small non-streaming generation to validate a connection.

        A reasoning model may spend the budget thinking, or answer with
        reasoning alone: the endpoint, key, model, and effort all answered,
        so the probe passes.
        """
        return await self._complete(
            PROBE_SYSTEM_PROMPT,
            probe_user_prompt(prompt),
            operation="probe",
            model=model,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            probe=True,
        )

    async def _complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        operation: str,
        json_mode: bool = False,
        model: str | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        probe: bool = False,
    ) -> AiCompletion:
        payload = self._payload(
            model=model,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
            chat=False,
        )
        payload["messages"] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        log = _CallLog(self.provider, operation, payload["model"], stream=False)
        reply = await self._send_once(payload, log)
        message = reply.message
        text, _ = _split_content(message.get("content")) if message is not None else (None, "")
        if message is None or text is None:
            log.invalid_line(
                reason="malformed_response",
                status_code=reply.status_code,
                request_id=reply.request_id,
            )
            raise AiProviderError(
                "malformed completion response",
                status_code=reply.status_code,
                retryable=True,
                provider_request_id=reply.request_id,
            )
        reasoning = _reasoning_field(message)
        finish = reply.finish_reason or ""
        if not text.strip() and not (probe and (reasoning or finish in _LENGTH_FINISH)):
            raise self._empty_answer(
                log,
                finish=finish,
                reasoning_chars=len(reasoning),
                max_tokens=payload.get("max_tokens"),
                status_code=reply.status_code,
                request_id=reply.request_id,
            )
        usage = _normalize_usage(reply.usage)
        result = AiCompletion(
            text=text.strip(),
            model=reply.model or payload["model"],
            usage=usage,
        )
        log.completed_line(
            status_code=reply.status_code,
            request_id=reply.request_id,
            finish_reason=finish or "stop",
            response_model=result.model,
            text_chars=len(result.text),
            reasoning_chars=len(reasoning),
            tool_names=[],
            chunks=None,
            usage=usage,
        )
        return result

    # -- agent chat -------------------------------------------------------------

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
        payload = self._payload(model=model, reasoning_effort=None, max_tokens=None, chat=True)
        payload["messages"] = self._request_messages(messages)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if stream or listener is not None:
            return await self._stream_chat(payload, listener or ChatStreamListener())
        return await self._chat_once(payload)

    async def _chat_once(self, payload: dict[str, Any]) -> ChatResult:
        log = _CallLog(self.provider, "chat", payload["model"], stream=False)
        reply = await self._send_once(payload, log)
        message = reply.message
        text, _ = _split_content(message.get("content")) if message is not None else (None, "")
        if message is None or text is None:
            log.invalid_line(
                reason="malformed_response",
                status_code=reply.status_code,
                request_id=reply.request_id,
            )
            raise AiProviderError(
                "malformed chat response",
                status_code=reply.status_code,
                retryable=True,
                provider_request_id=reply.request_id,
            )
        reasoning = _reasoning_field(message)
        tool_calls = _parse_tool_calls(message.get("tool_calls"))
        finish = reply.finish_reason or ""
        if not text.strip() and not tool_calls:
            raise self._empty_answer(
                log,
                finish=finish,
                reasoning_chars=len(reasoning),
                max_tokens=payload.get("max_tokens"),
                status_code=reply.status_code,
                request_id=reply.request_id,
            )
        extra = self._reasoning_extra(reasoning, self._reasoning_signature(message.get("content")))
        return self._chat_result(
            log,
            text=text,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish=finish,
            model=reply.model or payload["model"],
            usage=_normalize_usage(reply.usage),
            extra=extra,
            status_code=reply.status_code,
            request_id=reply.request_id,
            chunks=None,
        )

    async def _stream_chat(
        self,
        payload: dict[str, Any],
        listener: ChatStreamListener,
    ) -> ChatResult:
        log = _CallLog(self.provider, "chat", payload["model"], stream=True)
        log.started_line(payload, self.timeout_seconds)
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        signature: str | None = None
        call_slots: dict[int, dict[str, str]] = {}
        finish = ""
        usage: dict[str, int] = {}
        model_name = str(payload["model"])
        chunk_count = 0
        status_code: int | None = None
        request_id: str | None = None
        # The per-read timeout restarts on every byte, so a stream must also
        # deliver an event within ``timeout_seconds`` of the previous one.
        idle_limit = max(1.0, float(self.timeout_seconds))
        async with contextlib.AsyncExitStack() as stack:
            try:
                opened = await stack.enter_async_context(self._open_stream(payload))
            except Exception as exc:
                raise self._failure(exc, log) from exc
            status_code, request_id = opened.status_code, opened.request_id
            while True:
                try:
                    async with asyncio.timeout(idle_limit):
                        chunk = await anext(opened.chunks)
                except StopAsyncIteration:
                    break
                except TimeoutError as exc:
                    raise self._failure_from(
                        TransportFailure(
                            error_type="ReadTimeout",
                            message="stream made no progress within the timeout",
                            timeout=True,
                            retryable=True,
                        ),
                        log,
                    ) from exc
                except Exception as exc:
                    raise self._failure(exc, log, status_code, request_id) from exc
                chunk_count += 1
                if chunk.usage:
                    usage = _normalize_usage(chunk.usage)
                if chunk.model:
                    model_name = chunk.model
                delta = chunk.delta
                reasoning_piece = _reasoning_field(delta)
                signature = self._reasoning_signature(delta.get("content")) or signature
                if reasoning_piece:
                    reasoning_parts.append(reasoning_piece)
                    await listener.on_reasoning(reasoning_piece)
                piece = _split_content(delta.get("content"))[0]
                if piece:
                    text_parts.append(piece)
                    await listener.on_text(piece)
                raw_calls = delta.get("tool_calls")
                if isinstance(raw_calls, list):
                    for call_delta in _accumulate_tool_calls(call_slots, raw_calls):
                        await listener.on_tool_call_delta(call_delta)
                if chunk.finish_reason:
                    finish = chunk.finish_reason
        text = "".join(text_parts)
        reasoning = "".join(reasoning_parts)
        if (
            call_slots
            and not finish
            and not text_parts
            and not reasoning_parts
            and not _streamed_tool_calls_complete(call_slots)
        ):
            # The connection closed before the vendor finished and before any
            # output reached the caller: partial tool-call arguments are not
            # an answer, so the call fails (and may switch to the backup).
            log.invalid_line(
                reason="truncated_stream", status_code=status_code, request_id=request_id
            )
            raise AiProviderError(
                "truncated stream",
                status_code=status_code,
                retryable=True,
                provider_request_id=request_id,
            )
        tool_calls = _build_streamed_tool_calls(call_slots)
        if not text.strip() and not tool_calls:
            raise self._empty_answer(
                log,
                finish=finish,
                reasoning_chars=len(reasoning),
                max_tokens=payload.get("max_tokens"),
                status_code=status_code,
                request_id=request_id,
            )
        return self._chat_result(
            log,
            text=text,
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish=finish,
            model=model_name,
            usage=usage,
            extra=self._reasoning_extra(reasoning, signature),
            status_code=status_code,
            request_id=request_id,
            chunks=chunk_count,
        )

    def _chat_result(
        self,
        log: _CallLog,
        *,
        text: str,
        reasoning: str,
        tool_calls: list[Any],
        finish: str,
        model: str,
        usage: dict[str, int],
        extra: dict[str, Any] | None,
        status_code: int | None,
        request_id: str | None,
        chunks: int | None,
    ) -> ChatResult:
        resolved_finish = finish or ("tool_calls" if tool_calls else "stop")
        raw_message = _raw_assistant_message(text, tool_calls)
        if extra:
            raw_message["extra_content"] = extra
        result = ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=resolved_finish,
            model=model,
            usage=usage,
            raw_assistant_message=raw_message,
            reasoning=reasoning,
            extra_content=extra,
        )
        log.completed_line(
            status_code=status_code,
            request_id=request_id,
            finish_reason=resolved_finish,
            response_model=model,
            text_chars=len(text),
            reasoning_chars=len(reasoning),
            tool_names=[call.name for call in tool_calls],
            chunks=chunks,
            usage=usage,
        )
        return result

    # -- failures ---------------------------------------------------------------

    async def _send_once(self, payload: dict[str, Any], log: _CallLog) -> SdkReply:
        """Send one request under the total deadline; map every SDK failure."""
        log.started_line(payload, self.timeout_seconds)
        try:
            async with asyncio.timeout(non_stream_deadline(self.timeout_seconds)):
                return await self._send(payload)
        except TimeoutError as exc:
            raise self._failure_from(
                TransportFailure(
                    error_type="ReadTimeout",
                    message="total request deadline exceeded",
                    timeout=True,
                    retryable=True,
                ),
                log,
            ) from exc
        except Exception as exc:
            raise self._failure(exc, log) from exc

    def _failure(
        self,
        exc: BaseException,
        log: _CallLog,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> BaseException:
        """Return the archive error for ``exc``, or ``exc`` itself when unknown."""
        if isinstance(exc, AiProviderError):
            return exc
        failure = self._classify(exc)
        if failure is None:
            return exc
        if isinstance(failure, MalformedFailure) and failure.status_code is None:
            failure = MalformedFailure(
                reason=failure.reason,
                status_code=status_code,
                request_id=failure.request_id or request_id,
            )
        return self._failure_from(failure, log)

    def _failure_from(self, failure: Failure, log: _CallLog) -> AiProviderError:
        if isinstance(failure, HttpFailure):
            return self._http_failure(failure, log)
        if isinstance(failure, TransportFailure):
            logger.warning(
                "provider request failed provider=%s operation=%s call_id=%s model=%s "
                "stream=%s status=network_error duration_ms=%d error_type=%s "
                "error_message=%r classification=%s retryable=%s",
                log.provider,
                log.operation,
                log.call_id,
                log.model,
                log.stream,
                log.elapsed_ms(),
                failure.error_type,
                _clip_error_text(failure.message) or "-",
                "timeout" if failure.timeout else "network_error",
                failure.retryable,
            )
            message = _clip_error_text(failure.message)
            return AiProviderError(
                f"network error ({failure.error_type}): {message or 'no detail'}",
                retryable=failure.retryable,
                provider_error_type=failure.error_type,
                provider_error_message=message,
            )
        log.invalid_line(
            reason=failure.reason,
            status_code=failure.status_code,
            request_id=failure.request_id,
        )
        return AiProviderError(
            failure.reason.replace("_", " "),
            status_code=failure.status_code,
            retryable=True,
            provider_request_id=failure.request_id,
        )

    def _http_failure(self, failure: HttpFailure, log: _CallLog) -> AiProviderError:
        """Classify a non-2xx answer; only bounded error fields are logged."""
        code, error_type, message = _error_fields(failure.body)
        context_window = self._is_context_error(failure.body, code)
        retryable = _is_retryable_status(failure.status_code)
        logger.warning(
            "provider request failed provider=%s operation=%s call_id=%s model=%s "
            "stream=%s status=%d duration_ms=%d request_id=%s error_code=%s "
            "error_type=%s error_message=%r body_bytes=%d classification=%s retryable=%s",
            log.provider,
            log.operation,
            log.call_id,
            log.model,
            log.stream,
            failure.status_code,
            log.elapsed_ms(),
            failure.request_id or "-",
            code or "-",
            error_type or "-",
            message or "-",
            len(failure.body),
            "context_window" if context_window else "http_error",
            retryable,
        )
        if context_window:
            return AiContextWindowError(
                f"HTTP {failure.status_code}: context window exceeded",
                status_code=failure.status_code,
                provider_request_id=failure.request_id,
                provider_error_code=code,
                provider_error_type=error_type,
                provider_error_message=message,
            )
        detail = f"HTTP {failure.status_code}"
        if code:
            detail += f" ({code})"
        if message:
            detail += f": {message}"
        return AiProviderError(
            detail,
            status_code=failure.status_code,
            retryable=retryable,
            provider_request_id=failure.request_id,
            provider_error_code=code,
            provider_error_type=error_type,
            provider_error_message=message,
            retry_after_seconds=retry_after_seconds(failure.retry_after),
        )

    def _is_context_error(self, body: bytes, code: str | None) -> bool:
        """Whether an error answer says the prompt exceeds the context window."""
        del code
        return _is_context_window_error(body)

    def _empty_answer(
        self,
        log: _CallLog,
        *,
        finish: str,
        reasoning_chars: int,
        max_tokens: int | None,
        status_code: int | None,
        request_id: str | None,
    ) -> AiProviderError:
        """Classify a 2xx answer with no text and no tool call."""
        if finish in _LENGTH_FINISH:
            reason = "output_limit"
        elif finish in _CONTEXT_FINISH:
            reason = "context_window"
        else:
            reason = "empty_completion"
        log.invalid_line(
            reason=reason,
            status_code=status_code,
            request_id=request_id,
            finish_reason=finish,
            reasoning_chars=reasoning_chars,
        )
        if reason == "output_limit":
            # The model spent its budget (usually on reasoning): not an outage.
            return AiOutputLimitError(reasoning_chars=reasoning_chars, max_tokens=max_tokens)
        if reason == "context_window":
            return AiContextWindowError(
                "the context window filled before an answer",
                status_code=status_code,
                provider_request_id=request_id,
            )
        return AiEmptyResponseError(
            finish_reason=finish or None,
            reasoning_chars=reasoning_chars,
            status_code=status_code,
            provider_request_id=request_id,
        )


__all__ = [
    "Failure",
    "HttpFailure",
    "MalformedFailure",
    "SdkChunk",
    "SdkReply",
    "SdkStream",
    "TransportFailure",
    "VendorChatClient",
]
