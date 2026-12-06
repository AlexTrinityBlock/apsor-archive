"""Tavily adapter on the official SDK: wire shape, byte cap, errors, environment.

Every request goes to an ``httpx.MockTransport`` handed to the adapter's own
``httpx.AsyncClient`` (the client the SDK runs on), so nothing leaves the
process and the SDK's real request building and response handling run.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from tavily import AsyncTavilyClient

from app.infrastructure.web.tavily_client import (
    EXTRACT_RESPONSE_LIMIT_BYTES,
    SEARCH_RESPONSE_LIMIT_BYTES,
    TavilyWebClient,
)
from app.module.web_research.exception.domain_error import (
    WebProviderAuthenticationError,
    WebProviderError,
)

KEY = "tvly-row-key-0123456789"
BASE_URL = "https://tavily.example.invalid"
PAGE = "https://example.com/guide"
EXPECTED_HEADERS = {
    "host",
    "accept",
    "accept-encoding",
    "connection",
    "user-agent",
    "authorization",
    "content-type",
    "content-length",
}

Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler, *, timeout_seconds: float = 25.0) -> TavilyWebClient:
    return TavilyWebClient(
        api_key=KEY,
        base_url=BASE_URL,
        timeout_seconds=timeout_seconds,
        transport=httpx.MockTransport(handler),
    )


def _search(client: TavilyWebClient) -> object:
    return asyncio.run(
        client.search(
            "battery recycling",
            max_results=3,
            search_depth="advanced",
            include_domains=["example.com"],
            exclude_domains=[],
        )
    )


def _search_body() -> dict[str, object]:
    return {
        "request_id": "req-1",
        "results": [
            {"url": PAGE, "title": "Guide", "content": "Passage.", "score": 0.8},
            {"url": "javascript:alert(1)", "title": "Unsafe", "content": "x"},
        ],
    }


class _ChunkStream(httpx.AsyncByteStream):
    """A body of ``chunks`` pieces without a Content-Length; counts reads."""

    def __init__(self, chunk: bytes, chunks: int) -> None:
        self.chunk = chunk
        self.chunks = chunks
        self.sent = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(self.chunks):
            self.sent += 1
            yield self.chunk


def test_search_sends_the_documented_payload_and_only_allowlisted_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every environment variable the SDK reads; none may reach the wire.
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-ambient-env-key")
    monkeypatch.setenv("TAVILY_PROJECT", "ambient-project")
    monkeypatch.setenv("TAVILY_ORG_ID", "ambient-org")
    monkeypatch.setenv("TAVILY_HTTP_PROXY", "http://proxy.example.invalid:3128")
    monkeypatch.setenv("TAVILY_HTTPS_PROXY", "http://proxy.example.invalid:3128")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_search_body())

    response = asyncio.run(
        _client(handler, timeout_seconds=7.0).search(
            "battery recycling",
            max_results=3,
            search_depth="advanced",
            include_domains=["example.com"],
            exclude_domains=[],
        )
    )

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == f"{BASE_URL}/search"
    assert json.loads(request.content) == {
        "query": "battery recycling",
        "search_depth": "advanced",
        "max_results": 3,
        "include_answer": False,
        "include_raw_content": False,
        "include_domains": ["example.com"],
        "exclude_domains": [],
    }
    assert {name.lower() for name in request.headers} == EXPECTED_HEADERS
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert request.headers["accept-encoding"] == "identity"
    assert request.headers["user-agent"].startswith("python-httpx/")
    assert "ambient" not in json.dumps(dict(request.headers))
    assert request.extensions["timeout"] == httpx.Timeout(7.0).as_dict()
    assert [hit.url for hit in response.results] == [PAGE]
    assert response.results[0].score == 0.8


def test_extract_keeps_the_provider_timeout_and_the_client_timeout_apart() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"results": [{"url": PAGE, "raw_content": "# Guide\n\nBody"}]},
        )

    response = asyncio.run(_client(handler, timeout_seconds=45.0).fetch(PAGE, max_chars=10))

    request = requests[0]
    assert str(request.url) == f"{BASE_URL}/extract"
    assert json.loads(request.content) == {
        "urls": [PAGE],
        "extract_depth": "advanced",
        "format": "markdown",
        "timeout": 40.0,
    }
    # The SDK would use the provider timeout (40 s) for HTTP too; the adapter
    # keeps the configured, longer client timeout as before.
    assert request.extensions["timeout"] == httpx.Timeout(45.0).as_dict()
    assert {name.lower() for name in request.headers} == EXPECTED_HEADERS
    assert response.content == "# Guide\n\nBody"


def test_an_unconfigured_key_never_falls_back_to_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-ambient-env-key")
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_search_body())

    client = TavilyWebClient(api_key="", transport=httpx.MockTransport(handler))

    assert client.configured is False
    with pytest.raises(WebProviderError, match="not configured"):
        _search(client)
    assert calls == []


def test_streamed_body_over_the_cap_stops_reading_early() -> None:
    chunk = b"x" * 65_536
    stream = _ChunkStream(chunk, chunks=200)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream)

    with pytest.raises(WebProviderError, match="response too large"):
        _search(_client(handler))
    # 2 MB / 64 KB = 32 chunks fit; the 33rd trips the cap and nothing more
    # is pulled from the provider.
    assert stream.sent == SEARCH_RESPONSE_LIMIT_BYTES // len(chunk) + 1


def test_extract_allows_a_larger_body_than_search() -> None:
    content = "y" * (SEARCH_RESPONSE_LIMIT_BYTES + 1_000)
    body = json.dumps({"results": [{"url": PAGE, "raw_content": content}]}).encode()
    assert len(body) < EXTRACT_RESPONSE_LIMIT_BYTES

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    response = asyncio.run(_client(handler).fetch(PAGE, max_chars=10))

    assert response.content == content


def test_declared_length_over_the_cap_fails_before_the_body_is_read() -> None:
    stream = _ChunkStream(b"{}", chunks=1)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": str(SEARCH_RESPONSE_LIMIT_BYTES + 1)},
            stream=stream,
        )

    with pytest.raises(WebProviderError, match="response too large"):
        _search(_client(handler))
    assert stream.sent == 0


def test_a_compressed_body_is_refused_rather_than_inflated() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            content=b"\x1f\x8b",
        )

    with pytest.raises(WebProviderError, match="unexpected response encoding"):
        _search(_client(handler))


@pytest.mark.parametrize("status", [401, 403])
def test_auth_statuses_map_to_the_authentication_error(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": {"error": f"bad key {KEY}"}})

    with pytest.raises(WebProviderAuthenticationError) as caught:
        _search(_client(handler))
    assert str(caught.value) == f"The tavily provider rejected the API key (HTTP {status})."


@pytest.mark.parametrize("status", [400, 429, 432, 500])
def test_other_error_statuses_carry_the_redacted_body_snippet(
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=f"quota\n  exceeded for {KEY}")

    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.tavily_client")
    with pytest.raises(WebProviderError) as caught:
        _search(_client(handler))

    assert str(caught.value) == f"The web provider failed: HTTP {status}: quota exceeded for ***"
    assert KEY not in caplog.text
    assert BASE_URL not in caplog.text


def test_an_oversized_error_body_is_capped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, stream=_ChunkStream(b"e" * 1_024, chunks=8))

    with pytest.raises(WebProviderError, match="response too large"):
        _search(_client(handler))


def test_a_redirect_is_not_followed() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://elsewhere.invalid/"})

    with pytest.raises(WebProviderError, match="HTTP 302"):
        _search(_client(handler))
    assert len(requests) == 1


def test_timeouts_and_transport_errors_use_fixed_messages_without_retry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[httpx.Request] = []

    def timeout(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ReadTimeout(f"timed out reading {request.url}", request=request)

    def broken(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.tavily_client")
    with pytest.raises(WebProviderError) as timed_out:
        _search(_client(timeout))
    assert str(timed_out.value) == "The web provider failed: request timed out"
    assert len(calls) == 1

    with pytest.raises(WebProviderError) as failed:
        asyncio.run(_client(broken).fetch(PAGE, max_chars=10))
    assert str(failed.value) == "The web provider failed: network error"
    assert len(calls) == 2
    assert BASE_URL not in caplog.text
    assert PAGE not in caplog.text


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b"\xff\xfe"])
def test_a_malformed_body_is_a_malformed_json_error(raw: bytes) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=raw)

    with pytest.raises(WebProviderError, match="malformed JSON response"):
        _search(_client(handler))


def test_failed_extraction_reports_the_provider_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"results": [], "failed_results": [{"url": PAGE, "error": "blocked"}]},
        )

    with pytest.raises(WebProviderError, match="blocked"):
        asyncio.run(_client(handler).fetch(PAGE, max_chars=10))


def test_success_logs_carry_only_the_url_digest(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"url": PAGE, "raw_content": "Body"}]})

    caplog.set_level(logging.DEBUG, logger="app.infrastructure.web.tavily_client")
    asyncio.run(_client(handler).fetch(PAGE, max_chars=10))

    assert "url_hash=" in caplog.text
    assert PAGE not in caplog.text
    assert KEY not in caplog.text
    assert BASE_URL not in caplog.text


def test_an_attribute_error_from_a_bug_is_not_disguised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*args: object, **kwargs: object) -> object:
        raise AttributeError("a bug, not a provider reply")

    monkeypatch.setattr(AsyncTavilyClient, "search", broken)

    with pytest.raises(AttributeError, match="a bug"):
        _search(_client(lambda request: httpx.Response(200, json=_search_body())))
