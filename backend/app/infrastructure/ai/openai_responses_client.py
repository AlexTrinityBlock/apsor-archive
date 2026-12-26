"""OpenAI-compatible chat through the **Responses API**, on the official SDK.

The ``openai-responses`` provider kind talks to any server that implements
``POST /v1/responses`` (OpenAI's own API, and OpenAI-compatible servers that
serve it). Every request is one ``AsyncOpenAI.responses.create`` call of the
official ``openai`` SDK (https://github.com/openai/openai-python), built by
``openai_sdk.async_openai`` (``max_retries=0``, redirects off, no fingerprint
headers); the SDK builds the request, parses the SSE stream into typed events,
and raises its typed exceptions. The ``openai-compatible`` kind keeps the Chat
Completions client (``deepseek_client``) unchanged.

* Stateless: every request sends ``store=False`` and the whole conversation
  as ``input`` items; ``previous_response_id`` and ``conversation`` are never
  sent, so PostgreSQL stays the only transcript and the context stays
  append-only (each request is the previous one plus new items).
* Messages map onto input items in order: ``system``/``developer``/``user``
  messages are message items (text parts become ``input_text``, images
  ``input_image``); an assistant message becomes its text as an assistant
  message item followed by one ``function_call`` item per tool call; a ``tool``
  message becomes a ``function_call_output`` with the same ``call_id``.
  Images a tool returned move into one user message after the tool results,
  exactly as on the Chat Completions client (``openai_tool_image_messages``).
* Tools are function tools (``{"type": "function", "name", "description",
  "parameters", "strict": false}``); ``strict`` is sent as ``false`` because
  the Responses API defaults it to true, which would demand a strict schema.
* Reasoning: an effort is sent as ``reasoning={"effort": ...}`` and then no
  ``temperature``; chat also asks for ``summary: "auto"`` so a summary streams
  as reasoning. Chat requests ``include=["reasoning.encrypted_content"]``; the
  returned reasoning items that carry encrypted content are kept on the stored
  assistant message (``extra_content = {"openai_responses": {"origin":
  <base URL>, "reasoning": [...]}}``) and resent before that message's text
  and calls on later turns, so a reasoning model keeps its chain without
  server-side state. Only the endpoint origin that produced them receives
  them; every other client ignores or strips ``extra_content``.
* A 400 that names a field this request sent (``include``, the reasoning
  summary, ``reasoning``, or ``max_output_tokens``) is resent once without it,
  and the first three are then omitted for that endpoint and model for the
  rest of the process.
* ``status="incomplete"`` with ``max_output_tokens`` is a ``length`` finish;
  without text or a tool call it is ``AiOutputLimitError``. A ``failed``
  response, an ``error`` event, a non-2xx status, a transport failure, or a
  stream that ends without a terminal event before any usable output raises
  ``AiProviderError``, so ``FallbackTextGenerator`` can switch to the backup.

It never logs a key, a prompt, or a response body.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
import openai
from openai import AsyncOpenAI

from app.infrastructure.ai.deepseek_client import (
    _elapsed_ms,
    _http_error,
    _is_empty_event_error,
    _malformed_stream,
    _network_error,
    _parse_arguments,
    _response_request_id,
    _status_error,
    _stream_error_event,
    openai_tool_image_messages,
)
from app.infrastructure.ai.http_deadline import deadline_timeout, non_stream_deadline
from app.infrastructure.ai.openai_sdk import OMIT_SDK_HEADERS, async_openai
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
    AiEmptyResponseError,
    AiOutputLimitError,
    AiProviderError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

logger = logging.getLogger(__name__)

PROVIDER = "openai-responses"
# The key of this client's state inside a stored message's ``extra_content``.
EXTRA_CONTENT_KEY = "openai_responses"
ENCRYPTED_REASONING = "reasoning.encrypted_content"

# Optional request fields an endpoint and model rejected with a 400. Once a
# retry without the field succeeds, every later call in this process omits it.
_FIELD_REJECTED: set[tuple[str, str, str]] = set()
_FIELD_INCLUDE = "include"
_FIELD_SUMMARY = "summary"
_FIELD_REASONING = "reasoning"


def field_rejected(base_url: str, model: str, name: str) -> bool:
    """Return whether ``model`` at ``base_url`` rejected the optional field ``name``."""
    return (base_url.rstrip("/"), model, name) in _FIELD_REJECTED


def _to_dict(value: object) -> dict[str, Any] | None:
    """Return an SDK model as the dict the provider sent, extra fields included."""
    if isinstance(value, openai.BaseModel):
        return value.to_dict(warnings=False)
    return value if isinstance(value, dict) else None


def _create_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    """Turn one payload into ``responses.create`` arguments.

    Every key is a documented ``create`` parameter (``model``, ``input``,
    ``store``, ``temperature``, ``reasoning``, ``include``,
    ``max_output_tokens``, ``tools``, ``tool_choice``, ``text``, ``stream``);
    ``extra_headers`` removes the SDK's fingerprint headers (``openai_sdk``).
    """
    arguments = dict(payload)
    arguments["extra_headers"] = OMIT_SDK_HEADERS
    return arguments


# ----------------------------------------------------------------------
# Request translation
# ----------------------------------------------------------------------


def _text_of(content: object) -> str:
    """Return the text of a string or a list of text parts."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    texts: list[str] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") in {"text", "input_text", "output_text"}:
            text = part.get("text")
            if isinstance(text, str):
                texts.append(text)
    return "\n\n".join(texts)


