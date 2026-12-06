"""Pure rules for MCP server configuration: pasted ``.mcp.json``, URLs, headers.

Pasted configuration is only ever *read*. Nothing in it is executed: a
``command``/``args``/``env`` entry (a local stdio server) is refused, a
``headersHelper`` is ignored, and ``${VAR}``-style placeholders are never
expanded from this server's environment. They become blank fields the person
must fill in, and a server cannot be saved while one remains.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import SplitResult, urlsplit, urlunsplit

from app.module.mcp.domain.address_domain import is_refused_host
from app.module.mcp.exception.domain_error import (
    McpBlockedAddressError,
    McpHeaderInvalidError,
    McpJsonInvalidError,
    McpPlaceholderUnfilledError,
    McpStdioNotAllowedError,
    McpTransportUnsupportedError,
    McpUrlInvalidError,
)
from app.shared.net.address_policy import canonical_host

CONFIG_MAX_CHARS = 65_536
URL_MAX_CHARS = 2_048
MAX_HEADERS = 16
HEADERS_MAX_BYTES = 8_192
HEADER_VALUE_MAX_CHARS = 4_096
SLUG_MAX_CHARS = 32
DISPLAY_NAME_MAX_CHARS = 80

AuthKind = Literal["none", "bearer", "api_key_header", "custom"]
EntryStatus = Literal["ok", "stdio", "sse", "ws", "unsupported", "missing_url"]

_HTTP_TYPES = frozenset({"http", "streamable-http", "streamable_http", "streamablehttp"})
_URL_KEYS = ("url", "serverUrl", "httpUrl")
_IGNORED_KEYS = frozenset(
    {"oauth", "auth", "headersHelper", "timeout", "alwaysLoad", "disabled", "description"}
)
_KNOWN_KEYS = frozenset({"type", "transport", "headers", "name", *_URL_KEYS, *_IGNORED_KEYS})
_STDIO_KEYS = frozenset({"command", "args", "env", "cwd", "envFile"})
_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$")
_PLACEHOLDER = re.compile(r"\$\{[^}]*\}|<[A-Za-z0-9 _.:-]{1,64}>")
_FORBIDDEN_HEADERS = frozenset(
    {
        "accept",
        "accept-encoding",
        "connection",
        "content-encoding",
        "content-length",
        "content-type",
        "cookie",
        "host",
        "keep-alive",
        "last-event-id",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_FORBIDDEN_HEADER_PREFIXES = ("mcp-", "proxy-", "sec-")


@dataclass(frozen=True)
class ParsedEntry:
    """One server entry of a pasted configuration, as the preview shows it."""

    name: str
    status: EntryStatus
    url: str | None = None
    headers: tuple[tuple[str, str], ...] = ()
    placeholder_headers: tuple[str, ...] = ()
    ignored_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedConfig:
    entries: tuple[ParsedEntry, ...]
    warnings: tuple[str, ...] = field(default_factory=tuple)


def strip_json_comments(text: str) -> str:
    """Remove ``//`` and ``/* */`` comments and trailing commas outside strings."""
    out: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < length:
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if text.startswith("//", index):
            end = text.find("\n", index)
            index = length if end < 0 else end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            # Keep newlines so a JSON error still reports the right line.
            chunk = text[index : length if end < 0 else end + 2]
            out.append("\n" * chunk.count("\n"))
            index = length if end < 0 else end + 2
            continue
        out.append(char)
        index += 1
    return _strip_trailing_commas("".join(out))


def _strip_trailing_commas(text: str) -> str:
    out: list[str] = []
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
        elif char == ",":
            look = index + 1
            while look < len(text) and text[look] in " \t\r\n":
                look += 1
            if look < len(text) and text[look] in "}]":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def has_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER.search(value))


def parse_config(text: str) -> ParsedConfig:
    """Parse a pasted ``.mcp.json`` (Claude Code, Cursor, VS Code, single object)."""
    if not text.strip():
        raise McpJsonInvalidError("Paste a configuration first.")
    if len(text) > CONFIG_MAX_CHARS:
        raise McpJsonInvalidError("The configuration is too long.")
    try:
        document = json.loads(strip_json_comments(text))
    except json.JSONDecodeError as exc:
        raise McpJsonInvalidError(
            f"The configuration is not valid JSON (line {exc.lineno}).",
            line=exc.lineno,
        ) from exc
    if not isinstance(document, dict):
        raise McpJsonInvalidError("The configuration must be a JSON object.")
    container: object = None
    for key in ("mcpServers", "servers"):
        if key in document:
            container = document[key]
            break
    if container is None:
        if any(key in document for key in (*_URL_KEYS, "command", "type")):
            name = document.get("name")
            container = {name if isinstance(name, str) and name.strip() else "server": document}
        else:
            raise McpJsonInvalidError("No servers were found in the configuration.")
    if not isinstance(container, dict) or not container:
        raise McpJsonInvalidError("No servers were found in the configuration.")
    entries = tuple(_parse_entry(str(name), value) for name, value in container.items())
    return ParsedConfig(entries=entries[:20])


