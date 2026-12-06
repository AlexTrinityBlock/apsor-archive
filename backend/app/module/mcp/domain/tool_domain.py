"""Pure rules for MCP tools: normalisation, hashing, permissions, arguments.

Tool definitions come from a third-party server and are untrusted. They are
capped, hashed over a canonical form, and approved by the account; a changed
or new definition is pending until the account approves it again, so a server
cannot swap a tool's behaviour behind an earlier approval ("rug pull").
Annotations such as ``readOnlyHint`` are hints from the server, never proof.
"""

import hashlib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import islice
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.protocols import Validator
from jsonschema.validators import extend, validator_for
from referencing import Registry
from referencing.exceptions import Unresolvable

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


# -- argument validation (the official ``jsonschema`` package) -----------------

# Report at most this many problems, only for values nested at most
# ``_MAX_DEPTH`` levels below the arguments object, and only for the first
# ``_MAX_ITEMS`` entries of an array, as the earlier validator did.
_MAX_ERRORS = 8
_MAX_DEPTH = 8
_MAX_ITEMS = 100
# Errors examined before giving up on finding more reportable ones.
_MAX_SCANNED_ERRORS = 200
_UNRESOLVABLE_REF = (
    "arguments: the tool's input schema refers to a definition outside the schema, "
    "which is never fetched"
)
_INVALID_SCHEMA = "arguments: the tool's input schema is not a valid JSON Schema"
_TOO_DEEP = "arguments: nested too deeply to check"


# -- regex keywords are not enforced -------------------------------------------
#
# The schema comes from an untrusted MCP server and the instance from the
# model. Python's ``re`` has no timeout, so a pattern such as ``^(a+)+$``
# against a long string would backtrack for minutes on the event loop and stall
# every account. The earlier validator never checked regex keywords, and the
# server still judges its own arguments, so the validator class is extended
# (``jsonschema.validators.extend``, which replaces a keyword's callable) to:
#
# * skip ``pattern`` and ``patternProperties`` entirely;
# * judge ``additionalProperties`` against ``properties`` alone, without the
#   ``patternProperties`` regexes jsonschema would otherwise run on each key;
# * skip ``unevaluatedProperties``, whose bookkeeping also runs those regexes.
#
# ``format`` stays unenforced as well: no format checker is passed, so
# jsonschema treats ``format`` as an annotation. ``check_schema`` still
# compiles each pattern (the meta-schema's ``regex`` format), which matches
# nothing and so cannot backtrack.


