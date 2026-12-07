"""MCP tool arguments checked with the official ``jsonschema`` validator.

The messages keep the adapter's own shape (``arguments.<path>: <problem>``);
nothing from jsonschema's ``repr``-based messages reaches the detail. A remote
``$ref`` is never fetched.
"""

import gc
import logging
import socket
import time
import tracemalloc
import urllib.request
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for
from referencing.exceptions import Unresolvable

from app.module.mcp.domain.tool_domain import (
    SCHEMA_MAX_BYTES,
    _argument_validator,
    _schema_problem,
    argument_errors,
    canonical_json,
)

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
        'arguments.mode: must be one of ["fast","slow"]',
        'arguments.kind: must equal "note"',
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
            "choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "items": {"type": "array", "minItems": 2, "uniqueItems": True},
        },
    }

    errors = argument_errors(schema, {"choice": [], "items": [1]})

    assert errors == [
        "arguments.choice: must match exactly one allowed form",
        "arguments.items: fewer than 2 items",
    ]


def test_a_catastrophic_pattern_is_not_run() -> None:
    # ``^(a+)+$`` against 64 a's and a "!" would backtrack for far longer than
    # any test timeout under ``re``; skipped, it returns at once.
    schema = {
        "type": "object",
        "properties": {"code": {"type": "string", "pattern": "^(a+)+$"}},
    }
    started = time.perf_counter()

    errors = argument_errors(schema, {"code": "a" * 64 + "!"})

    assert errors == []
    assert time.perf_counter() - started < 1.0


def test_pattern_properties_are_ignored() -> None:
    schema = {
        "type": "object",
        "patternProperties": {"^(a+)+$": {"type": "integer"}},
    }
    started = time.perf_counter()

    assert argument_errors(schema, {"a" * 64 + "!": "x", "aaa": "not an integer"}) == []
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("additional", [False, {"type": "integer"}])
def test_additional_properties_is_not_judged_beside_pattern_properties(
    additional: object,
) -> None:
    # The patterns never run, so which keys they admit is unknown; a key the
    # server's pattern would accept must not be refused here.
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "patternProperties": {"^x-": {"type": "string"}},
        "additionalProperties": additional,
    }

    assert argument_errors(schema, {"name": "x", "x-trace": "abc", "other": "y"}) == []


def test_additional_properties_without_patterns_is_still_judged() -> None:
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "patternProperties": {},
        "additionalProperties": False,
    }

    assert argument_errors(schema, {"name": "x", "other": 1}) == [
        "arguments.other: not an argument of this tool"
    ]


def test_long_key_names_are_clipped() -> None:
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    key = "k" * 500

    assert argument_errors(schema, {key: 1}) == [
        f"arguments.{'k' * 64}: not an argument of this tool"
    ]


def test_property_name_problems_are_reported_against_the_key() -> None:
    schema = {
        "type": "object",
        "properties": {"tags": {"type": "object", "propertyNames": {"maxLength": 3}}},
    }

    assert argument_errors(schema, {"tags": {"ok": 1, "toolong": 2}}) == [
        "arguments.tags.toolong: property name longer than 3 characters"
    ]


def test_additional_properties_schema_still_applies_to_extras() -> None:
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "additionalProperties": {"type": "integer"},
    }

    assert argument_errors(schema, {"name": "x", "count": 2}) == []
    assert argument_errors(schema, {"name": "x", "count": "two"}) == [
        "arguments.count: expected integer"
    ]


def test_format_is_not_asserted() -> None:
    schema = {
        "type": "object",
        "properties": {"when": {"type": "string", "format": "date-time"}},
    }

    assert argument_errors(schema, {"when": "not a date"}) == []
    assert _argument_validator(schema).format_checker is None


def test_the_regex_free_validator_does_not_change_jsonschema_globally() -> None:
    argument_errors({"type": "object", "properties": {"x": {"pattern": "^a$"}}}, {"x": "b"})
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "properties": {"x": {"pattern": "^a$"}},
    }

    assert validator_for(schema) is Draft202012Validator
    assert not Draft202012Validator(schema).is_valid({"x": "b"})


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


def test_arguments_with_an_array_over_a_hundred_items_are_left_to_the_server() -> None:
    schema = {"type": "object", "properties": {"xs": {"items": {"type": "integer"}}}}
    values: list[object] = [1] * 99 + ["late"]

    assert argument_errors(schema, {"xs": values}) == ["arguments.xs[99]: expected integer"]
    values.append(2)
    assert argument_errors(schema, {"xs": values}) == []


