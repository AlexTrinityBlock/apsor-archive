"""A minimal Streamable HTTP MCP client (JSON-RPC 2.0 over POST).

Only what the MCP Library needs: discover a server (``server/discover`` for
the stateless 2026-07-28 protocol, falling back to the ``initialize``
handshake of 2025-03-26 through 2025-11-25), page through ``tools/list``, and
run ``tools/call``. A reply may be one JSON document or a per-request SSE
stream; notifications and server requests inside the stream are skipped.

Safety properties:

* every connection goes through ``net_guard`` (resolve once, check every
  address, pin it; https unless root allowlisted the LAN host);
* redirects are refused, proxies from the environment are ignored;
* every reply is read incrementally and abandoned past ``MAX_RESPONSE_BYTES``;
* every request is bounded by per-phase timeouts and an overall deadline;
* header values are secrets: they are sent only to the saved URL and are
  never logged. Logs carry the host, the method, the status, and the timing.
"""

import asyncio
import json
import logging
import ssl
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx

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
    LEGACY_PROTOCOL_VERSIONS,
    MAX_RESPONSE_BYTES,
    MODERN_PROTOCOL_VERSION,
    TEST_TOTAL_TIMEOUT_SECONDS,
    McpCallRequest,
    McpCallResult,
    McpContentPart,
    McpDiscovery,
    McpEndpoint,
    McpProbeResult,
    ProtocolEra,
)
from app.module.mcp.domain.tool_domain import (
    MAX_LIST_PAGES,
    MAX_TOOLS,
    encode_header_value,
    header_value,
    normalize_tools,
)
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

_ACCEPT = "application/json, text/event-stream"
_ERROR_BODY_BYTES = 65_536
_LEGACY_SESSION_TTL_SECONDS = 300.0
_MAX_CACHED_SESSIONS = 256
_RPC_METHOD_NOT_FOUND = -32601
_RPC_UNSUPPORTED_VERSION = -32022
_FALLBACK_STATUSES = frozenset({400, 404, 405, 406, 415, 422})


