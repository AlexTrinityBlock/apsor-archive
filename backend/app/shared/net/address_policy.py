"""Is this host or address public? One answer for every outbound check.

Built on the standard library (``ipaddress`` and ``socket``) plus the ``idna``
package for international host names; there is no maintained official SSRF
library, and these are the official building blocks.

Two callers use it, with different strength:

- Web research (``web_fetch``) checks the URL text only. The provider (DeepSeek,
  Tavily, or Exa) resolves and fetches the URL on its own side, so this is
  defence in depth, not the SSRF boundary.
- MCP connects itself. It checks every address the host name resolves to at
  DNS time with :func:`always_blocked` and :func:`is_public`, pins the
  connection to the vetted address, and lets root's LAN allowlist open the
  private (but never the always-blocked) ranges.

Rules this module implements:

- **Host canonicalisation**: a host containing ``%`` is refused, because a
  fetcher may percent-decode ``127%2e0%2e0%2e1`` into ``127.0.0.1``. A
  non-ASCII host is mapped with IDNA 2008 / UTS #46 non-transitional
  processing via the ``idna`` package, the mapping browsers use; httpx then
  receives the already-ASCII host. Fullwidth digits and letters, circled
  letters, and the ideographic full stop ``。`` all become ASCII, so
  ``１２７.０.０.１`` is ``127.0.0.1``, ``ⓛocalhost`` is ``localhost``, and
  ``faß.example`` keeps its ``ß`` as ``xn--fa-hia.example``. A host ``idna``
  rejects, or one with an invalid ``xn--`` label, is refused. The result must
  then be an IP literal or dot-separated labels of ``a-z0-9_-`` (no ``\\``,
  quotes, or empty labels), because a WHATWG fetcher reads ``\\`` as ``/``.
  Every check runs on that ASCII result, and callers send or store it.
- **Host normalisation**: lowercase, IPv6 brackets removed, one trailing DNS
  dot removed (``LOCALHOST.`` is ``localhost``).
- **IP literals**: ``ipaddress.ip_address`` first. A host it rejects but
  ``socket.inet_aton`` accepts is a legacy IPv4 spelling that browsers and the
  C library still resolve (``127.1``, ``0x7f000001``, ``2130706433``,
  ``0177.0.0.1``); it denotes the dotted IPv4 address ``inet_aton`` returns and
  is judged as that address. ``inet_aton`` is fed only hosts made of hex
  digits, ``x``, and dots, because glibc ignores anything after a space.
- **Numeric hosts**: a host whose last label is a number (WHATWG URL "ends in
  a number": all decimal digits, or ``0x`` plus hex digits) is never a DNS
  name, since no top-level domain is numeric; browsers parse it as IPv4 or
  reject it. :func:`ends_in_number` lets callers refuse such a host when it is
  not a valid literal (``0x.1``, ``08.1``, ``1.2.3.4.5``). Names with letters
  in the last label (``1e100.example``, ``123.example``) are ordinary names.
- **Embedded IPv4**: IPv4-mapped (``::ffff:a.b.c.d``) and NAT64
  (``64:ff9b::/96``, and ``64:ff9b:1::/48`` per RFC 8215, read with the /96
  layout, i.e. the low 32 bits) are translations: they *are* the embedded IPv4
  address and are judged only by it, so a DNS64 network still reaches public
  IPv4 servers. 6to4 (``2002::/16``) and Teredo (``2001::/32``, the client
  address) are tunnels: the IPv6 address and the embedded IPv4 address are
  both judged.
- **Public**: not private, loopback, link-local, multicast, unspecified,
  reserved, or IPv6 site-local (deprecated ``fec0::/10``), and ``is_global``
  (which also excludes carrier-grade NAT ``100.64/10``, documentation, and
  benchmarking ranges). A scoped IPv6 address (``fe80::1%eth0``) is never
  public: a zone only makes sense on a local link.
- **Blocked names**: ``localhost``, ``*.localhost``, ``local``, ``*.local``,
  ``internal``, ``*.internal`` (which covers ``metadata.google.internal``).

``inet_aton`` is platform dependent; the tests pin its behaviour on the
Linux (glibc) runtime the archive ships on.
"""

