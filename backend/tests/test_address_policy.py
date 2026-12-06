"""The shared address policy: host spellings, embedded IPv4, and the public test.

Offline and table driven. ``socket.inet_aton`` is platform dependent, so the
legacy-spelling rows pin its behaviour on the Linux (glibc) runtime the
archive ships on. The web URL check and the MCP pre-DNS host check are
exercised here too, because both are thin callers of the same module.
"""

import ipaddress

import pytest

from app.module.mcp.domain.address_domain import (
    address_allowed,
    is_refused_host,
    parse_lan_pattern,
)
from app.module.mcp.domain.config_domain import validate_url
from app.module.mcp.exception.domain_error import McpBlockedAddressError, McpUrlInvalidError
from app.module.web_research.domain.url_safety_domain import WebUrlSafety
from app.module.web_research.exception.domain_error import WebUrlInvalidError
from app.shared.net.address_policy import (
    always_blocked,
    canonical_host,
    embedded_ipv4,
    ends_in_number,
    is_always_blocked_hostname,
    is_blocked_hostname,
    is_public,
    literal_address,
    normalize_host,
)

# Teredo: 2001:0:<server>:<flags>:<~port>:<~client>; the client IPv4 is stored
# bit-inverted, so ~192.168.1.5 is 3f57:fefa and ~127.0.0.1 is 80ff:fffe.
TEREDO_PRIVATE = "2001:0:4136:e378:8000:63bf:3f57:fefa"
TEREDO_LOOPBACK = "2001:0:4136:e378:8000:63bf:80ff:fffe"

BLOCKED_NAME = "blocked-name"
NUMERIC = "numeric"
PRIVATE = "private"
PUBLIC = "public"
NAME = "name"
INVALID = "invalid"