def _assert_fast(schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    assert len(canonical_json(schema).encode()) <= SCHEMA_MAX_BYTES
    assert len(canonical_json(arguments)) <= 32_000
    # Time a schema's first check: the meta-schema verdict is cached after it.
    _schema_problem.cache_clear()
    # Freeze what earlier tests left on the heap, so that a full garbage
    # collection over the whole test process is not timed as the check's work.
    gc.collect()
    gc.freeze()
    try:
        started = time.perf_counter()
        errors = argument_errors(schema, arguments)
        elapsed = time.perf_counter() - started
    finally:
        gc.unfreeze()
    # The slowest shapes measured take about 0.1 s (median), and single runs
    # reached 0.25 s on a heavily loaded host; the limit is twice that.
    assert elapsed < 0.5
    return errors


def test_unique_items_over_a_large_array_does_no_quadratic_work() -> None:
    # Took seconds unbounded: an O(n^2) comparison of unhashable items.
    schema = {"type": "object", "properties": {"x": {"uniqueItems": True}}}

    assert _assert_fast(schema, {"x": [[]] * 7_000}) == []
    assert _assert_fast(schema, {"x": [[]] * 100}) == ["arguments.x: items must be unique"]


def test_a_large_enum_over_many_values_is_bounded() -> None:
    # Took seconds unbounded: every value compared with thousands of entries.
    enum = list(range(2_500))
    flat = {"type": "object", "properties": {"x": {"items": {"enum": enum}}}}
    nested = {"type": "object", "properties": {"x": {"items": {"items": {"enum": enum}}}}}

    assert _assert_fast(flat, {"x": [-1] * 7_000}) == []
    assert _assert_fast(nested, {"x": [[-1] * 100] * 60}) == []


def test_ref_fan_out_is_bounded() -> None:
    # Each definition refers twice to the next: 2^22 evaluations unbounded.
    definitions: dict[str, Any] = {
        f"d{index}": {
            "anyOf": [{"$ref": f"#/$defs/d{index + 1}"}, {"$ref": f"#/$defs/d{index + 1}"}]
        }
        for index in range(22)
    }
    definitions["d22"] = {"type": "string"}
    schema = {
        "$defs": definitions,
        "type": "object",
        "properties": {"x": {"$ref": "#/$defs/d0"}},
    }

    assert _assert_fast(schema, {"x": 1}) == []


def _fan_out(leaf: dict[str, Any], levels: int, combinator: str = "anyOf") -> dict[str, Any]:
    """A schema whose ``x`` reaches ``leaf`` along 2^levels combinator paths."""
    definitions: dict[str, Any] = {f"d{levels}": leaf}
    for index in range(levels):
        definitions[f"d{index}"] = {combinator: [{"$ref": f"#/$defs/d{index + 1}"}] * 2}
    return {"$defs": definitions, "type": "object", "properties": {"x": {"$ref": "#/$defs/d0"}}}


def test_a_long_required_list_reports_eight_names_without_quadratic_work() -> None:
    # Took 3.5 s: every error re-listed every missing name. The list is over
    # the meta-check's array limit, so only the arguments are checked.
    schema = {"type": "object", "required": [f"r{index}" for index in range(1_800)]}

    assert _assert_fast(schema, {}) == [f"arguments.r{index}: required" for index in range(8)]


def test_errors_collected_under_ref_fan_out_are_charged() -> None:
    # Unmetered errors grew to gigabytes: each of 2^13 leaves missed 1,800 names.
    schema = _fan_out({"required": [f"r{index}" for index in range(1_800)]}, 13)

    assert _assert_fast(schema, {"x": {}}) == []
    tracemalloc.start()
    try:
        argument_errors(schema, {"x": {}})
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 32 * 1024 * 1024


@pytest.mark.parametrize("keyword", ["const", "enum"])
def test_large_const_and_enum_values_are_charged_by_size(keyword: str) -> None:
    # Took a second: every leaf compared a 1,500-key object in full.
    value = {f"k{index}": 0 for index in range(1_500)}
    arguments = {"x": {**value, "k1499": 1}}
    leaf = {"const": value} if keyword == "const" else {"enum": [value]}

    assert _assert_fast(_fan_out(leaf, 13), arguments) == []


@pytest.mark.parametrize("leaf", [{"const": 0}, {"enum": [0]}, {"type": "string"}])
def test_errors_about_large_arguments_are_charged_by_size(leaf: dict[str, Any]) -> None:
    # jsonschema renders the judged value into each message it builds.
    arguments = {"x": {f"k{index}": "v" for index in range(2_500)}}

    assert _assert_fast(_fan_out(leaf, 13), arguments) == []


def test_unique_items_over_large_items_is_charged_by_size() -> None:
    items = [{**{f"k{key}": 0 for key in range(28)}, "z": index} for index in range(100)]

    assert _assert_fast(_fan_out({"uniqueItems": True}, 10), {"x": items}) == []


def _keywordless(kind: str, count: int) -> tuple[dict[str, Any], object]:
    """A leaf of ``count`` subschemas with no keyword of their own, and a value."""
    keys = {f"k{index}": 0 for index in range(count)}
    leaves: dict[str, tuple[dict[str, Any], object]] = {
        "properties": ({"properties": {key: {} for key in keys}}, keys),
        "properties-true": ({"properties": dict.fromkeys(keys, True)}, keys),
        "allOf": ({"allOf": [{}] * count}, 1),
        "prefixItems": ({"prefixItems": [{}] * count}, [0] * 100),
        "dependentSchemas": ({"dependentSchemas": {key: {} for key in keys}}, keys),
    }
    return leaves[kind]


@pytest.mark.parametrize("count", [300, 1_000], ids=["meta-checked", "over-the-limit"])
@pytest.mark.parametrize(
    "kind", ["properties", "properties-true", "allOf", "prefixItems", "dependentSchemas"]
)
def test_subschemas_without_keywords_are_charged(kind: str, count: int) -> None:
    # Took 3.4-3.8 s: an empty ``{}`` has no keyword of its own to charge.
    leaf, value = _keywordless(kind, count)

    assert _assert_fast(_fan_out(leaf, 12, "allOf"), {"x": value}) == []


def test_thousands_of_empty_subschemas_stay_within_the_budget() -> None:
    # The meta-schema check alone took a second; it is skipped, and the
    # ``allOf`` charges one unit per subschema, more than the whole budget.
    schema = {"type": "object", "allOf": [{}] * 5_000, "required": ["x"]}

    assert _assert_fast(schema, {}) == []


def test_a_large_schema_still_checks_the_arguments() -> None:
    # Over the meta-check's limit: a tool with 200 described properties.
    schema = {
        "type": "object",
        "properties": {
            f"p{index}": {"type": "string", "description": "d" * 40} for index in range(200)
        },
        "required": ["p0"],
    }

    assert _assert_fast(schema, {"p0": 5, "p1": "ok"}) == ["arguments.p0: expected string"]


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "frob"},
        {"required": 5},
        {"properties": [1]},
        {"minimum": "x"},
        {"maxLength": "x"},
        {"anyOf": {"a": 1}},
        {"$ref": 5},
    ],
    ids=str,
)
def test_an_unchecked_malformed_schema_leaves_the_arguments_to_the_server(
    bad: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.module.mcp.domain.tool_domain")
    padding: dict[str, Any] = {f"pad{index}": {} for index in range(450)}
    schema = {"type": "object", "properties": {"x": bad, **padding}}

    for value in (1, "a", {"b": 2}, [1]):
        assert argument_errors(schema, {"x": value}) == []
    assert all("reason=schema_unchecked" in record.getMessage() for record in caplog.records)


def test_long_pointers_and_anchors_are_charged() -> None:
    deep: dict[str, Any] = {"type": "string"}
    for _ in range(900):
        deep = {"a": deep}
    pointer = _fan_out({"$ref": "#/$defs/deep" + "/a" * 900}, 12, "allOf")
    pointer["$defs"]["deep"] = deep
    anchor = _fan_out({"$ref": "#leaf"}, 12, "allOf")
    anchor["$defs"]["leaf"] = {"$anchor": "leaf", "type": "string"}
    anchor["$defs"]["ids"] = {"allOf": [{"$id": f"urn:s{index}"} for index in range(400)]}

    assert _assert_fast(pointer, {"x": 1}) == []
    assert _assert_fast(anchor, {"x": 1}) == []


@pytest.mark.parametrize("leaf", [{"additionalProperties": {}}, {"propertyNames": {}}])
def test_keywords_applied_to_every_key_are_charged_per_key(leaf: dict[str, Any]) -> None:
    # Took 3.2-3.5 s: an empty ``{}`` applied to 3,000 keys at every leaf.
    arguments = {"x": {f"k{index}": 0 for index in range(3_000)}}

    assert _assert_fast(_fan_out(leaf, 12, "allOf"), arguments) == []


# Over the meta-check's array limit, so a malformed keyword value is evaluated.
_UNCHECKED = {"x-pad": [0] * 301}


def test_a_string_enum_is_charged_by_length() -> None:
    # Took 0.31 s: an 11 KB string iterated character by character per leaf.
    schema = {**_fan_out({"enum": "abc" * 3_800}, 13), **_UNCHECKED}

    assert _assert_fast(schema, {"x": "z" * 15_000}) == []


@pytest.mark.parametrize("names", ["string", "list"])
def test_names_inside_a_mapping_are_charged_by_length(names: str) -> None:
    # Took 0.18 s with a 14 KB string: ``dependentRequired`` lists are free.
    leaf: dict[str, Any]
    if names == "string":
        letters = "abcdefghijklmnopqrstuvwxyz"
        leaf = {"dependentRequired": {"a": letters * 540}}
        value = dict.fromkeys(letters, 0)
    else:
        listed = [str(index) for index in range(1_900)]
        leaf = {"dependentRequired": {"0": listed}}
        value = dict.fromkeys(listed, 0)

    assert _assert_fast({**_fan_out(leaf, 13, "allOf"), **_UNCHECKED}, {"x": value}) == []


def test_a_number_too_large_for_a_float_leaves_the_arguments_to_the_server(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # ``multipleOf`` divides as floats: 10**4000 raised OverflowError.
    caplog.set_level(logging.INFO, logger="app.module.mcp.domain.tool_domain")
    schema = {"type": "object", "properties": {"x": {"type": "number", "multipleOf": 0.5}}}

    assert argument_errors(schema, {"x": 10**4000}) == []
    assert [record.getMessage() for record in caplog.records] == [
        "mcp argument check skipped: reason=arithmetic nodes=6 arguments=1"
    ]


@pytest.mark.parametrize("dialect", ["multipleOf", "divisibleBy"])
def test_a_zero_divisor_in_an_unchecked_schema_leaves_the_arguments_to_the_server(
    dialect: str,
) -> None:
    schema: dict[str, Any] = {"type": "object", "properties": {"x": {dialect: 0}}, **_UNCHECKED}
    if dialect == "divisibleBy":
        schema["$schema"] = "http://json-schema.org/draft-03/schema#"

    assert argument_errors(schema, {"x": 5}) == []


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"x": {"type": ["", *range(2_800)]}}},
        {
            "$schema": "http://json-schema.org/draft-04/schema#",
            "type": "object",
            "properties": {"x": {"enum": ["", *range(3_000)]}},
        },
    ],
    ids=["2020-12-type", "draft-04-enum"],
)
def test_a_long_unsortable_array_skips_the_meta_schema_check(schema: dict[str, Any]) -> None:
    # Took 1.6-1.9 s: the meta-schema's ``uniqueItems`` compared every pair.
    # The ``type`` list cannot be evaluated either; the ``enum`` is checked.
    errors = _assert_fast(schema, {"x": "neither"})

    if "$schema" in schema:
        assert len(errors) == 1
        assert errors[0].startswith('arguments.x: must be one of ["",0,1,2,')
    else:
        assert errors == []


