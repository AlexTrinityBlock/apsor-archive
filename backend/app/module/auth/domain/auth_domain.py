"""Pure account validation rules."""

import ipaddress
import re

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,62}[A-Za-z0-9]$")
PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 256


class AuthDomain:
    """Validation rules that do not touch the database or HTTP layer."""

    @staticmethod
    def normalize_username(username: str) -> str:
        return username.strip().lower()

    @staticmethod
    def throttle_address(remote_address: str) -> str:
        """The client address a sign-in throttle window is keyed on.

        IPv4 (including an IPv4-mapped IPv6 address) stays one address. IPv6 is
        widened to its /64, the smallest block an ISP hands one subscriber, so
        one connection cannot mint 2^64 fresh windows by rotating its own
        interface identifier. A value that is not an IP address (no client
        information) is kept as it is.
        """
        try:
            address = ipaddress.ip_address(remote_address)
        except ValueError:
            return remote_address
        if isinstance(address, ipaddress.IPv6Address):
            if address.ipv4_mapped is not None:
                return str(address.ipv4_mapped)
            return str(ipaddress.ip_network(f"{address}/64", strict=False))
        return str(address)

    @staticmethod
    def is_valid_username(username: str) -> bool:
        return bool(USERNAME_PATTERN.fullmatch(username))

    @staticmethod
    def is_valid_password(password: str) -> bool:
        if len(password) < PASSWORD_MIN_LENGTH or len(password) > PASSWORD_MAX_LENGTH:
            return False
        return bool(password.strip())
