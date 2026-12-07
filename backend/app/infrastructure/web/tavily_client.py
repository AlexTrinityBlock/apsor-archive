"""Tavily search/extract client on the official ``tavily-python`` SDK.

Requests go through ``tavily.AsyncTavilyClient``, given our own
``httpx.AsyncClient`` as its README shows ("Async (custom
``httpx.AsyncClient``)"). That client carries every guarantee the earlier
hand-rolled adapter made:

* The key comes only from the configured provider row. It is the client's
  ``Authorization: Bearer`` header, which the SDK never overrides, and it is
  passed explicitly, so the SDK never reads ``TAVILY_API_KEY``. A request hook
  keeps only an allowlist of headers, so the SDK's ``X-Client-Source``
  telemetry and the ``X-Project-ID`` / ``X-Tavily-Orgid`` headers it would take
  from ``TAVILY_PROJECT`` / ``TAVILY_ORG_ID`` never go on the wire. Given a
  client, the SDK ignores ``TAVILY_HTTP_PROXY`` / ``TAVILY_HTTPS_PROXY``.
* Response bodies stream through a hard byte cap (2 MB search, 5 MB extract,
  4 KB for an error body). ``Accept-Encoding: identity`` keeps the counted
  bytes equal to the decoded bytes, and a compressed body is refused.
* The configured timeout applies to every request, whatever timeout the SDK
  passes; httpx makes no retries and follows no redirects.
* A non-200 response becomes a domain error in a response hook before the SDK
  reads it, so the user-facing detail is the redacted, truncated body snippet,
  never a header, the key, or the request URL.
"""

import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal, cast
from urllib.parse import urlsplit

import httpx
from tavily import AsyncTavilyClient
from tavily.errors import TimeoutError as TavilyTimeoutError

from app.module.web_research.exception.domain_error import (
    WebProviderAuthenticationError,
    WebProviderError,
)
from app.module.web_research.schema.web_research_schema import (
    WebFetchResponse,
    WebSearchHit,
    WebSearchResponse,
)
from app.shared.time import utcnow

DEFAULT_BASE_URL = "https://api.tavily.com"
SEARCH_RESPONSE_LIMIT_BYTES = 2 * 1024 * 1024
EXTRACT_RESPONSE_LIMIT_BYTES = 5 * 1024 * 1024
_SEARCH_CONTENT_CHARS = 8_000
_TITLE_CHARS = 500
_ERROR_DETAIL_CHARS = 300
_ERROR_BODY_LIMIT_BYTES = 4_096
# Advanced extraction defaults to a 30-second provider timeout. Leave the
# provider more room than its default while keeping the HTTP client above it.
_EXTRACT_TIMEOUT_SECONDS = 40.0
# Every header the adapter sends: httpx adds Host, Accept-Encoding, Connection,
# User-Agent, and Content-Length, and the adapter sets the rest.
_ALLOWED_HEADERS = frozenset(
    {
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "user-agent",
        "authorization",
        "content-type",
        "content-length",
    }
)

logger = logging.getLogger(__name__)

TavilyCall = Callable[[AsyncTavilyClient], Awaitable[object]]


