"""The offered tool definitions stay small and say only how to call a tool.

archive-tools-v41 trimmed the catalog from about 42,800 to about 25,200 JSON
characters. Every request carries it, so a budget keeps it from creeping back.
A description says when to use the tool, what its arguments mean, and which
combinations are allowed; error codes, repair hints, and the fields a result
returns are explained by the result itself when it arrives.
"""

import json
from typing import Any

import pytest

from app.infrastructure.ai.token_counting import tools_text
from app.module.agent.domain.tool_catalog import TOOLS_VERSION, tool_definitions

# The whole offered catalog, serialized as the token counter reads it.
TOOL_DEFINITIONS_MAX_CHARS = 30_000

# Error codes and result-only fields a description must never name.
RESULT_ONLY_TERMS = (
    "offset_chunk_conflict",
    "page_offset_conflict",
    "page_chunk_conflict",
    "grep_place_conflict",
    "grep_show_char_length_conflict",
    "memory_id_type_error",
    "memory_not_found",
    "legacy_ref_unmapped",
    "file_indexing",
    "life_story_read_only",
    "story_memory_read_only",
    "file_version_replaced",
    "text_edit_path_exists",
    "trash_path_is_file",
    "next_offset",
    "offset_start",
    "offset_end",
    "total_chars",
    "next_page",
    "seam",
    "spans",
    "render_note",
    "not_shown_to_user",
    'shared="read-only"',
    "mcp_result",
    "search_hint",
    'status="indexing"',
)


def _descriptions(value: Any) -> list[str]:
    """Every description string in a definition: the tool's and each argument's."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "description" and isinstance(item, str):
                found.append(item)
            else:
                found.extend(_descriptions(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_descriptions(item))
    return found


@pytest.mark.parametrize("companion", [False, True])
def test_the_offered_tool_definitions_stay_within_the_budget(companion: bool) -> None:
    assert TOOLS_VERSION == "archive-tools-v41"
    size = len(tools_text(tool_definitions(companion=companion)))
    assert size < TOOL_DEFINITIONS_MAX_CHARS, size


@pytest.mark.parametrize("companion", [False, True])
def test_descriptions_name_no_error_code_or_result_field(companion: bool) -> None:
    for definition in tool_definitions(companion=companion):
        name = definition["function"]["name"]
        for text in _descriptions(definition):
            for term in RESULT_ONLY_TERMS:
                assert term not in text, f"{name}: {term!r} in {text!r}"


def test_the_definitions_are_static_and_deterministic() -> None:
    first = json.dumps(tool_definitions(companion=True), sort_keys=True)
    second = json.dumps(tool_definitions(companion=True), sort_keys=True)
    assert first == second
