"""The MCP Library's Streamable HTTP client, built on the official MCP Python SDK.

The protocol is entirely the SDK's (``mcp``, modelcontextprotocol/python-sdk):
era negotiation (``server/discover`` for 2026-07-28 with the ``initialize``
handshake as the fallback), sessions, JSON-RPC, SSE, paging and tool calls.
This module only supplies the HTTP client the SDK runs on and maps SDK results
and errors to the library's domain types. SDK calls, as documented at
https://py.sdk.modelcontextprotocol.io/:

* ``streamable_http_client(url, http_client=...)`` and ``Client(transport)``
  ("Bring your own httpx2.AsyncClient", client/transports/);
* ``Client(..., mode="auto" | "legacy" | "2026-07-28")`` (protocol-versions/);
* ``client.protocol_version``, ``server_info``, ``server_capabilities``,
  ``instructions`` and ``client.list_tools(cursor=...)`` (client/ and
  advanced/pagination/);
* ``client.session.call_tool(..., allow_input_required=True)``, the documented
  way to receive an ``InputRequiredResult`` instead of answering it, after
  listing the tool so its ``x-mcp-header`` arguments are mirrored
  (advanced/header-parameters/ and the ``ClientSession.call_tool`` reference).

Safety properties, all carried by the ``httpx2.AsyncClient`` handed to the SDK:

* every connection goes through ``net_guard`` (resolve once, check every
  address, pin it; https unless root allowlisted the LAN host);
* redirects are refused, including the same-origin 307/308 the SDK would
  otherwise follow, and proxies from the environment are ignored;
* every reply is read incrementally and abandoned past ``MAX_RESPONSE_BYTES``;
* the discovery, listing, and call of one operation share per-phase timeouts
  and one overall deadline. Closing the session afterwards (the SDK's DELETE)
  has its own short bound and never changes a result already received;
* the SDK's background GET listen stream is answered locally with 405 and
  never opens a connection: the library offers no server-initiated features;
* header values are secrets: they are sent only to the saved URL and are
  never logged. Logs carry the host, the method, the status, and the timing;
  the SDK's own loggers are silenced because they log server replies.
"""

import asyncio
import logging
import ssl
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from typing import Any, TypeVar

import anyio
import httpx2
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import (
    CONNECTION_CLOSED,
    INVALID_REQUEST,
    PARSE_ERROR,
    REQUEST_TIMEOUT,
    UNSUPPORTED_PROTOCOL_VERSION,
    CallToolResult,
    Implementation,
    InputRequiredResult,
)
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError

