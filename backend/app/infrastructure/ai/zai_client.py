"""Z.ai GLM chat through the official ``zai-sdk`` (provider kind ``zai``).

Every request goes through ``zai.ZaiClient(...).chat.completions.create``
exactly as the Z.ai Python SDK guide shows
(https://docs.z.ai/guides/develop/python/introduction). The archive's request
flow, deadlines, and error classes live in ``vendor_chat.py``; this module
owns the SDK:

* ``max_retries=0``: the SDK retries timeouts, connection errors, 408, 409,
  429, and 5xx three times by default; the backup endpoint takes over instead;
* ``timeout`` from the deployment's Z.ai timeout, and
  ``http_client=httpx.Client(follow_redirects=False)`` (the guide's custom
  HTTP client option), so a redirect never resends the prompt and key;
* ``base_url`` from the endpoint row: the international
  ``https://api.z.ai/api/paas/v4`` by default, or the mainland China
  ``https://open.bigmodel.cn/api/paas/v4``.

The SDK is synchronous (it has no asyncio client), so each call runs in a
worker thread with ``asyncio.to_thread``, the pattern the Google adapters use.
A stream is read in its thread and handed to the event loop chunk by chunk;
leaving the stream closes its response, which ends the reading thread.

Reasoning (https://docs.z.ai/guides/capabilities/thinking-mode): ``thinking``
is ``{"type": "enabled" | "disabled"}`` and GLM-5.2 and later also take
``reasoning_effort``. The endpoint's effort maps as follows: empty omits both
(the model's default, thinking on); ``none`` or ``disabled`` sends thinking
``disabled``; ``enabled`` sends thinking ``enabled`` alone (models before
GLM-5.2); any other value sends thinking ``enabled`` plus that
``reasoning_effort``. A ``temperature`` is sent only while thinking is off.
The reply's ``reasoning_content`` reaches ``on_reasoning`` and
``ChatResult.reasoning``. Z.ai asks for it to be returned with later turns
(preserved thinking), so it is stored as ``extra_content["zai"]`` and sent back
as the assistant message's ``reasoning_content`` when this kind replays the
transcript.
"""

import asyncio
import contextlib
import copy
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
from zai import ZaiClient as ZaiSdkClient
from zai.core import (
    APIResponseError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    ZaiError,
)

# The SDK raises ``APIConnectionError`` for a transport failure but exports it
# only from the module that defines it (``zai.core`` lists its subclass
# ``APITimeoutError``).
from zai.core._errors import APIConnectionError

from app.infrastructure.ai.deepseek_client import _is_context_window_error
from app.infrastructure.ai.vendor_chat import (
    Failure,
    HttpFailure,
    MalformedFailure,
    SdkChunk,
    SdkReply,
    SdkStream,
    TransportFailure,
    VendorChatClient,
)

logger = logging.getLogger(__name__)

ZAI_DEFAULT_BASE_URL = "https://api.z.ai/api/paas/v4"
ZAI_CHINA_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
# Z.ai endpoints have no environment settings: the key lives only on the
# endpoint row, and these are the call timeout and the background text/JSON cap
# (GLM counts thinking against it).
ZAI_TIMEOUT_SECONDS = 120.0
ZAI_MAX_TOKENS = 4000

# Efforts that turn GLM thinking off, and the one that turns it on without
# a depth (models before GLM-5.2 accept no ``reasoning_effort``).
_THINKING_OFF = frozenset({"none", "disabled"})
_THINKING_ON = "enabled"
# Z.ai's error code for a prompt over the model's context window.
_CONTEXT_ERROR_CODES = frozenset({"1261"})


def _http_client(**options: Any) -> httpx.Client:
    """Return the HTTP client of one SDK call; redirects are not followed.

    ``options`` exist for tests, which pass an ``httpx.MockTransport``.
    """
    return httpx.Client(follow_redirects=False, **options)


