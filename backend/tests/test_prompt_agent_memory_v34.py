"""archive-agent-v34: the agent saves its own memory without asking.

The seeded Instructions line about save_memory splits by subject, the companion
persona rules say the approval rule covers only the person's archive, and the
seeded-prompt migration rewrites the exact old line only (customised rows stay
untouched) with a working downgrade.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

from sqlalchemy import Engine, text

from app.module.agent.domain.tool_catalog import PROMPT_VERSION
from app.module.companion.service.companion_seeder import load_seed_bundle
from tests.prompt_seed_history import v35_sections

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/d8f3b6a1c4e7_agent_memory_without_asking.py"


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("prompt_v34_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _instructions() -> str:
    """The seeded Instructions before archive-agent-v36 condensed them."""
    return next(section["body"] for section in v35_sections() if section["title"] == "Instructions")


def test_version_is_bumped() -> None:
    assert PROMPT_VERSION == "archive-agent-v36"


def test_seed_lets_the_agent_save_its_own_memory_without_asking() -> None:
    instructions = _instructions()
    module = migration()
    assert module._NEW in instructions
    assert module._OLD not in instructions
    assert 'subject "agent"' in instructions
    assert "needs no permission or approval, so never ask" in instructions
    # The person's archive keeps its approval rule.
    assert 'subject "user"' in instructions
    assert "explicitly asks you to save or remember something" in instructions


def test_persona_rules_scope_the_approval_rule_to_the_person() -> None:
    rules = load_seed_bundle().templates[("persona_rules", "en")]
    assert 'save it to your own memory at once with save_memory and subject "agent"' in rules
    assert "never needs permission or approval" in rules
    assert 'applies only to the person\'s archive (subject "user")' in rules
    assert 'still pass subject "agent"' in rules


def test_migration_rewrites_exact_text_only_and_downgrades(owner_engine: Engine) -> None:
    module = migration()
    assert module.down_revision == "c5e9a3f7d1b4"
    current = _instructions()
    old = current.replace(module._NEW, module._OLD)
    assert old != current
    customised = "- Save memories only when I say so."
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(
                text("UPDATE system_prompt_section SET body = :body WHERE title = 'Instructions'"),
                {"body": old},
            )
            connection.execute(
                text(
                    "INSERT INTO system_prompt_section (title, body, sort_order) "
                    "VALUES ('Instructions', :body, 900)"
                ),
                {"body": customised},
            )

            def bodies() -> list[str]:
                rows = connection.execute(
                    text(
                        "SELECT body FROM system_prompt_section "
                        "WHERE title = 'Instructions' ORDER BY id"
                    )
                ).all()
                return [row.body for row in rows]

            params = {"title": module._TITLE, "from_text": module._OLD, "to_text": module._NEW}
            for _ in range(2):  # running the upgrade twice changes nothing more
                connection.execute(module._SECTION_REPLACE_ONCE, params)
            assert bodies() == [current, customised]

            connection.execute(
                module._SECTION_REPLACE_ONCE,
                {"title": module._TITLE, "from_text": module._NEW, "to_text": module._OLD},
            )
            assert bodies() == [old, customised]
        finally:
            transaction.rollback()
