"""Turn a form or a pasted configuration into one connection to test.

Shared by the library service (test, save, edit) and the agent service
(calls). Pure apart from the secret box: nothing here touches the network or
the database.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.module.mcp.domain.address_domain import LanPattern, parse_lan_pattern
from app.module.mcp.domain.config_domain import (
    AuthKind,
    auth_kind_for,
    fill_placeholders,
    parse_config,
    secret_hint,
    select_entry,
    validate_headers,
    validate_url,
)
from app.module.mcp.domain.protocol_domain import McpEndpoint
from app.module.mcp.exception.domain_error import (
    McpHeaderInvalidError,
    McpUrlInvalidError,
)
from app.module.mcp.model.mcp_model import McpServerModel
from app.module.mcp.protocol.mcp_protocol import SecretBoxProtocol
from app.module.mcp.schema.mcp_schema import McpConnectionInputSchema

DEFAULT_API_KEY_HEADER = "X-API-Key"


@dataclass(frozen=True)
class ResolvedConnection:
    display_name: str
    url: str
    auth_kind: AuthKind
    headers: dict[str, str]

    @property
    def header_names(self) -> list[str]:
        return list(self.headers)

    @property
    def key_hint(self) -> str | None:
        return secret_hint(self.headers)


def decrypt_headers(secrets: SecretBoxProtocol, server: McpServerModel) -> dict[str, str]:
    if not server.headers_encrypted:
        return {}
    decoded = json.loads(secrets.decrypt(server.headers_encrypted))
    if not isinstance(decoded, dict):
        return {}
    return {str(name): str(value) for name, value in decoded.items()}


def encrypt_headers(secrets: SecretBoxProtocol, headers: Mapping[str, str]) -> str | None:
    if not headers:
        return None
    return secrets.encrypt(json.dumps(dict(headers), ensure_ascii=False))


def lan_patterns(raw_patterns: Sequence[str]) -> tuple[LanPattern, ...]:
    patterns: list[LanPattern] = []
    for raw in raw_patterns:
        try:
            patterns.append(parse_lan_pattern(raw))
        except ValueError:
            continue
    return tuple(patterns)


def _stored(stored: Mapping[str, str], name: str) -> str | None:
    lowered = name.lower()
    return next((value for key, value in stored.items() if key.lower() == lowered), None)


def resolve_connection(
    payload: McpConnectionInputSchema,
    *,
    stored_headers: Mapping[str, str] | None = None,
    stored_name: str | None = None,
) -> ResolvedConnection:
    """Validate the input and return the URL, headers, and name to use.

    ``stored_headers`` are the decrypted headers of the server being edited: a
    blank secret keeps the stored value of the same header.
    """
    stored = stored_headers or {}
    if payload.config_json is not None and payload.config_json.strip():
        entry = select_entry(parse_config(payload.config_json), payload.config_entry)
        filled = fill_placeholders(entry.headers, payload.placeholder_values)
        headers = validate_headers(filled)
        url, _ = validate_url(entry.url or "")
        name = (payload.display_name or entry.name).strip()
        return ResolvedConnection(
            display_name=name[:80] or "server",
            url=url,
            auth_kind=auth_kind_for(headers),
            headers=headers,
        )
    if payload.url is None or not payload.url.strip():
        raise McpUrlInvalidError("Enter the server URL.")
    url, parts = validate_url(payload.url)
    pairs: list[tuple[str, str]] = []
    token = (payload.token or "").strip()
    if payload.auth_kind == "bearer":
        if token:
            value = token if token.lower().startswith("bearer ") else f"Bearer {token}"
        else:
            value = _stored(stored, "Authorization") or ""
        if not value:
            raise McpHeaderInvalidError("Enter the bearer token.")
        pairs.append(("Authorization", value))
    elif payload.auth_kind == "api_key_header":
        header = (payload.api_key_header or DEFAULT_API_KEY_HEADER).strip()
        value = token or _stored(stored, header) or ""
        if not value:
            raise McpHeaderInvalidError("Enter the API key.")
        pairs.append((header, value))
    elif payload.auth_kind == "custom":
        for row in payload.headers:
            value = row.value.strip() or _stored(stored, row.name.strip()) or ""
            pairs.append((row.name, value))
    headers = validate_headers(tuple(pairs))
    name = (payload.display_name or stored_name or parts.hostname or "server").strip()
    return ResolvedConnection(
        display_name=name[:80],
        url=url,
        auth_kind=payload.auth_kind,
        headers=headers,
    )


def endpoint_for(
    url: str,
    headers: Mapping[str, str],
    patterns: tuple[LanPattern, ...],
    *,
    session_key: str | None = None,
) -> McpEndpoint:
    return McpEndpoint(
        url=url, headers=dict(headers), lan_patterns=patterns, session_key=session_key
    )


__all__ = [
    "DEFAULT_API_KEY_HEADER",
    "ResolvedConnection",
    "decrypt_headers",
    "encrypt_headers",
    "endpoint_for",
    "lan_patterns",
    "resolve_connection",
]