import ipaddress
import re
import socket

import idna

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_NAT64_NETWORKS = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
)
_LEGACY_IPV4_CHARS = re.compile(r"[0-9a-fx.]+")
_HOST_NAME_TEXT = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
_LOOPBACK_NAMES = frozenset({"localhost"})
_LOOPBACK_SUFFIXES = (".localhost",)
_PRIVATE_USE_NAMES = frozenset({"local", "internal"})
_PRIVATE_USE_SUFFIXES = (".local", ".internal")
_METADATA_NAMES = frozenset({"metadata.google.internal"})


def normalize_host(host: str) -> str:
    """Lowercase a host and drop IPv6 brackets and one trailing DNS dot."""
    value = host.strip().lower()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return value.removesuffix(".")


def canonical_host(host: str) -> str:
    """Return the normalized ASCII host a browser or fetcher would use.

    Raise ``ValueError`` for a percent-encoded host or a non-ASCII host the
    ``idna`` codec cannot map.
    """
    if "%" in host:
        raise ValueError("percent-encoded host")
    value = host.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    if not value.isascii():
        try:
            value = idna.encode(value, uts46=True, transitional=False).decode("ascii")
        except (idna.IDNAError, UnicodeError) as exc:
            raise ValueError("host is not a valid international name") from exc
    value = normalize_host(value)
    return check_host_text(value)


def is_name_text(host: str) -> bool:
    """Return whether ``host`` is dot-separated labels of ``a-z0-9_-``.

    The one definition of the characters a host name may contain, shared by
    URL hosts and the MCP LAN allowlist.
    """
    return bool(_HOST_NAME_TEXT.fullmatch(host))


def check_host_text(host: str) -> str:
    """Return a normalized host made only of name characters, or an IP literal.

    Raise ``ValueError`` otherwise. Python's ``urlsplit`` keeps ``\\`` and
    quotes inside the host while a WHATWG fetcher reads ``\\`` as ``/``, so
    ``127.0.0.1\\x.example`` would be fetched from 127.0.0.1. The check runs
    on every host, ASCII or the output of ``idna``, so no host character
    mapping can produce one. Only labels of letters, digits, ``-``, and ``_``
    (no empty label) pass, and every ``xn--`` label must be a valid IDNA
    A-label. An empty host is returned as is for the caller to report.
    """
    if not host or parse_ip(host) is not None:
        return host
    if not is_name_text(host):
        raise ValueError("host contains characters a name cannot have")
    # httpx decodes every ``xn--`` label to build the Host header and raises
    # idna.IDNAError on an invalid one, so such a host is refused here.
    for label in host.split("."):
        if label.startswith("xn--"):
            try:
                idna.decode(label)
            except (idna.IDNAError, UnicodeError) as exc:
                raise ValueError("host has an invalid IDNA label") from exc
    return host


def parse_ip(host: str) -> IpAddress | None:
    """Return a standard IP literal (IPv6 may carry a zone), else ``None``."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _parse_legacy_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Return the IPv4 address a legacy numeric spelling denotes, else ``None``.

    ``127.1``, ``0x7f.1``, ``0x7f000001``, ``2130706433``, ``017700000001``,
    and ``0177.0.0.1`` all denote 127.0.0.1 to ``inet_aton``, and so to the
    resolver a fetcher may use. Only lowercase hex digits, ``x``, and dots are
    passed on, so glibc's habit of ignoring text after whitespace cannot turn
    ``127.0.0.1 foo`` into an address.
    """
    if not _LEGACY_IPV4_CHARS.fullmatch(host):
        return None
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def literal_address(host: str) -> IpAddress | None:
    """Return the address a normalized host denotes, or ``None`` for a name.

    A standard literal wins; a legacy IPv4 spelling is read as the dotted
    address it denotes (``0x7f000001`` is ``127.0.0.1``).
    """
    address = parse_ip(host)
    if address is not None:
        return address
    return _parse_legacy_ipv4(host)


