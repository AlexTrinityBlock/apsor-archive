"""Mistral chat through the official ``mistralai`` SDK (provider kind ``mistral``).

Every request goes through ``mistralai.client.Mistral`` exactly as the SDK
README shows (https://github.com/mistralai/client-python): ``chat.complete_async``
for one answer and ``chat.stream_async`` for a stream. The archive's request
flow, deadlines, and error classes live in ``vendor_chat.py``; this module
owns the SDK:

* ``retry_config=RetryConfig("none", ...)``: the SDK's documented way to turn
  its retries off, so an account slot's backup endpoint takes over at once;
* ``timeout_ms`` from the deployment's Mistral timeout;
* ``async_client=httpx2.AsyncClient(follow_redirects=False)``: the README's
  custom HTTP client option. The SDK's own default follows redirects, which
  would resend the prompt and key to wherever a server pointed;
* ``debug_logger`` is a no-op logger, so ``MISTRAL_DEBUG`` can never print a
  request's headers (the key) or body.

Reasoning (https://docs.mistral.ai/capabilities/reasoning/): the endpoint's
effort is sent as ``reasoning_effort`` (an empty effort omits it, so the
model's default applies). A reasoning reply's ``content`` is a list of
``ThinkChunk`` (``{"type": "thinking", "thinking": [TextChunk, ...]}``) and
``TextChunk`` items, in streamed deltas too; thinking reaches
``on_reasoning`` and ``ChatResult.reasoning``, text reaches ``on_text``. While
an effort other than ``none`` is sent no ``temperature`` is: the effort
controls sampling. Mistral asks for the full assistant message, thinking
included, to be replayed, so the joined thinking is stored on the assistant
message as ``extra_content["mistral"]`` and turned back into one
``ThinkChunk`` before the text when this kind replays the transcript.
"""

import contextlib
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx2
from mistralai.client import Mistral, errors
from mistralai.client.utils import BackoffStrategy, RetryConfig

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

MISTRAL_DEFAULT_BASE_URL = "https://api.mistral.ai"
# Mistral endpoints have no environment settings: the key lives only on the
# endpoint row, and these are the call timeout and the background text/JSON cap.
MISTRAL_TIMEOUT_SECONDS = 120.0
MISTRAL_MAX_TOKENS = 4000

# Process environment the SDK reads on its own: telemetry export
# (``MISTRAL_SDK_TELEMETRY``, ``MISTRAL_OTLP_TRACES_ENDPOINT``,
# ``MISTRAL_SDK_DEBUG_TRACING``), a service-account token file that would
# replace a missing key (``MISTRAL_SA_TOKEN_PATH``), and debug logging of
# whole requests (``MISTRAL_DEBUG``). An endpoint row configures every
# provider, so they are removed from this process when the adapter is imported.
SDK_ENVIRONMENT = (
    "MISTRAL_SDK_TELEMETRY",
    "MISTRAL_OTLP_TRACES_ENDPOINT",
    "MISTRAL_SDK_DEBUG_TRACING",
    "MISTRAL_SA_TOKEN_PATH",
    "MISTRAL_DEBUG",
)


def clear_sdk_environment() -> list[str]:
    """Remove the SDK's ambient variables; return the names that were set."""
    removed = [name for name in SDK_ENVIRONMENT if os.environ.pop(name, None) is not None]
    if removed:
        logger.warning(
            "ignoring mistralai SDK environment variables; endpoint rows configure "
            "every provider names=%s",
            ",".join(removed),
        )
    return removed


clear_sdk_environment()

# "none" makes the SDK send each request exactly once (``utils.retries``); the
# backoff values are required by the constructor and never used.
_NO_RETRIES = RetryConfig("none", BackoffStrategy(0, 0, 1.0, 0), False)


class _NoOpLogger:
    """The SDK's ``Logger`` protocol with every message dropped."""

    def debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
        del msg, args, kwargs


def _http_client(**options: Any) -> httpx2.AsyncClient:
    """Return the async HTTP client of one SDK call; redirects are not followed.

    ``options`` exist for tests, which pass an ``httpx2.MockTransport``.
    """
    return httpx2.AsyncClient(follow_redirects=False, **options)


# The SDK builds a synchronous client when none is given, and this adapter
# only calls its async methods. One unused, redirect-free client is shared so
# no call pays for a second TLS context it never opens.
_IDLE_SYNC_CLIENT: httpx2.Client | None = None


def _idle_sync_client() -> httpx2.Client:
    global _IDLE_SYNC_CLIENT
    if _IDLE_SYNC_CLIENT is None:
        _IDLE_SYNC_CLIENT = httpx2.Client(follow_redirects=False)
    return _IDLE_SYNC_CLIENT


def _server_url(base_url: str) -> str:
    """Return the origin the SDK appends ``/v1/chat/completions`` to.

    A row may store the origin or the ``/v1`` prefix an OpenAI-compatible row
    used; both resolve to the same request URL.
    """
    base = base_url.strip().rstrip("/")
    for suffix in ("/v1/chat/completions", "/v1"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base or MISTRAL_DEFAULT_BASE_URL


def _request_id(headers: httpx2.Headers) -> str | None:
    for name in ("x-request-id", "mistral-correlation-id", "cf-ray"):
        value = headers.get(name)
        if value:
            return str(value)
    return None


def _dump(model: object) -> dict[str, Any]:
    """Return an SDK model as the JSON the vendor sent (unset fields omitted)."""
    dump = getattr(model, "model_dump", None)
    if dump is None:
        return {}
    value = dump(mode="json", by_alias=True)
    return value if isinstance(value, dict) else {}


def _first_choice(body: dict[str, Any]) -> dict[str, Any] | None:
    choices = body.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0]
    return None


