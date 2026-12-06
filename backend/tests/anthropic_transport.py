"""Offline transport for the Anthropic SDK client.

``AnthropicClient`` builds its HTTP client through
``anthropic_client._http_client``. Tests wrap that function so the production
client (its ``X-Api-Key`` auth hook, no redirects) runs over
``httpx2.MockTransport``, the transport-level fake the SDK documentation
describes; no test opens a socket.

The ``anthropic`` SDK is built on ``httpx2``. Handlers shared with the
OpenAI-compatible client may still build ``httpx`` responses or raise
``httpx`` errors; those are converted to their ``httpx2`` equivalents here so
one handler can serve both providers.
"""

import inspect
from collections.abc import Callable
from typing import Any

import httpx
import httpx2
import pytest
from anthropic import DefaultAsyncHttpxClient

from app.infrastructure.ai import anthropic_client

_PRODUCTION_HTTP_CLIENT = anthropic_client._http_client


def _to_httpx2(response: object) -> httpx2.Response:
    if isinstance(response, httpx2.Response):
        return response
    if isinstance(response, httpx.Response):
        return httpx2.Response(
            response.status_code,
            headers=list(response.headers.multi_items()),
            content=response.content,
        )
    raise TypeError(f"unexpected handler response {type(response).__name__}")


def _reraise_as_httpx2(error: httpx.HTTPError, request: httpx2.Request) -> None:
    equivalent = getattr(httpx2, type(error).__name__, None)
    if isinstance(equivalent, type) and issubclass(equivalent, httpx2.RequestError):
        raise equivalent(str(error), request=request) from error
    raise error


def install_anthropic_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[Any], Any],
) -> None:
    """Route every SDK request made by ``AnthropicClient`` to ``handler``."""

    async def route(request: httpx2.Request) -> httpx2.Response:
        try:
            result = handler(request)
            if inspect.isawaitable(result):
                result = await result
        except httpx.HTTPError as error:
            _reraise_as_httpx2(error, request)
            raise
        return _to_httpx2(result)

    production = _PRODUCTION_HTTP_CLIENT

    def build(api_key: str) -> DefaultAsyncHttpxClient:
        return production(api_key, transport=httpx2.MockTransport(route))

    monkeypatch.setattr(anthropic_client, "_http_client", build)
