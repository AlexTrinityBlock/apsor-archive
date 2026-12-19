"""A connection pinned to one vetted address.

Callers resolve a host name once, check every address it resolves to, and
build a transport whose network backend can only open a TCP connection to the
one vetted address. The URL keeps the host name, so the ``Host`` header, TLS
SNI, and certificate verification all still use the name, never the IP. A DNS
answer that changes between the check and the connection (DNS rebinding)
therefore cannot redirect the connection. Proxy environment variables are
ignored. The MCP client (``app.infrastructure.mcp.net_guard``) and the URL
downloader (``app.infrastructure.net.url_fetcher``) share it.
"""

import ssl
from collections.abc import Iterable
from typing import Any

import certifi
import httpcore2
import httpx2

from app.shared.net.address_policy import IpAddress, normalize_host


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


__all__ = ["PinnedNetworkBackend", "PinnedTransport", "default_ssl_context"]