def test_a_schema_over_the_byte_limit_is_not_checked() -> None:
    schema = {"type": "object", "description": "d" * SCHEMA_MAX_BYTES, "required": ["x"]}

    assert argument_errors(schema, {}) == []


def test_a_too_deep_verdict_is_not_cached() -> None:
    _schema_problem.cache_clear()
    schema: dict[str, Any] = {"type": "integer"}
    for _ in range(390):
        schema = {"not": schema}

    assert argument_errors(schema, {}) == ["arguments: nested too deeply to check"]
    assert _schema_problem.cache_info().currsize == 0


def test_the_meta_schema_check_runs_once_per_schema() -> None:
    _schema_problem.cache_clear()
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}

    argument_errors(schema, {"x": "one"})
    assert argument_errors(dict(schema), {"x": "two"}) == ["arguments.x: expected integer"]

    info = _schema_problem.cache_info()
    assert (info.misses, info.hits) == (1, 1)


def test_skipping_the_check_logs_only_counts(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.module.mcp.domain.tool_domain")
    secret = "do-not-log-this"

    argument_errors(_fan_out({"type": "string"}, 22), {"x": 1, secret: secret})
    argument_errors({"type": "object"}, {secret: [secret] * 101})
    unchecked = {"type": "object", "properties": {"x": {"type": "frob"}}, "allOf": [{}] * 600}
    argument_errors(unchecked, {"x": 1, secret: secret})

    lines = [record.getMessage() for record in caplog.records]
    assert lines == [
        "mcp argument check skipped: reason=work_budget budget=5000 arguments=2",
        "mcp argument check skipped: reason=long_array item_limit=100 arguments=1",
        "mcp argument check skipped: reason=schema_unchecked nodes=606 longest_array=600",
    ]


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


@pytest.mark.parametrize("dialect", [[], {}, ["x"], True, 5], ids=repr)
def test_a_non_string_dialect_fails_closed(dialect: object) -> None:
    # ``validator_for`` raised TypeError and ``check_schema`` AttributeError.
    _schema_problem.cache_clear()
    schema = {"$schema": dialect, "type": "object"}

    for _ in range(2):
        assert argument_errors(schema, {}) == [
            "arguments: the tool's input schema is not a valid JSON Schema"
        ]
    assert _schema_problem.cache_info().currsize == 0
