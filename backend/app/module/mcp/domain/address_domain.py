"""LAN allowlist rules for remote MCP servers.

Every address a server name resolves to must be public, unless root put the
host (or a network containing the address) on the global LAN allowlist.
Loopback, link-local (which includes the cloud metadata address
169.254.169.254), multicast, unspecified, and reserved addresses stay blocked
even when allowlisted, so a server can never reach this machine itself.

What counts as public or always blocked, including embedded IPv4 in mapped,
NAT64, 6to4, and Teredo addresses, is the shared
:mod:`app.shared.net.address_policy`; this module adds only the allowlist.
"""

import ipaddress
from dataclasses import dataclass

from app.shared.net.address_policy import (
    IpAddress,
    always_blocked,
    canonical_host,
    embedded_ipv4,
    ends_in_number,
    is_always_blocked_hostname,
    is_name_text,
    is_public,
    normalize_host,
    parse_ip,
)

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_MAX_LABEL_CHARS = 63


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
        """Return whether ``address``, or the IPv4 address it embeds, is in this network."""
        if self.network is None:
            return False
        embedded = embedded_ipv4(address)
        return address in self.network or (embedded is not None and embedded in self.network)


def is_hostname(value: str) -> bool:
    """Return whether ``value`` is a host name the allowlist can hold.

    The characters are the shared URL-host rule (``a-z0-9_-`` labels, so
    ``my_nas.lan`` is accepted); DNS adds the 253 and 63 character limits.
    """
    if not value or len(value) > 253 or not is_name_text(value):
        return False
    return all(len(label) <= _MAX_LABEL_CHARS for label in value.split("."))


def is_refused_host(host: str) -> bool:
    """Return whether a URL host is refused before any DNS lookup.

    The loopback and metadata names, and any numeric host that is not a
    standard IP literal: a legacy IPv4 spelling (``127.1``, ``0x7f000001``)
    or a host ending in a number that no resolver treats as a name. Names under
    ``.local`` and ``.internal`` are not refused here: they are judged by the
    addresses they resolve to, so root can allowlist a ``nas.local``.
    """
    value = normalize_host(host)
    return is_always_blocked_hostname(value) or (parse_ip(value) is None and ends_in_number(value))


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
    # A CIDR network is parsed strictly by ipaddress (ASCII digits only); a
    # host name or address goes through the shared canonical form.
    value = normalize_host(raw) if "/" in raw else canonical_host(raw)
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
        # Python reports fec0::/10 and NAT64 networks as global, so the
        # endpoints are judged with the shared public test instead.
        if any(
            is_public(address) for address in (network.network_address, network.broadcast_address)
        ):
            raise ValueError("public network")
        return LanPattern(raw=str(network), network=network)
    address = parse_ip(value)
    if address is not None:
        if always_blocked(address):
            raise ValueError("address")
        network = ipaddress.ip_network(address)
        return LanPattern(raw=str(address), network=network)
    if is_refused_host(value) or not is_hostname(value):
        raise ValueError("host")
    return LanPattern(raw=value, host=value)


__all__ = [
    "IpAddress",
    "LanPattern",
    "address_allowed",
    "host_allowlisted",
    "is_hostname",
    "is_refused_host",
    "parse_lan_pattern",
    "plain_http_allowed",
]