class _RpcError(Exception):
    def __init__(self, code: int | None, message: str, data: object = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class _HttpStatusError(Exception):
    def __init__(self, status: int, document: object = None) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.document = document


@dataclass(frozen=True)
class _Reply:
    result: dict[str, Any]
    session_id: str | None


@dataclass
class _Session:
    era: ProtocolEra
    version: str
    session_id: str | None = None
    expires_at: float = 0.0


def _client_meta(version: str) -> dict[str, Any]:
    return {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
        "io.modelcontextprotocol/clientCapabilities": {},
    }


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


def _map_transport_error(exc: Exception) -> McpError:
    if isinstance(exc, httpx.TimeoutException):
        return McpTimeoutError()
    if isinstance(exc, httpx.UnsupportedProtocol | httpx.InvalidURL):
        return McpUrlInvalidError()
    if isinstance(exc, httpx.ConnectError) and _is_tls_failure(exc):
        return McpTlsError()
    return McpUnreachableError()


def _rpc_error(document: object) -> _RpcError | None:
    if not isinstance(document, dict):
        return None
    error = document.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    message = error.get("message")
    return _RpcError(
        code if isinstance(code, int) else None,
        " ".join(str(message).split())[:300] if message is not None else "",
        error.get("data"),
    )


async def _read_capped(response: httpx.Response, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise McpTooLargeError()
        chunks.append(chunk)
    return b"".join(chunks)


def _matching(document: object, request_id: int) -> dict[str, Any] | None:
    """Return the JSON-RPC response for ``request_id`` (a batch is searched)."""
    candidates = document if isinstance(document, list) else [document]
    for item in candidates:
        if (
            isinstance(item, dict)
            and item.get("id") == request_id
            and ("result" in item or "error" in item)
        ):
            return item
    return None


async def _read_sse(response: httpx.Response, request_id: int, limit: int) -> dict[str, Any]:
    """Read SSE events until the response for ``request_id`` arrives."""
    total = 0
    buffer = b""
    data_lines: list[str] = []

    def dispatch() -> dict[str, Any] | None:
        if not data_lines:
            return None
        payload = "\n".join(data_lines)
        data_lines.clear()
        try:
            document = json.loads(payload)
        except json.JSONDecodeError:
            return None
        return _matching(document, request_id)

    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise McpTooLargeError()
        buffer += chunk
        while True:
            newline = buffer.find(b"\n")
            if newline < 0:
                break
            line = buffer[:newline].rstrip(b"\r").decode("utf-8", errors="replace")
            buffer = buffer[newline + 1 :]
            if line == "":
                found = dispatch()
                if found is not None:
                    return found
            elif line.startswith("data:"):
                value = line[5:]
                data_lines.append(value[1:] if value.startswith(" ") else value)
    found = dispatch()
    if found is not None:
        return found
    raise McpNotMcpError("The event stream ended without a response.")


class McpHttpClient:
    """Process-wide MCP client; one short-lived httpx client per operation."""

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
        self._sessions: dict[str, _Session] = {}
        self._next_id = 0

    # -- public API ------------------------------------------------------------

    async def probe(
        self,
        endpoint: McpEndpoint,
        *,
        timeout_seconds: float = TEST_TOTAL_TIMEOUT_SECONDS,
    ) -> McpProbeResult:
        """Discover the server and list its tools within one deadline."""
        started = time.monotonic()
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self._http(endpoint, read_timeout=timeout_seconds) as http:
                    session = await self._discover(http, endpoint)
                    discovery = session[0]
                    state = session[1]
                    try:
                        raw_tools, ttl_ms = await self._list_tools(http, endpoint, state)
                    finally:
                        if state.era == "legacy" and state.session_id:
                            await self._end_session(http, endpoint, state)
        except TimeoutError as exc:
            raise McpTimeoutError() from exc
        logger.info(
            "mcp probe host=%s era=%s version=%s tools=%d duration_ms=%d",
            httpx.URL(endpoint.url).host,
            discovery.era,
            discovery.protocol_version,
            len(raw_tools),
            int((time.monotonic() - started) * 1000),
        )
        ttl_seconds = (
            int(ttl_ms // 1000) if isinstance(ttl_ms, int | float) and ttl_ms > 0 else None
        )
        return McpProbeResult(
            discovery=discovery,
            tools=normalize_tools(raw_tools),
            ttl_seconds=ttl_seconds,
        )

    async def call_tool(self, endpoint: McpEndpoint, request: McpCallRequest) -> McpCallResult:
        """Run one tool and return its content (binary parts are dropped)."""
        timeout = min(max(request.timeout_seconds, 1.0), CALL_MAX_TIMEOUT_SECONDS)
        started = time.monotonic()
        try:
            async with asyncio.timeout(timeout):
                async with self._http(endpoint, read_timeout=timeout) as http:
                    result = await self._call(http, endpoint, request)
        except TimeoutError as exc:
            raise McpTimeoutError() from exc
        logger.info(
            "mcp call host=%s era=%s is_error=%s parts=%d duration_ms=%d",
            httpx.URL(endpoint.url).host,
            request.era,
            result.is_error,
            len(result.parts),
            int((time.monotonic() - started) * 1000),
        )
        return result

    # -- transport -------------------------------------------------------------

    @asynccontextmanager
    async def _http(
        self,
        endpoint: McpEndpoint,
        *,
        read_timeout: float,
    ) -> AsyncIterator[httpx.AsyncClient]:
        url = httpx.URL(endpoint.url)
        host, address = await vet_destination(url, endpoint.lan_patterns, self._resolver)
        transport = self._transport_factory(host, address, self._ssl_context)
        timeout = httpx.Timeout(
            connect=CONNECT_TIMEOUT_SECONDS,
            read=read_timeout,
            write=CONNECT_TIMEOUT_SECONDS * 2,
            pool=CONNECT_TIMEOUT_SECONDS,
        )
        async with httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as http:
            yield http

    def _request_id(self) -> int:
        self._next_id = (self._next_id + 1) % 1_000_000_000
        return self._next_id

    def _headers(
        self,
        endpoint: McpEndpoint,
        *,
        method: str,
        state: _Session | None,
        extra: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        headers = dict(endpoint.headers)
        headers["Accept"] = _ACCEPT
        headers["Content-Type"] = "application/json"
        if state is not None:
            if state.era == "modern":
                headers["MCP-Protocol-Version"] = state.version
                headers["Mcp-Method"] = method
            else:
                headers["MCP-Protocol-Version"] = state.version
                if state.session_id:
                    headers["Mcp-Session-Id"] = state.session_id
        if extra:
            headers.update(extra)
        return headers

    async def _post(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> _Reply | None:
        """POST one JSON-RPC message; ``None`` for an accepted notification."""
        request_id = payload.get("id")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            async with http.stream("POST", endpoint.url, content=body, headers=headers) as response:
                status = response.status_code
                if 300 <= status < 400:
                    raise McpRedirectNotAllowedError(http_status=status)
                if status in {401, 403}:
                    raise McpAuthFailedError(http_status=status)
                if request_id is None:
                    if status in {200, 202, 204}:
                        return None
                    raise _HttpStatusError(status)
                if status >= 400:
                    document: object = None
                    try:
                        raw = await _read_capped(response, _ERROR_BODY_BYTES)
                        document = json.loads(raw) if raw else None
                    except (McpTooLargeError, json.JSONDecodeError, UnicodeDecodeError):
                        document = None
                    raise _HttpStatusError(status, document)
                content_type = (
                    response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                )
                if status == 202 or content_type not in {"application/json", "text/event-stream"}:
                    raise McpNotMcpError(http_status=status)
                if content_type == "application/json":
                    raw = await _read_capped(response, self._max_bytes)
                    try:
                        parsed = json.loads(raw)
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        raise McpNotMcpError(http_status=status) from exc
                    document_reply = _matching(parsed, int(request_id))
                    if document_reply is None:
                        raise McpNotMcpError(http_status=status)
                else:
                    document_reply = await _read_sse(response, int(request_id), self._max_bytes)
                session_id = response.headers.get("mcp-session-id")
        except McpError:
            raise
        except (_HttpStatusError, _RpcError):
            raise
        except httpx.HTTPError as exc:
            raise _map_transport_error(exc) from exc
        error = _rpc_error(document_reply)
        if error is not None:
            raise error
        result = document_reply.get("result")
        if not isinstance(result, dict):
            raise McpNotMcpError(http_status=status)
        return _Reply(result=result, session_id=session_id.strip() if session_id else None)

    async def _rpc(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        state: _Session,
        method: str,
        params: dict[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> _Reply:
        payload_params = dict(params)
        if state.era == "modern":
            payload_params["_meta"] = _client_meta(state.version)
        payload = {
            "jsonrpc": "2.0",
            "id": self._request_id(),
            "method": method,
            "params": payload_params,
        }
        headers = self._headers(endpoint, method=method, state=state, extra=extra_headers)
        reply = await self._post(http, endpoint, payload, headers)
        if reply is None:  # pragma: no cover - a request always has an id
            raise McpNotMcpError()
        if state.era == "modern" and reply.result.get("resultType") == "input_required":
            raise McpInputRequiredUnsupportedError()
        return reply

    # -- discovery -------------------------------------------------------------

    async def _discover(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
    ) -> tuple[McpDiscovery, _Session]:
        modern = _Session(era="modern", version=MODERN_PROTOCOL_VERSION)
        try:
            reply = await self._rpc(http, endpoint, modern, "server/discover", {})
        except _HttpStatusError as exc:
            modern_error = _rpc_error(exc.document)
            if modern_error is not None and modern_error.code == _RPC_UNSUPPORTED_VERSION:
                return await self._legacy_after_refusal(http, endpoint, modern_error)
            if exc.status in _FALLBACK_STATUSES:
                return await self._initialize(http, endpoint)
            raise _status_error(exc.status) from exc
        except _RpcError as exc:
            if exc.code == _RPC_UNSUPPORTED_VERSION:
                return await self._legacy_after_refusal(http, endpoint, exc)
            # A legacy server answers an unknown pre-initialize method with
            # "method not found", "invalid request", or a session error.
            return await self._initialize(http, endpoint)
        except McpNotMcpError:
            return await self._initialize(http, endpoint)
        result = reply.result
        versions = _string_list(
            result.get("supportedVersions")
            or result.get("protocolVersions")
            or result.get("versions")
        )
        if versions and MODERN_PROTOCOL_VERSION not in versions:
            if any(version in LEGACY_PROTOCOL_VERSIONS for version in versions):
                return await self._initialize(http, endpoint)
            raise McpProtocolUnsupportedError()
        _require_tools(result.get("capabilities"))
        return (
            McpDiscovery(
                era="modern",
                protocol_version=MODERN_PROTOCOL_VERSION,
                server_info=_server_info(result),
                instructions=_instructions(result),
            ),
            modern,
        )

    async def _legacy_after_refusal(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        error: _RpcError,
    ) -> tuple[McpDiscovery, _Session]:
        data = error.data if isinstance(error.data, dict) else {}
        supported = _string_list(data.get("supported"))
        if supported and not any(version in LEGACY_PROTOCOL_VERSIONS for version in supported):
            raise McpProtocolUnsupportedError()
        return await self._initialize(http, endpoint)

    async def _initialize(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
    ) -> tuple[McpDiscovery, _Session]:
        state = _Session(era="legacy", version=LEGACY_PROTOCOL_VERSIONS[0])
        payload = {
            "jsonrpc": "2.0",
            "id": self._request_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": LEGACY_PROTOCOL_VERSIONS[0],
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
            },
        }
        headers = self._headers(endpoint, method="initialize", state=None)
        try:
            reply = await self._post(http, endpoint, payload, headers)
        except _HttpStatusError as exc:
            raise _status_error(exc.status) from exc
        except _RpcError as exc:
            raise McpProtocolUnsupportedError() from exc
        if reply is None:  # pragma: no cover - a request always has an id
            raise McpNotMcpError()
        result = reply.result
        version = result.get("protocolVersion")
        if not isinstance(version, str) or version not in LEGACY_PROTOCOL_VERSIONS:
            raise McpProtocolUnsupportedError()
        _require_tools(result.get("capabilities"), required=True)
        state.version = version
        state.session_id = reply.session_id
        notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        try:
            await self._post(
                http,
                endpoint,
                notification,
                self._headers(endpoint, method="notifications/initialized", state=state),
            )
        except _HttpStatusError:
            # Some servers answer the notification with an error status; the
            # session still works, so the handshake continues.
            pass
        return (
            McpDiscovery(
                era="legacy",
                protocol_version=version,
                server_info=_server_info(result),
                instructions=_instructions(result),
            ),
            state,
        )

    async def _end_session(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        state: _Session,
    ) -> None:
        """Best-effort DELETE of a legacy session (405 is a valid answer)."""
        try:
            await http.delete(
                endpoint.url,
                headers=self._headers(endpoint, method="", state=state),
            )
        except httpx.HTTPError:
            logger.info("mcp session end failed host=%s", httpx.URL(endpoint.url).host)

    # -- tools -----------------------------------------------------------------

    async def _list_tools(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        state: _Session,
    ) -> tuple[list[object], object]:
        tools: list[object] = []
        cursor: str | None = None
        ttl_ms: object = None
        for page in range(MAX_LIST_PAGES):
            params: dict[str, Any] = {} if cursor is None else {"cursor": cursor}
            try:
                reply = await self._rpc(http, endpoint, state, "tools/list", params)
            except _HttpStatusError as exc:
                raise _status_error(exc.status) from exc
            except _RpcError as exc:
                raise McpProtocolError(_rpc_detail(exc)) from exc
            listed = reply.result.get("tools")
            if not isinstance(listed, list):
                raise McpNotMcpError("The server's tool list is not valid.")
            if page == 0:
                ttl_ms = reply.result.get("ttlMs")
            tools.extend(listed)
            next_cursor = reply.result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor or len(tools) > MAX_TOOLS:
                break
            cursor = next_cursor
        return tools, ttl_ms

    async def _call(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        request: McpCallRequest,
    ) -> McpCallResult:
        extra: dict[str, str] = {}
        params = {"name": request.tool, "arguments": dict(request.arguments)}
        if request.era == "modern":
            state = _Session(era="modern", version=request.protocol_version)
            extra["Mcp-Name"] = encode_header_value(request.tool)
            for argument, header in request.header_params:
                if argument in request.arguments:
                    value = header_value(request.arguments[argument])
                    if value is not None:
                        extra[f"Mcp-Param-{header}"] = value
            reply = await self._call_once(http, endpoint, state, params, extra)
            return _call_result(reply.result)
        state = await self._legacy_session(http, endpoint)
        try:
            reply = await self._call_once(http, endpoint, state, params, extra)
        except _SessionExpiredError:
            self._forget(endpoint)
            state = await self._legacy_session(http, endpoint)
            reply = await self._call_once(http, endpoint, state, params, extra)
        return _call_result(reply.result)

    async def _call_once(
        self,
        http: httpx.AsyncClient,
        endpoint: McpEndpoint,
        state: _Session,
        params: dict[str, Any],
        extra: Mapping[str, str],
    ) -> _Reply:
        try:
            return await self._rpc(http, endpoint, state, "tools/call", params, extra_headers=extra)
        except _HttpStatusError as exc:
            if exc.status == 404 and state.era == "legacy" and state.session_id:
                raise _SessionExpiredError() from exc
            raise _status_error(exc.status) from exc
        except _RpcError as exc:
            raise McpProtocolError(_rpc_detail(exc)) from exc

    async def _legacy_session(self, http: httpx.AsyncClient, endpoint: McpEndpoint) -> _Session:
        key = endpoint.session_key
        now = time.monotonic()
        if key is not None:
            cached = self._sessions.get(key)
            if cached is not None and cached.expires_at > now:
                return cached
        _discovery, state = await self._initialize(http, endpoint)
        state.expires_at = now + _LEGACY_SESSION_TTL_SECONDS
        if key is not None:
            if len(self._sessions) >= _MAX_CACHED_SESSIONS:
                self._sessions = {
                    name: value for name, value in self._sessions.items() if value.expires_at > now
                }
                while len(self._sessions) >= _MAX_CACHED_SESSIONS:
                    self._sessions.pop(next(iter(self._sessions)))
            self._sessions[key] = state
        return state

    def _forget(self, endpoint: McpEndpoint) -> None:
        if endpoint.session_key is not None:
            self._sessions.pop(endpoint.session_key, None)


class _SessionExpiredError(Exception):
    """A legacy server answered 404 for our session: initialize again once."""


def _status_error(status: int) -> McpError:
    if status >= 500:
        return McpUnreachableError(
            "The server answered with an internal error.", http_status=status
        )
    return McpNotMcpError(http_status=status)


def _rpc_detail(error: _RpcError) -> str:
    code = f" ({error.code})" if error.code is not None else ""
    message = error.message or "no message"
    return f"The server returned an error{code}: {message}"


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _require_tools(capabilities: object, *, required: bool = False) -> None:
    if isinstance(capabilities, dict):
        if "tools" not in capabilities:
            raise McpToolsUnsupportedError()
    elif required:
        raise McpNotMcpError("The server did not describe its capabilities.")


def _server_info(result: Mapping[str, Any]) -> dict[str, Any]:
    info = result.get("serverInfo")
    if not isinstance(info, dict):
        return {}
    clean: dict[str, Any] = {}
    for key in ("name", "title", "version"):
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            clean[key] = value.strip()[:200]
    return clean


def _instructions(result: Mapping[str, Any]) -> str | None:
    value = result.get("instructions")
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
