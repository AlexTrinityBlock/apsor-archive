"""archive-agent-v31: tool descriptions are the single source of truth.

The seeded prompt sections keep behavioural guidance only; how to call a tool
(argument names, argument JSON, retired tools) lives in the frozen tool
descriptions. Covers the seed text, that every removed mechanic is still
carried by a tool description, the version gating (prompt bumped, tools not),
the seeded-prompt migration (exact-text only, customised rows untouched, a
working downgrade), and that a conversation frozen earlier keeps its bytes.
"""

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.domain.system_entry_domain import build_system_data, default_sections
from app.module.agent.domain.tool_catalog import (
    PROMPT_VERSION,
    TOOL_SPECS,
    TOOLS_VERSION,
    tool_definitions,
)
from app.module.agent.test.fake_chat_generator import FakeChatGenerator
from tests.prompt_seed_history import v35_sections

BACKEND = Path(__file__).resolve().parents[1]
CONVERSATIONS = "/api/v1/agent/conversations"
MIGRATION = "alembic/versions/a6c2e8f4d1b7_prompt_defers_to_tool_descriptions.py"

RETIRED_TOOLS = (*tuple(spec.name for spec in TOOL_SPECS if spec.retired), "view_image")
# Argument names that only a tool description may explain.
ARGUMENT_NAMES = (
    "objective",
    "supersedes",
    "show_user_file",
    "show_user_memory",
    "read_image",
    "grep",
    "chunk_range",
    "message_range",
    "message_id",
    "file_id",
    "resource_type",
)


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("prompt_v31_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed_at_v30() -> dict[str, str]:
    """Return the seeded section bodies as they stood at archive-agent-v30."""
    bodies = {section["title"]: section["body"] for section in v35_sections()}
    for title, old, new in migration()._REPLACEMENTS:
        bodies[title] = bodies[title].replace(new, old)
    return bodies


def _all_seed_text() -> str:
    return "\n".join(section["body"] for section in default_sections())


def test_versions() -> None:
    assert PROMPT_VERSION == "archive-agent-v36"
    # TOOLS_VERSION moved on to archive-tools-v37 (MCP tools, trash, one MCP tool, SVG read_image);
    # no prompt change.
    assert TOOLS_VERSION == "archive-tools-v48"


def test_seed_names_no_retired_tool_and_no_argument() -> None:
    seed = _all_seed_text()
    for name in RETIRED_TOOLS:
        assert name not in seed, name
    for name in ARGUMENT_NAMES:
        assert re.search(rf"\b{name}\b", seed) is None, name
    # No argument JSON in the examples.
    assert "<tool_call " not in seed and '{"' not in seed


def test_seed_keeps_the_behaviour() -> None:
    instructions = next(
        section["body"] for section in default_sections() if section["title"] == "Instructions"
    )
    # archive-agent-v36 condensed the wording; the behaviour stays.
    assert "first read around it (neighbouring chunks or messages)" in instructions
    assert "just before or after the first hit" in instructions
    assert "- Be curious:" in instructions
    assert "viewer card" in instructions
    assert "look at the picture itself" in instructions
    assert "the latest verbatim" in instructions
    assert "ids like w3" in instructions


def test_tool_descriptions_carry_the_removed_mechanics() -> None:
    tools = {item["function"]["name"]: item["function"] for item in tool_definitions()}
    assert not set(RETIRED_TOOLS) & set(tools)
    read_file = json.dumps(tools["read_file"])
    for needle in ("show_user_file", "read_image", "grep", "offset", "show_char_length"):
        assert needle in read_file, needle
    read_memory = json.dumps(tools["read_memory"])
    assert "show_user_memory" in read_memory
    history = json.dumps(tools["history_message"])
    for needle in ("grep", "message_id", "message_range", "read_file grep"):
        assert needle in history, needle
    # The grep term rules are stated once, on read_file's grep.
    assert "OR'd" in read_file
    save = json.dumps(tools["save_memory"])
    assert "supersedes" in save and "omit content" in save
    search = json.dumps(tools["web_search"])
    assert "objective" in search and "what should rank first" in search


def test_migration_maps_the_v30_seed_onto_the_v31_seed_and_back() -> None:
    module = migration()
    old = seed_at_v30()
    current = {section["title"]: section["body"] for section in v35_sections()}
    upgraded = dict(old)
    for title, before, after in module._REPLACEMENTS:
        assert old[title].count(before) == 1, before
        upgraded[title] = upgraded[title].replace(before, after)
    assert upgraded == current
    assert old != current
    assert "show_user_file=true" in old["Instructions"]
    assert module.down_revision == "d9b4f7a2c6e1"


def test_migration_rewrites_exact_text_only_and_downgrades(owner_engine: Engine) -> None:
    module = migration()
    old = seed_at_v30()
    current = {section["title"]: section["body"] for section in v35_sections()}
    customised = "- Use tools. Pass show_user_file=true to read_file, my way."
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            for title, body in old.items():
                connection.execute(
                    text("UPDATE system_prompt_section SET body = :body WHERE title = :title"),
                    {"title": title, "body": body},
                )
            connection.execute(
                text(
                    "INSERT INTO system_prompt_section (title, body, sort_order) "
                    "VALUES ('Instructions', :body, 900)"
                ),
                {"body": customised},
            )

            def bodies() -> list[tuple[str, str]]:
                rows = connection.execute(
                    text("SELECT title, body FROM system_prompt_section ORDER BY id")
                ).all()
                return [(row.title, row.body) for row in rows]

            for _ in range(2):  # running the upgrade twice changes nothing more
                for title, before, after in module._REPLACEMENTS:
                    connection.execute(
                        module._SECTION_REPLACE_ONCE,
                        {"title": title, "from_text": before, "to_text": after},
                    )
            upgraded = bodies()
            assert upgraded[:-1] == [(title, current[title]) for title, _ in upgraded[:-1]]
            assert upgraded[-1] == ("Instructions", customised)

            for title, before, after in module._REPLACEMENTS:
                connection.execute(
                    module._SECTION_REPLACE_ONCE,
                    {"title": title, "from_text": after, "to_text": before},
                )
            downgraded = bodies()
            assert downgraded[:-1] == [(title, old[title]) for title, _ in downgraded[:-1]]
            assert downgraded[-1] == ("Instructions", customised)
        finally:
            transaction.rollback()


def test_new_conversation_freezes_v31_and_an_old_one_keeps_its_bytes(
    client: TestClient,
) -> None:
    client.app.state.agent_chat_generator = FakeChatGenerator([])
    created = client.post(CONVERSATIONS, json={"title": "Frozen"})
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    detail = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    system = next(entry for entry in detail["entries"] if entry["kind"] == "pi.system")
    assert system["data"]["prompt_version"] == "archive-agent-v36"
    prompt = system["model"][0]["content"]
    assert "show_user_file=true" not in prompt and "chunk_range (for example" not in prompt

    # Editing the rows afterwards never changes the frozen entry.
    sections = client.get("/api/v1/agent/settings/system-prompt").json()["resources"]
    instructions = next(item for item in sections if item["title"] == "Instructions")
    updated = client.put(
        f"/api/v1/agent/settings/system-prompt/{instructions['id']}",
        json={"title": "Instructions", "body": seed_at_v30()["Instructions"]},
    )
    assert updated.status_code == 200, updated.text
    again = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    frozen = next(entry for entry in again["entries"] if entry["kind"] == "pi.system")
    assert frozen["model"] == system["model"]
    assert frozen["data"]["sections"] == system["data"]["sections"]


def test_system_data_uses_the_bumped_version() -> None:
    data = build_system_data(provider="deepseek", model="m")
    assert data["prompt_version"] == PROMPT_VERSION
    assert data["tools_version"] == TOOLS_VERSION
