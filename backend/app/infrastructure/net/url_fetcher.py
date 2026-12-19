"""The guarded HTTP fetch behind the agent's ``download_url`` tool.

Only the worker uses it. Every hop of a download is checked the same way:

* the URL text passes ``validate_download_url`` (http(s), no credentials, no
  reserved name, no literal non-public address);
* the host is resolved once and the whole hop is refused when any resolved
  address is not public (``app.shared.net.address_policy.is_public``); there
  is no LAN allowlist;
* the connection is pinned to the vetted address (``PinnedTransport``), so a
  DNS answer that changes afterwards cannot move it; proxy environment
  variables are ignored (``trust_env=False``);
* redirects are followed by hand, at most ``max_redirects`` hops, and a hop
  from https to plain http is refused.

Errors are the knowledge slice's ``UrlDownload*Error`` types with safe
messages; URLs never reach a log line beyond their scheme and host.
"""

import asyncio
import socket
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from urllib.parse import urljoin

import httpx2

from app.infrastructure.net.pinned_transport import PinnedTransport
from app.module.knowledge.domain.url_download_domain import is_downgrade, validate_download_url
from app.module.knowledge.exception.domain_error import (
    UrlDownloadBlockedAddressError,
    UrlDownloadFailedError,
    UrlDownloadHttpError,
    UrlDownloadInvalidUrlError,
    UrlDownloadTimeoutError,
)
from app.module.knowledge.protocol.url_fetcher_protocol import UrlBodyProtocol, UrlResponseHead
from app.shared.net.address_policy import (
    IpAddress,
    check_host_text,
    ends_in_number,
    is_blocked_hostname,
    is_public,
    literal_address,
    normalize_host,
    parse_ip,
)

Resolver = Callable[[str, int], Awaitable[tuple[IpAddress, ...]]]
TransportFactory = Callable[[str, IpAddress, ssl.SSLContext | None], httpx2.AsyncBaseTransport]

MAX_REDIRECTS = 5
BODY_CHUNK_BYTES = 64 * 1024
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_USER_AGENT = "ApsorArchive/1.0 (+url-download)"


def make_system_resolver(timeout_seconds: float) -> Resolver:
    """The operating system resolver, bounded in time."""

    async def resolve(host: str, port: int) -> tuple[IpAddress, ...]:
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(timeout_seconds):
                infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (OSError, TimeoutError) as exc:
            raise UrlDownloadFailedError("The server name could not be resolved.") from exc
        addresses: list[IpAddress] = []
        for info in infos:
            address = parse_ip(str(info[4][0]).split("%", 1)[0])
            if address is not None and address not in addresses:
                addresses.append(address)
        if not addresses:
            raise UrlDownloadFailedError("The server name could not be resolved.")
        return tuple(addresses)

    return resolve


def pinned_transport(
    host: str,
    address: IpAddress,
    ssl_context: ssl.SSLContext | None,
) -> httpx2.AsyncBaseTransport:
    return PinnedTransport(host, address, ssl_context)


async def vet_public_destination(url: httpx2.URL, resolver: Resolver) -> tuple[str, IpAddress]:
    """Resolve and check one hop's host; return the host and the address to pin.

    The vetted name is httpx2's own ASCII (IDNA) host, the bytes the pinned
    backend compares against (see ``mcp.net_guard.vet_destination``).
    """
    try:
        host = check_host_text(normalize_host(url.raw_host.decode("ascii")))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UrlDownloadInvalidUrlError("The URL's host is not a valid name or address.") from exc
    if not host:
        raise UrlDownloadInvalidUrlError("The URL has no host name.")
    if is_blocked_hostname(host):
        raise UrlDownloadBlockedAddressError()
    literal = literal_address(host)
    if literal is None and ends_in_number(host):
        raise UrlDownloadInvalidUrlError("The URL's host is not a valid name or address.")
    port = url.port or (443 if url.scheme == "https" else 80)
    addresses = (literal,) if literal is not None else await resolver(host, port)
    if not addresses or not all(is_public(address) for address in addresses):
        raise UrlDownloadBlockedAddressError()
    return host, addresses[0]


