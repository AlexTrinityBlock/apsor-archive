"""MCP tool arguments checked with the official ``jsonschema`` validator.

The messages keep the adapter's own shape (``arguments.<path>: <problem>``);
nothing from jsonschema's ``repr``-based messages reaches the detail. A remote
``$ref`` is never fetched.
"""

import socket
import urllib.request
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from referencing.exceptions import Unresolvable

from app.module.mcp.domain.tool_domain import argument_errors

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "minLength": 2, "maxLength": 5},
        "count": {"type": "integer", "minimum": 1, "maximum": 3},
        "mode": {"enum": ["fast", "slow"]},
        "kind": {"const": "note"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title"],
    "additionalProperties": False,
}


def test_valid_arguments_have_no_errors() -> None:
    arguments = {"title": "abc", "count": 2, "mode": "fast", "kind": "note", "tags": ["a"]}

    assert argument_errors(SCHEMA, arguments) == []


def test_messages_keep_the_adapter_shape() -> None:
    errors = argument_errors(
        SCHEMA,
        {
            "count": 9,
            "mode": "medium",
            "kind": "memo",
            "tags": ["ok", 7],
            "extra": True,
        },
    )

    assert errors == [
        "arguments.count: above the maximum 3",
        "arguments.mode: must be one of [\"fast\",\"slow\"]",
        "arguments.kind: must equal \"note\"",
        "arguments.tags[1]: expected string",
        "arguments.title: required",
        "arguments.extra: not an argument of this tool",
    ]


def test_type_mismatch_hides_the_other_problems_of_that_value() -> None:
    schema = {
        "type": "object",
        "properties": {"title": {"enum": ["a"], "type": "string", "minLength": 3}},
    }

    assert argument_errors(schema, {"title": 5}) == ["arguments.title: expected string"]


def test_string_bounds_and_union_types() -> None:
    schema = {
        "type": "object",
        "properties": {
            "short": {"type": "string", "minLength": 2},
            "long": {"type": "string", "maxLength": 2},
            "either": {"type": ["string", "null"]},
        },
    }

    assert argument_errors(schema, {"short": "a", "long": "abc", "either": 1}) == [
        "arguments.short: shorter than 2 characters",
        "arguments.long: longer than 2 characters",
        "arguments.either: expected one of string, null",
    ]


def test_keywords_the_old_subset_skipped_are_now_checked() -> None:
    schema = {
        "type": "object",
        "properties": {
            "code": {"type": "string", "pattern": "^[A-Z]+$"},
            "choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "items": {"type": "array", "minItems": 2, "uniqueItems": True},
        },
    }

    errors = argument_errors(schema, {"code": "abc", "choice": [], "items": [1]})

    assert errors == [
        'arguments.code: does not match the pattern "^[A-Z]+$"',
        "arguments.choice: must match exactly one allowed form",
        "arguments.items: fewer than 2 items",
    ]


def test_messages_do_not_echo_the_argument_value() -> None:
    secret = "do-not-echo-this-value"
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}

    errors = argument_errors(schema, {"x": secret})

    assert errors == ["arguments.x: expected integer"]
    assert secret not in " ".join(errors)


def test_errors_are_bounded_in_number() -> None:
    schema = {
        "type": "object",
        "properties": {f"p{index}": {"type": "integer"} for index in range(20)},
    }

    errors = argument_errors(schema, {f"p{index}": "x" for index in range(20)})

    assert len(errors) == 8


def test_only_the_first_hundred_items_are_judged() -> None:
    schema = {"type": "object", "properties": {"xs": {"items": {"type": "integer"}}}}
    values: list[object] = [1] * 100 + ["late"]

    assert argument_errors(schema, {"xs": values}) == []
    values[3] = "early"
    assert argument_errors(schema, {"xs": values}) == ["arguments.xs[3]: expected integer"]


