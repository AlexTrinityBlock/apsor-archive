"""Network address policy for remote MCP servers.

Every address a server name resolves to must be public, unless root put the
host (or a network containing the address) on the global LAN allowlist.
Loopback, link-local (which includes the cloud metadata address
169.254.169.254), multicast, unspecified, and reserved addresses stay blocked
even when allowlisted, so a server can never reach this machine itself.

Embedded IPv4 addresses are unwrapped before any check: IPv4-mapped IPv6
(``::ffff:127.0.0.1``), NAT64 (``64:ff9b::/96`` and ``64:ff9b:1::/48``), and
6to4 (``2002::/16``) would otherwise look like ordinary global IPv6.
"""

import ipaddress
import re
from dataclasses import dataclass

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_NAT64_NETWORKS = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_BLOCKED_HOST_NAMES = frozenset({"localhost", "local", "internal", "metadata.google.internal"})
_BLOCKED_HOST_SUFFIXES = (".localhost",)


@dataclass(frozen=True)
class LanPattern:
    """One root-allowlisted host name or network."""

    raw: str
    host: str | None = None
    network: IpNetwork | None = None

    def matches_host(self, host: str) -> bool:
        """Return whether ``host`` (a name or an IP literal) is this entry."""
        normalized = normalize_host(host)
        if self.host is not None:
            return normalized == self.host
        address = parse_ip(normalized)
        return address is not None and self.network is not None and address in self.network

    def contains(self, address: IpAddress) -> bool:
        return self.network is not None and unwrap(address) in self.network


def normalize_host(host: str) -> str:
    """Lowercase a host and drop one trailing DNS dot and IPv6 brackets."""
    value = host.strip().lower()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return value.rstrip(".")


def parse_ip(host: str) -> IpAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def is_hostname(value: str) -> bool:
    """Return whether ``value`` is a syntactically valid DNS host name."""
    if not value or len(value) > 253:
        return False
    return all(_HOST_LABEL.match(label) for label in value.split("."))


def looks_like_legacy_ipv4(host: str) -> bool:
    """Detect numeric IPv4 spellings such as ``127.1`` or ``0x7f000001``."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return False
    for part in parts:
        value = part.lower()
        if value.startswith("0x"):
            digits = value[2:]
            if not digits or any(character not in "0123456789abcdef" for character in digits):
                return False
        elif not value.isdigit():
            return False
    return True


def is_blocked_hostname(host: str) -> bool:
    """Reject loopback names that never need DNS to reach this machine."""
    lowered = normalize_host(host)
    return lowered in _BLOCKED_HOST_NAMES or lowered.endswith(_BLOCKED_HOST_SUFFIXES)


def unwrap(address: IpAddress) -> IpAddress:
    """Return the IPv4 address embedded in a mapped, NAT64, or 6to4 address."""
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            return mapped
        for network in _NAT64_NETWORKS:
            if address in network:
                return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        sixtofour = address.sixtofour
        if sixtofour is not None:
            return sixtofour
    return address


def always_blocked(address: IpAddress) -> bool:
    """Addresses no MCP server may use, allowlisted or not."""
    value = unwrap(address)
    return bool(
        value.is_loopback
        or value.is_link_local
        or value.is_multicast
        or value.is_unspecified
        or value.is_reserved
    )


def is_public(address: IpAddress) -> bool:
    """Return ``True`` only for globally routable unicast addresses."""
    value = unwrap(address)
    if always_blocked(value) or value.is_private:
        return False
    return value.is_global


def host_allowlisted(host: str, patterns: tuple[LanPattern, ...]) -> bool:
    """Return whether the URL host itself is on the LAN allowlist."""
    return any(pattern.matches_host(host) for pattern in patterns)


def address_allowed(
    address: IpAddress,
    patterns: tuple[LanPattern, ...],
    *,
    host_listed: bool,
) -> bool:
    """Return whether one resolved address may be connected to."""
    if always_blocked(address):
        return False
    if is_public(address):
        return True
    if host_listed:
        return True
    return any(pattern.contains(address) for pattern in patterns)


def plain_http_allowed(
    host: str,
    addresses: tuple[IpAddress, ...],
    patterns: tuple[LanPattern, ...],
) -> bool:
    """Plain http is only for hosts root allowed: by name, or every address."""
    if host_allowlisted(host, patterns):
        return True
    return bool(addresses) and all(
        any(pattern.contains(address) for pattern in patterns) for address in addresses
    )


def parse_lan_pattern(raw: str) -> LanPattern:
    """Parse one allowlist entry; raise ``ValueError`` when it is not usable.

    A host name, an IP address, or a network in CIDR form. Loopback,
    link-local, multicast, and unspecified addresses (and networks that
    contain them, such as ``0.0.0.0/0``) are refused: allowlisting them could
    never work and would only suggest that it does.
    """
    value = normalize_host(raw)
    if not value or len(value) > 253:
        raise ValueError("empty")
    if "/" in value:
        try:
            network = ipaddress.ip_network(value, strict=False)
        except ValueError as exc:
            raise ValueError("network") from exc
        if network.prefixlen == 0 or any(
            always_blocked(address)
            for address in (network.network_address, network.broadcast_address)
        ):
            raise ValueError("network")
        if network.is_global:
            raise ValueError("public network")
        return LanPattern(raw=str(network), network=network)
    address = parse_ip(value)
    if address is not None:
        if always_blocked(address):
            raise ValueError("address")
        network = ipaddress.ip_network(address)
        return LanPattern(raw=str(address), network=network)
    if looks_like_legacy_ipv4(value) or not is_hostname(value) or is_blocked_hostname(value):
        raise ValueError("host")
    return LanPattern(raw=value, host=value)


__all__ = [
    "IpAddress",
    "LanPattern",
    "address_allowed",
    "always_blocked",
    "host_allowlisted",
    "is_blocked_hostname",
    "is_hostname",
    "is_public",
    "looks_like_legacy_ipv4",
    "normalize_host",
    "parse_ip",
    "parse_lan_pattern",
    "plain_http_allowed",
    "unwrap",
]
