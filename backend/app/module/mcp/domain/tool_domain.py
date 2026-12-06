"""Pure rules for MCP tools: normalisation, hashing, permissions, arguments.

Tool definitions come from a third-party server and are untrusted. They are
capped, hashed over a canonical form, and approved by the account; a changed
or new definition is pending until the account approves it again, so a server
cannot swap a tool's behaviour behind an earlier approval ("rug pull").
Annotations such as ``readOnlyHint`` are hints from the server, never proof.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache, lru_cache
from itertools import islice
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, UnknownType, ValidationError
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

logger = logging.getLogger(__name__)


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
# ``_MAX_DEPTH`` levels below the arguments object, as the earlier validator did.
_MAX_ERRORS = 8
_MAX_DEPTH = 8
# Arguments holding an array longer than this are not checked at all (the
# server still judges them); the earlier validator judged only this many items.
_MAX_ITEMS = 100
# Errors examined before giving up on finding more reportable ones.
_MAX_SCANNED_ERRORS = 200
# Units of work one check may spend: one per keyword evaluated and one per
# error it yields, plus one per ``_CHEAP_COMPARISONS_PER_UNIT`` JSON values
# those passes compare or render (visiting a value is far cheaper than a
# keyword); see ``_WorkBudget``. A check that runs out is abandoned and the
# arguments go to the server unchecked.
_WORK_BUDGET = 5_000
_CHEAP_COMPARISONS_PER_UNIT = 16
# ``check_schema`` is not metered. It costs up to about 0.25 ms per JSON value
# in the schema (an empty ``{}`` subschema), and the meta-schemas' own
# ``uniqueItems`` compares every pair of an array it cannot sort. A schema
# with more values, or a longer array (at most about 45,000 pairs), than these
# is not meta-checked (its arguments are still validated, within the work
# budget); at the limits a first meta-check takes about 0.1 s. Verdicts are
# cached for ``_CHECKED_SCHEMAS`` schemas.
_MAX_SCHEMA_NODES = 400
_MAX_SCHEMA_ARRAY = 300
_CHECKED_SCHEMAS = 256
# Keywords that apply one subschema to every item or key of the arguments.
_MEMBERWISE_KEYWORDS = frozenset(
    {
        "additionalItems",
        "additionalProperties",
        "contains",
        "items",
        "propertyNames",
        "unevaluatedItems",
    }
)
# What jsonschema may raise on keyword values of the wrong shape, in a schema
# that was never meta-checked.
_MALFORMED_SCHEMA_ERRORS = (
    SchemaError,
    UnknownType,
    TypeError,
    ValueError,
    LookupError,
    AttributeError,
)
_KEY_CHARS = 64
_UNRESOLVABLE_REF = (
    "arguments: the tool's input schema refers to a definition outside the schema, "
    "which is never fetched"
)
_INVALID_SCHEMA = "arguments: the tool's input schema is not a valid JSON Schema"
_TOO_DEEP = "arguments: nested too deeply to check"


# -- what the validator does not run ------------------------------------------
#
# The schema comes from an untrusted MCP server and the instance from the
# model, and the check runs on the event loop. The validator class is extended
# (``jsonschema.validators.extend``, which replaces a keyword's callable, or
# wraps it by delegating to ``OldValidator.VALIDATORS[keyword]``) so that a
# check can never stall the process:
#
# * Regex keywords never run. Python's ``re`` has no timeout, so a pattern such
#   as ``^(a+)+$`` against a long string would backtrack for minutes.
#   ``pattern``, ``patternProperties``, and ``unevaluatedProperties`` (whose
#   bookkeeping runs the ``patternProperties`` regexes) are skipped, as the
#   earlier validator skipped them. ``additionalProperties`` is judged against
#   ``properties`` only when the schema has no ``patternProperties``; with
#   them, which keys they admit is unknown, so it is not judged at all.
# * ``format`` is an annotation only: no format checker is passed.
#   ``check_schema`` compiles each pattern (the meta-schema's ``regex``
#   format), which matches nothing and so cannot backtrack.
# * Work is metered (``_WorkBudget``). Every keyword evaluated and every error
#   it yields charge a shared budget, sized by the JSON values involved:
#   ``enum`` and ``const`` by the schema value they compare, any other keyword
#   by the subschemas or names its value lists, a keyword applied to every
#   item or key by the arguments' length, ``$ref`` by its pointer segments or,
#   for an anchor or URI, by the whole schema it may crawl, ``uniqueItems`` by
#   its item count (at most ``_MAX_ITEMS``) times the array, and a new error by the
#   value it is about, since jsonschema renders that value into its message.
#   At most ``_MAX_ERRORS`` messages are phrased. ``$ref`` fan-out (two
#   references to a definition that again holds two references, and so on)
#   would otherwise grow exponentially in time and in collected errors.
#   Arguments with a longer array are not checked.
# * The schema itself is checked against its meta-schema (``check_schema``)
#   only when it holds at most ``_MAX_SCHEMA_NODES`` JSON values and no array
#   over ``_MAX_SCHEMA_ARRAY`` items, and the verdict is cached per canonical
#   schema, so an approved schema is checked once. A larger schema still
#   validates the arguments; if its keyword values have shapes jsonschema
#   cannot evaluate, the arguments go to the server unchecked.
# * ``required`` is rewritten so that each error carries only the one missing
#   name, which the detail names without parsing jsonschema's ``repr`` text.


class _WorkBudgetExceeded(Exception):
    """The check spent its work budget; the server judges the arguments."""


@dataclass
class _WorkBudget:
    """The work one argument check may still do, in units."""

    remaining: int
    # JSON values in the whole schema.
    schema_nodes: int
    # JSON value counts by ``id``. The schema and the arguments outlive the
    # check, so an id names the same value for the whole check.
    sizes: dict[int, int]

    def spend(self, units: int) -> None:
        self.remaining -= units
        if self.remaining < 0:
            raise _WorkBudgetExceeded

    def size_units(self, value: object) -> int:
        """Units for one pass over ``value``: its JSON values, sixteen a unit.

        The count stops once it is past what the budget could still pay, so
        counting never costs more than the units it charges.
        """
        count = self.sizes.get(id(value))
        if count is None:
            limit = (self.remaining + 1) * _CHEAP_COMPARISONS_PER_UNIT
            count = 0
            pending = [value]
            while pending and count <= limit:
                current = pending.pop()
                count += 1
                if isinstance(current, list):
                    pending.extend(current)
                elif isinstance(current, dict):
                    pending.extend(current.values())
            if not pending:
                self.sizes[id(value)] = count
        return count // _CHEAP_COMPARISONS_PER_UNIT

    def charge_keyword(self, keyword: str, value: object, instance: object) -> None:
        units = 1
        if keyword in ("enum", "const"):
            # Equality never visits more of the arguments than the value holds.
            units += self.size_units(value)
        elif isinstance(value, (list, dict)):
            # One per subschema or name the keyword may visit, even an empty
            # ``{}`` that has no keyword of its own to charge.
            units += len(value)
        elif keyword in ("$ref", "$dynamicRef") and isinstance(value, str):
            # ``referencing`` walks a JSON pointer one segment at a time, and
            # resolves anything else (an anchor, a URI) by crawling the whole
            # schema for identifiers.
            if value.startswith("#/") or value == "#":
                units += value.count("/")
            else:
                units += self.schema_nodes
        if isinstance(value, str):
            # A string where a list belongs (``enum``, ``required``) is
            # iterated character by character.
            units += len(value) // _CHEAP_COMPARISONS_PER_UNIT
        elif isinstance(value, dict) and keyword not in ("enum", "const"):
            # Names listed inside a mapping, as in ``dependentRequired``.
            nested = sum(len(each) for each in value.values() if isinstance(each, (list, str)))
            units += nested // _CHEAP_COMPARISONS_PER_UNIT
        if keyword in _MEMBERWISE_KEYWORDS and isinstance(instance, (list, dict)):
            # One descent per item or key, even into an empty ``{}``.
            units += len(instance)
        if keyword == "uniqueItems" and isinstance(instance, list):
            # Each item may be compared with every other one: half the item
            # count times one pass over the whole array.
            units += min(len(instance), _MAX_ITEMS) * self.size_units(instance) // 2
        self.spend(units)

    def charge_error(self, error: ValidationError, instance: object) -> None:
        units = 1
        if not isinstance(error.validator, str):
            # A new error, not one passed up from a nested value (those carry
            # their keyword already): its message may render ``instance``.
            units += self.size_units(instance)
        self.spend(units)


_work_budget: ContextVar[_WorkBudget | None] = ContextVar("_work_budget", default=None)

KeywordCheck = Callable[[Validator, Any, Any, Mapping[str, Any]], Iterator[ValidationError]]


def _required(
    validator: Validator, value: object, instance: object, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    """jsonschema's ``required``; the error message is the missing name alone."""
    del schema
    if not (validator.is_type(instance, "object") and isinstance(value, list)):
        return
    for name in value:
        if name not in cast("dict[str, Any]", instance):
            yield ValidationError(str(name))