def _not_enforced(
    validator: Validator, value: object, instance: object, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    del validator, value, instance, schema
    return iter(())


def _additional_properties(
    validator: Validator, value: object, instance: object, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    """jsonschema's ``additionalProperties``, with ``patternProperties`` ignored."""
    if not isinstance(instance, dict):
        return
    extras = _extra_keys(schema, instance)
    if isinstance(value, dict):
        for extra in extras:
            yield from validator.descend(instance[extra], value, path=extra)
    elif value is False and extras:
        yield ValidationError("additional properties are not allowed")


_REGEX_FREE_KEYWORDS = {
    "pattern": _not_enforced,
    "patternProperties": _not_enforced,
    "unevaluatedProperties": _not_enforced,
    "additionalProperties": _additional_properties,
}


@cache
def _regex_free(validator_class: type[Validator]) -> type[Validator]:
    # No ``version``: the extended class must not register itself for a
    # ``$schema`` URI and change ``validator_for`` for the rest of the process.
    return cast(
        "type[Validator]",
        extend(validator_class, validators=_REGEX_FREE_KEYWORDS),
    )


def _argument_validator(schema: Mapping[str, Any]) -> Validator:
    """Build the validator for an approved input schema.

    The dialect comes from ``$schema`` and defaults to Draft 2020-12, the MCP
    default, with the regex keywords left unenforced (see above). The registry
    is an empty ``referencing.Registry`` with no ``retrieve`` function, so a
    ``$ref`` resolves only inside the schema document (and the bundled
    meta-schemas); a remote reference raises ``Unresolvable`` instead of being
    downloaded. Without an explicit registry, jsonschema would fall back to
    fetching the URL. No ``format_checker`` is given, so ``format`` is not
    asserted.
    """
    dialect = validator_for(schema, default=Draft202012Validator)
    dialect.check_schema(schema)
    return _regex_free(dialect)(schema, registry=Registry())


def _path(parts: Sequence[object]) -> str:
    rendered = "arguments"
    for part in parts:
        rendered += f"[{part}]" if isinstance(part, int) else f".{part}"
    return rendered


def _reportable(error: ValidationError) -> bool:
    parts = list(error.absolute_path)
    if len(parts) > _MAX_DEPTH:
        return False
    return not any(isinstance(part, int) and part >= _MAX_ITEMS for part in parts)


def _extra_keys(schema: Mapping[str, Any], instance: Mapping[str, Any]) -> list[str]:
    """Keys not named in ``properties``; ``patternProperties`` is not consulted."""
    properties = schema.get("properties")
    known = properties if isinstance(properties, dict) else {}
    return [str(key) for key in instance if key not in known]


def _describe(error: ValidationError) -> list[str]:
    """Phrase one validation error in this module's own words.

    jsonschema's messages quote the instance and schema with ``repr``; the
    detail goes back to the model and the person, so it is rebuilt from the
    keyword and its value instead.
    """
    path = _path(list(error.absolute_path))
    keyword = error.validator
    value = error.validator_value
    instance = error.instance
    if keyword == "type":
        if isinstance(value, list):
            return [f"{path}: expected one of {', '.join(map(str, value))}"]
        return [f"{path}: expected {value}"]
    if keyword == "required" and isinstance(instance, dict) and isinstance(value, list):
        return [f"{path}.{key}: required" for key in value if key not in instance]
    if keyword == "additionalProperties" and isinstance(instance, dict):
        return [
            f"{path}.{key}: not an argument of this tool"
            for key in _extra_keys(error.schema, instance)
        ]
    messages: dict[object, str] = {
        "enum": f"{path}: must be one of {_clip(value, 200)}",
        "const": f"{path}: must equal {_clip(value, 100)}",
        "minLength": f"{path}: shorter than {value} characters",
        "maxLength": f"{path}: longer than {value} characters",
        "minimum": f"{path}: below the minimum {value}",
        "maximum": f"{path}: above the maximum {value}",
        "exclusiveMinimum": f"{path}: must be above {value}",
        "exclusiveMaximum": f"{path}: must be below {value}",
        "multipleOf": f"{path}: must be a multiple of {value}",
        "minItems": f"{path}: fewer than {value} items",
        "maxItems": f"{path}: more than {value} items",
        "uniqueItems": f"{path}: items must be unique",
        "minProperties": f"{path}: fewer than {value} properties",
        "maxProperties": f"{path}: more than {value} properties",
        "anyOf": f"{path}: does not match any allowed form",
        "oneOf": f"{path}: must match exactly one allowed form",
        "not": f"{path}: matches a form the schema forbids",
        None: f"{path}: not allowed here",
    }
    message = messages.get(keyword)
    if message is not None:
        return [message]
    return [f"{path}: does not satisfy the schema keyword {_clip(keyword, 64)}"]


def _clip(value: object, limit: int) -> str:
    try:
        return canonical_json(value)[:limit]
    except (TypeError, ValueError):
        return "the schema's value"


def argument_errors(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> list[str]:
    """Check arguments against the approved input schema with ``jsonschema``.

    Every keyword of the declared dialect is checked except the regex keywords
    (``pattern``, ``patternProperties``, ``unevaluatedProperties``) and
    ``format``, which are never enforced. A type mismatch hides the
    other problems of the same value, as before, and the report is bounded by
    ``_MAX_ERRORS``, ``_MAX_DEPTH``, and ``_MAX_ITEMS``. A schema that is not
    valid JSON Schema, or that refers outside itself, fails the call closed.
    """
    instance = dict(arguments)
    try:
        validator = _argument_validator(dict(schema))
        found = list(islice(validator.iter_errors(instance), _MAX_SCANNED_ERRORS))
    except Unresolvable:
        return [_UNRESOLVABLE_REF]
    except SchemaError:
        return [_INVALID_SCHEMA]
    except RecursionError:
        return [_TOO_DEEP]
    reportable = [error for error in found if _reportable(error)]
    mistyped = {
        tuple(error.absolute_path) for error in reportable if error.validator == "type"
    }
    errors: list[str] = []
    for error in reportable:
        if error.validator != "type" and tuple(error.absolute_path) in mistyped:
            continue
        for message in _describe(error):
            if message not in errors:
                errors.append(message)
    return errors[:_MAX_ERRORS]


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
    "header_params",
    "is_destructive",
    "is_read_only",
    "normalize_tools",
]