def _input_parts(content: object) -> str | list[dict[str, Any]]:
    """Map one message's content onto Responses input content."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind in {"text", "input_text"}:
            text = part.get("text")
            if isinstance(text, str):
                parts.append({"type": "input_text", "text": text})
        elif kind == "image_url":
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            if isinstance(url, str) and url:
                detail = image.get("detail") if isinstance(image, dict) else None
                parts.append(
                    {
                        "type": "input_image",
                        "image_url": url,
                        "detail": detail if isinstance(detail, str) and detail else "auto",
                    }
                )
        elif kind == "image":
            source = part.get("source")
            if (
                isinstance(source, dict)
                and source.get("type") == "base64"
                and isinstance(source.get("media_type"), str)
                and isinstance(source.get("data"), str)
            ):
                parts.append(
                    {
                        "type": "input_image",
                        "image_url": f"data:{source['media_type']};base64,{source['data']}",
                        "detail": "auto",
                    }
                )
        elif kind == "input_image":
            parts.append(part)
    return parts


def _replayed_reasoning(message: dict[str, Any], origin: str) -> list[dict[str, Any]]:
    """Return the reasoning items this origin stored on an assistant message."""
    extra = message.get("extra_content")
    state = extra.get(EXTRA_CONTENT_KEY) if isinstance(extra, dict) else None
    if not isinstance(state, dict) or state.get("origin") != origin:
        return []
    items = state.get("reasoning")
    if not isinstance(items, list):
        return []
    return [
        dict(item)
        for item in items
        if isinstance(item, dict)
        and item.get("type") == "reasoning"
        and isinstance(item.get("encrypted_content"), str)
    ]


def _call_arguments(function: dict[str, Any]) -> str:
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        return arguments or "{}"
    return json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True)


def responses_input(messages: list[dict[str, Any]], *, origin: str) -> list[dict[str, Any]]:
    """Translate the stored message list into Responses ``input`` items.

    A pure function of its input: replaying the same transcript always gives
    the same request, so an appended turn only appends items.
    """
    items: list[dict[str, Any]] = []
    for message in openai_tool_image_messages(messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": str(message.get("tool_call_id") or ""),
                    "output": _text_of(content),
                }
            )
            continue
        if role == "assistant":
            items.extend(_replayed_reasoning(message, origin))
            text = _text_of(content)
            if text:
                items.append({"role": "assistant", "content": text})
            calls = message.get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                function = function if isinstance(function, dict) else {}
                items.append(
                    {
                        "type": "function_call",
                        "call_id": str(call.get("id") or ""),
                        "name": str(function.get("name") or ""),
                        "arguments": _call_arguments(function),
                    }
                )
            continue
        if role in {"system", "developer", "user"}:
            items.append({"role": role, "content": _input_parts(content)})
    return items


def responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate Chat Completions function tools into Responses function tools."""
    translated: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        source = function if isinstance(function, dict) else tool
        name = source.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        parameters = source.get("parameters")
        entry: dict[str, Any] = {
            "type": "function",
            "name": name,
            "parameters": (
                parameters if isinstance(parameters, dict) else {"type": "object", "properties": {}}
            ),
            "strict": False,
        }
        description = source.get("description")
        if isinstance(description, str) and description:
            entry["description"] = description
        translated.append(entry)
    return translated


# ----------------------------------------------------------------------
# Response parsing
# ----------------------------------------------------------------------


@dataclass
class _Output:
    """What one response's ``output`` items say."""

    text: str = ""
    tool_calls: list[ChatToolCall] = field(default_factory=list)
    reasoning: str = ""
    reasoning_items: list[dict[str, Any]] = field(default_factory=list)


def _reasoning_text(item: dict[str, Any]) -> str:
    """Return a reasoning item's summary text, else its raw reasoning text."""
    for key, kind in (("summary", "summary_text"), ("content", "reasoning_text")):
        parts = item.get(key)
        if not isinstance(parts, list):
            continue
        texts = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and part.get("type") == kind
            and isinstance(part.get("text"), str)
        ]
        if texts:
            return "\n\n".join(texts)
    return ""