class TavilyWebClient:
    """A search and fetch client for one Tavily deployment."""

    provider = "tavily"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None = None,
        timeout_seconds: float = 25.0,
        extract_depth: Literal["basic", "advanced"] = "advanced",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.extract_depth = extract_depth
        self.configured = bool(self._api_key)
        # Test seam for an ``httpx.MockTransport``. Production keeps httpx's
        # default transport, as the earlier adapter did.
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        search_depth: Literal["basic", "advanced"],
        include_domains: list[str],
        exclude_domains: list[str],
        objective: str = "",
    ) -> WebSearchResponse:
        # Tavily has no separate objective field; the query already carries the
        # retrieval intent and the provider adapts it server-side.
        del objective
        if not self.configured:
            raise WebProviderError("Tavily API key is not configured.")
        started = time.perf_counter()
        logger.info(
            "tavily search started depth=%s max_results=%d include_domains=%d exclude_domains=%d",
            search_depth,
            max_results,
            len(include_domains),
            len(exclude_domains),
        )

        async def call(client: AsyncTavilyClient) -> object:
            return await client.search(
                query,
                search_depth=search_depth,
                max_results=max_results,
                include_answer=False,
                include_raw_content=False,
                include_domains=include_domains,
                exclude_domains=exclude_domains,
                timeout=self.timeout_seconds,
            )

        body = await self._run("/search", SEARCH_RESPONSE_LIMIT_BYTES, call)
        elapsed_ms = _elapsed_ms(started)
        results, truncated = _parse_search_results(body.get("results"), max_results)
        logger.info(
            "tavily search completed status=200 elapsed_ms=%d results=%d "
            "truncated=%s request_id=%s",
            elapsed_ms,
            len(results),
            truncated,
            _request_id(body) or "-",
        )
        return WebSearchResponse(
            provider=self.provider,
            query=query,
            results=results,
            elapsed_ms=elapsed_ms,
            truncated=truncated,
            cached=False,
            retrieved_at=utcnow(),
        )

    async def fetch(self, url: str, *, max_chars: int) -> WebFetchResponse:
        # ``max_chars`` is used by WebResearchService for the full-text cache limit
        # and for slicing, and is not applied here; the client always returns the
        # provider's full content so there is a single source for slicing and the
        # truncated semantics.
        del max_chars
        if not self.configured:
            raise WebProviderError("Tavily API key is not configured.")
        started = time.perf_counter()
        logger.info(
            "tavily fetch started extract_depth=%s provider_timeout_s=%s "
            "client_timeout_s=%s url_hash=%s",
            self.extract_depth,
            _EXTRACT_TIMEOUT_SECONDS,
            self.timeout_seconds,
            _url_digest(url),
        )

        async def call(client: AsyncTavilyClient) -> object:
            # ``timeout`` is the provider-side extraction timeout in the payload.
            # The SDK also uses it as the HTTP timeout; the request hook pins
            # the HTTP timeout back to the configured, longer client timeout.
            return await client.extract(
                urls=[url],
                extract_depth=self.extract_depth,
                format="markdown",
                timeout=_EXTRACT_TIMEOUT_SECONDS,
            )

        body = await self._run("/extract", EXTRACT_RESPONSE_LIMIT_BYTES, call)
        elapsed_ms = _elapsed_ms(started)
        content, resolved_url = _parse_extract_result(body, url)
        logger.info(
            "tavily fetch completed status=200 elapsed_ms=%d raw_chars=%d "
            "request_id=%s url_hash=%s",
            elapsed_ms,
            len(content),
            _request_id(body) or "-",
            _url_digest(url),
        )
        return WebFetchResponse(
            provider=self.provider,
            url=resolved_url,
            content=content,
            elapsed_ms=elapsed_ms,
            truncated=False,
            cached=False,
            retrieved_at=utcnow(),
        )

    async def _run(self, path: str, limit_bytes: int, call: TavilyCall) -> dict[str, Any]:
        """Run one SDK call on a fresh guarded client and map every failure."""
        try:
            async with self._http_client(path, limit_bytes) as http:
                sdk = AsyncTavilyClient(
                    api_key=self._api_key,
                    api_base_url=self.base_url,
                    client=http,
                )
                body = await call(sdk)
        except WebProviderError:
            raise
        except (httpx.TimeoutException, TavilyTimeoutError) as exc:
            logger.warning("tavily request failed endpoint=%s error=timeout", path)
            raise WebProviderError("request timed out") from exc
        except httpx.HTTPError as exc:
            # httpx exception strings can contain the URL or proxy details, so they
            # are always replaced with a fixed message.
            logger.warning(
                "tavily request failed endpoint=%s error_type=%s",
                path,
                type(exc).__name__,
            )
            raise WebProviderError("network error") from exc
        # The response hook has already refused a body that is not a JSON
        # object, so the SDK's own decoding cannot fail here.
        if not isinstance(body, dict):
            logger.warning("tavily response invalid endpoint=%s error=non_object", path)
            raise WebProviderError("malformed JSON response")
        return cast("dict[str, Any]", body)

    def _http_client(self, path: str, limit_bytes: int) -> httpx.AsyncClient:
        timeout = httpx.Timeout(self.timeout_seconds)
        authorization = f"Bearer {self._api_key}"

        async def on_request(request: httpx.Request) -> None:
            for name in list(request.headers.keys()):
                if name.lower() not in _ALLOWED_HEADERS:
                    del request.headers[name]
            request.headers["Authorization"] = authorization
            # The SDK passes its own per-request timeout; the configured client
            # timeout is the one this adapter promises.
            request.extensions["timeout"] = timeout.as_dict()

        async def on_response(response: httpx.Response) -> None:
            await self._guard_response(path, limit_bytes, response)

        return httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                # The key only ever goes in a header; neither the payload nor
                # the query string carries credentials.
                "Authorization": authorization,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            timeout=timeout,
            follow_redirects=False,
            event_hooks={"request": [on_request], "response": [on_response]},
            transport=self._transport,
        )

    async def _guard_response(
        self,
        path: str,
        limit_bytes: int,
        response: httpx.Response,
    ) -> None:
        status = response.status_code
        if status in {401, 403}:
            logger.warning(
                "tavily request failed endpoint=%s status=%d error=auth",
                path,
                status,
            )
            raise WebProviderAuthenticationError(self.provider, status)
        _cap_response(response, limit_bytes if status == 200 else _ERROR_BODY_LIMIT_BYTES)
        if status == 200:
            # Read (through the cap) and check the body here, so the SDK's
            # ``response.json()`` and ``.get`` only ever see a JSON object;
            # httpx keeps the bytes it read for the SDK.
            raw = await response.aread()
            try:
                parsed = json.loads(raw)
            except ValueError:
                logger.warning(
                    "tavily response invalid endpoint=%s body_bytes=%d error=malformed_json",
                    path,
                    len(raw),
                )
                raise WebProviderError("malformed JSON response") from None
            if not isinstance(parsed, dict):
                logger.warning(
                    "tavily response invalid endpoint=%s body_bytes=%d error=non_object",
                    path,
                    len(raw),
                )
                raise WebProviderError("malformed JSON response")
            return
        # Keep only the redacted, truncated snippet; the error envelope must
        # never carry headers or keys.
        body = await response.aread()
        detail = self._redact(body.decode("utf-8", errors="replace"))
        logger.warning(
            "tavily request failed endpoint=%s status=%d error=%r",
            path,
            status,
            detail or "-",
        )
        raise WebProviderError(f"HTTP {status}: {detail}".strip())

    def _redact(self, text: str) -> str:
        cleaned = " ".join(text.split())
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, "***")
        return cleaned[:_ERROR_DETAIL_CHARS]


