"""The pinned transport connects to the vetted IP but verifies TLS by name.

A local TLS server on 127.0.0.1 presents a self-signed certificate for
``mcp.example.com``. Pinning that name to 127.0.0.1 must still send SNI
``mcp.example.com``, a ``Host: mcp.example.com`` header, and verify the
certificate against the name; pinning another name to the same address must
fail certificate verification. Nothing leaves the machine.
"""

import asyncio
import datetime
import ipaddress
import ssl
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpcore2
import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.infrastructure.mcp.http_client import _map_transport_error
from app.infrastructure.mcp.net_guard import (
    PinnedNetworkBackend,
    PinnedTransport,
    vet_destination,
)
from app.module.mcp.exception.domain_error import McpTlsError, McpUrlInvalidError
from app.shared.net.address_policy import IpAddress

HOST = "mcp.example.com"
LOOPBACK = ipaddress.ip_address("127.0.0.1")


def _certificate(tmp_path: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


async def _exchange(tmp_path: Path, url_host: str) -> tuple[list[str], list[str], int | None]:
    cert_path, key_path = _certificate(tmp_path)
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_context.load_cert_chain(cert_path, key_path)
    sni_seen: list[str] = []
    hosts_seen: list[str] = []
    server_context.sni_callback = lambda _sock, name, _ctx: sni_seen.append(name or "")

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()
            return
        for line in head.decode("latin-1").split("\r\n"):
            if line.lower().startswith("host:"):
                hosts_seen.append(line.split(":", 1)[1].strip())
        body = b'{"ok":true}'
        writer.write(
            b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
            + f"content-length: {len(body)}\r\nconnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=server_context)
    port = server.sockets[0].getsockname()[1]
    client_context = ssl.create_default_context(cafile=str(cert_path))
    status: int | None = None
    try:
        transport = PinnedTransport(url_host, LOOPBACK, client_context)
        async with httpx2.AsyncClient(transport=transport, trust_env=False) as client:
            response = await client.get(f"https://{url_host}:{port}/mcp")
            status = response.status_code
    finally:
        server.close()
        await server.wait_closed()
    return sni_seen, hosts_seen, status


def test_pinned_connection_keeps_sni_and_certificate_checks(tmp_path: Path) -> None:
    sni, hosts, status = asyncio.run(_exchange(tmp_path, HOST))
    assert status == 200
    assert sni == [HOST]
    assert hosts and hosts[0].startswith(HOST)


def test_certificate_for_another_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(httpx2.ConnectError) as caught:
        asyncio.run(_exchange(tmp_path, "other.example.com"))
    assert isinstance(_map_transport_error(caught.value), McpTlsError)


def test_backend_refuses_unvetted_hosts() -> None:
    backend = PinnedNetworkBackend(HOST, LOOPBACK)
    with pytest.raises(httpcore2.ConnectError):
        asyncio.run(backend.connect_tcp("evil.example.com", 443))
    with pytest.raises(httpcore2.ConnectError):
        asyncio.run(backend.connect_unix_socket("/tmp/socket"))


class _RecordingBackend(httpcore2.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - httpcore2 signature
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        self.calls.append((host, port))
        raise httpcore2.ConnectError("recorded")


def test_transport_sends_through_the_pinned_pool() -> None:
    # Pins the ``_pool`` override in ``PinnedTransport``: if httpx2 stopped
    # routing requests through ``_pool``, this request would resolve the name
    # itself instead of reaching the pinned backend with the vetted address.
    recorder = _RecordingBackend()
    vetted = ipaddress.ip_address("93.184.216.34")

    async def send() -> None:
        transport = PinnedTransport(HOST, vetted, inner_backend=recorder)
        async with httpx2.AsyncClient(transport=transport, trust_env=False) as client:
            await client.get(f"https://{HOST}/mcp")

    with pytest.raises(httpx2.ConnectError):
        asyncio.run(send())
    assert recorder.calls == [("93.184.216.34", 443)]


def test_punycode_deviation_host_is_vetted_and_pinned_by_its_ascii_name() -> None:
    # xn--fa-hia is "faß"; re-encoding its Unicode form with IDNA 2003 would
    # give "fass", so vetting must use the bytes httpx2 actually connects with.
    url = httpx2.URL("https://xn--fa-hia.example/mcp")
    public = ipaddress.ip_address("93.184.216.34")
    resolved: list[str] = []

    async def resolver(host: str, port: int) -> tuple[IpAddress, ...]:
        resolved.append(host)
        return (public,)

    recorder = _RecordingBackend()

    async def run() -> tuple[str, IpAddress]:
        host, address = await vet_destination(url, (), resolver)
        transport = PinnedTransport(host, address, inner_backend=recorder)
        async with httpx2.AsyncClient(transport=transport, trust_env=False) as client:
            with pytest.raises(httpx2.ConnectError, match="recorded"):
                await client.get(url)
        return host, address

    host, address = asyncio.run(run())
    assert host == "xn--fa-hia.example"
    assert resolved == ["xn--fa-hia.example"]
    assert address == public
    assert recorder.calls == [("93.184.216.34", 443)]


def test_vetting_refuses_a_raw_host_that_is_not_a_name() -> None:
    async def resolver(host: str, port: int) -> tuple[IpAddress, ...]:
        raise AssertionError("must not resolve")

    with pytest.raises(McpUrlInvalidError):
        asyncio.run(vet_destination(httpx2.URL("https://a_b!.example/mcp"), (), resolver))
