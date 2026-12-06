"""Exa search and contents client on the official ``exa-py`` SDK.

The web-research slice owns this adapter. It calls ``exa_py.AsyncExa`` as the
SDK documents it: ``AsyncExa(api_key=..., base_url=..., timeout=...)`` used as
an ``async with`` block, then ``search(...)`` or ``get_contents(...)``.

* The key comes only from the configured provider row and the base URL only
  from the adapter, both passed explicitly, so the SDK never reads
  ``EXA_API_KEY`` or ``EXA_BASE_URL``. The SDK sends the key in the
  ``x-api-key`` header; it is never placed in the payload or a URL.
* The SDK makes no retries and its httpx client follows no redirects. The
  configured timeout is the SDK's documented client ``timeout``.
* ``AsyncExa`` builds its own httpx client and cannot be given one, so there is
  no client-side byte cap. The size is bounded by Exa's documented request
  parameters instead: ``num_results`` and highlights for a search, and
  ``text.max_characters`` for contents, set to the full-text limit the
  web-research service passes in. The service then caches the document once
  and pages it locally.
* The SDK turns a response's ``warnings`` into ``ExaWarning`` through Python's
  ``warnings`` module, which would print server text (it can quote the query or
  a URL) to stderr. They are silenced with the filter the SDK documents, and
  only their count and codes are logged.
* SDK errors map to the same domain errors as before. A provider error body is
  redacted and truncated before it becomes a detail and is not kept on the
  exception chain, and logs carry no key, URL, or body: only the URL digest,
  counts, and the request id.

Search follows Exa's recommended request shape: a natural-language query,
``type="auto"``, and ``contents={"highlights": True}``. The optional
``objective`` is the goal the search serves; it is forwarded unchanged and is
never logged. Contents is the known-URL extraction path and requests the full
rendered text with a fresh crawl.
"""

import hashlib
import logging
import re
import time
import warnings
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

import httpx
from exa_py import AsyncExa, ExaWarning
from exa_py.api import ContentStatus, CostDollars, Result, ResultWithText, SearchResponse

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

DEFAULT_BASE_URL = "https://api.exa.ai"
_ERROR_DETAIL_CHARS = 300
_TITLE_CHARS = 500
_LIVE_CRAWL_TIMEOUT_MS = 15_000
_WARNING_CODE_CHARS = 64
# Exa's server default result count; a different count is sent explicitly.
_EXA_DEFAULT_RESULTS = 10
# ``AsyncExa.async_request`` raises ``ValueError`` with this message for a
# non-2xx response (exa_py/api.py, ``_async_exchange``). It is the only place
# the SDK reports the status code.
_STATUS_ERROR = re.compile(r"^Request failed with status code (\d{3}): (.*)$", re.DOTALL)

