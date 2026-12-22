"""The tool definitions stay small and say only how to call a tool.

archive-tools-v41 trimmed the catalog from about 42,800 to about 25,200 JSON
characters. Every request carries only ``run_code``, which has its own small
budget; the catalog itself is what a program reads through get_tools and what
search_tools ranks, so a budget keeps it from creeping back.
A description says when to use the tool, what its arguments mean, and which
combinations are allowed; error codes, repair hints, and the fields a result
returns are explained by the result itself when it arrives.
"""

import json
import re
from typing import Any

import pytest

from app.infrastructure.ai.token_counting import tools_text
from app.module.agent.domain.run_code_domain import CodeLimits, run_code_definition
from app.module.agent.domain.tool_catalog import TOOLS_VERSION, tool_definitions
from app.module.agent.domain.tool_search_domain import SEARCH_TOOLS_LIMIT_MAX

# The whole searchable catalog, serialized as the token counter reads it.
# archive-tools-v44 added the ten Gmail and Calendar tools (about 6,900
# characters), so the budget rose from 30,000; archive-tools-v45 added
# manage_schedule (about 2,700 characters), so it rose again from 36,000;
# archive-tools-v47 added the six Google Contacts tools (about 3,600
# characters), so it rose from 38,500. archive-tools-v49 condensed the
# descriptions and dropped the arguments models' docstrings from the schemas
# (about 41,600 to 38,400 characters), so it fell back to 40,000.
TOOL_DEFINITIONS_MAX_CHARS = 40_000
# run_code, the one tool every request carries (about 1,600 characters).
RUN_CODE_DEFINITION_MAX_CHARS = 2_500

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
    "has_more",
    "memory_chars",
    "read_pages",
    'indexed="',
    'verbatim="true"',
    "move_extension_change",
    "declined_by_user",
    "invalid_tool_arguments",
    "input_schema",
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
def test_the_tool_definitions_stay_within_the_budget(companion: bool) -> None:
    assert TOOLS_VERSION == "archive-tools-v49"
    size = len(tools_text(tool_definitions(companion=companion)))
    assert size < TOOL_DEFINITIONS_MAX_CHARS, size


def test_the_one_tool_every_request_carries_stays_within_its_budget() -> None:
    definition = run_code_definition(CodeLimits(), SEARCH_TOOLS_LIMIT_MAX)
    size = len(tools_text([definition]))
    assert size < RUN_CODE_DEFINITION_MAX_CHARS, size
    for text in _descriptions(definition):
        for term in RESULT_ONLY_TERMS:
            assert term not in text, term
        assert "code_" not in text and "_error" not in text


@pytest.mark.parametrize("companion", [False, True])
def test_descriptions_name_no_error_code_or_result_field(companion: bool) -> None:
    for definition in tool_definitions(companion=companion):
        name = definition["function"]["name"]
        for text in _descriptions(definition):
            for term in RESULT_ONLY_TERMS:
                assert term not in text, f"{name}: {term!r} in {text!r}"


# snake_case words a description may use that are neither a tool, an argument,
# nor an enum value of the catalog. Keep it empty unless a word is truly needed.
SNAKE_CASE_ALLOWLIST: frozenset[str] = frozenset()
SNAKE_CASE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
# An XML tag (<search_note, </file>) or an attribute (page="N") in a
# description describes a result; ``file:<id>`` is how ids are written.
MARKUP = re.compile(r"</?[A-Za-z_][\w-]*|\b[A-Za-z_][\w-]*=\"")


def _catalog_vocabulary(definitions: list[dict[str, Any]]) -> set[str]:
    """Tool names, every argument name at any depth, and every enum value."""
    words: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            properties = value.get("properties")
            if isinstance(properties, dict):
                words.update(properties)
            for item in value.get("enum", []):
                if isinstance(item, str):
                    words.add(item)
            for key, item in value.items():
                if key != "description":
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for definition in definitions:
        words.add(definition["function"]["name"])
        walk(definition["function"]["parameters"])
    return words


@pytest.mark.parametrize("companion", [False, True])
def test_descriptions_use_only_catalog_words_and_no_markup(companion: bool) -> None:
    """A structural form of the owner rule: no result vocabulary at all.

    Every snake_case word in a description (tool or argument) must be a tool
    name, an argument name, or an enum value of the offered catalog, so a
    result field (has_more, memory_chars, read_pages), an error code
    (invalid_tool_arguments, declined_by_user), or a refusal code
    (move_extension_change) cannot slip in under a new name.
    """
    definitions = tool_definitions(companion=companion)
    vocabulary = _catalog_vocabulary(definitions) | SNAKE_CASE_ALLOWLIST
    for definition in definitions:
        name = definition["function"]["name"]
        for text in _descriptions(definition):
            unknown = set(SNAKE_CASE.findall(text)) - vocabulary
            assert not unknown, f"{name}: {sorted(unknown)} in {text!r}"
            markup = MARKUP.findall(text.replace("file:<id>", ""))
            assert not markup, f"{name}: {markup} in {text!r}"


def test_the_structural_check_catches_result_vocabulary() -> None:
    vocabulary = _catalog_vocabulary(tool_definitions(companion=True))
    for word in ("has_more", "memory_chars", "read_pages", "move_extension_change"):
        assert word not in vocabulary
        assert SNAKE_CASE.findall(f"see {word} here") == [word]
    for text in ('indexed="false"', 'verbatim="true"', "a <search_note> ends it"):
        assert MARKUP.findall(text), text
    assert not MARKUP.findall("as in file:<id>".replace("file:<id>", ""))


def test_the_definitions_are_static_and_deterministic() -> None:
    first = json.dumps(tool_definitions(companion=True), sort_keys=True)
    second = json.dumps(tool_definitions(companion=True), sort_keys=True)
    assert first == second