class MistralClient(VendorChatClient):
    """The only place that knows the Mistral chat contract."""

    provider = "mistral"

    def _sdk(self, http: httpx2.AsyncClient) -> Mistral:
        """Build the SDK client of one call around ``http``; the caller closes it."""
        return Mistral(
            api_key=self.api_key,
            server_url=_server_url(self.base_url),
            client=_idle_sync_client(),
            async_client=http,
            retry_config=_NO_RETRIES,
            timeout_ms=max(1, int(self.timeout_seconds * 1000)),
            debug_logger=_NoOpLogger(),
        )

    def _reasoning_fields(self, effort: str | None) -> tuple[dict[str, Any], bool]:
        if effort is None:
            return {}, False
        return {"reasoning_effort": effort}, effort != "none"

    async def _send(self, payload: dict[str, Any]) -> SdkReply:
        async with _http_client() as http:
            response = await self._sdk(http).chat.complete_async(**payload)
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
            request_id=_text(body.get("id")),
        )

    @contextlib.asynccontextmanager
    async def _open_stream(self, payload: dict[str, Any]) -> AsyncIterator[SdkStream]:
        async with _http_client() as http:
            events = await self._sdk(http).chat.stream_async(**payload)
            async with events:
                response = events.response
                yield SdkStream(
                    status_code=response.status_code,
                    request_id=_request_id(response.headers),
                    chunks=_chunks(events),
                )

    def _classify(self, exc: BaseException) -> Failure | None:
        if isinstance(exc, errors.ResponseValidationError):
            return MalformedFailure(
                reason="malformed_response",
                status_code=exc.status_code,
                request_id=_request_id(exc.headers),
            )
        if isinstance(exc, errors.MistralError):
            if 200 <= exc.status_code < 300:
                return MalformedFailure(
                    reason="malformed_response",
                    status_code=exc.status_code,
                    request_id=_request_id(exc.headers),
                )
            return HttpFailure(
                status_code=exc.status_code,
                body=(exc.body or "").encode("utf-8", "ignore"),
                request_id=_request_id(exc.headers),
                retry_after=exc.headers.get("retry-after"),
            )
        if isinstance(exc, errors.NoResponseError):
            return TransportFailure(
                error_type="NoResponseError",
                message=str(exc),
                timeout=False,
                retryable=True,
            )
        if isinstance(exc, httpx2.TransportError):
            return TransportFailure(
                error_type=type(exc).__name__,
                message=str(exc),
                timeout=isinstance(exc, httpx2.TimeoutException),
                retryable=isinstance(
                    exc,
                    (httpx2.TimeoutException, httpx2.NetworkError, httpx2.RemoteProtocolError),
                ),
            )
        return None

    def _reasoning_signature(self, content: object) -> str | None:
        if not isinstance(content, list):
            return None
        for chunk in content:
            if isinstance(chunk, dict) and chunk.get("type") == "thinking":
                signature = chunk.get("signature")
                if isinstance(signature, str) and signature:
                    return signature
        return None

    def _reasoning_extra(self, reasoning: str, signature: str | None) -> dict[str, Any] | None:
        if not reasoning:
            return None
        stored: dict[str, Any] = {"thinking": reasoning}
        if signature:
            stored["signature"] = signature
        return {self.provider: stored}

    def _replay_assistant(self, message: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
        """Put the stored thinking back as one ``ThinkChunk`` before the text."""
        thinking = own.get("thinking")
        content = message.get("content")
        if not isinstance(thinking, str) or not thinking or not isinstance(content, str | None):
            return message
        chunk: dict[str, Any] = {
            "type": "thinking",
            "thinking": [{"type": "text", "text": thinking}],
        }
        signature = own.get("signature")
        if isinstance(signature, str) and signature:
            chunk["signature"] = signature
        parts: list[dict[str, Any]] = [chunk]
        if content:
            parts.append({"type": "text", "text": content})
        return {**message, "content": parts}


async def _chunks(events: AsyncIterator[Any]) -> AsyncIterator[SdkChunk]:
    """Turn the SDK's ``CompletionEvent`` stream into plain chunks."""
    async for event in events:
        body = _dump(getattr(event, "data", None))
        choice = _first_choice(body) or {}
        delta = choice.get("delta")
        model = body.get("model")
        yield SdkChunk(
            delta=delta if isinstance(delta, dict) else {},
            finish_reason=_text(choice.get("finish_reason")),
            usage=body.get("usage") if isinstance(body.get("usage"), dict) else None,
            model=model if isinstance(model, str) and model else None,
        )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "MISTRAL_DEFAULT_BASE_URL",
    "MISTRAL_MAX_TOKENS",
    "MISTRAL_TIMEOUT_SECONDS",
    "SDK_ENVIRONMENT",
    "MistralClient",
    "clear_sdk_environment",
]
