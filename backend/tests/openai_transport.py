"""Offline transport for the official ``openai`` SDK clients.

Every OpenAI-compatible adapter builds its SDK client through
``app.infrastructure.ai.openai_sdk``, which passes ``http_client=
DefaultAsyncHttpx2Client(...)``. Tests replace that factory so the SDK sends
each request to an ``httpx2.MockTransport`` handler (README "Configuring the
HTTP client"); no request ever leaves the process.
"""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
import pytest
from openai import DefaultAsyncHttpx2Client

from app.infrastructure.ai import openai_sdk

Handler = Callable[[httpx2.Request], httpx2.Response | Awaitable[httpx2.Response]]


def install_openai_transport(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> None:
    """Route every SDK request built by ``openai_sdk`` through ``handler``."""

    def factory(**kwargs: Any) -> httpx2.AsyncClient:
        return DefaultAsyncHttpx2Client(transport=httpx2.MockTransport(handler), **kwargs)

    monkeypatch.setattr(openai_sdk, "DefaultAsyncHttpx2Client", factory)


def sse_response(lines: list[str] | tuple[str, ...], *, status_code: int = 200) -> httpx2.Response:
    """Build one ``text/event-stream`` response from ``data:`` lines."""
    body = "".join(f"{line}\n\n" for line in lines).encode("utf-8")
    return httpx2.Response(
        status_code,
        headers={"content-type": "text/event-stream"},
        content=body,
    )


__all__ = ["install_openai_transport", "sse_response"]
