"""URL policy for outbound web fetches.

The configured provider (DeepSeek, Tavily, or Exa) issues the actual HTTP
request, not this service, so this is not the main SSRF boundary; it is still defense-in-depth: it
keeps the agent from asking a third-party crawler to probe loopback, private
networks, or special-use addresses, and keeps URLs with credentials or
non-http(s) schemes out of the fetch cache.

Whether a host or address is public is decided by the shared
:mod:`app.shared.net.address_policy`; this module checks the URL text only and
never resolves DNS, because the provider resolves the name on its own side.
"""

from urllib.parse import SplitResult, urlsplit, urlunsplit

from app.module.web_research.exception.domain_error import WebUrlInvalidError
from app.shared.net.address_policy import (
    canonical_host,
    ends_in_number,
    is_blocked_hostname,
    is_public,
    literal_address,
)

_MAX_URL_CHARS = 2_048
_ALLOWED_SCHEMES = frozenset({"http", "https"})


class WebUrlSafety:
    """Pure, stateless URL validation and normalization."""

    @staticmethod
    def validate(url: str) -> str:
        """Return a normalized URL or raise :class:`WebUrlInvalidError`.

        Normalization is a prerequisite for cache correctness: different spellings
        of the same resource (case, default port, empty path, fragment) must
        converge on one string so the fetch cache key stays stable; a fragment is
        never sent to the server, so it is always removed.
        """
        raw = url.strip()
        if not raw or len(raw) > _MAX_URL_CHARS:
            raise WebUrlInvalidError("URL must contain 1 to 2048 characters.")
        # Control characters and whitespace can make different parsers derive a
        # different host (browser vs urllib), so they are rejected outright to keep
        # one string from being read differently by the two layers.
        if any(character.isspace() or ord(character) < 0x20 for character in raw):
            raise WebUrlInvalidError("URL must not contain whitespace or control characters.")

        try:
            parts = urlsplit(raw)
        except ValueError as exc:
            raise WebUrlInvalidError("URL could not be parsed.") from exc

        scheme = parts.scheme.lower()
        if scheme not in _ALLOWED_SCHEMES:
            raise WebUrlInvalidError("Only http and https URLs are allowed.")
        # A username/password would show up in provider logs and error messages and
        # serves no purpose for fetching.
        if parts.username is not None or parts.password is not None:
            raise WebUrlInvalidError("URLs must not contain credentials.")

        host = parts.hostname
        if not host:
            raise WebUrlInvalidError("URL must include a hostname.")
        # The host is checked and sent in the ASCII form a browser or fetcher
        # would use: fullwidth or circled characters and `。` are mapped by
        # IDNA 2008 / UTS #46 (`１２７.０.０.１` is 127.0.0.1, `ⓛocalhost` is
        # localhost), a percent-encoded host or one with characters a name
        # cannot have (`\`, quotes) is refused, and one trailing DNS dot is
        # stripped so `localhost.` cannot pass the reserved-name check.
        try:
            normalized_host = canonical_host(host)
        except ValueError as exc:
            raise WebUrlInvalidError("URL host is not a valid address or name.") from exc
        if not normalized_host:
            raise WebUrlInvalidError("URL must include a hostname.")
        if is_blocked_hostname(normalized_host):
            raise WebUrlInvalidError("URL host is not reachable from the public internet.")
        # A legacy IPv4 spelling (127.1, 0x7f000001, 2130706433) is read as the
        # dotted address it denotes, judged as that address, and sent in dotted
        # form, so the provider fetches exactly the address that was checked.
        address = literal_address(normalized_host)
        if address is None:
            # A host ending in a number is IPv4 or invalid to a browser, never
            # a name (0x.1, 08.1, 1.2.3.4.5), so it is refused rather than
            # passed to a provider that may parse it differently.
            if ends_in_number(normalized_host):
                raise WebUrlInvalidError("URL host is not a valid address or name.")
        elif not is_public(address):
            raise WebUrlInvalidError("URL host is a private or special-use address.")
        else:
            normalized_host = str(address)

        try:
            port = parts.port
        except ValueError as exc:
            raise WebUrlInvalidError("URL port is invalid.") from exc
        # Omit the default port so `https://example.com` and `https://example.com:443`
        # produce the same cache key.
        if port is not None and port == (80 if scheme == "http" else 443):
            port = None

        netloc = f"[{normalized_host}]" if ":" in normalized_host else normalized_host
        if port is not None:
            netloc = f"{netloc}:{port}"
        return urlunsplit(
            SplitResult(
                scheme=scheme,
                netloc=netloc,
                path=parts.path or "/",
                query=parts.query,
                fragment="",
            )
        )
