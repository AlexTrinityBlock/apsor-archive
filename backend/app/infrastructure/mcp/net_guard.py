"""Resolve-time address checks and a connection pinned to the vetted address.

The MCP client never lets httpx2 (the HTTP stack of the official MCP SDK)
resolve a host name on its own. The guard
resolves it once, refuses the whole request if any resolved address is not
allowed (see ``address_domain`` and ``app.shared.net.address_policy``), and
builds a transport whose network backend can only open a TCP connection to
that one vetted address. The URL keeps the
host name, so the ``Host`` header, TLS SNI, and certificate verification all
still use the name, never the IP. A DNS answer that changes between the check
and the connection (DNS rebinding) therefore cannot redirect the connection.
Redirects are never followed and proxy environment variables are ignored.
"""

import asyncio
import socket
import ssl
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import certifi
import httpcore2
import httpx2

from app.module.mcp.domain.address_domain import (
    LanPattern,
    address_allowed,
    host_allowlisted,
    plain_http_allowed,
)
from app.module.mcp.domain.protocol_domain import CONNECT_TIMEOUT_SECONDS
from app.module.mcp.exception.domain_error import (
    McpBlockedAddressError,
    McpHttpsRequiredError,
    McpUnreachableError,
    McpUrlInvalidError,
)
from app.shared.net.address_policy import IpAddress, check_host_text, normalize_host, parse_ip

Resolver = Callable[[str, int], Awaitable[tuple[IpAddress, ...]]]
TransportFactory = Callable[[str, IpAddress, ssl.SSLContext | None], httpx2.AsyncBaseTransport]


async def system_resolver(host: str, port: int) -> tuple[IpAddress, ...]:
    """Resolve ``host`` with the operating system resolver, bounded in time."""
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, TimeoutError) as exc:
        raise McpUnreachableError("The server name could not be resolved.") from exc
    addresses: list[IpAddress] = []
    for info in infos:
        raw = info[4][0]
        address = parse_ip(str(raw).split("%", 1)[0])
        if address is not None and address not in addresses:
            addresses.append(address)
    if not addresses:
        raise McpUnreachableError("The server name could not be resolved.")
    return tuple(addresses)


class PinnedNetworkBackend(httpcore2.AsyncNetworkBackend):
    """Open TCP connections only to the one address the guard vetted."""

    def __init__(
        self,
        host: str,
        address: IpAddress,
        inner: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        self._host = normalize_host(host)
        self._address = str(address)
        self._inner = inner or httpcore2.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore2 signature
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        if normalize_host(host) != self._host:
            raise httpcore2.ConnectError("Connection to an unvetted host was refused.")
        return await self._inner.connect_tcp(
            self._address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore2 signature
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        raise httpcore2.ConnectError("Unix sockets are not allowed.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def default_ssl_context() -> ssl.SSLContext:
    """Certificate-verifying TLS context with the certifi trust store."""
    return ssl.create_default_context(cafile=certifi.where())


class PinnedTransport(httpx2.AsyncHTTPTransport):
    """An httpx2 transport whose connection pool uses the pinned backend."""

    def __init__(
        self,
        host: str,
        address: IpAddress,
        ssl_context: ssl.SSLContext | None = None,
        *,
        inner_backend: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        context = ssl_context or default_ssl_context()
        super().__init__(verify=context, trust_env=False, retries=0)
        # httpx2 has no public hook for a custom network backend, so the pool
        # ``AsyncHTTPTransport.__init__`` built is replaced (``_pool`` is the
        # attribute its ``handle_async_request`` sends through). If an httpx2
        # upgrade renames it, ``test_mcp_tls_pinning`` fails: it checks that a
        # request reaches the pinned backend with the vetted address.
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=context,
            max_connections=4,
            max_keepalive_connections=2,
            keepalive_expiry=5.0,
            retries=0,
            network_backend=PinnedNetworkBackend(host, address, inner_backend),
        )


def pinned_transport(
    host: str,
    address: IpAddress,
    ssl_context: ssl.SSLContext | None,
) -> httpx2.AsyncBaseTransport:
    return PinnedTransport(host, address, ssl_context)


async def vet_destination(
    url: httpx2.URL,
    patterns: tuple[LanPattern, ...],
    resolver: Resolver,
) -> tuple[str, IpAddress]:
    """Resolve and check the URL host; return the host and the address to pin."""
    # httpx2 hands httpcore2 ``url.raw_host``, its own ASCII (IDNA) encoding
    # of the host, and the pinned backend compares against that name. Vet exactly
    # those bytes: re-encoding the Unicode ``url.host`` with another codec can
    # yield a different name (``xn--fa-hia.example`` would become
    # ``fass.example``), which the pinned backend would then refuse.
    try:
        host = check_host_text(normalize_host(url.raw_host.decode("ascii")))
    except (UnicodeDecodeError, ValueError) as exc:
        raise McpUrlInvalidError() from exc
    port = url.port or (443 if url.scheme == "https" else 80)
    literal = parse_ip(host)
    addresses = (literal,) if literal is not None else await resolver(host, port)
    listed = host_allowlisted(host, patterns)
    for address in addresses:
        if not address_allowed(address, patterns, host_listed=listed):
            raise McpBlockedAddressError()
    if url.scheme == "http" and not plain_http_allowed(host, addresses, patterns):
        raise McpHttpsRequiredError()
    return host, addresses[0]


__all__ = [
    "PinnedNetworkBackend",
    "PinnedTransport",
    "Resolver",
    "TransportFactory",
    "default_ssl_context",
    "pinned_transport",
    "system_resolver",
    "vet_destination",
]