def verdict(raw: str) -> str:
    """How the shared module classifies one URL host."""
    try:
        host = canonical_host(raw)
    except ValueError:
        return INVALID
    if is_blocked_hostname(host):
        return BLOCKED_NAME
    address = literal_address(host)
    if address is None:
        return NUMERIC if ends_in_number(host) else NAME
    return PUBLIC if is_public(address) else PRIVATE


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        # Loopback, in standard and legacy IPv4 spellings.
        ("127.0.0.1", PRIVATE),
        ("127.1", PRIVATE),
        ("0x7f.1", PRIVATE),
        ("0x7f000001", PRIVATE),
        ("0X7F000001", PRIVATE),
        ("2130706433", PRIVATE),
        ("017700000001", PRIVATE),
        ("0177.0.0.1", PRIVATE),
        ("127.0.0.01", PRIVATE),
        # IPv6 literals and IPv4 embedded in IPv6.
        ("[::1]", PRIVATE),
        ("[::ffff:127.0.0.1]", PRIVATE),
        ("[::ffff:7f00:1]", PRIVATE),
        ("[64:ff9b::7f00:1]", PRIVATE),
        ("[64:ff9b:1::a00:1]", PRIVATE),
        ("[2002:7f00:1::]", PRIVATE),
        (f"[{TEREDO_PRIVATE}]", PRIVATE),
        (f"[{TEREDO_LOOPBACK}]", PRIVATE),
        ("[fec0::1]", PRIVATE),
        ("[fe80::1%25eth0]", INVALID),  # any % is refused before parsing
        ("[fe80::1]", PRIVATE),
        ("[fc00::1]", PRIVATE),
        ("[fd00::1]", PRIVATE),
        ("[ff02::1]", PRIVATE),
        # Special-use IPv4.
        ("0.0.0.0", PRIVATE),
        ("[::]", PRIVATE),
        ("10.0.0.1", PRIVATE),
        ("172.16.0.1", PRIVATE),
        ("192.168.1.1", PRIVATE),
        ("100.64.0.1", PRIVATE),
        ("169.254.169.254", PRIVATE),
        ("192.0.2.1", PRIVATE),
        ("198.18.0.1", PRIVATE),
        ("224.0.0.1", PRIVATE),
        ("255.255.255.255", PRIVATE),
        ("0", PRIVATE),
        ("10.1", PRIVATE),
        # Reserved names, after normalisation.
        ("localhost", BLOCKED_NAME),
        ("localhost.", BLOCKED_NAME),
        ("LOCALHOST", BLOCKED_NAME),
        ("foo.localhost", BLOCKED_NAME),
        ("local", BLOCKED_NAME),
        ("printer.local.", BLOCKED_NAME),
        ("internal", BLOCKED_NAME),
        ("x.internal", BLOCKED_NAME),
        ("metadata.google.internal", BLOCKED_NAME),
        # Public addresses and names.
        ("8.8.8.8", PUBLIC),
        ("1.1.1.1", PUBLIC),
        ("[2606:4700:4700::1111]", PUBLIC),
        ("[2001:4860:4860::8888]", PUBLIC),
        ("[::ffff:8.8.8.8]", PUBLIC),
        ("[64:ff9b::808:808]", PUBLIC),
        ("134744072", PUBLIC),  # legacy spelling of 8.8.8.8
        ("1.2.3", PUBLIC),  # inet_aton reads it as 1.2.0.3
        ("example.com", NAME),
        ("Example.COM.", NAME),
        ("sub.example.org", NAME),
        ("localhost.example.com", NAME),
        ("local.example.com", NAME),
        # Numeric-looking but legitimate names keep passing.
        ("1e100.example", NAME),
        ("123.example", NAME),
        ("3com.example", NAME),
        ("0x.example.com", NAME),
        ("1.2.3.4.example.com", NAME),
        ("1-2-3-4.example.com", NAME),
        ("dead.beef", NAME),
        ("0xdead.beef", NAME),
        # Hosts ending in a number that are not valid IP literals: no
        # resolver treats them as names, and browsers parse them as IPv4.
        ("0x.1", NUMERIC),
        ("08.1", NUMERIC),
        ("1.2.3.4.5", NUMERIC),
        ("999.1.1.1", NUMERIC),
        ("4294967296", NUMERIC),
        ("example.123", NUMERIC),
        ("127.0.0.1.", PRIVATE),  # one trailing dot is stripped
        ("127.0.0.1..", INVALID),  # an empty label is not a name
        # A WHATWG fetcher reads a backslash as "/", so these would reach the
        # address before it; the idna codec maps fullwidth ＼ and ＂ to ASCII.
        ("127.0.0.1\\x.example", INVALID),
        ("169.254.169.254\\.example.com", INVALID),
        ("127.0.0.1＼x.example", INVALID),
        ('127.0.0.1"x', INVALID),
        ("127.0.0.1＂x", INVALID),
        ("a<b.example", INVALID),
        ("a_b.example", NAME),
        # Non-ASCII spellings a browser maps to ASCII (idna nameprep), and
        # percent-encoded hosts a fetcher may decode.
        ("１２７.０.０.１", PRIVATE),
        ("127。0。0。1", PRIVATE),
        ("127．0．0．1", PRIVATE),
        ("169.254.169.254。", PRIVATE),
        ("１０.０.０.１", PRIVATE),
        ("ⓛocalhost", BLOCKED_NAME),
        ("ｌｏｃａｌｈｏｓｔ", BLOCKED_NAME),
        ("ＬＯＣＡＬＨＯＳＴ。", BLOCKED_NAME),
        ("printer。local", BLOCKED_NAME),
        ("127%2e0%2e0%2e1", INVALID),
        ("%6c%6f%63%61%6c%68%6f%73%74", INVALID),
        ("bücher.example", NAME),
        ("ＥＸＡＭＰＬＥ.com", NAME),
        ("ü" + "x" * 70 + ".example", INVALID),  # label too long for idna
    ],
)
def test_host_verdicts(host: str, expected: str) -> None:
    assert verdict(host) == expected


@pytest.mark.parametrize(
    ("host", "dotted"),
    [
        ("127.1", "127.0.0.1"),
        ("0x7f.1", "127.0.0.1"),
        ("0x7f000001", "127.0.0.1"),
        ("2130706433", "127.0.0.1"),
        ("017700000001", "127.0.0.1"),
        ("0177.0.0.1", "127.0.0.1"),
        ("0x7f.0x0.0.1", "127.0.0.1"),
        ("1.2.3", "1.2.0.3"),
        ("10.1", "10.0.0.1"),
        ("0", "0.0.0.0"),
        ("123", "0.0.0.123"),
        ("0xffffffff", "255.255.255.255"),
        ("134744072", "8.8.8.8"),
    ],
)
def test_legacy_ipv4_spellings_read_as_dotted(host: str, dotted: str) -> None:
    assert literal_address(host) == ipaddress.IPv4Address(dotted)


