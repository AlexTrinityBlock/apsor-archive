"""The calculate expression cap and the evaluator's resource guards.

The cap is 2,000 characters so a sum of a few hundred numbers fits in one call.
Within that length, pathological input (deep nesting, long ``**`` chains, huge
factor products) must fail fast with a clean ``CalculationError`` instead of a
RecursionError, a MemoryError, or a hang.
"""

import time
from fractions import Fraction
from types import SimpleNamespace

import pytest

from app.module.agent.domain.calculation_domain import (
    MAX_EXPRESSION_CHARS,
    CalculationError,
    evaluate_expression,
)
from app.module.agent.domain.tool_catalog import TOOL_SPECS
from app.module.agent.service.tool_registry import AgentToolRegistry

FAST_SECONDS = 0.5


def _calc_error(expression: str) -> str:
    """Return the CalculationError message and require it to be raised fast."""
    started = time.perf_counter()
    with pytest.raises(CalculationError) as caught:
        evaluate_expression(expression)
    assert time.perf_counter() - started < FAST_SECONDS
    return str(caught.value)


def test_a_long_sum_of_many_numbers_evaluates_exactly() -> None:
    terms: list[str] = []
    for index in range(1, 1_000):
        candidate = "+".join([*terms, f"{index}.25"])
        if len(candidate) > 1_900:
            break
        terms.append(f"{index}.25")
    expression = "+".join(terms)
    assert 1_850 <= len(expression) <= 1_900
    started = time.perf_counter()
    result = evaluate_expression(expression)
    assert time.perf_counter() - started < FAST_SECONDS
    assert Fraction(str(result.result)) == sum(Fraction(term) for term in terms)
    listed = "sum([" + ",".join(terms) + "])"
    assert len(listed) <= MAX_EXPRESSION_CHARS
    assert evaluate_expression(listed).result == result.result


def test_the_cap_is_two_thousand_characters_with_a_clear_error() -> None:
    assert MAX_EXPRESSION_CHARS == 2_000
    spec = next(spec for spec in TOOL_SPECS if spec.name == "calculate")
    expression_schema = spec.parameters()["properties"]["expression"]
    assert "at most 2000 characters" in expression_schema["description"]
    assert expression_schema["maxLength"] == 2_000

    expression = "1+" * 1_000 + "1"
    assert len(expression) == 2_001
    registry = AgentToolRegistry(SimpleNamespace())  # type: ignore[arg-type]
    _arguments, outcome = registry.validate_arguments("calculate", {"expression": expression})
    assert outcome is not None and outcome.error_code == "invalid_tool_arguments"
    assert (
        "expression: is 2001 characters long; the maximum is 2000 characters. "
        "Split the work into several calculate calls."
    ) in outcome.content
    message = _calc_error(expression)
    assert "the maximum is 2000" in message and "Split the work" in message


def test_the_longest_accepted_expression_still_evaluates() -> None:
    expression = "1+" * 999 + "1"
    assert len(expression) == 1_999
    assert evaluate_expression(expression).result == 1_000


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("(" * 900 + "1" + ")" * 900, "nested too deeply"),
        ("-" * 1_990 + "1", "nested too deeply"),
        ("abs(" * 300 + "1" + ")" * 300, "nested too deeply"),
        ("**".join(["9"] * 600), "nested too deeply"),
        ("**".join(["2"] * 20), "too large"),
        ("9**9**9", "too large"),
        ("*".join(["10**9999"] * 180), "too large"),
        ("*".join(["(2**10000)"] * 150), "too large"),
        ("*".join(["(10**1000)"] * 180), "too large"),
        ("exp(" * 200 + "1" + ")" * 200, "too large"),
    ],
)
def test_pathological_input_fails_fast_with_a_clean_error(expression: str, message: str) -> None:
    assert len(expression) <= MAX_EXPRESSION_CHARS
    assert message in _calc_error(expression)


def test_ordinary_large_products_still_work() -> None:
    expression = "*".join(["999999999"] * 190)
    assert evaluate_expression(expression).result == 999_999_999**190
