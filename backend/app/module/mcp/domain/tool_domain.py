"""Pure rules for MCP tools: normalisation, hashing, permissions, arguments.

Tool definitions come from a third-party server and are untrusted. They are
capped, hashed over a canonical form, and approved by the account; a changed
or new definition is pending until the account approves it again, so a server
cannot swap a tool's behaviour behind an earlier approval ("rug pull").
Annotations such as ``readOnlyHint`` are hints from the server, never proof.
"""

import base64
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
HEADER_TOKEN = re.compile(r"^[A-Za-z0-9-]{1,64}$")
MAX_TOOLS = 200
MAX_LIST_PAGES = 10
DESCRIPTION_MAX_CHARS = 2_000
TITLE_MAX_CHARS = 200
SCHEMA_MAX_BYTES = 16_384
_ANNOTATION_KEYS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")

Permission = Literal["allow", "ask", "off"]
ToolState = Literal["active", "pending"]
PERMISSIONS: tuple[Permission, ...] = ("allow", "ask", "off")


@dataclass(frozen=True)
class ToolDefinition:
    """One validated tool definition as a server listed it."""

    name: str
    title: str | None
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    annotations: dict[str, Any]
    definition_hash: str

    @property
    def read_only(self) -> bool:
        return is_read_only(self.annotations)

    @property
    def destructive(self) -> bool:
        return is_destructive(self.annotations)


@dataclass(frozen=True)
class NormalizedTools:
    tools: tuple[ToolDefinition, ...]
    skipped: int = 0
    truncated: bool = False


def is_read_only(annotations: Mapping[str, Any]) -> bool:
    return annotations.get("readOnlyHint") is True


def is_destructive(annotations: Mapping[str, Any]) -> bool:
    """Only an explicit ``destructiveHint: true`` earns the stronger badge."""
    return not is_read_only(annotations) and annotations.get("destructiveHint") is True


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def definition_hash(
    name: str,
    title: str | None,
    description: str,
    input_schema: Mapping[str, Any],
    output_schema: Mapping[str, Any] | None,
    annotations: Mapping[str, Any],
) -> str:
    document = {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": input_schema,
        "outputSchema": output_schema,
        "annotations": annotations,
    }
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


def _clean_annotations(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key in _ANNOTATION_KEYS if isinstance(raw.get(key), bool)}


def _schema_ok(schema: object) -> bool:
    if not isinstance(schema, dict):
        return False
    try:
        return len(canonical_json(schema).encode("utf-8")) <= SCHEMA_MAX_BYTES
    except (TypeError, ValueError):
        return False


def header_params(schema: Mapping[str, Any]) -> tuple[tuple[str, str], ...] | None:
    """Return ``(argument, header)`` pairs from ``x-mcp-header`` annotations.

    ``None`` means an annotation is invalid and the tool must be dropped.
    """
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return ()
    pairs: list[tuple[str, str]] = []
    for argument, spec in properties.items():
        if not isinstance(spec, dict) or "x-mcp-header" not in spec:
            continue
        header = spec["x-mcp-header"]
        if not isinstance(header, str) or not HEADER_TOKEN.match(header):
            return None
        pairs.append((str(argument), header))
    return tuple(pairs)


def normalize_tools(raw_tools: Sequence[object]) -> NormalizedTools:
    """Validate raw ``tools/list`` entries within the caps.

    A tool with an invalid name, a schema that is not an object, a schema
    over 16 KiB, a duplicate name, or an invalid ``x-mcp-header`` annotation
    is skipped. Descriptions are clipped; at most 200 tools are kept.
    """
    tools: list[ToolDefinition] = []
    seen: set[str] = set()
    skipped = 0
    truncated = False
    for raw in raw_tools:
        if len(tools) >= MAX_TOOLS:
            truncated = True
            break
        if not isinstance(raw, dict):
            skipped += 1
            continue
        name = raw.get("name")
        input_schema = raw.get("inputSchema", {"type": "object"})
        output_schema = raw.get("outputSchema")
        if (
            not isinstance(name, str)
            or not TOOL_NAME_PATTERN.match(name)
            or name in seen
            or not _schema_ok(input_schema)
            or (output_schema is not None and not _schema_ok(output_schema))
            or header_params(input_schema) is None
        ):
            skipped += 1
            continue
        raw_title = raw.get("title")
        if not isinstance(raw_title, str):
            annotations_raw = raw.get("annotations")
            raw_title = annotations_raw.get("title") if isinstance(annotations_raw, dict) else None
        title = (
            (raw_title.strip()[:TITLE_MAX_CHARS] or None) if isinstance(raw_title, str) else None
        )
        raw_description = raw.get("description")
        description = (
            raw_description.strip()[:DESCRIPTION_MAX_CHARS]
            if isinstance(raw_description, str)
            else ""
        )
        annotations = _clean_annotations(raw.get("annotations"))
        tools.append(
            ToolDefinition(
                name=name,
                title=title,
                description=description,
                input_schema=dict(input_schema),
                output_schema=dict(output_schema) if isinstance(output_schema, dict) else None,
                annotations=annotations,
                definition_hash=definition_hash(
                    name, title, description, input_schema, output_schema, annotations
                ),
            )
        )
        seen.add(name)
    return NormalizedTools(tools=tuple(tools), skipped=skipped, truncated=truncated)