@pytest.mark.parametrize(
    "host",
    [
        "0x.1",
        "0x",
        "08.1",
        "1.2.3.4.5",
        "999.1.1.1",
        "4294967296",
        "1..1",
        ".1",
        "1.",
        "127.0.0.1a",
        "+1",
        "-1",
        # glibc ignores everything after whitespace; the character guard must
        # keep these from becoming 127.0.0.1 or 0.0.0.1.
        "127.0.0.1 foo",
        "127.0.0.1\tx",
        "1 ",
        "example.com",
        "",
    ],
)
def test_legacy_parser_refuses_non_addresses(host: str) -> None:
    assert literal_address(host) is None


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("LOCALHOST.", "localhost"),
        ("[::1]", "::1"),
        ("[FE80::1%25ETH0]", "fe80::1%25eth0"),
        ("Example.COM", "example.com"),
        ("example.com..", "example.com."),
        ("  example.com  ", "example.com"),
    ],
)
def test_normalize_host(raw: str, normalized: str) -> None:
    assert normalize_host(raw) == normalized


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("１２７.０.０.１", "127.0.0.1"),
        ("127。0。0。1", "127.0.0.1"),
        ("127．0．0．1", "127.0.0.1"),
        ("169.254.169.254。", "169.254.169.254"),
        ("ⓛocalhost", "localhost"),
        ("ｌｏｃａｌｈｏｓｔ", "localhost"),
        ("bücher.example", "xn--bcher-kva.example"),
        # UTS #46 non-transitional, as browsers and httpx: ß is kept, not "ss".
        ("faß.example", "xn--fa-hia.example"),
        ("xn--fa-hia.example", "xn--fa-hia.example"),
        ("ＬＯＣＡＬＨＯＳＴ。", "localhost"),
        ("１０.０.０.１", "10.0.0.1"),
        ("a_b.example", "a_b.example"),
        ("Example.COM.", "example.com"),
        ("[::1]", "::1"),
    ],
)
def test_canonical_host_maps_to_ascii(raw: str, canonical: str) -> None:
    assert canonical_host(raw) == canonical


@pytest.mark.parametrize(
    "raw",
    [
        "127%2e0%2e0%2e1",
        "[fe80::1%25eth0]",
        "a%2eexample",
        "ü" + "x" * 70 + ".example",
        "127.0.0.1\\x.example",
        "127.0.0.1＼x.example",
        '127.0.0.1"x',
        "a..b",
        "xn--zz.example",  # not a valid A-label
    ],
)
def test_canonical_host_refuses_percent_and_bad_idna(raw: str) -> None:
    with pytest.raises(ValueError):
        canonical_host(raw)


@pytest.mark.parametrize(
    ("address", "embedded"),
    [
        ("::ffff:127.0.0.1", "127.0.0.1"),
        ("64:ff9b::7f00:1", "127.0.0.1"),
        ("64:ff9b:1::a00:1", "10.0.0.1"),
        ("2002:7f00:1::", "127.0.0.1"),
        (TEREDO_PRIVATE, "192.168.1.5"),
        (TEREDO_LOOPBACK, "127.0.0.1"),
        ("2606:4700:4700::1111", None),
        ("8.8.8.8", None),
    ],
)
def test_embedded_ipv4(address: str, embedded: str | None) -> None:
    expected = None if embedded is None else ipaddress.IPv4Address(embedded)
    assert embedded_ipv4(ipaddress.ip_address(address)) == expected


@pytest.mark.parametrize(
    ("address", "blocked"),
    [
        # Never reachable, allowlisted or not.
        ("127.0.0.1", True),
        ("::1", True),
        ("169.254.169.254", True),
        ("fe80::1", True),
        ("224.0.0.1", True),
        ("ff02::1", True),
        ("0.0.0.0", True),
        ("::", True),
        ("240.0.0.1", True),
        ("::ffff:127.0.0.1", True),
        ("64:ff9b::7f00:1", True),
        ("2002:7f00:1::", True),
        (TEREDO_LOOPBACK, True),
        # Private, so root may allowlist them.
        ("10.0.0.1", False),
        ("192.168.1.20", False),
        ("100.64.0.1", False),
        ("fd00::1", False),
        ("fec0::1", False),
        ("64:ff9b::a00:1", False),
        (TEREDO_PRIVATE, False),
        # Public.
        ("8.8.8.8", False),
        ("64:ff9b::808:808", False),
    ],
)
def test_always_blocked_separates_never_from_allowlistable(address: str, blocked: bool) -> None:
    assert always_blocked(ipaddress.ip_address(address)) is blocked


