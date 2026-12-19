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
from collections.abc import Awaitable, Callable

import httpx2

from app.infrastructure.net.pinned_transport import (
    PinnedNetworkBackend,
    PinnedTransport,
    default_ssl_context,
)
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