def test_values_deeper_than_eight_levels_are_not_judged() -> None:
    leaf: dict[str, Any] = {"type": "integer"}
    for _ in range(9):
        leaf = {"type": "object", "properties": {"n": leaf}}
    shallow: dict[str, Any] = {"type": "object", "properties": {"n": {"type": "integer"}}}

    deep_value: object = "nine levels down"
    for _ in range(9):
        deep_value = {"n": deep_value}

    assert argument_errors(leaf, deep_value) == []  # type: ignore[arg-type]
    assert argument_errors(shallow, {"n": "x"}) == ["arguments.n: expected integer"]


def test_a_local_ref_resolves() -> None:
    schema = {
        "$defs": {"name": {"type": "string"}},
        "type": "object",
        "properties": {"who": {"$ref": "#/$defs/name"}},
    }

    assert argument_errors(schema, {"who": "Ada"}) == []
    assert argument_errors(schema, {"who": 1}) == ["arguments.who: expected string"]


@pytest.mark.parametrize(
    "ref",
    [
        "https://schemas.example.invalid/name.json",
        "http://127.0.0.1:9/name.json",
        "file:///etc/passwd",
        "name.json",
    ],
)
def test_a_remote_ref_is_refused_without_any_fetch(
    ref: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetched: list[object] = []

    def refuse_urlopen(*args: object, **kwargs: object) -> None:
        fetched.append(args)
        raise AssertionError("a $ref must never be fetched")

    def refuse_connection(*args: object, **kwargs: object) -> None:
        fetched.append(args)
        raise AssertionError("a $ref must never open a connection")

    # jsonschema's own fallback registry fetches with urllib (or requests,
    # which also opens a socket). Neither may be reached.
    monkeypatch.setattr(urllib.request, "urlopen", refuse_urlopen)
    monkeypatch.setattr(socket, "create_connection", refuse_connection)
    monkeypatch.setattr(socket.socket, "connect", refuse_connection)
    schema = {
        "$id": "https://tool.example.invalid/root.json",
        "type": "object",
        "properties": {"who": {"$ref": ref}},
    }

    errors = argument_errors(schema, {"who": "Ada"})

    assert errors == [
        "arguments: the tool's input schema refers to a definition outside the schema, "
        "which is never fetched"
    ]
    assert fetched == []


def test_without_the_empty_registry_jsonschema_would_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control: the guard above is what stops the fetch, not the test setup."""
    fetched: list[object] = []

    def record_urlopen(request: object, *args: object, **kwargs: object) -> None:
        fetched.append(getattr(request, "full_url", request))
        raise OSError("offline test")

    monkeypatch.setattr(urllib.request, "urlopen", record_urlopen)
    ref = "https://schemas.example.invalid/name.json"
    validator = Draft202012Validator({"properties": {"who": {"$ref": ref}}})

    with pytest.raises(Unresolvable):
        list(validator.iter_errors({"who": "Ada"}))
    assert fetched == [ref]


def test_the_declared_dialect_is_used() -> None:
    # Draft 4 spells an exclusive bound as a boolean beside ``maximum``; Draft
    # 2020-12 would reject that schema as invalid.
    schema = {
        "$schema": "http://json-schema.org/draft-04/schema#",
        "type": "object",
        "properties": {"n": {"type": "number", "maximum": 3, "exclusiveMaximum": True}},
    }

    assert argument_errors(schema, {"n": 2}) == []
    assert argument_errors(schema, {"n": 3}) == ["arguments.n: above the maximum 3"]


def test_an_unknown_dialect_falls_back_to_draft_2020_12() -> None:
    schema = {
        "$schema": "https://schemas.example.invalid/custom",
        "type": "object",
        "properties": {"n": {"type": "integer"}},
    }

    assert argument_errors(schema, {"n": "x"}) == ["arguments.n: expected integer"]


def test_an_invalid_schema_fails_closed() -> None:
    schema = {"type": "object", "properties": {"n": {"type": "whole number"}}}

    assert argument_errors(schema, {"n": 1}) == [
        "arguments: the tool's input schema is not a valid JSON Schema"
    ]