def test_tunnels_judge_both_ends() -> None:
    # A 6to4 or Teredo address is a real IPv6 address in a non-global range,
    # so even a public embedded IPv4 does not make it public.
    assert not is_public(ipaddress.ip_address("2002:808:808::"))
    # Translations are the IPv4 address itself, so DNS64 keeps working.
    assert is_public(ipaddress.ip_address("64:ff9b::808:808"))
    assert is_public(ipaddress.ip_address("::ffff:8.8.8.8"))


def test_scoped_ipv6_is_never_public() -> None:
    assert not is_public(ipaddress.ip_address("2606:4700:4700::1111%eth0"))


def test_always_blocked_names() -> None:
    for host in ("localhost", "LOCALHOST.", "a.localhost", "local", "internal"):
        assert is_always_blocked_hostname(host)
    assert is_always_blocked_hostname("metadata.google.internal")
    for host in ("nas.local", "db.internal", "homeassistant.lan", "example.com"):
        assert not is_always_blocked_hostname(host)


# --- Web research: URL text only --------------------------------------------


@pytest.mark.parametrize(
    ("url", "normalized"),
    [
        ("https://Example.COM.:443/a#frag", "https://example.com/a"),
        ("http://example.com", "http://example.com/"),
        ("http://134744072/x", "http://8.8.8.8/x"),
        ("http://1.2.3/", "http://1.2.0.3/"),
        ("https://[2606:4700:4700:0::1111]/", "https://[2606:4700:4700::1111]/"),
        ("https://1e100.example/", "https://1e100.example/"),
        ("https://123.example/", "https://123.example/"),
        ("https://ＥＸＡＭＰＬＥ.com/", "https://example.com/"),
        ("https://bücher.example/", "https://xn--bcher-kva.example/"),
    ],
)
def test_web_urls_are_normalized(url: str, normalized: str) -> None:
    assert WebUrlSafety.validate(url) == normalized


@pytest.mark.parametrize(
    "url",
    [
        "http://127.1/",
        "http://0x7f000001/",
        "http://2130706433/",
        "http://017700000001/",
        "http://0177.0.0.1/",
        "http://[::ffff:7f00:1]/",
        "http://[64:ff9b::7f00:1]/",
        "http://[64:ff9b:1::a00:1]/",
        "http://[2002:7f00:1::]/",
        f"http://[{TEREDO_PRIVATE}]/",
        "http://[fec0::1]/",
        "http://100.64.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://１２７.０.０.１/",
        "http://127。0。0。1/",
        "http://127．0．0．1/",
        "http://169.254.169.254。/",
    ],
)
def test_web_refuses_special_use_literals(url: str) -> None:
    with pytest.raises(WebUrlInvalidError, match="private or special-use address"):
        WebUrlSafety.validate(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://0x.1/",
        "http://08.1/",
        "http://1.2.3.4.5/",
        "http://127%2e0%2e0%2e1/",
        "http://[fe80::1%25eth0]/",
        "http://" + "ü" + "x" * 70 + ".example/",
        "http://127.0.0.1\\x.example/",
        "http://169.254.169.254\\.example.com/",
        "http://127.0.0.1＼x.example/",
        'http://127.0.0.1"x/',
    ],
)
def test_web_refuses_invalid_hosts(url: str) -> None:
    with pytest.raises(WebUrlInvalidError, match="not a valid address or name"):
        WebUrlSafety.validate(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost./",
        "http://LOCALHOST/",
        "http://foo.localhost/",
        "http://printer.local./",
        "http://ⓛocalhost/",
        "http://ｌｏｃａｌｈｏｓｔ/",
    ],
)
def test_web_refuses_reserved_names(url: str) -> None:
    with pytest.raises(WebUrlInvalidError, match="not reachable from the public internet"):
        WebUrlSafety.validate(url)


# --- MCP: pre-DNS host check and the allowlist -------------------------------


@pytest.mark.parametrize(
    ("host", "refused"),
    [
        ("localhost", True),
        ("localhost.", True),
        ("a.localhost", True),
        ("local", True),
        ("internal", True),
        ("metadata.google.internal", True),
        ("127.1", True),
        ("0x7f000001", True),
        ("134744072", True),
        ("0x.1", True),
        ("1.2.3.4.5", True),
        # Judged by what they resolve to, so root can allowlist them.
        ("nas.local", False),
        ("db.internal", False),
        ("homeassistant.lan", False),
        ("127.0.0.1", False),  # a standard literal is judged as an address
        ("1e100.example", False),
        ("123.example", False),
    ],
)
def test_mcp_refused_hosts(host: str, refused: bool) -> None:
    assert is_refused_host(host) is refused