def _not_enforced(
    validator: Validator, value: object, instance: object, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    del validator, value, instance, schema
    return iter(())


def _additional_properties(
    validator: Validator, value: object, instance: object, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    """jsonschema's ``additionalProperties`` without the regexes.

    With a non-empty ``patternProperties`` the keyword is not judged, since the
    patterns that decide which keys are additional never run.
    """
    if not isinstance(instance, dict):
        return
    patterns = schema.get("patternProperties")
    if isinstance(patterns, dict) and patterns:
        return
    extras = _extra_keys(schema, instance)
    if isinstance(value, dict):
        for extra in extras:
            yield from validator.descend(instance[extra], value, path=extra)
    elif value is False and extras:
        yield ValidationError("additional properties are not allowed")


def _property_names(
    validator: Validator, value: object, instance: object, schema: Mapping[str, Any]
) -> Iterator[ValidationError]:
    """jsonschema's ``propertyNames``, reporting the problem against the key."""
    del schema
    if not isinstance(instance, dict):
        return
    for key in instance:
        for problem in validator.descend(instance=key, schema=value):
            described = _describe(problem)
            detail = described[0].removeprefix("arguments: ") if described else "not allowed"
            yield ValidationError(detail, path=[key])
            break


def _metered(keyword: str, check: KeywordCheck) -> KeywordCheck:
    def run(
        validator: Validator, value: Any, instance: Any, schema: Mapping[str, Any]
    ) -> Iterator[ValidationError]:
        budget = _work_budget.get()
        if budget is None:
            yield from check(validator, value, instance, schema)
            return
        budget.charge_keyword(keyword, value, instance)
        for error in check(validator, value, instance, schema):
            budget.charge_error(error, instance)
            yield error

    return run


@cache
def _bounded(validator_class: type[Validator]) -> type[Validator]:
    keywords: dict[str, KeywordCheck] = dict(validator_class.VALIDATORS)
    keywords.update(
        {
            "pattern": _not_enforced,
            "patternProperties": _not_enforced,
            "unevaluatedProperties": _not_enforced,
            "additionalProperties": _additional_properties,
            "propertyNames": _property_names,
        }
    )
    if "required" in keywords:  # Draft 3 spells it inside ``properties``.
        keywords["required"] = _required
    # No ``version``: the extended class must not register itself for a
    # ``$schema`` URI and change ``validator_for`` for the rest of the process.
    return cast(
        "type[Validator]",
        extend(
            validator_class,
            validators={keyword: _metered(keyword, check) for keyword, check in keywords.items()},
        ),
    )


def _argument_validator(schema: Mapping[str, Any]) -> Validator:
    """Build the validator for an approved input schema.

    The dialect comes from ``$schema`` and defaults to Draft 2020-12, the MCP
    default, bounded as described above. The registry is an empty
    ``referencing.Registry`` with no ``retrieve`` function, so a ``$ref``
    resolves only inside the schema document (and the bundled meta-schemas); a
    remote reference raises ``Unresolvable`` instead of being downloaded.
    Without an explicit registry, jsonschema would fall back to fetching the
    URL. No ``format_checker`` is given, so ``format`` is not asserted. The
    schema is checked against its meta-schema separately, by
    ``_schema_problem``.
    """
    dialect = validator_for(schema, default=Draft202012Validator)
    return _bounded(dialect)(schema, registry=Registry())


def _json_shape(value: object) -> tuple[int, int]:
    """``value``'s JSON node count (itself included) and its longest array."""
    nodes = 0
    longest = 0
    pending = [value]
    while pending:
        current = pending.pop()
        nodes += 1
        if isinstance(current, dict):
            pending.extend(current.values())
        elif isinstance(current, list):
            longest = max(longest, len(current))
            pending.extend(current)
    return nodes, longest


@lru_cache(maxsize=_CHECKED_SCHEMAS)
def _schema_problem(canonical_schema: str) -> str | None:
    """Check a schema against its dialect's meta-schema, once per process.

    Keyed by the canonical JSON, so an approved schema pays ``check_schema``
    on its first call only. Returns the detail for an invalid schema, or
    ``None``. A ``RecursionError`` propagates uncached, since it depends on
    the caller's stack.
    """
    schema = json.loads(canonical_schema)
    try:
        validator_for(schema, default=Draft202012Validator).check_schema(schema)
    except SchemaError:
        return _INVALID_SCHEMA
    return None


def _skipped(reason: str, **counts: int) -> list[str]:
    """Log, with counts only, why arguments go to the server unchecked."""
    details = " ".join(f"{name}={value}" for name, value in counts.items())
    logger.info("mcp argument check skipped: reason=%s %s", reason, details)
    return []


def _has_long_array(value: object) -> bool:
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, list):
            if len(current) > _MAX_ITEMS:
                return True
            pending.extend(current)
        elif isinstance(current, dict):
            pending.extend(current.values())
    return False


def _key(part: object) -> str:
    return str(part)[:_KEY_CHARS]


def _path(parts: Sequence[object]) -> str:
    rendered = "arguments"
    for part in parts:
        rendered += f"[{part}]" if isinstance(part, int) else f".{_key(part)}"
    return rendered


def _reportable(error: ValidationError) -> bool:
    return len(error.absolute_path) <= _MAX_DEPTH


def _extra_keys(schema: Mapping[str, Any], instance: Mapping[str, Any]) -> list[str]:
    """Keys not named in ``properties``."""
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
    if keyword == "required":
        # ``_required`` puts the one missing name in the message.
        return [f"{path}.{_key(error.message)}: required"]
    if keyword == "additionalProperties" and isinstance(instance, dict):
        extras = islice(_extra_keys(error.schema, instance), _MAX_ERRORS)
        return [f"{path}.{_key(key)}: not an argument of this tool" for key in extras]
    if keyword == "propertyNames":
        # ``_property_names`` already phrased the problem in these words.
        return [f"{path}: property name {error.message}"]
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
    ``format``, which are never enforced; ``additionalProperties`` is not
    judged beside ``patternProperties``. A type mismatch hides the other
    problems of the same value, as before, and the report is bounded by
    ``_MAX_ERRORS`` and ``_MAX_DEPTH``.

    A schema over ``_MAX_SCHEMA_NODES`` JSON values or with an array over
    ``_MAX_SCHEMA_ARRAY`` items is not checked against its meta-schema, but
    the arguments are still validated against it. Arguments with an array
    over ``_MAX_ITEMS`` entries, a schema over ``SCHEMA_MAX_BYTES``, a check
    that would exceed ``_WORK_BUDGET``, or an unchecked schema that
    jsonschema cannot evaluate are returned unchecked (no errors) for the
    server to judge, with a counts-only log line. A meta-checked schema that
    is not valid JSON Schema, or any schema that refers outside itself, fails
    the call closed.
    """
    instance = dict(arguments)
    if _has_long_array(instance):
        return _skipped("long_array", item_limit=_MAX_ITEMS, arguments=len(instance))
    try:
        canonical_schema = canonical_json(schema)
    except RecursionError:
        return [_TOO_DEEP]
    schema_bytes = len(canonical_schema.encode("utf-8"))
    if schema_bytes > SCHEMA_MAX_BYTES:
        return _skipped("schema_bytes", schema_bytes=schema_bytes, byte_limit=SCHEMA_MAX_BYTES)
    nodes, longest = _json_shape(schema)
    meta_checked = nodes <= _MAX_SCHEMA_NODES and longest <= _MAX_SCHEMA_ARRAY
    if meta_checked:
        try:
            problem = _schema_problem(canonical_schema)
        except RecursionError:
            return [_TOO_DEEP]
        except _MALFORMED_SCHEMA_ERRORS:
            # A ``$schema`` that is not a string breaks ``validator_for`` or
            # ``check_schema`` itself. The exception is not cached; the next
            # call reaches the same verdict.
            return [_INVALID_SCHEMA]
        if problem is not None:
            return [problem]
    else:
        logger.debug(
            "mcp schema meta-check skipped: nodes=%d node_limit=%d longest_array=%d array_limit=%d",
            nodes,
            _MAX_SCHEMA_NODES,
            longest,
            _MAX_SCHEMA_ARRAY,
        )
    token = _work_budget.set(_WorkBudget(remaining=_WORK_BUDGET, schema_nodes=nodes, sizes={}))
    try:
        validator = _argument_validator(dict(schema))
        found = list(islice(validator.iter_errors(instance), _MAX_SCANNED_ERRORS))
    except _WorkBudgetExceeded:
        return _skipped("work_budget", budget=_WORK_BUDGET, arguments=len(instance))
    except Unresolvable:
        return [_UNRESOLVABLE_REF]
    except RecursionError:
        return [_TOO_DEEP]
    except _MALFORMED_SCHEMA_ERRORS:
        # Only a schema that was never meta-checked should get here: its
        # keyword values may have the wrong shape for jsonschema's code.
        return _skipped("schema_unchecked", nodes=nodes, longest_array=longest)
    except ArithmeticError:
        # A number too large for a float (``multipleOf`` against 10**4000) or
        # a zero divisor in an unchecked schema: the server judges it.
        return _skipped("arithmetic", nodes=nodes, arguments=len(instance))
    finally:
        _work_budget.reset(token)
    reportable = [error for error in found if _reportable(error)]
    mistyped = {tuple(error.absolute_path) for error in reportable if error.validator == "type"}
    errors: list[str] = []
    seen: set[str] = set()
    for error in reportable:
        if error.validator != "type" and tuple(error.absolute_path) in mistyped:
            continue
        for message in _describe(error):
            if message not in seen:
                seen.add(message)
                errors.append(message)
        if len(errors) >= _MAX_ERRORS:
            break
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