def _parse_entry(name: str, value: object) -> ParsedEntry:
    clean_name = name.strip()[:DISPLAY_NAME_MAX_CHARS] or "server"
    if not isinstance(value, dict):
        return ParsedEntry(name=clean_name, status="unsupported")
    if any(key in value for key in _STDIO_KEYS):
        return ParsedEntry(name=clean_name, status="stdio")
    raw_type = value.get("type", value.get("transport"))
    kind = raw_type.strip().lower() if isinstance(raw_type, str) else None
    if kind == "stdio":
        return ParsedEntry(name=clean_name, status="stdio")
    if kind == "sse":
        return ParsedEntry(name=clean_name, status="sse")
    if kind in {"ws", "websocket"}:
        return ParsedEntry(name=clean_name, status="ws")
    if kind is not None and kind not in _HTTP_TYPES:
        return ParsedEntry(name=clean_name, status="unsupported")
    url = next((value[key] for key in _URL_KEYS if isinstance(value.get(key), str)), None)
    ignored = tuple(sorted(key for key in value if key not in _KNOWN_KEYS or key in _IGNORED_KEYS))
    raw_headers = value.get("headers")
    headers: list[tuple[str, str]] = []
    if isinstance(raw_headers, dict):
        for header_name, header_value in raw_headers.items():
            if isinstance(header_value, str | int | float):
                headers.append((str(header_name), str(header_value)))
    placeholders = tuple(name for name, header_value in headers if has_placeholder(header_value))
    if url is None:
        return ParsedEntry(name=clean_name, status="missing_url", ignored_keys=ignored)
    return ParsedEntry(
        name=clean_name,
        status="ok",
        url=url.strip(),
        headers=tuple(headers),
        placeholder_headers=placeholders,
        ignored_keys=ignored,
    )


def select_entry(config: ParsedConfig, entry_name: str | None) -> ParsedEntry:
    """Pick the entry to connect and refuse anything that is not remote HTTP."""
    candidates = config.entries
    if entry_name is not None:
        candidates = tuple(entry for entry in candidates if entry.name == entry_name.strip())
    if not candidates:
        raise McpJsonInvalidError("That server is not in the configuration.")
    if entry_name is None and len(candidates) > 1:
        raise McpJsonInvalidError("The configuration has several servers; pick one.")
    entry = candidates[0]
    if entry.status == "stdio":
        raise McpStdioNotAllowedError()
    if entry.status in {"sse", "ws", "unsupported"}:
        raise McpTransportUnsupportedError()
    if entry.status == "missing_url" or entry.url is None:
        raise McpJsonInvalidError("The server entry has no url.")
    return entry


def fill_placeholders(
    headers: tuple[tuple[str, str], ...],
    values: Mapping[str, str],
) -> tuple[tuple[str, str], ...]:
    """Replace each placeholder header value with the value the person typed."""
    filled: list[tuple[str, str]] = []
    lowered = {key.lower(): value for key, value in values.items()}
    for name, value in headers:
        replacement = lowered.get(name.lower())
        match = _PLACEHOLDER.search(value)
        if match is not None and replacement is not None and replacement.strip():
            stripped = replacement.strip()
            # ``Bearer ${TOKEN}`` keeps its prefix when only the secret is typed.
            prefix = value[: match.start()]
            if prefix and not stripped.lower().startswith(prefix.strip().lower()):
                stripped = f"{prefix}{stripped}"
            filled.append((name, stripped))
        else:
            filled.append((name, value))
    return tuple(filled)