def _request_id(response: httpx.Response | None) -> str | None:
    if response is None:
        return None
    for name in ("x-request-id", "x-log-id", "cf-ray"):
        value = response.headers.get(name)
        if value:
            return str(value)
    return None


def _dump(model: object) -> dict[str, Any]:
    """Return an SDK model as the JSON the vendor sent (``to_dict``)."""
    to_dict = getattr(model, "to_dict", None)
    if to_dict is None:
        return {}
    value = to_dict(warnings=False)
    return value if isinstance(value, dict) else {}


def _first_choice(body: dict[str, Any]) -> dict[str, Any] | None:
    choices = body.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0]
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


class ZaiClient(VendorChatClient):
    """The only place that knows the Z.ai GLM chat contract."""

    provider = "zai"

    def _sdk(self, http: httpx.Client) -> ZaiSdkClient:
        """Build the SDK client of one call around ``http``; the caller closes it."""
        return ZaiSdkClient(
            api_key=self.api_key,
            base_url=self.base_url or ZAI_DEFAULT_BASE_URL,
            timeout=self.timeout_seconds,
            max_retries=0,
            http_client=http,
        )

    def _reasoning_fields(self, effort: str | None) -> tuple[dict[str, Any], bool]:
        if effort is None:
            # GLM thinks by default; the model's default applies.
            return {}, True
        if effort in _THINKING_OFF:
            return {"thinking": {"type": "disabled"}}, False
        if effort == _THINKING_ON:
            return {"thinking": {"type": "enabled"}}, True
        return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}, True

    @staticmethod
    def _arguments(payload: dict[str, Any]) -> dict[str, Any]:
        """Return ``create`` arguments; the SDK edits image parts in place.

        ``create`` strips a data-URL prefix from image content inside the
        message dicts it is given, so it gets a copy and the caller's
        transcript (the stored conversation) stays untouched.
        """
        arguments = dict(payload)
        arguments["messages"] = copy.deepcopy(payload["messages"])
        return arguments

    async def _send(self, payload: dict[str, Any]) -> SdkReply:
        arguments = self._arguments(payload)

        def call() -> object:
            with _http_client() as http:
                return self._sdk(http).chat.completions.create(**arguments)

        response = await asyncio.to_thread(call)
        body = _dump(response)
        choice = _first_choice(body)
        message = choice.get("message") if choice is not None else None
        model = body.get("model")
        return SdkReply(
            message=message if isinstance(message, dict) else None,
            finish_reason=_text(choice.get("finish_reason")) if choice is not None else None,
            usage=body.get("usage") if isinstance(body.get("usage"), dict) else None,
            model=model if isinstance(model, str) and model else None,
            status_code=200,
            request_id=_text(body.get("request_id")) or _text(body.get("id")),
        )

    @contextlib.asynccontextmanager
    async def _open_stream(self, payload: dict[str, Any]) -> AsyncIterator[SdkStream]:
        arguments = self._arguments(payload)
        arguments["stream"] = True
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        http = _http_client()
        closed = False

        def put(kind: str, value: Any) -> None:
            if not closed:
                loop.call_soon_threadsafe(queue.put_nowait, (kind, value))

        def read() -> None:
            # Runs in a worker thread: the SDK's stream is a blocking iterator.
            try:
                stream = self._sdk(http).chat.completions.create(**arguments)
                put("open", getattr(stream, "response", None))
                for chunk in stream:
                    put("chunk", chunk)
                put("end", None)
            except BaseException as exc:  # handed to the event loop as is
                put("error", exc)

        reader = asyncio.ensure_future(asyncio.to_thread(read))
        try:
            kind, value = await queue.get()
            if kind == "error":
                raise value
            response = value if kind == "open" else None
            yield SdkStream(
                status_code=response.status_code if response is not None else None,
                request_id=_request_id(response),
                chunks=_queued_chunks(queue, first=(kind, value)),
            )
        finally:
            closed = True
            # Closing the client closes the open response, so a reading
            # thread blocked on the socket ends with an error nobody waits for.
            http.close()
            with contextlib.suppress(BaseException):
                await reader

    def _classify(self, exc: BaseException) -> Failure | None:
        if isinstance(exc, APIStatusError):
            response = exc.response
            return HttpFailure(
                status_code=exc.status_code,
                body=response.content,
                request_id=_request_id(response),
                retry_after=response.headers.get("retry-after"),
            )
        if isinstance(exc, APIResponseValidationError):
            return MalformedFailure(
                reason="malformed_response",
                status_code=exc.status_code,
                request_id=_request_id(exc.response),
            )
        if isinstance(exc, APITimeoutError):
            return TransportFailure(
                error_type="ReadTimeout",
                message=str(exc),
                timeout=True,
                retryable=True,
            )
        if isinstance(exc, APIConnectionError):
            cause = exc.__cause__
            return TransportFailure(
                error_type=type(cause).__name__ if cause is not None else "APIConnectionError",
                message=str(cause or exc),
                timeout=isinstance(cause, httpx.TimeoutException),
                retryable=cause is None
                or isinstance(
                    cause, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
                ),
            )
        if isinstance(exc, APIResponseError):
            # An ``error`` object inside a 2xx stream.
            error = exc.json_data if isinstance(exc.json_data, dict) else {"message": exc.message}
            return HttpFailure(
                status_code=200,
                body=json.dumps({"error": error}, ensure_ascii=False).encode("utf-8"),
            )
        if isinstance(exc, json.JSONDecodeError):
            # A ``data:`` line that is not JSON.
            return MalformedFailure(reason="malformed_stream")
        if isinstance(exc, httpx.TransportError):
            # A read failure while the stream is consumed.
            return TransportFailure(
                error_type=type(exc).__name__,
                message=str(exc),
                timeout=isinstance(exc, httpx.TimeoutException),
                retryable=isinstance(
                    exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
                ),
            )
        if isinstance(exc, ZaiError):
            return MalformedFailure(reason="provider_error")
        return None

    def _is_context_error(self, body: bytes, code: str | None) -> bool:
        return code in _CONTEXT_ERROR_CODES or _is_context_window_error(body)

    def _reasoning_extra(self, reasoning: str, signature: str | None) -> dict[str, Any] | None:
        del signature
        return {self.provider: {"reasoning_content": reasoning}} if reasoning else None

    def _replay_assistant(self, message: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
        """Send the stored reasoning back as ``reasoning_content``."""
        reasoning = own.get("reasoning_content")
        if not isinstance(reasoning, str) or not reasoning:
            return message
        return {**message, "reasoning_content": reasoning}


async def _queued_chunks(
    queue: "asyncio.Queue[tuple[str, Any]]",
    *,
    first: tuple[str, Any],
) -> AsyncIterator[SdkChunk]:
    """Yield the chunks the reading thread queued, raising its error in order."""
    kind, value = first
    while True:
        if kind == "chunk":
            yield _chunk(value)
        elif kind == "end":
            return
        elif kind == "error":
            raise value
        kind, value = await queue.get()


def _chunk(model: object) -> SdkChunk:
    body = _dump(model)
    choice = _first_choice(body) or {}
    delta = choice.get("delta")
    model_name = body.get("model")
    return SdkChunk(
        delta=delta if isinstance(delta, dict) else {},
        finish_reason=_text(choice.get("finish_reason")),
        usage=body.get("usage") if isinstance(body.get("usage"), dict) else None,
        model=model_name if isinstance(model_name, str) and model_name else None,
    )


__all__ = [
    "ZAI_CHINA_BASE_URL",
    "ZAI_DEFAULT_BASE_URL",
    "ZAI_MAX_TOKENS",
    "ZAI_TIMEOUT_SECONDS",
    "ZaiClient",
]