def test_mcp_allowlist_never_opens_wrapped_loopback() -> None:
    by_name = (parse_lan_pattern("nas.local"),)
    for raw in ("::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", TEREDO_LOOPBACK):
        assert not address_allowed(ipaddress.ip_address(raw), by_name, host_listed=True)
    for raw in ("192.168.1.5", "fec0::1", "64:ff9b::c0a8:105", TEREDO_PRIVATE):
        assert address_allowed(ipaddress.ip_address(raw), by_name, host_listed=True)
        assert not address_allowed(ipaddress.ip_address(raw), (), host_listed=False)


def test_mcp_allowlisted_network_matches_embedded_ipv4() -> None:
    network = (parse_lan_pattern("192.168.1.0/24"),)
    for raw in ("192.168.1.5", "::ffff:192.168.1.5", "64:ff9b::c0a8:105", TEREDO_PRIVATE):
        assert address_allowed(ipaddress.ip_address(raw), network, host_listed=False)
    assert not address_allowed(ipaddress.ip_address("192.168.2.5"), network, host_listed=False)


def test_mcp_lan_patterns_refuse_numeric_spellings() -> None:
    for raw in ("127.1", "0xc0a80105", "3232235781", "0x.1", "fe80::/10", "::ffff:127.0.0.1"):
        with pytest.raises(ValueError):
            parse_lan_pattern(raw)
    assert parse_lan_pattern("nas.local").raw == "nas.local"
    assert parse_lan_pattern("[fec0::1]").raw == "fec0::1"


@pytest.mark.parametrize(
    ("url", "stored"),
    [
        # A literal is stored in ASCII and judged at connect time.
        ("https://１２７.０.０.１/mcp", "https://127.0.0.1/mcp"),
        ("https://127。0。0。1/mcp", "https://127.0.0.1/mcp"),
        # A reserved name is refused at once.
        ("https://ⓛocalhost/mcp", None),
        ("https://ｌｏｃａｌｈｏｓｔ/mcp", None),
    ],
)
def test_mcp_urls_map_non_ascii_hosts_before_checking(url: str, stored: str | None) -> None:
    if stored is not None:
        assert validate_url(url)[0] == stored
    else:
        with pytest.raises(McpBlockedAddressError):
            validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://127%2e0%2e0%2e1/mcp",
        "https://[fe80::1%25eth0]/mcp",
        "https://ü" + "x" * 70 + ".example/",
        "https://127.0.0.1\\x.example/mcp",
        "https://127.0.0.1＼x.example/mcp",
    ],
)
def test_mcp_urls_refuse_percent_and_bad_idna(url: str) -> None:
    with pytest.raises(McpUrlInvalidError):
        validate_url(url)


def test_mcp_idn_url_is_stored_in_ascii() -> None:
    assert validate_url("https://bücher.example/mcp")[0] == "https://xn--bcher-kva.example/mcp"
    assert validate_url("https://faß.example/mcp")[0] == "https://xn--fa-hia.example/mcp"


def test_web_idn_deviation_character_is_kept() -> None:
    assert WebUrlSafety.validate("https://faß.example/") == "https://xn--fa-hia.example/"


def test_mcp_lan_networks_are_judged_by_the_shared_public_test() -> None:
    # Python reports both as global; neither contains a public address.
    assert parse_lan_pattern("fec0::/10").raw == "fec0::/10"
    assert parse_lan_pattern("64:ff9b::a00:0/120").raw == "64:ff9b::a00:0/120"
    assert parse_lan_pattern("ｎａｓ.lan").raw == "nas.lan"
    # Allowlist names use the same characters as URL hosts, underscore included.
    assert parse_lan_pattern("my_nas.lan").raw == "my_nas.lan"
    assert validate_url("http://my_nas.lan/mcp")[0] == "http://my_nas.lan/mcp"
    for raw in ("a" * 64 + ".lan", "nas!.lan", "nas..lan"):
        with pytest.raises(ValueError):
            parse_lan_pattern(raw)
    for raw in (
        "8.8.8.0/24",
        "2606:4700::/32",
        "64:ff9b::808:800/120",
        "nas%2elan",
        "１９２.１６８.１.０/24",
        "nas\\x.lan",
    ):
        with pytest.raises(ValueError):
            parse_lan_pattern(raw)