def _replay_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """Keep a reasoning item only when its encrypted content can be resent."""
    encrypted = item.get("encrypted_content")
    if not isinstance(encrypted, str) or not encrypted:
        return None
    summary = item.get("summary")
    kept: dict[str, Any] = {
        "type": "reasoning",
        "summary": summary if isinstance(summary, list) else [],
        "encrypted_content": encrypted,
    }
    if isinstance(item.get("id"), str) and item["id"]:
        kept["id"] = item["id"]
    return kept


def parse_output(items: list[Any]) -> _Output:
    """Fold ``output`` items into text, tool calls, and reasoning."""
    texts: list[str] = []
    reasoning: list[str] = []
    output = _Output()
    for index, raw in enumerate(items):
        item = _to_dict(raw)
        if item is None:
            continue
        kind = item.get("type")
        if kind == "message":
            content = item.get("content")
            for part in content if isinstance(content, list) else []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
                elif part.get("type") == "refusal" and isinstance(part.get("refusal"), str):
                    texts.append(part["refusal"])
        elif kind == "function_call":
            raw_arguments = item.get("arguments")
            raw_arguments = raw_arguments if isinstance(raw_arguments, str) else ""
            parsed, parse_error = _parse_arguments(raw_arguments)
            output.tool_calls.append(
                ChatToolCall(
                    call_id=str(item.get("call_id") or item.get("id") or f"call_{index}"),
                    name=str(item.get("name") or "unknown"),
                    arguments=parsed,
                    raw_arguments=raw_arguments or "{}",
                    parse_error=parse_error,
                )
            )
        elif kind == "reasoning":
            text = _reasoning_text(item)
            if text:
                reasoning.append(text)
            kept = _replay_item(item)
            if kept is not None:
                output.reasoning_items.append(kept)
    output.text = "".join(texts)
    output.reasoning = "\n\n".join(reasoning)
    return output


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def normalize_usage(raw: object) -> dict[str, int]:
    """Map Responses ``usage`` onto the repository's OpenAI-shaped keys.

    ``input_tokens`` includes the cached tokens, as ``prompt_tokens`` does on
    Chat Completions; ``output_tokens`` includes the reasoning tokens.
    """
    if not isinstance(raw, dict):
        return {}
    prompt = _int(raw.get("input_tokens"))
    output = _int(raw.get("output_tokens"))
    input_details = raw.get("input_tokens_details")
    output_details = raw.get("output_tokens_details")
    cached = _int(input_details.get("cached_tokens")) if isinstance(input_details, dict) else 0
    reasoning = (
        _int(output_details.get("reasoning_tokens")) if isinstance(output_details, dict) else 0
    )
    usage = {
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "total_tokens": _int(raw.get("total_tokens")) or prompt + output,
        "prompt_cache_hit_tokens": cached,
        "cached_tokens": cached,
    }
    if reasoning > 0:
        usage["reasoning_tokens"] = reasoning
    return usage


def _finish_reason(response: dict[str, Any], tool_calls: list[ChatToolCall]) -> str:
    if response.get("status") == "incomplete":
        details = response.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if reason == "content_filter":
            return "content_filter"
        # ``max_output_tokens`` (and an unnamed stop) is the output limit.
        return "length" if reason in {None, "max_output_tokens"} else str(reason)
    if tool_calls:
        return "tool_calls"
    return "stop"


def _response_model(response: dict[str, Any]) -> str | None:
    model = response.get("model")
    return model if isinstance(model, str) and model else None


@dataclass
class _StreamState:
    """Everything one stream has delivered so far."""

    text_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    reasoning_part_key: tuple[object, object] | None = None
    # Function calls by ``output_index``; ``position`` is the call's index in
    # the result's ``tool_calls`` (the order the items appear in).
    calls: dict[int, dict[str, Any]] = field(default_factory=dict)
    done_items: dict[int, dict[str, Any]] = field(default_factory=dict)
    final: dict[str, Any] | None = None
    model: str = ""
    events: int = 0
    first_event_ms: int | None = None

    def call_slot(self, output_index: int) -> dict[str, Any]:
        slot = self.calls.get(output_index)
        if slot is None:
            slot = {
                "position": len(self.calls),
                "call_id": "",
                "name": "",
                "arguments": "",
                "named": False,
            }
            self.calls[output_index] = slot
        return slot

    def output_items(self) -> list[dict[str, Any]]:
        """The final output: the terminal response's, else what the stream built."""
        if self.final is not None:
            output = self.final.get("output")
            if isinstance(output, list) and output:
                return [item for item in output if isinstance(item, dict)]
        if self.done_items:
            return [self.done_items[index] for index in sorted(self.done_items)]
        items: list[dict[str, Any]] = []
        if self.text_parts:
            items.append(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "".join(self.text_parts)}],
                }
            )
        for index in sorted(self.calls):
            slot = self.calls[index]
            items.append(
                {
                    "type": "function_call",
                    "call_id": slot["call_id"],
                    "name": slot["name"],
                    "arguments": slot["arguments"],
                }
            )
        return items

    def calls_complete(self) -> bool:
        """Whether every streamed call has a name and a whole JSON object."""
        for slot in self.calls.values():
            if not slot["name"] or not str(slot["arguments"]).strip():
                return False
            if _parse_arguments(slot["arguments"])[1] is not None:
                return False
        return True