def ends_in_number(host: str) -> bool:
    """Return whether the last label is numeric (WHATWG "ends in a number").

    Such a host is an IPv4 address or an invalid URL to a browser, never a DNS
    name. One empty last label (a trailing dot) is skipped, as in WHATWG.
    """
    labels = host.split(".")
    if len(labels) > 1 and labels[-1] == "":
        labels.pop()
    return bool(_NUMERIC_LABEL.fullmatch(labels[-1]))


def _is_loopback_hostname(host: str) -> bool:
    """``localhost`` and ``*.localhost``: names that never need DNS."""
    value = normalize_host(host).rstrip(".")
    return value in _LOOPBACK_NAMES or value.endswith(_LOOPBACK_SUFFIXES)


def _is_private_use_hostname(host: str) -> bool:
    """``local``, ``*.local``, ``internal``, ``*.internal``: never public names."""
    value = normalize_host(host).rstrip(".")
    return value in _PRIVATE_USE_NAMES or value.endswith(_PRIVATE_USE_SUFFIXES)


def is_always_blocked_hostname(host: str) -> bool:
    """Names no caller may use even with an allowlist.

    The loopback names, the bare ``local`` and ``internal`` labels, and the
    cloud metadata name.
    """
    value = normalize_host(host).rstrip(".")
    return _is_loopback_hostname(value) or value in _PRIVATE_USE_NAMES or value in _METADATA_NAMES


def is_blocked_hostname(host: str) -> bool:
    """Every reserved name: loopback names and private-use DNS suffixes."""
    return _is_loopback_hostname(host) or _is_private_use_hostname(host)


def _translated_ipv4(address: IpAddress) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv4-mapped or NAT64 address stands for."""
    if not isinstance(address, ipaddress.IPv6Address):
        return None
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if any(address in network for network in _NAT64_NETWORKS):
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def _tunneled_ipv4(address: IpAddress) -> ipaddress.IPv4Address | None:
    """The IPv4 endpoint inside a 6to4 or Teredo (client) address."""
    if not isinstance(address, ipaddress.IPv6Address):
        return None
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    return None


def embedded_ipv4(address: IpAddress) -> ipaddress.IPv4Address | None:
    """The IPv4 address inside a mapped, NAT64, 6to4, or Teredo address."""
    translated = _translated_ipv4(address)
    return translated if translated is not None else _tunneled_ipv4(address)


def _judged(address: IpAddress) -> tuple[IpAddress, ...]:
    """Every address a check must hold for: see the module docstring."""
    translated = _translated_ipv4(address)
    if translated is not None:
        return (translated,)
    tunneled = _tunneled_ipv4(address)
    return (address,) if tunneled is None else (address, tunneled)


def _is_site_local(address: IpAddress) -> bool:
    return isinstance(address, ipaddress.IPv6Address) and address.is_site_local


def _always_blocked_one(address: IpAddress) -> bool:
    return bool(
        address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    )


def _is_public_one(address: IpAddress) -> bool:
    # Python 3.13 reports multicast (224.0.0.1, ff02::1) and site-local
    # (fec0::/10) as is_global, so the explicit list must come first.
    if _always_blocked_one(address) or address.is_private or _is_site_local(address):
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id:
        return False
    return address.is_global


def always_blocked(address: IpAddress) -> bool:
    """Loopback, link-local, multicast, unspecified, or reserved, or wraps one.

    These are never reachable, allowlisted or not. Private ranges (RFC 1918,
    unique local, site-local, carrier-grade NAT) are not in this set.
    """
    return any(_always_blocked_one(value) for value in _judged(address))


def is_public(address: IpAddress) -> bool:
    """Return ``True`` only for a globally routable unicast address."""
    return all(_is_public_one(value) for value in _judged(address))


__all__ = [
    "IpAddress",
    "always_blocked",
    "canonical_host",
    "check_host_text",
    "embedded_ipv4",
    "ends_in_number",
    "is_always_blocked_hostname",
    "is_blocked_hostname",
    "is_name_text",
    "is_public",
    "literal_address",
    "normalize_host",
    "parse_ip",
]
