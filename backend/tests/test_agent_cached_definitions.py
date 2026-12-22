"""Cached tool schemas and the regex CJK count change no byte the provider sees.

The frozen system entry and the tool definitions are the KV-cache prefix of
every conversation, so the per-process caches must produce exactly what a
fresh build produces, and every caller must get its own copy.
"""

import json
import random
from datetime import UTC, datetime
from typing import Any

import pytest

from app.module.agent.domain import compaction_domain, tool_catalog
from app.module.agent.domain.companion_persona_domain import CompanionPersona
from app.module.agent.domain.system_entry_domain import build_system_data, build_system_model
from app.module.agent.domain.system_prompt_domain import SystemPromptSection
from app.module.agent.domain.tool_catalog import (
    TOOL_SPECS,
    _clean_schema,
    _inline_refs,
    tool_definitions,
)
from app.module.agent.domain.tool_catalog import (
    tool_catalog as public_tool_catalog,
)
from app.module.agent.domain.user_profile_domain import UserProfile, UserProfileCard


def _uncached_parameters(spec: tool_catalog.ToolSpec, *, companion: bool) -> dict[str, Any]:
    """The schema exactly as it was built before the cache existed."""
    model = spec.args_model
    if not companion and spec.plain_args_model is not None:
        model = spec.plain_args_model
    schema = _inline_refs(_clean_schema(model.model_json_schema()))
    # archive-tools-v49: the arguments model's docstring is not sent.
    schema.pop("description", None)
    if spec.required_fields:
        required = list(schema.get("required", []))
        for field_name in spec.required_fields:
            if field_name not in required:
                required.append(field_name)
        schema["required"] = required
    return schema


def _uncached_definitions(*, companion: bool) -> list[dict[str, Any]]:
    definitions: list[dict[str, Any]] = []
    for spec in TOOL_SPECS:
        if spec.retired:
            continue
        description = spec.description
        if not companion and spec.plain_description is not None:
            description = spec.plain_description
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": description,
                    "parameters": _uncached_parameters(spec, companion=companion),
                },
            }
        )
    return definitions


def _clear_caches() -> None:
    tool_catalog._parameters_schema.cache_clear()
    tool_catalog._tool_definitions_json.cache_clear()


def _bytes(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


@pytest.mark.parametrize("companion", [False, True])
def test_cached_tool_definitions_are_byte_identical_to_a_fresh_build(companion: bool) -> None:
    _clear_caches()
    cold = tool_definitions(companion=companion)
    warm = tool_definitions(companion=companion)
    fresh = _uncached_definitions(companion=companion)
    assert cold == fresh
    assert warm == fresh
    assert _bytes(cold) == _bytes(fresh)
    assert _bytes(warm) == _bytes(fresh)


def test_every_caller_gets_its_own_copy() -> None:
    first = tool_definitions(companion=True)
    first[0]["function"]["parameters"]["mutated"] = True
    first[0]["function"]["description"] = "changed"
    second = tool_definitions(companion=True)
    assert "mutated" not in second[0]["function"]["parameters"]
    assert second == _uncached_definitions(companion=True)

    spec = next(spec for spec in TOOL_SPECS if not spec.retired)
    parameters = spec.parameters()
    parameters["required"] = ["mutated"]
    assert spec.parameters() == _uncached_parameters(spec, companion=True)


def test_public_catalog_matches_a_fresh_build() -> None:
    _clear_caches()
    catalog = public_tool_catalog()
    for entry, spec in zip(catalog, [s for s in TOOL_SPECS if not s.retired], strict=True):
        assert _bytes(entry["parameters"]) == _bytes(_uncached_parameters(spec, companion=True))


@pytest.mark.parametrize("with_companion", [False, True])
def test_frozen_system_entry_is_byte_identical_cold_and_warm(with_companion: bool) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    sections = [
        SystemPromptSection(
            id=1,
            title="Role",
            body="You are the archive.",
            sort_order=1,
            created_at=now,
            updated_at=now,
        ),
        SystemPromptSection(
            id=2, title="Rules", body="Cite sources.", sort_order=2, created_at=now, updated_at=now
        ),
    ]
    profile = UserProfile(
        display_name="Ada",
        cards=(UserProfileCard(title="Work", content="Engineer"),),
    )
    companion = (
        CompanionPersona(ref="preset:vellum", name="Vellum", locale="en", content="V.")
        if with_companion
        else None
    )

    def build() -> tuple[str, str]:
        data = build_system_data(
            provider="deepseek",
            model="deepseek-flash",
            sections=sections,
            user_profile=profile,
            companion=companion,
        )
        return _bytes(data), _bytes(build_system_model(data))

    _clear_caches()
    cold = build()
    warm = build()
    assert cold == warm
    data = json.loads(cold[0])
    assert _bytes(data["tools"]) == _bytes(_uncached_definitions(companion=with_companion))


def _reference_cjk_count(value: str) -> int:
    """The per-character count the regex replaced."""
    return sum(
        1
        for character in value
        if ord(character) >= 0x1100
        and any(start <= ord(character) <= end for start, end in compaction_domain._CJK_CODE_RANGES)
    )


def test_regex_cjk_count_matches_the_per_character_reference() -> None:
    edges = [
        code
        for start, end in compaction_domain._CJK_CODE_RANGES
        for code in (start - 1, start, end, end + 1)
    ]
    rng = random.Random(7)
    alphabet = [chr(code) for code in edges] + list('ab{}":,- 中文かな한글ｱ１') + ["\U00020000"]
    samples = ["", "plain ascii", "中文 and English", "".join(chr(code) for code in edges)]
    samples += [
        "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 400))) for _ in range(200)
    ]
    for sample in samples:
        regex = sum(len(run) for run in compaction_domain._CJK_RUN_PATTERN.findall(sample))
        assert regex == _reference_cjk_count(sample), sample
        expected = _reference_cjk_count(sample)
        if expected == 0:
            estimate = -(-len(sample) // 4)
            assert compaction_domain._cjk_aware_token_estimate(sample, 4.0) == estimate