@dataclass(frozen=True)
class _Call:
    """One finished non-streaming request: the context its result is logged with."""

    call_id: str
    status_code: int
    request_id: str | None
    started: float


def _int_field(event: dict[str, Any], name: str) -> int:
    value = event.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


# ----------------------------------------------------------------------
# The client
# ----------------------------------------------------------------------


class OpenAIResponsesClient:
    """The only place that knows the OpenAI Responses API contract."""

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
        reasoning_effort: str | None = None,
        brief_reasoning_effort: str = "",
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model_name = model
        self.timeout_seconds = timeout_seconds
        # Summaries and JSON extraction keep the smaller extraction budget;
        # chat sends the endpoint cap or the catalog maximum, and an unknown
        # model (0) omits ``max_output_tokens`` so the server's limit applies.
        self.max_tokens = max_tokens
        self.chat_max_tokens = chat_max_tokens or 0
        self._chat_cap_rejected = False
        self.temperature = temperature
        # Free text from the endpoint row; empty omits ``reasoning``.
        self.reasoning_effort = reasoning_effort
        # The effort ``complete_brief`` sends: the model's lowest documented
        # effort, or empty (omit) for a model the catalog does not know.
        self.brief_reasoning_effort = brief_reasoning_effort

    def _client(self) -> AsyncOpenAI:
        """Build the SDK client for one call (see ``openai_sdk``)."""
        return async_openai(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout_seconds=self.timeout_seconds,
        )

    @property
    def max_output_tokens(self) -> int:
        """The output-token cap for one agent chat call; 0 means unlimited."""
        if self._chat_cap_rejected:
            return 0
        return self.chat_max_tokens

    # -- request building ------------------------------------------------

    def _rejected(self, model: str, name: str) -> bool:
        return field_rejected(self.base_url, model, name)

    def _effective_effort(self, override: str | None, model: str) -> str | None:
        if self._rejected(model, _FIELD_REASONING):
            return None
        value = self.reasoning_effort if override is None else override
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    def _base_payload(
        self,
        model: str | None,
        *,
        chat: bool = False,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        name = model or self.model_name
        payload: dict[str, Any] = {"model": name, "store": False}
        effort = self._effective_effort(reasoning_effort, name)
        if effort is None:
            payload["temperature"] = self.temperature
        else:
            # An effort lets the model control sampling: reasoning models
            # reject a non-default temperature.
            reasoning: dict[str, Any] = {"effort": effort}
            if chat and not self._rejected(name, _FIELD_SUMMARY):
                reasoning["summary"] = "auto"
            payload["reasoning"] = reasoning
        if chat and not self._rejected(name, _FIELD_INCLUDE):
            payload["include"] = [ENCRYPTED_REASONING]
        cap = (
            max_tokens
            if max_tokens is not None
            else (self.chat_max_tokens if chat else self.max_tokens)
        )
        if cap and not (chat and self._chat_cap_rejected):
            payload["max_output_tokens"] = cap
        return payload

    def _retry_payload(
        self,
        payload: dict[str, Any],
        exc: openai.BadRequestError,
        *,
        allow_cap_drop: bool,
    ) -> dict[str, Any] | None:
        """Return the payload to resend after a 400 that names a sent field.

        Each field is removed at most once, so a call sends at most five
        requests; ``None`` fails the call with the 400.
        """
        if exc.status_code != 400:
            return None
        body = exc.response.content.lower()
        model = str(payload.get("model") or self.model_name)
        trimmed = dict(payload)
        reasoning = payload.get("reasoning")
        if "include" in payload and _names_include(body):
            trimmed.pop("include")
            dropped = _FIELD_INCLUDE
        elif isinstance(reasoning, dict) and "summary" in reasoning and b"summar" in body:
            trimmed["reasoning"] = {k: v for k, v in reasoning.items() if k != "summary"}
            dropped = _FIELD_SUMMARY
        elif "reasoning" in payload and b"reasoning" in body:
            trimmed.pop("reasoning")
            dropped = _FIELD_REASONING
        elif allow_cap_drop and "max_output_tokens" in payload and b"max_output_tokens" in body:
            trimmed.pop("max_output_tokens")
            self._chat_cap_rejected = True
            dropped = "max_output_tokens"
        else:
            return None
        if dropped != "max_output_tokens":
            _FIELD_REJECTED.add((self.base_url, model, dropped))
        logger.warning(
            "provider rejected a request field; retrying without it "
            "provider=%s model=%s field=%s status=400",
            PROVIDER,
            model or "-",
            dropped,
        )
        return trimmed

    async def _create(
        self,
        client: AsyncOpenAI,
        payload: dict[str, Any],
        *,
        allow_cap_drop: bool,
    ) -> tuple[Any, dict[str, Any]]:
        """Send one non-streaming request; return the raw response and payload."""
        while True:
            try:
                raw = await client.responses.with_raw_response.create(**_create_arguments(payload))
            except openai.BadRequestError as exc:
                retry = self._retry_payload(payload, exc, allow_cap_drop=allow_cap_drop)
                if retry is None:
                    raise
                payload = retry
                continue
            return raw, payload

    async def _respond(
        self,
        payload: dict[str, Any],
        *,
        operation: str,
        allow_cap_drop: bool,
    ) -> tuple[dict[str, Any], dict[str, Any], _Call]:
        """Run one non-streaming request; return the response, payload, and context."""
        call_id = uuid4().hex[:12]
        model = str(payload.get("model") or self.model_name)
        started = time.monotonic()
        _log_started(operation, call_id, model, False, payload, self.timeout_seconds)
        try:
            async with (
                asyncio.timeout(non_stream_deadline(self.timeout_seconds)),
                self._client() as client,
            ):
                raw, payload = await self._create(client, payload, allow_cap_drop=allow_cap_drop)
        except openai.APIStatusError as exc:
            raise _status_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
                provider=PROVIDER,
            ) from None
        except (openai.APIConnectionError, TimeoutError) as exc:
            raise _network_error(
                exc if isinstance(exc, openai.APIConnectionError) else deadline_timeout(),
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                started=started,
                provider=PROVIDER,
            ) from exc
        http_response = raw.http_response
        status_code = http_response.status_code
        request_id = _response_request_id(http_response)
        try:
            parsed = raw.parse()
        except ValueError:
            parsed = None
        response = _to_dict(parsed)
        if response is None or not isinstance(response.get("output"), list):
            _log_invalid(
                operation,
                call_id,
                model,
                False,
                status_code,
                request_id,
                started,
                "malformed_response",
            )
            raise AiProviderError(
                "malformed response",
                status_code=status_code,
                provider_request_id=request_id,
            )
        if response.get("status") == "failed":
            raise _failed_error(
                response,
                operation=operation,
                call_id=call_id,
                model=model,
                stream=False,
                status_code=status_code,
                request_id=request_id,
                started=started,
            )
        return response, payload, _Call(call_id, status_code, request_id, started)

    # -- the knowledge slice's text surface --------------------------------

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
        payload = self._base_payload(
            model, reasoning_effort=reasoning_effort, max_tokens=max_tokens
        )
        payload["input"] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload["stream"] = False
        if json_mode:
            payload["text"] = {"format": {"type": "json_object"}}
        response, payload, call = await self._respond(
            payload, operation=operation, allow_cap_drop=False
        )
        request_model = str(payload.get("model") or self.model_name)
        output = parse_output(response["output"])
        finish = _finish_reason(response, output.tool_calls)
        text = output.text
        if not text.strip() and not (allow_truncated and finish == "length"):
            # A probe on a reasoning model may spend the whole budget thinking:
            # the endpoint, key, model, and effort still answered.
            output_limit = finish == "length"
            _log_invalid(
                operation,
                call.call_id,
                request_model,
                False,
                call.status_code,
                call.request_id,
                call.started,
                "output_limit" if output_limit else "empty_completion",
            )
            if output_limit:
                raise AiOutputLimitError(
                    reasoning_chars=len(output.reasoning),
                    max_tokens=payload.get("max_output_tokens"),
                )
            raise AiProviderError(
                "empty completion",
                status_code=call.status_code,
                retryable=True,
                provider_request_id=call.request_id,
            )
        result = AiCompletion(
            text=text.strip(),
            model=_response_model(response) or request_model,
            usage=normalize_usage(response.get("usage")),
        )
        _log_completed(
            operation,
            call,
            request_model,
            stream=False,
            finish_reason=finish,
            response_model=result.model,
            text_chars=len(result.text),
            tool_names=[],
            usage=result.usage,
        )
        return result

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete(
            system_prompt=system_prompt, user_prompt=user_prompt, json_mode=False
        )

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion:
        return await self._complete(
            system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True
        )

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion:
        """Run a capped completion at the model's lowest documented effort."""
        return await self._complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
            max_tokens=max(16, max_tokens),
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

        A reasoning model that spends the whole budget thinking still answered:
        an incomplete response at the cap passes with empty text.
        """
        return await self._complete(
            system_prompt=PROBE_SYSTEM_PROMPT,
            user_prompt=probe_user_prompt(prompt),
            json_mode=False,
            model=model,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            allow_truncated=True,
        )

    # -- the agent's chat surface ------------------------------------------

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> ChatResult:
        """Run one chat response, optionally streaming to ``listener``."""
        payload = self._base_payload(model, chat=True)
        payload["input"] = responses_input(messages, origin=self.base_url)
        translated = responses_tools(tools)
        if translated:
            payload["tools"] = translated
            payload["tool_choice"] = "auto"
        should_stream = stream or listener is not None
        payload["stream"] = should_stream
        if should_stream:
            return await self._stream_chat(payload, listener or ChatStreamListener())
        response, payload, call = await self._respond(
            payload, operation="chat", allow_cap_drop=True
        )
        return self._chat_result(response, payload, call, stream=False)

    def _chat_result(
        self,
        response: dict[str, Any],
        payload: dict[str, Any],
        call: _Call,
        *,
        stream: bool,
        streamed_reasoning: str = "",
        events: int | None = None,
        first_event_ms: int | None = None,
        output_items: list[dict[str, Any]] | None = None,
    ) -> ChatResult:
        request_model = str(payload.get("model") or self.model_name)
        items = output_items if output_items is not None else response.get("output") or []
        output = parse_output(items)
        reasoning = output.reasoning or streamed_reasoning
        finish = _finish_reason(response, output.tool_calls)
        if not output.text.strip() and not output.tool_calls:
            output_limit = finish == "length"
            _log_invalid(
                "chat",
                call.call_id,
                request_model,
                stream,
                call.status_code,
                call.request_id,
                call.started,
                "output_limit" if output_limit else "empty_completion",
            )
            if output_limit:
                raise AiOutputLimitError(
                    reasoning_chars=len(reasoning),
                    max_tokens=payload.get("max_output_tokens"),
                )
            raise AiEmptyResponseError(
                finish_reason=finish or None,
                reasoning_chars=len(reasoning),
                status_code=call.status_code,
                provider_request_id=call.request_id,
            )
        extra_content = (
            {EXTRA_CONTENT_KEY: {"origin": self.base_url, "reasoning": output.reasoning_items}}
            if output.reasoning_items
            else None
        )
        usage = normalize_usage(response.get("usage"))
        response_model = _response_model(response) or request_model
        result = ChatResult(
            text=output.text,
            tool_calls=output.tool_calls,
            finish_reason=finish,
            model=response_model,
            usage=usage,
            raw_assistant_message=_raw_assistant_message(
                output.text, output.tool_calls, extra_content
            ),
            reasoning=reasoning,
            extra_content=extra_content,
        )
        _log_completed(
            "chat",
            call,
            request_model,
            stream=stream,
            finish_reason=finish,
            response_model=response_model,
            text_chars=len(output.text),
            tool_names=[tool_call.name for tool_call in output.tool_calls],
            usage=usage,
            events=events,
            first_event_ms=first_event_ms,
        )
        return result

    async def _stream_chat(
        self,
        payload: dict[str, Any],
        listener: ChatStreamListener,
    ) -> ChatResult:
        operation = "chat"
        call_id = uuid4().hex[:12]
        request_model = str(payload.get("model") or self.model_name)
        started = time.monotonic()
        state = _StreamState(model=request_model)
        status_code: int | None = None
        request_id: str | None = None
        _log_started(operation, call_id, request_model, True, payload, self.timeout_seconds)
        # The SDK's per-read timeout restarts on every byte, so a stream must
        # also deliver an event within ``timeout_seconds`` of the last one.
        idle_limit = max(1.0, float(self.timeout_seconds))
        last_progress = time.monotonic()
        try:
            async with self._client() as client:
                while True:
                    try:
                        async with client.responses.with_streaming_response.create(
                            **_create_arguments(payload)
                        ) as response:
                            status_code = response.status_code
                            request_id = _response_request_id(response.http_response)
                            events = aiter(await response.parse())
                            while True:
                                remaining = idle_limit - (time.monotonic() - last_progress)
                                try:
                                    async with asyncio.timeout(max(0.0, remaining)):
                                        event = await anext(events)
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
                                        provider=PROVIDER,
                                    ) from exc
                                except (openai.APIStatusError, openai.APIConnectionError):
                                    raise
                                except openai.APIError as exc:
                                    raise _stream_error_event(
                                        exc,
                                        operation=operation,
                                        call_id=call_id,
                                        model=request_model,
                                        status_code=status_code,
                                        request_id=request_id,
                                        started=started,
                                        provider=PROVIDER,
                                    ) from exc
                                except ValueError as exc:
                                    raise _malformed_stream(
                                        operation=operation,
                                        call_id=call_id,
                                        model=request_model,
                                        status_code=status_code,
                                        request_id=request_id,
                                        chunks=state.events,
                                        started=started,
                                        empty_event=_is_empty_event_error(exc),
                                        provider=PROVIDER,
                                    ) from exc
                                last_progress = time.monotonic()
                                data = _to_dict(event)
                                if data is None:
                                    continue
                                state.events += 1
                                if state.first_event_ms is None:
                                    state.first_event_ms = _elapsed_ms(started)
                                await self._on_event(
                                    data,
                                    state,
                                    listener,
                                    call_id=call_id,
                                    status_code=status_code,
                                    request_id=request_id,
                                    started=started,
                                )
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
                provider=PROVIDER,
            ) from None
        except openai.APIConnectionError as exc:
            raise _network_error(
                exc,
                operation=operation,
                call_id=call_id,
                model=request_model,
                stream=True,
                started=started,
                provider=PROVIDER,
            ) from exc

        if (
            state.final is None
            and not state.text_parts
            and not state.done_items
            and (not state.calls or not state.calls_complete())
        ):
            # The connection closed before a terminal event and before any
            # usable output: partial tool-call arguments are not an answer.
            _log_invalid(
                operation,
                call_id,
                request_model,
                True,
                status_code,
                request_id,
                started,
                "truncated_stream",
            )
            raise AiProviderError(
                "truncated stream",
                status_code=status_code,
                retryable=True,
                provider_request_id=request_id,
            )
        final = state.final or {"model": state.model}
        return self._chat_result(
            final,
            payload,
            _Call(call_id, status_code or 200, request_id, started),
            stream=True,
            streamed_reasoning="".join(state.reasoning_parts),
            events=state.events,
            first_event_ms=state.first_event_ms,
            output_items=state.output_items(),
        )

    async def _on_event(
        self,
        event: dict[str, Any],
        state: _StreamState,
        listener: ChatStreamListener,
        *,
        call_id: str,
        status_code: int | None,
        request_id: str | None,
        started: float,
    ) -> None:
        """Fold one stream event into ``state`` and notify the listener."""
        kind = event.get("type")
        if kind in {"response.created", "response.in_progress"}:
            response = event.get("response")
            if isinstance(response, dict) and _response_model(response):
                state.model = str(response["model"])
        elif kind in {"response.output_text.delta", "response.refusal.delta"}:
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                state.text_parts.append(delta)
                await listener.on_text(delta)
        elif kind in {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"}:
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                part_key = (
                    event.get("item_id"),
                    event.get("summary_index", event.get("content_index")),
                )
                if state.reasoning_parts and part_key != state.reasoning_part_key:
                    state.reasoning_parts.append("\n\n")
                    await listener.on_reasoning("\n\n")
                state.reasoning_part_key = part_key
                state.reasoning_parts.append(delta)
                await listener.on_reasoning(delta)
        elif kind == "response.output_item.added":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "function_call":
                slot = state.call_slot(_int_field(event, "output_index"))
                slot["call_id"] = str(item.get("call_id") or slot["call_id"])
                await self._call_delta(
                    slot, listener, name=item.get("name"), arguments=item.get("arguments")
                )
        elif kind == "response.function_call_arguments.delta":
            slot = state.call_slot(_int_field(event, "output_index"))
            await self._call_delta(slot, listener, name=None, arguments=event.get("delta"))
        elif kind == "response.function_call_arguments.done":
            slot = state.call_slot(_int_field(event, "output_index"))
            arguments = event.get("arguments")
            if not slot["arguments"] and isinstance(arguments, str):
                await self._call_delta(slot, listener, name=event.get("name"), arguments=arguments)
        elif kind == "response.output_item.done":
            item = event.get("item")
            if isinstance(item, dict):
                state.done_items[_int_field(event, "output_index")] = item
        elif kind in {"response.completed", "response.incomplete"}:
            response = event.get("response")
            state.final = response if isinstance(response, dict) else {}
            if _response_model(state.final) is None:
                state.final = {**state.final, "model": state.model}
        elif kind == "response.failed":
            response = event.get("response")
            raise _failed_error(
                response if isinstance(response, dict) else {},
                operation="chat",
                call_id=call_id,
                model=state.model,
                stream=True,
                status_code=status_code or 200,
                request_id=request_id,
                started=started,
            )
        elif kind == "error":
            error = {
                key: event[key]
                for key in ("code", "message", "param", "type")
                if isinstance(event.get(key), str)
            }
            raise _http_error(
                operation="chat",
                call_id=call_id,
                model=state.model,
                stream=True,
                status_code=status_code or 200,
                request_id=request_id,
                body=json.dumps({"error": error}, ensure_ascii=False).encode("utf-8"),
                started=started,
                provider=PROVIDER,
            )

    @staticmethod
    async def _call_delta(
        slot: dict[str, Any],
        listener: ChatStreamListener,
        *,
        name: object,
        arguments: object,
    ) -> None:
        """Record one function-call fragment and report it for display."""
        first_name: str | None = None
        if isinstance(name, str) and name and not slot["name"]:
            slot["name"] = name
        if slot["name"] and not slot["named"]:
            slot["named"] = True
            first_name = slot["name"]
        piece = arguments if isinstance(arguments, str) else ""
        slot["arguments"] += piece
        if piece or first_name is not None:
            await listener.on_tool_call_delta(
                ToolCallDelta(index=slot["position"], name=first_name, arguments=piece)
            )


# ----------------------------------------------------------------------
# Errors and logging
# ----------------------------------------------------------------------


def _names_include(body: bytes) -> bool:
    """Whether a 400 body rejects the ``include`` parameter, not just says "include".

    The error's ``param`` names it, or the message names the included value or
    calls ``include`` a parameter; "include" alone is an ordinary English word.
    """
    if b"encrypted_content" in body:
        return True
    try:
        payload = json.loads(body[:8192].decode("utf-8", "ignore"))
    except ValueError:
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict) and error.get("param") == "include":
        return True
    return b"include" in body and b"parameter" in body


def _failed_error(
    response: dict[str, Any],
    *,
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    status_code: int,
    request_id: str | None,
    started: float,
) -> AiProviderError:
    """Classify a ``failed`` response by its ``error`` object."""
    error = response.get("error")
    body = {"error": error if isinstance(error, dict) else {"message": "response failed"}}
    return _http_error(
        operation=operation,
        call_id=call_id,
        model=model,
        stream=stream,
        status_code=status_code,
        request_id=request_id,
        body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        started=started,
        provider=PROVIDER,
    )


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
            }
            for call in tool_calls
        ]
    if extra_content:
        message["extra_content"] = extra_content
    return message


def _log_started(
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> None:
    reasoning = payload.get("reasoning")
    logger.info(
        "provider request started provider=%s operation=%s call_id=%s model=%s "
        "stream=%s items=%d tools=%d max_output_tokens=%s effort=%s timeout_s=%s",
        PROVIDER,
        operation,
        call_id,
        model or "-",
        stream,
        len(payload.get("input") or []),
        len(payload.get("tools") or []),
        payload.get("max_output_tokens", "-"),
        reasoning.get("effort", "-") if isinstance(reasoning, dict) else "-",
        timeout_seconds,
    )


def _log_completed(
    operation: str,
    call: _Call,
    model: str,
    *,
    stream: bool,
    finish_reason: str,
    response_model: str,
    text_chars: int,
    tool_names: list[str],
    usage: dict[str, int],
    events: int | None = None,
    first_event_ms: int | None = None,
) -> None:
    logger.info(
        "provider request completed provider=%s operation=%s call_id=%s model=%s stream=%s "
        "status=%d duration_ms=%d request_id=%s finish_reason=%s response_model=%s "
        "text_chars=%d tool_calls=%d tool_names=%s events=%s first_event_ms=%s "
        "prompt_tokens=%d completion_tokens=%d cached_tokens=%d",
        PROVIDER,
        operation,
        call.call_id,
        model or "-",
        stream,
        call.status_code,
        _elapsed_ms(call.started),
        call.request_id or "-",
        finish_reason or "-",
        response_model or "-",
        text_chars,
        len(tool_names),
        ",".join(tool_names) if tool_names else "-",
        events if events is not None else "-",
        first_event_ms if first_event_ms is not None else "-",
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
        usage.get("prompt_cache_hit_tokens", 0),
    )


def _log_invalid(
    operation: str,
    call_id: str,
    model: str,
    stream: bool,
    status_code: int | None,
    request_id: str | None,
    started: float,
    reason: str,
) -> None:
    logger.warning(
        "provider response invalid provider=%s operation=%s call_id=%s model=%s "
        "stream=%s status=%s duration_ms=%d request_id=%s reason=%s",
        PROVIDER,
        operation,
        call_id,
        model or "-",
        stream,
        status_code if status_code is not None else "-",
        _elapsed_ms(started),
        request_id or "-",
        reason,
    )


__all__ = [
    "ENCRYPTED_REASONING",
    "EXTRA_CONTENT_KEY",
    "PROVIDER",
    "OpenAIResponsesClient",
    "field_rejected",
    "normalize_usage",
    "parse_output",
    "responses_input",
    "responses_tools",
]