# The filter ``ExaWarning``'s own docstring documents. The response keeps its
# ``warnings``, which ``search`` logs as a count and codes only.
warnings.filterwarnings("ignore", category=ExaWarning)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class ExaWebClient:
    """One Exa deployment's search and contents endpoints."""

    provider = "exa"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None = None,
        timeout_seconds: float = 25.0,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.configured = bool(self._api_key)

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
        if not self.configured:
            raise WebProviderError("Exa API key is not configured.")
        # Exa's auto mode is the recommended default. Tavily's basic/advanced
        # hint has no direct Exa equivalent, so it is intentionally accepted and
        # not sent; callers with an explicit latency requirement can add a mode
        # through a future provider-specific control.
        del search_depth
        started = time.perf_counter()
        options = _search_options(
            max_results=max_results,
            include_domains=include_domains,
            exclude_domains=exclude_domains,
            objective=objective,
        )
        logger.info(
            "exa search started type=auto max_results=%d objective_chars=%d "
            "include_domains=%d exclude_domains=%d",
            max_results,
            len(objective.strip()),
            len(include_domains),
            len(exclude_domains),
        )

        async def call(exa: AsyncExa) -> SearchResponse[Result]:
            return await exa.search(query, **options)

        response = await self._run("/search", call)
        elapsed_ms = _elapsed_ms(started)
        hits, truncated = _parse_search_results(response.results, max_results)
        api_warnings = response.warnings or []
        logger.info(
            "exa search completed status=2xx elapsed_ms=%d results=%d truncated=%s "
            "request_id=%s cost_usd=%s warnings=%d warning_codes=%s",
            elapsed_ms,
            len(hits),
            truncated,
            response.request_id or "-",
            _cost(response.cost_dollars),
            len(api_warnings),
            ",".join(_clip_text(item.code, _WARNING_CODE_CHARS) for item in api_warnings) or "-",
        )
        return WebSearchResponse(
            provider=self.provider,
            query=query,
            results=hits,
            elapsed_ms=elapsed_ms,
            truncated=truncated,
            cached=False,
            retrieved_at=utcnow(),
        )

    async def fetch(self, url: str, *, max_chars: int) -> WebFetchResponse:
        if not self.configured:
            raise WebProviderError("Exa API key is not configured.")
        started = time.perf_counter()
        # ``max_chars`` is the web-research service's full-text limit: Exa
        # returns at most that much text, which bounds the response.
        max_characters = max(1, max_chars)
        logger.info(
            "exa contents started max_chars=%d url_hash=%s",
            max_characters,
            _url_digest(url),
        )

        async def call(exa: AsyncExa) -> SearchResponse[ResultWithText]:
            return await exa.get_contents(
                [url],
                text={"verbosity": "full", "max_characters": max_characters},
                max_age_hours=0,
                livecrawl_timeout=_LIVE_CRAWL_TIMEOUT_MS,
            )

        response = await self._run("/contents", call)
        elapsed_ms = _elapsed_ms(started)
        content, resolved_url, truncated = _parse_contents_result(
            response,
            requested_url=url,
            max_characters=max_characters,
        )
        logger.info(
            "exa contents completed status=2xx elapsed_ms=%d text_chars=%d truncated=%s "
            "request_id=%s cost_usd=%s url_hash=%s",
            elapsed_ms,
            len(content),
            truncated,
            response.request_id or "-",
            _cost(response.cost_dollars),
            _url_digest(url),
        )
        return WebFetchResponse(
            provider=self.provider,
            url=resolved_url,
            content=content,
            elapsed_ms=elapsed_ms,
            truncated=truncated,
            cached=False,
            retrieved_at=utcnow(),
        )

    async def _run(self, path: str, call: Callable[[AsyncExa], Awaitable[T]]) -> T:
        """Run one SDK call on a fresh client and map every failure."""
        try:
            # Every argument is explicit: an absent key or base URL would make
            # the SDK read EXA_API_KEY or EXA_BASE_URL from the environment.
            async with AsyncExa(
                api_key=self._api_key,
                base_url=self.base_url,
                timeout=self.timeout_seconds,
            ) as exa:
                return await call(exa)
        except httpx.TimeoutException as exc:
            # ``ExaTimeoutError`` is also an ``httpx.TimeoutException`` (README,
            # "Timeouts"), so one clause covers both.
            logger.warning("exa request failed endpoint=%s error=timeout", path)
            raise WebProviderError("request timed out") from exc
        except httpx.HTTPError as exc:
            # httpx exception strings can contain the URL or proxy details, so
            # they are always replaced with a fixed message.
            logger.warning(
                "exa request failed endpoint=%s error_type=%s",
                path,
                type(exc).__name__,
            )
            raise WebProviderError("network error") from exc
        except ValueError as exc:
            status_error = _STATUS_ERROR.match(str(exc))
            if status_error is None:
                # A 2xx body that is not JSON. ``from None`` keeps the SDK's
                # message, which quotes the body, off the exception chain.
                logger.warning("exa response invalid endpoint=%s error=malformed_json", path)
                raise WebProviderError("malformed JSON response") from None
            status = int(status_error.group(1))
            if status in {401, 403}:
                logger.warning(
                    "exa request failed endpoint=%s status=%d error=auth",
                    path,
                    status,
                )
                raise WebProviderAuthenticationError(self.provider, status) from None
            detail = self._redact(status_error.group(2))
            logger.warning(
                "exa request failed endpoint=%s status=%d error=%r",
                path,
                status,
                detail or "-",
            )
            raise WebProviderError(f"HTTP {status}: {detail}".strip()) from None
        except (KeyError, TypeError, AttributeError):
            # Raised while the SDK parses a 2xx JSON body that is not the
            # documented shape. ``call`` only invokes the SDK, so these never
            # come from the adapter's own code.
            logger.warning(
                "exa response invalid endpoint=%s error=malformed_json error_type=shape",
                path,
            )
            raise WebProviderError("malformed JSON response") from None

    def _redact(self, text: str) -> str:
        cleaned = " ".join(text.split())
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, "***")
        return cleaned[:_ERROR_DETAIL_CHARS]