def validate_url(raw: str) -> tuple[str, SplitResult]:
    """Normalize a server URL; the address policy is checked at connect time."""
    value = raw.strip()
    if not value or len(value) > URL_MAX_CHARS:
        raise McpUrlInvalidError("The server URL must contain 1 to 2048 characters.")
    if any(character.isspace() or ord(character) < 0x20 for character in value):
        raise McpUrlInvalidError("The server URL must not contain spaces or control characters.")
    if has_placeholder(value):
        raise McpPlaceholderUnfilledError("The server URL still contains a placeholder.")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise McpUrlInvalidError() from exc
    scheme = parts.scheme.lower()
    if scheme in {"ws", "wss"}:
        raise McpTransportUnsupportedError()
    if scheme not in {"http", "https"}:
        raise McpUrlInvalidError("The server URL must start with https://.")
    if parts.username is not None or parts.password is not None:
        raise McpUrlInvalidError("The server URL must not contain a user name or password.")
    try:
        host = canonical_host(parts.hostname or "")
    except ValueError as exc:
        raise McpUrlInvalidError("The server URL host is not a valid address or name.") from exc
    if not host:
        raise McpUrlInvalidError("The server URL must include a host name.")
    if is_refused_host(host):
        raise McpBlockedAddressError()
    if port is not None and port == (443 if scheme == "https" else 80):
        port = None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    normalized = SplitResult(scheme, netloc, parts.path or "/", parts.query, "")
    return urlunsplit(normalized), normalized


def display_url(url: str) -> str:
    """Host and path only: a query string may carry a key and is never shown."""
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path if parts.path != '/' else ''}"


def validate_headers(headers: tuple[tuple[str, str], ...]) -> dict[str, str]:
    """Check header names and values and return them as one ordered map."""
    if len(headers) > MAX_HEADERS:
        raise McpHeaderInvalidError(f"At most {MAX_HEADERS} headers are allowed.")
    result: dict[str, str] = {}
    seen: set[str] = set()
    total = 0
    for raw_name, raw_value in headers:
        name = raw_name.strip()
        value = raw_value.strip()
        lowered = name.lower()
        if not _TOKEN.match(name):
            raise McpHeaderInvalidError("A header name contains characters that are not allowed.")
        if lowered in _FORBIDDEN_HEADERS or lowered.startswith(_FORBIDDEN_HEADER_PREFIXES):
            raise McpHeaderInvalidError(f"The {name} header cannot be set.")
        if lowered in seen:
            raise McpHeaderInvalidError(f"The {name} header appears twice.")
        if not value:
            raise McpHeaderInvalidError(f"The {name} header has no value.")
        if has_placeholder(value):
            raise McpPlaceholderUnfilledError(
                f"The {name} header still contains a placeholder; fill in the real value."
            )
        if len(value) > HEADER_VALUE_MAX_CHARS or any(
            ord(character) < 0x20 or ord(character) == 0x7F for character in value
        ):
            raise McpHeaderInvalidError(f"The {name} header value is not allowed.")
        total += len(name.encode("utf-8")) + len(value.encode("utf-8"))
        if total > HEADERS_MAX_BYTES:
            raise McpHeaderInvalidError("The headers are too large.")
        seen.add(lowered)
        result[name] = value
    return result


def auth_kind_for(headers: Mapping[str, str]) -> AuthKind:
    """Classify pasted headers the way the form would show them."""
    if not headers:
        return "none"
    if len(headers) == 1:
        (name, value) = next(iter(headers.items()))
        if name.lower() == "authorization" and value.lower().startswith("bearer "):
            return "bearer"
        return "api_key_header"
    return "custom"


def secret_hint(headers: Mapping[str, str]) -> str | None:
    """The last four characters of the first secret value, for the UI."""
    for value in headers.values():
        compact = value.strip()
        if compact.lower().startswith("bearer "):
            compact = compact[7:].strip()
        if len(compact) < 4:
            return "...set"
        return f"...{compact[-4:]}"
    return None


def slugify(name: str) -> str:
    """Derive the short id the agent uses for a server (``^[a-z0-9_-]{1,32}$``)."""
    lowered = name.strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "_", lowered).strip("_")
    return (slug or "server")[:SLUG_MAX_CHARS].strip("_") or "server"


def unique_slug(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    for counter in range(2, 1000):
        suffix = f"_{counter}"
        candidate = f"{base[: SLUG_MAX_CHARS - len(suffix)]}{suffix}"
        if candidate not in taken:
            return candidate
    raise McpJsonInvalidError("Could not derive a unique server id.")


def entry_payload(entry: ParsedEntry) -> dict[str, Any]:
    """Serialise a parsed entry for the parse endpoint (never echoes values)."""
    return {
        "name": entry.name,
        "status": entry.status,
        "url": entry.url,
        "header_names": [name for name, _ in entry.headers],
        "placeholder_headers": list(entry.placeholder_headers),
        "ignored_keys": list(entry.ignored_keys),
    }


__all__ = [
    "AuthKind",
    "ParsedConfig",
    "ParsedEntry",
    "auth_kind_for",
    "display_url",
    "entry_payload",
    "fill_placeholders",
    "has_placeholder",
    "parse_config",
    "secret_hint",
    "select_entry",
    "slugify",
    "strip_json_comments",
    "unique_slug",
    "validate_headers",
    "validate_url",
]