class _CappedStream(httpx.AsyncByteStream):
    """Pass a response body through, failing once it exceeds ``limit`` bytes."""

    def __init__(self, inner: httpx.AsyncByteStream, limit: int) -> None:
        self._inner = inner
        self._limit = limit

    async def __aiter__(self) -> AsyncIterator[bytes]:
        total = 0
        async for chunk in self._inner:
            total += len(chunk)
            if total > self._limit:
                raise WebProviderError("response too large")
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


def _cap_response(response: httpx.Response, limit: int) -> None:
    """Put the byte cap on a response before anything reads its body.

    Checking Content-Length first only fails early; the limit itself is
    enforced by counting the streamed bytes, because a provider can omit or
    misreport Content-Length. The request asks for ``identity``, so the counted
    bytes are the bytes the SDK decodes; a body compressed anyway is refused
    rather than inflated past the cap.
    """
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise WebProviderError("response too large")
        except ValueError:
            pass
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding not in {"", "identity"}:
        raise WebProviderError("unexpected response encoding")
    response.stream = _CappedStream(cast(httpx.AsyncByteStream, response.stream), limit)


def _parse_search_results(
    raw: object,
    max_results: int,
) -> tuple[list[WebSearchHit], bool]:
    if not isinstance(raw, list):
        raise WebProviderError("malformed search response")
    hits: list[WebSearchHit] = []
    truncated = len(raw) > max_results
    for item in raw[:max_results]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not _is_http_url(url.strip()):
            # Only return citable http(s) results, so provider content such as
            # javascript:/file: never reaches the agent XML or a frontend link.
            continue
        title = item.get("title")
        content = item.get("content")
        text = content if isinstance(content, str) else ""
        if len(text) > _SEARCH_CONTENT_CHARS:
            text = text[:_SEARCH_CONTENT_CHARS]
            truncated = True
        score = _as_score(item.get("score"))
        hits.append(
            WebSearchHit(
                title=(title if isinstance(title, str) else "").strip()[:_TITLE_CHARS],
                url=url.strip(),
                content=text,
                score=score,
            )
        )
    return hits, truncated


def _parse_extract_result(body: dict[str, Any], requested_url: str) -> tuple[str, str]:
    raw_results = body.get("results")
    if isinstance(raw_results, list):
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            content = item.get("raw_content")
            if not isinstance(content, str) or not content.strip():
                content = item.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            url = item.get("url")
            resolved = url.strip() if isinstance(url, str) and url.strip() else requested_url
            return content, resolved
    detail = _failed_result_detail(body.get("failed_results"))
    raise WebProviderError(detail or "the page produced no extractable text")


def _failed_result_detail(raw: object) -> str:
    if not isinstance(raw, list):
        return ""
    for item in raw:
        if not isinstance(item, dict):
            continue
        error = item.get("error")
        if isinstance(error, str) and error.strip():
            return " ".join(error.split())[:_ERROR_DETAIL_CHARS]
    return ""


def _is_http_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)


def _as_score(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return float(raw)


def _request_id(body: dict[str, Any]) -> str | None:
    value = body.get("request_id")
    return value if isinstance(value, str) and value else None


def _url_digest(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1_000))


__all__ = [
    "DEFAULT_BASE_URL",
    "EXTRACT_RESPONSE_LIMIT_BYTES",
    "SEARCH_RESPONSE_LIMIT_BYTES",
    "TavilyWebClient",
]