def _search_options(
    *,
    max_results: int,
    include_domains: list[str],
    exclude_domains: list[str],
    objective: str,
) -> dict[str, Any]:
    """Keyword arguments for ``AsyncExa.search``, the recommended request shape.

    Only highlights are requested: the hit excerpt is all the adapter reads.
    """
    options: dict[str, Any] = {
        "type": "auto",
        "contents": {"highlights": True},
    }
    # Exa's server default is 10. Send a count only when the caller chose a
    # different product limit; the agent tool defaults to five.
    if max_results != _EXA_DEFAULT_RESULTS:
        options["num_results"] = max_results
    if objective.strip():
        options["objective"] = objective.strip()
    include = _normalize_domains(include_domains)
    exclude = _normalize_domains(exclude_domains)
    if include:
        options["include_domains"] = include
    if exclude:
        options["exclude_domains"] = exclude
    return options


def _parse_search_results(
    results: Sequence[Result],
    max_results: int,
) -> tuple[list[WebSearchHit], bool]:
    hits: list[WebSearchHit] = []
    for item in results[:max_results]:
        url = item.url
        if not isinstance(url, str) or not _is_http_url(url.strip()):
            continue
        title = item.title
        hits.append(
            WebSearchHit(
                title=(title if isinstance(title, str) else "").strip()[:_TITLE_CHARS],
                url=url.strip(),
                content=_result_content(item),
                score=_as_score(item.score),
            )
        )
    return hits, len(results) > max_results


def _result_content(item: Result) -> str:
    highlights = item.highlights
    if isinstance(highlights, list):
        parts = [value.strip() for value in highlights if isinstance(value, str) and value.strip()]
        if parts:
            return "\n\n".join(parts)
    text = item.text
    if isinstance(text, str):
        return text
    return ""


def _parse_contents_result(
    response: SearchResponse[ResultWithText],
    *,
    requested_url: str,
    max_characters: int,
) -> tuple[str, str, bool]:
    results = response.results
    statuses = response.statuses or []
    if not results:
        detail = _status_detail(statuses, requested_url)
        raise WebProviderError(detail or "the page produced no extractable text")
    item = results[0]
    content = item.text
    if not isinstance(content, str) or not content.strip():
        detail = _status_detail(statuses, requested_url)
        raise WebProviderError(detail or "the page produced no extractable text")
    url = item.url
    resolved = url.strip() if isinstance(url, str) and url.strip() else requested_url
    status_error = _status_detail(statuses, resolved)
    if status_error:
        raise WebProviderError(status_error)
    return content, resolved, len(content) >= max_characters


def _status_detail(statuses: Sequence[ContentStatus], requested_url: str) -> str:
    matching = [item for item in statuses if item.id in {requested_url, None}]
    # Exa can key a status by a document id supplied through ``ids``. With a
    # single requested URL the one returned status is still unambiguous.
    if not matching and len(statuses) == 1:
        matching = list(statuses)
    for item in matching:
        status = item.status
        if status == "success":
            return ""
        error = item.error
        if error is not None:
            tag = _clip_text(error.tag)
            status_code = error.http_status_code
            if tag and isinstance(status_code, int) and not isinstance(status_code, bool):
                return f"Exa contents error: {tag} (HTTP {status_code})"
            if tag:
                return f"Exa contents error: {tag}"
        if isinstance(status, str) and status.strip():
            return f"Exa contents status: {status.strip()[:_ERROR_DETAIL_CHARS]}"
    return ""


def _cost(cost: CostDollars | None) -> str:
    total = cost.total if cost is not None else None
    if isinstance(total, int | float) and not isinstance(total, bool):
        return f"{float(total):.6f}"
    return "-"


def _normalize_domains(domains: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in domains:
        text = value.strip().lower()
        if not text:
            continue
        if "://" in text:
            parts = urlsplit(text)
            host = parts.hostname or ""
            path = parts.path.rstrip("/")
            text = f"{host}{path}" if host else ""
        else:
            text = text.strip("/")
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)
    return cleaned


def _as_score(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return float(raw)


def _clip_text(value: object, limit: int = _ERROR_DETAIL_CHARS) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _is_http_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)


def _url_digest(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1_000))


__all__ = [
    "DEFAULT_BASE_URL",
    "ExaWebClient",
]