class _OpenBody:
    """One open 2xx response."""

    def __init__(self, head: UrlResponseHead, response: httpx2.Response) -> None:
        self._head = head
        self._response = response

    @property
    def head(self) -> UrlResponseHead:
        return self._head

    async def chunks(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._response.aiter_bytes(chunk_size=BODY_CHUNK_BYTES):
                if chunk:
                    yield chunk
        except httpx2.TimeoutException as exc:
            raise UrlDownloadTimeoutError() from exc
        except httpx2.HTTPError as exc:
            raise UrlDownloadFailedError(
                "The connection to the server broke during the download."
            ) from exc


def _content_length(response: httpx2.Response) -> int | None:
    """The body size, when the server states one we can count against."""
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding not in {"", "identity"}:
        # The decoded body is longer than the encoded length the header gives.
        return None
    raw = response.headers.get("content-length")
    if raw is None:
        return None
    value = raw.strip()
    if not value.isdigit():
        return None
    return int(value)


class GuardedUrlFetcher:
    """Open one public URL through pinned, vetted connections."""

    def __init__(
        self,
        *,
        connect_timeout_seconds: float,
        read_timeout_seconds: float,
        resolver: Resolver | None = None,
        transport_factory: TransportFactory | None = None,
        ssl_context: ssl.SSLContext | None = None,
        max_redirects: int = MAX_REDIRECTS,
    ) -> None:
        self._connect_timeout = connect_timeout_seconds
        self._read_timeout = read_timeout_seconds
        self._resolver = resolver or make_system_resolver(connect_timeout_seconds)
        self._transport_factory = transport_factory or pinned_transport
        self._ssl_context = ssl_context
        self._max_redirects = max(0, max_redirects)

    def _timeout(self) -> httpx2.Timeout:
        return httpx2.Timeout(
            connect=self._connect_timeout,
            read=self._read_timeout,
            write=self._connect_timeout,
            pool=self._connect_timeout,
        )

    @asynccontextmanager
    async def open(self, url: str) -> AsyncIterator[UrlBodyProtocol]:
        current = validate_download_url(url)
        for _hop in range(self._max_redirects + 1):
            try:
                target = httpx2.URL(current)
            except Exception as exc:
                raise UrlDownloadInvalidUrlError("The URL could not be read.") from exc
            host, address = await vet_public_destination(target, self._resolver)
            client = httpx2.AsyncClient(
                transport=self._transport_factory(host, address, self._ssl_context),
                timeout=self._timeout(),
                follow_redirects=False,
                trust_env=False,
                headers={"User-Agent": _USER_AGENT, "Accept": "*/*"},
            )
            response: httpx2.Response | None = None
            try:
                try:
                    response = await client.send(client.build_request("GET", target), stream=True)
                except httpx2.TimeoutException as exc:
                    raise UrlDownloadTimeoutError(
                        "The server did not answer in time, so the download was stopped."
                    ) from exc
                except httpx2.HTTPError as exc:
                    raise UrlDownloadFailedError("The server could not be reached.") from exc
                status = response.status_code
                if status in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise UrlDownloadHttpError(
                            f"The server answered HTTP {status} without saying where to go.",
                            status,
                        )
                    following = validate_download_url(urljoin(current, location.strip()))
                    if is_downgrade(current, following):
                        raise UrlDownloadInvalidUrlError(
                            "The server redirected from https to plain http, which the "
                            "archive refuses."
                        )
                    current = following
                    continue
                if status < 200 or status >= 300:
                    raise UrlDownloadHttpError(f"The server answered HTTP {status}.", status)
                head = UrlResponseHead(
                    final_url=current,
                    status_code=status,
                    content_length=_content_length(response),
                    content_type=response.headers.get("content-type"),
                    content_disposition=response.headers.get("content-disposition"),
                )
                yield _OpenBody(head, response)
                return
            finally:
                if response is not None:
                    with suppress(Exception):
                        await response.aclose()
                with suppress(Exception):
                    await client.aclose()
        raise UrlDownloadHttpError(
            f"The server redirected more than {self._max_redirects} times, so the "
            "download was stopped."
        )


__all__ = [
    "MAX_REDIRECTS",
    "GuardedUrlFetcher",
    "Resolver",
    "TransportFactory",
    "make_system_resolver",
    "pinned_transport",
    "vet_public_destination",
]