from app.infrastructure.mcp.net_guard import (
    Resolver,
    TransportFactory,
    pinned_transport,
    system_resolver,
    vet_destination,
)
from app.module.mcp.domain.protocol_domain import (
    CALL_MAX_TIMEOUT_SECONDS,
    CLIENT_NAME,
    CLIENT_VERSION,
    CONNECT_TIMEOUT_SECONDS,
    INSTRUCTIONS_MAX_CHARS,
    MAX_RESPONSE_BYTES,
    TEST_TOTAL_TIMEOUT_SECONDS,
    McpCallRequest,
    McpCallResult,
    McpContentPart,
    McpDiscovery,
    McpEndpoint,
    McpProbeResult,
    ProtocolEra,
)
from app.module.mcp.domain.tool_domain import MAX_LIST_PAGES, MAX_TOOLS, normalize_tools
from app.module.mcp.exception.domain_error import (
    McpAuthFailedError,
    McpError,
    McpInputRequiredUnsupportedError,
    McpNotMcpError,
    McpProtocolError,
    McpProtocolUnsupportedError,
    McpRedirectNotAllowedError,
    McpTimeoutError,
    McpTlsError,
    McpTooLargeError,
    McpToolsUnsupportedError,
    McpUnreachableError,
    McpUrlInvalidError,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_CLIENT_INFO = Implementation(name=CLIENT_NAME, version=CLIENT_VERSION)
# The SDK's synthesized JSON-RPC errors for a reply that is not MCP at all.
_NOT_MCP_MESSAGES = ("Unexpected content type", "server answered a request with 202")
_SESSION_TERMINATED = "Session terminated"
# The SDK's CONNECTION_CLOSED messages for an event stream that dropped before
# the reply (as opposed to one it could not parse).
_STREAM_DROPPED = ("SSE stream ended",)
# A session-close reply is never used; it only has to be drained.
_CLOSE_BODY_BYTES = 65_536
_STREAM_CLOSED = (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)


class _Guard:
    """What the HTTP layer saw during one operation.

    The SDK may swallow an exception raised inside its transport tasks (it
    turns a broken SSE stream into a synthesized JSON-RPC error, for
    example), so a refusal is recorded here and wins over whatever the SDK
    reports afterwards. Only refusals of a POST (the messages the operation
    waits for) are recorded; the SDK's own DELETE on close never decides the
    outcome.
    """

    def __init__(self, deadline_seconds: float) -> None:
        self.error: McpError | None = None
        self.post_status: int | None = None
        self.phase = "connect"
        self.deadline_at = time.monotonic() + deadline_seconds

    def fail(self, error: McpError, *, record: bool = True) -> McpError:
        if not record:
            return error
        if self.error is None:
            self.error = error
        return self.error

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.deadline_at


class _CappedStream(httpx2.AsyncByteStream):
    """A reply body that is abandoned once it passes the byte cap."""

    def __init__(
        self, inner: httpx2.AsyncByteStream, limit: int, guard: _Guard, *, record: bool
    ) -> None:
        self._inner = inner
        self._limit = limit
        self._guard = guard
        self._record = record

    async def __aiter__(self) -> AsyncIterator[bytes]:
        total = 0
        async for chunk in self._inner:
            total += len(chunk)
            if total > self._limit:
                raise self._guard.fail(McpTooLargeError(), record=self._record)
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class _GuardedTransport(httpx2.AsyncBaseTransport):
    """Wraps the pinned transport: saved URL only, no redirects, capped replies."""

    def __init__(
        self,
        inner: httpx2.AsyncBaseTransport,
        *,
        url: httpx2.URL,
        limit: int,
        guard: _Guard,
    ) -> None:
        self._inner = inner
        self._url = url
        self._limit = limit
        self._guard = guard

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url != self._url:
            # The SDK only ever addresses the saved URL; anything else would
            # carry the header secrets somewhere they were not configured for.
            raise self._guard.fail(McpRedirectNotAllowedError())
        if request.method == "GET":
            # The SDK opens a GET listen stream for server-initiated messages
            # after a handshake. The library offers no server-initiated
            # feature, so it is answered here with 405, which the Streamable
            # HTTP spec allows and the SDK handles, without a connection.
            return httpx2.Response(405, request=request)
        post = request.method == "POST"
        started = time.monotonic()
        if post:
            response = await self._inner.handle_async_request(request)
        else:
            response = await self._buffered(request)
        status = response.status_code
        logger.info(
            "mcp http host=%s method=%s status=%d duration_ms=%d",
            _log_host(request.url),
            request.method,
            status,
            int((time.monotonic() - started) * 1000),
        )
        if post:
            self._guard.post_status = status
        refusal: McpError | None = None
        if 300 <= status < 400:
            refusal = McpRedirectNotAllowedError(http_status=status)
        elif status in {401, 403}:
            refusal = McpAuthFailedError(http_status=status)
        else:
            length = response.headers.get("content-length", "")
            if length.isdigit() and int(length) > self._limit:
                refusal = McpTooLargeError()
        if refusal is not None:
            await response.aclose()
            raise self._guard.fail(refusal, record=post)
        stream = response.stream
        if not isinstance(stream, httpx2.AsyncByteStream):  # pragma: no cover - async transport
            await response.aclose()
            raise self._guard.fail(McpUnreachableError(), record=post)
        return httpx2.Response(
            status,
            headers=response.headers,
            stream=_CappedStream(stream, self._limit, self._guard, record=post),
            extensions=response.extensions,
            request=request,
        )

    async def _buffered(self, request: httpx2.Request) -> httpx2.Response:
        """The SDK's best-effort DELETE on close: headers and body, bounded.

        The whole exchange, body included, runs inside one short timeout and
        a small size cap, so a server that drips its reply cannot hold the
        operation open after the result is known.
        """
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
                response = await self._inner.handle_async_request(request)
                try:
                    body = bytearray()
                    stream = response.stream
                    if isinstance(stream, httpx2.AsyncByteStream):
                        async for chunk in stream:
                            body.extend(chunk)
                            if len(body) > _CLOSE_BODY_BYTES:
                                raise McpTooLargeError()
                finally:
                    await response.aclose()
        except TimeoutError as exc:
            raise httpx2.ReadTimeout("closing the session timed out", request=request) from exc
        headers = [
            (name, value)
            for name, value in response.headers.multi_items()
            if name.lower() not in {"content-length", "transfer-encoding"}
        ]
        return httpx2.Response(
            response.status_code,
            headers=headers,
            content=bytes(body),
            extensions=response.extensions,
            request=request,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def _is_tls_failure(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        text = str(current).lower()
        if "certificate" in text or "ssl" in text or "tls" in text:
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _log_host(url: str | httpx2.URL) -> str:
    """The ASCII host for a log line, never raising.

    ``raw_host`` is the ASCII name httpx2 connects with; ``URL.host`` decodes
    ``xn--`` labels, which the idna package refuses for an invalid A-label.
    """
    try:
        parsed = url if isinstance(url, httpx2.URL) else httpx2.URL(url)
    except httpx2.InvalidURL:
        return "?"
    return parsed.raw_host.decode("ascii", "replace")


def _map_transport_error(exc: Exception) -> McpError:
    if isinstance(exc, httpx2.TimeoutException):
        return McpTimeoutError()
    if isinstance(exc, httpx2.UnsupportedProtocol | httpx2.InvalidURL):
        return McpUrlInvalidError()
    if isinstance(exc, httpx2.ConnectError) and _is_tls_failure(exc):
        return McpTlsError()
    return McpUnreachableError()


def _leaves(exc: BaseException) -> Iterator[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _leaves(inner)
    else:
        yield exc


def _status_error(status: int) -> McpError:
    if status >= 500:
        return McpUnreachableError(
            "The server answered with an internal error.", http_status=status
        )
    return McpNotMcpError(http_status=status)


def _rpc_detail(error: MCPError) -> str:
    message = " ".join(str(error.message).split())[:300] or "no message"
    return f"The server returned an error ({error.code}): {message}"


def _domain_error(exc: Exception, guard: _Guard) -> McpError:
    """Translate whatever the SDK raised into the library's stable error codes.

    Every exception maps to an ``McpError``: callers catch only that, and an
    unmapped one would surface as an internal server error.
    """
    if guard.error is not None:
        return guard.error
    leaves = list(_leaves(exc))
    for leaf in leaves:
        if isinstance(leaf, McpError):
            return leaf
    for leaf in leaves:
        if isinstance(leaf, TimeoutError):
            return McpTimeoutError()
        # InvalidURL is not an HTTPError: a URL httpx2 cannot parse (for
        # example a row saved before hosts were canonicalised) is an invalid
        # URL, never a raw exception.
        if isinstance(leaf, httpx2.HTTPError | httpx2.InvalidURL):
            return _map_transport_error(leaf)
        if isinstance(leaf, MCPError):
            return _mcp_error(leaf, guard)
        if isinstance(leaf, ValidationError):
            return McpNotMcpError("The server's reply is not valid MCP.")
        if isinstance(leaf, RuntimeError):
            return _runtime_error(leaf, guard)
    # Anything else (a stream the SDK closed under us, an unexpected error
    # inside the SDK) never escapes unmapped.
    if guard.expired:
        return McpTimeoutError()
    if any(isinstance(leaf, _STREAM_CLOSED) for leaf in leaves):
        return McpUnreachableError("The connection closed before the server answered.")
    if guard.phase == "connect":
        return McpUnreachableError()
    return McpProtocolError("The server's reply could not be processed.")


def _runtime_error(error: RuntimeError, guard: _Guard) -> McpError:
    if guard.phase == "connect":
        # ``initialize`` or ``adopt`` found no protocol version in common.
        return McpProtocolUnsupportedError()
    if guard.phase == "call":
        if str(error).startswith("Invalid schema for tool"):
            return McpProtocolError("The tool's output schema is not a valid JSON Schema.")
        return McpProtocolError("The tool's result does not match its output schema.")
    return McpProtocolError("The server's reply could not be processed.")


def _mcp_error(error: MCPError, guard: _Guard) -> McpError:
    code = error.code
    message = str(error.message)
    status = guard.post_status
    if code == REQUEST_TIMEOUT:
        return McpTimeoutError()
    if code == INVALID_REQUEST and message == _SESSION_TERMINATED:
        return McpUnreachableError(
            "The server ended the session before the request finished.", http_status=status
        )
    if code == CONNECTION_CLOSED and message.startswith(_STREAM_DROPPED):
        return McpUnreachableError(
            "The connection dropped before the server finished its reply.", http_status=status
        )
    if code in {PARSE_ERROR, CONNECTION_CLOSED} or (
        code == INVALID_REQUEST and message.startswith(_NOT_MCP_MESSAGES)
    ):
        # The SDK's own stand-ins for a reply that is not MCP; their text
        # quotes the reply, so it is not passed on.
        return McpNotMcpError(http_status=status)
    if guard.phase == "connect" and code == UNSUPPORTED_PROTOCOL_VERSION:
        # The SDK raises this only when the server shares no version with it;
        # the spec lets the error arrive in a 400 body.
        return McpProtocolUnsupportedError()
    if status is not None and status >= 400:
        return _status_error(status)
    if guard.phase == "connect":
        return McpNotMcpError(http_status=status)
    return McpProtocolError(_rpc_detail(error))


class McpHttpClient:
    """Process-wide MCP client; one short-lived SDK ``Client`` per operation."""

    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        transport_factory: TransportFactory | None = None,
        ssl_context: ssl.SSLContext | None = None,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._resolver = resolver or system_resolver
        self._transport_factory = transport_factory or pinned_transport
        self._ssl_context = ssl_context
        self._max_bytes = max_response_bytes

    # -- public API ------------------------------------------------------------

    async def probe(
        self,
        endpoint: McpEndpoint,
        *,
        timeout_seconds: float = TEST_TOTAL_TIMEOUT_SECONDS,
    ) -> McpProbeResult:
        """Discover the server and list its tools within one deadline."""
        started = time.monotonic()

        async def action(client: Client, guard: _Guard) -> McpProbeResult:
            version = client.protocol_version
            era: ProtocolEra = "modern" if version in MODERN_PROTOCOL_VERSIONS else "legacy"
            if client.server_capabilities.tools is None:
                raise McpToolsUnsupportedError()
            discovery = McpDiscovery(
                era=era,
                protocol_version=version,
                server_info=_server_info(client.server_info),
                instructions=_instructions(client.instructions),
            )
            guard.phase = "list"
            raw_tools, ttl_ms = await _list_tools(client)
            return McpProbeResult(
                discovery=discovery,
                tools=normalize_tools(raw_tools),
                ttl_seconds=ttl_ms // 1000 if ttl_ms > 0 else None,
            )

        result = await self._run(endpoint, "auto", timeout_seconds, action)
        logger.info(
            "mcp probe host=%s era=%s version=%s tools=%d duration_ms=%d",
            _log_host(endpoint.url),
            result.discovery.era,
            result.discovery.protocol_version,
            len(result.tools.tools),
            int((time.monotonic() - started) * 1000),
        )
        return result

    async def call_tool(self, endpoint: McpEndpoint, request: McpCallRequest) -> McpCallResult:
        """Run one tool and return its content (binary parts are dropped)."""
        timeout = min(max(request.timeout_seconds, 1.0), CALL_MAX_TIMEOUT_SECONDS)
        started = time.monotonic()
        # A modern server is called at the version it was discovered with, with
        # no negotiation traffic; a legacy one needs its handshake first.
        modern = request.era == "modern" and request.protocol_version in MODERN_PROTOCOL_VERSIONS
        mode = request.protocol_version if modern else "legacy"

        async def action(client: Client, guard: _Guard) -> McpCallResult:
            guard.phase = "list"
            await _list_until(client, request.tool)
            guard.phase = "call"
            reply = await client.session.call_tool(
                request.tool, dict(request.arguments), allow_input_required=True
            )
            if isinstance(reply, InputRequiredResult):
                raise McpInputRequiredUnsupportedError()
            if not isinstance(reply, CallToolResult):  # pragma: no cover - no extensions
                raise McpNotMcpError("The server's tool result is not valid.")
            return _call_result(reply.model_dump(by_alias=True, mode="json", exclude_none=True))

        result = await self._run(endpoint, mode, timeout, action)
        logger.info(
            "mcp call host=%s era=%s is_error=%s parts=%d duration_ms=%d",
            _log_host(endpoint.url),
            request.era,
            result.is_error,
            len(result.parts),
            int((time.monotonic() - started) * 1000),
        )
        return result

    # -- transport -------------------------------------------------------------

    async def _run(
        self,
        endpoint: McpEndpoint,
        mode: str,
        deadline_seconds: float,
        action: Callable[[Client, _Guard], Awaitable[_T]],
    ) -> _T:
        guard = _Guard(deadline_seconds)
        # What the action itself produced: its result, or its error already
        # mapped. Either one is final; closing the session cannot change it.
        outcome: list[_T] = []
        failure: list[tuple[McpError, Exception]] = []
        try:
            async with asyncio.timeout(deadline_seconds) as deadline:
                async with self._client(endpoint, mode, deadline_seconds, guard) as client:
                    try:
                        outcome.append(await action(client, guard))
                    except Exception as exc:
                        failure.append((_domain_error(exc, guard), exc))
                    # When the action returned or raised, closing the session
                    # (the SDK's DELETE) gets a fresh short bound, never what is
                    # left of the call's. When the call's deadline cancelled
                    # the action, this line is not reached; close is then
                    # bounded by the guarded transport's own timeout.
                    loop = asyncio.get_running_loop()
                    deadline.reschedule(loop.time() + CONNECT_TIMEOUT_SECONDS)
        except Exception as exc:
            if not outcome and not failure:
                mapped = _domain_error(exc, guard)
                if mapped is exc:
                    raise
                raise mapped from exc
            # A tool that ran may have had side effects: a failure while
            # closing must never turn its answer into a retryable error.
            logger.info(
                "mcp session close failed host=%s error=%s",
                _log_host(endpoint.url),
                type(exc).__name__,
            )
        if outcome:
            return outcome[0]
        mapped, cause = failure[0]
        if mapped is cause:
            raise mapped
        raise mapped from cause

    @asynccontextmanager
    async def _client(
        self,
        endpoint: McpEndpoint,
        mode: str,
        read_timeout: float,
        guard: _Guard,
    ) -> AsyncIterator[Client]:
        url = httpx2.URL(endpoint.url)
        host, address = await vet_destination(url, endpoint.lan_patterns, self._resolver)
        transport = _GuardedTransport(
            self._transport_factory(host, address, self._ssl_context),
            url=url,
            limit=self._max_bytes,
            guard=guard,
        )
        timeout = httpx2.Timeout(
            connect=CONNECT_TIMEOUT_SECONDS,
            read=read_timeout,
            write=CONNECT_TIMEOUT_SECONDS * 2,
            pool=CONNECT_TIMEOUT_SECONDS,
        )
        async with httpx2.AsyncClient(
            transport=transport,
            headers=dict(endpoint.headers),
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as http:
            sdk_transport = streamable_http_client(
                endpoint.url, http_client=http, max_sse_event_size=self._max_bytes
            )
            async with Client(
                sdk_transport,
                mode=mode,
                read_timeout_seconds=read_timeout,
                client_info=_CLIENT_INFO,
                cache=None,
            ) as client:
                yield client


async def _list_tools(client: Client) -> tuple[list[object], int]:
    """Every page of ``tools/list`` within the caps, and the first page's TTL."""
    tools: list[object] = []
    cursor: str | None = None
    ttl_ms = 0
    for page in range(MAX_LIST_PAGES):
        result = await client.list_tools(cursor=cursor)
        if page == 0:
            ttl_ms = result.ttl_ms
        tools.extend(
            tool.model_dump(by_alias=True, mode="json", exclude_none=True) for tool in result.tools
        )
        if not result.next_cursor or len(tools) > MAX_TOOLS:
            break
        cursor = result.next_cursor
    return tools, ttl_ms


async def _list_until(client: Client, name: str) -> None:
    """List pages until ``name`` appears, so the SDK knows its schemas."""
    cursor: str | None = None
    for _page in range(MAX_LIST_PAGES):
        result = await client.list_tools(cursor=cursor)
        if not result.next_cursor or any(tool.name == name for tool in result.tools):
            return
        cursor = result.next_cursor


def _server_info(info: Implementation | None) -> dict[str, Any]:
    if info is None:
        return {}
    clean: dict[str, Any] = {}
    for key in ("name", "title", "version"):
        value = getattr(info, key, None)
        if isinstance(value, str) and value.strip():
            clean[key] = value.strip()[:200]
    return clean


def _instructions(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:INSTRUCTIONS_MAX_CHARS]


def _call_result(result: Mapping[str, Any]) -> McpCallResult:
    parts: list[McpContentPart] = []
    content = result.get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text" and isinstance(item.get("text"), str):
            parts.append(McpContentPart(kind="text", text=item["text"]))
        elif kind in {"image", "audio"}:
            mime = item.get("mimeType")
            parts.append(
                McpContentPart(kind=kind, mime_type=mime if isinstance(mime, str) else None)
            )
        elif kind == "resource_link":
            parts.append(
                McpContentPart(
                    kind="resource_link",
                    uri=_short(item.get("uri"), 2048),
                    name=_short(item.get("name"), 200),
                    mime_type=_short(item.get("mimeType"), 100),
                )
            )
        elif kind == "resource" and isinstance(item.get("resource"), dict):
            resource = item["resource"]
            text = resource.get("text")
            parts.append(
                McpContentPart(
                    kind="resource",
                    text=text if isinstance(text, str) else None,
                    uri=_short(resource.get("uri"), 2048),
                    mime_type=_short(resource.get("mimeType"), 100),
                )
            )
        else:
            parts.append(McpContentPart(kind="unknown"))
    return McpCallResult(
        is_error=result.get("isError") is True,
        parts=tuple(parts),
        structured_content=result.get("structuredContent"),
    )


def _short(value: object, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) else None


__all__ = ["McpHttpClient"]
