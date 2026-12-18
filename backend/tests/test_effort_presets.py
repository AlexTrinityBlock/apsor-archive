"""The reasoning-effort preset catalog: lookups, wire formats, and integrity."""

import re

import pytest

from app.module.knowledge.domain.effort_preset_domain import (
    EFFORT_PRESETS,
    GEMINI_25_BUDGETS,
    effort_preset_for,
    lowest_effort,
    normalize_model_id,
    omit_disables_thinking,
)


@pytest.mark.parametrize(
    ("provider", "model", "key"),
    [
        ("anthropic", "claude-opus-5-5", "claude-opus-5-5"),
        ("anthropic", "claude-sonnet-5-5-20261001", "claude-sonnet-5-5"),
        ("anthropic", "claude-haiku-5-5", "claude-haiku-5-5"),
        ("anthropic", "claude-fable-5-2", "claude-fable-5"),
        ("anthropic", "us.anthropic.claude-opus-4-6", "claude-4-6"),
        ("anthropic", "claude-haiku-4-5", "claude-no-effort"),
        ("deepseek", "deepseek-flash", "deepseek-v4"),
        ("deepseek", "DeepSeek-V4-Pro", "deepseek-v4"),
        ("openai-compatible", "deepseek-v4-pro", "deepseek-v4"),
        ("openai-compatible", "openai/gpt-5.5", "gpt-5-5"),
        ("openai-compatible", "gpt-5.1", "gpt-5-1"),
        ("openai-compatible", "o3", "openai-o-series"),
        ("openai-compatible", "gemini-2.5-flash", "gemini-2-5"),
        ("openai-compatible", "grok-4.6", "grok-4-6"),
        ("openai", "gpt-5.5", "gpt-5-5"),
        ("openai", "o3", "openai-o-series"),
        ("gemini", "gemini-4-carbon", "gemini-native-4-carbon"),
        ("gemini", "models/gemini-4-neon", "gemini-native-4-xhigh"),
        ("gemini", "gemini-helium", "gemini-native-helium"),
        ("gemini", "gemini-3-pro-preview", "gemini-native-3-pro"),
        ("gemini", "gemini-3.1-flash-lite", "gemini-native-3-flash-lite"),
        ("gemini", "gemini-2.5-pro", "gemini-native-2-5-pro"),
        ("gemini", "gemini-2.5-flash", "gemini-native-2-5"),
    ],
)
def test_known_models_resolve_to_their_family(provider: str, model: str, key: str) -> None:
    preset = effort_preset_for(provider, model)
    assert preset is not None
    assert preset.key == key


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("openai-compatible", "my-local-model"),
        ("openai-compatible", "qwen3-max"),
        # A Claude id on the OpenAI-compatible wire is not the Messages API.
        ("openai-compatible", "claude-opus-5-5"),
        # A DeepSeek id on the Anthropic wire is not cataloged.
        ("anthropic", "deepseek-flash"),
        ("deepseek", None),
        ("deepseek", ""),
    ],
)
def test_unknown_models_stay_free_text(provider: str, model: str | None) -> None:
    assert effort_preset_for(provider, model) is None


def test_documented_values_for_the_deployment_models() -> None:
    deepseek = effort_preset_for("deepseek", "deepseek-flash")
    haiku = effort_preset_for("anthropic", "claude-haiku-5-5")
    assert deepseek is not None and haiku is not None
    assert deepseek.efforts == ("low", "high", "max")
    assert deepseek.provider_default == "high"
    assert haiku.efforts == ("low", "medium", "high", "xhigh", "max")
    assert haiku.provider_default == "medium"


def test_normalization_keeps_only_the_model_part() -> None:
    assert normalize_model_id("openai-compatible", " OpenAI/GPT-5.5 ") == "gpt-5.5"
    assert normalize_model_id("anthropic", "global.anthropic.claude-opus-5-5") == "claude-opus-5-5"


def test_omitting_the_effort_turns_thinking_off_only_on_deepseek() -> None:
    assert omit_disables_thinking("deepseek") is True
    assert omit_disables_thinking("openai-compatible") is False
    assert omit_disables_thinking("anthropic") is False


def test_catalog_integrity() -> None:
    keys = [preset.key for preset in EFFORT_PRESETS]
    assert len(keys) == len(set(keys))
    for preset in EFFORT_PRESETS:
        re.compile(preset.pattern)
        assert preset.source_url.startswith("https://")
        assert len(set(preset.efforts)) == len(preset.efforts)
        assert all(0 < len(effort) <= 32 for effort in preset.efforts)
        if preset.recommended is not None:
            assert preset.recommended in preset.efforts
        if preset.provider_default is not None and preset.efforts:
            assert preset.provider_default in preset.efforts


def test_native_gemini_presets_are_expressible_by_the_client() -> None:
    """Every native preset value maps to a thinking level or a 2.5 budget."""
    levels = {"minimal", "low", "medium", "high", "xhigh"}
    for preset in EFFORT_PRESETS:
        if preset.providers != ("gemini",):
            continue
        allowed = set(GEMINI_25_BUDGETS) if "2-5" in preset.key else levels
        assert set(preset.efforts) <= allowed, preset.key


def test_lowest_effort_is_the_first_documented_value() -> None:
    assert lowest_effort("gemini", "gemini-4-carbon") == "low"
    assert lowest_effort("gemini", "gemini-helium") == "minimal"
    assert lowest_effort("openai", "gpt-5.5") == "none"
    assert lowest_effort("openai", "my-custom-model") == ""