def default_permission(read_only: bool) -> Permission:
    """A tool that says it only reads may run without asking; others ask."""
    return "allow" if read_only else "ask"


def allow_permitted(read_only: bool, ask_before_changes: bool) -> bool:
    """Allow is offered for read-only tools, or for any tool once the person
    switched off "Ask before tools that change things" for the server."""
    return read_only or not ask_before_changes


def effective_permission(
    permission: str,
    *,
    read_only: bool,
    ask_before_changes: bool,
) -> Permission:
    """The permission that actually applies to one call."""
    if permission == "off":
        return "off"
    if permission == "allow" and allow_permitted(read_only, ask_before_changes):
        return "allow"
    return "ask"


# -- argument validation (a deliberately small JSON Schema subset) -------------

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "null": (type(None),),
}
_MAX_ERRORS = 8


def _type_matches(value: object, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    types = _JSON_TYPES.get(expected)
    return True if types is None else isinstance(value, types)


def _check(value: object, schema: object, path: str, errors: list[str], depth: int) -> None:
    if len(errors) >= _MAX_ERRORS or depth > 8 or not isinstance(schema, dict):
        return
    expected = schema.get("type")
    if isinstance(expected, str):
        if not _type_matches(value, expected):
            errors.append(f"{path}: expected {expected}")
            return
    elif isinstance(expected, list) and expected:
        if not any(isinstance(item, str) and _type_matches(value, item) for item in expected):
            errors.append(f"{path}: expected one of {', '.join(map(str, expected))}")
            return
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        errors.append(f"{path}: must be one of {canonical_json(enum)[:200]}")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: must equal {canonical_json(schema['const'])[:100]}")
    if isinstance(value, str):
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path}: shorter than {minimum} characters")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"{path}: longer than {maximum} characters")
    if isinstance(value, int | float) and not isinstance(value, bool):
        low = schema.get("minimum")
        high = schema.get("maximum")
        if isinstance(low, int | float) and value < low:
            errors.append(f"{path}: below the minimum {low}")
        if isinstance(high, int | float) and value > high:
            errors.append(f"{path}: above the maximum {high}")
    if isinstance(value, dict):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    errors.append(f"{path}.{key}: required")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in properties:
                    errors.append(f"{path}.{key}: not an argument of this tool")
        for key, item in value.items():
            if key in properties:
                _check(item, properties[key], f"{path}.{key}", errors, depth + 1)
    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value[:100]):
                _check(item, items, f"{path}[{index}]", errors, depth + 1)


def argument_errors(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> list[str]:
    """Check arguments against the approved input schema.

    Covers ``type``, ``required``, ``properties``, ``additionalProperties:
    false``, ``enum``, ``const``, string lengths, numeric bounds, and array
    ``items``. Anything else is left for the server to judge.
    """
    errors: list[str] = []
    _check(dict(arguments), dict(schema), "arguments", errors, 0)
    return errors


def header_value(value: object) -> str | None:
    """Render an argument for an ``Mcp-Param-*`` header, or ``None`` to skip it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float | str):
        return encode_header_value(str(value))
    return None


def encode_header_value(value: str) -> str:
    """ASCII stays as-is; anything else is sent as ``=?base64?…?=``."""
    if value.isascii() and all(0x20 <= ord(character) < 0x7F for character in value):
        return value
    return f"=?base64?{base64.b64encode(value.encode('utf-8')).decode('ascii')}?="


__all__ = [
    "MAX_LIST_PAGES",
    "MAX_TOOLS",
    "PERMISSIONS",
    "NormalizedTools",
    "Permission",
    "ToolDefinition",
    "ToolState",
    "allow_permitted",
    "argument_errors",
    "canonical_json",
    "default_permission",
    "definition_hash",
    "effective_permission",
    "encode_header_value",
    "header_params",
    "header_value",
    "is_destructive",
    "is_read_only",
    "normalize_tools",
]
