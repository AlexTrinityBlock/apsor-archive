"""The seeded Instructions offer the agent an optional diary.

The seed carries the diary line right after the agent's own memory rule, and
the seeded-prompt migration inserts it only into a row that still holds the
seeded memory rule (customised rows stay untouched), once, with a downgrade
that removes exactly that line.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

from sqlalchemy import Engine, text

from tests.prompt_seed_history import v35_sections

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/e7c2a9d4f1b6_agent_diary_instruction.py"


def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("prompt_diary_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _instructions() -> str:
    """The seeded Instructions before archive-agent-v36 condensed them."""
    return next(section["body"] for section in v35_sections() if section["title"] == "Instructions")


def test_seed_offers_the_diary_after_the_memory_rule() -> None:
    module = migration()
    instructions = _instructions()
    assert module._ANCHOR + module._DIARY in instructions
    assert instructions.count(module._DIARY) == 1
    assert "You may keep a diary" in module._DIARY  # an offer, not an order


def test_migration_inserts_once_skips_customised_rows_and_downgrades(
    owner_engine: Engine,
) -> None:
    module = migration()
    assert module.down_revision == "d4b8e2f6a9c3"
    current = _instructions()
    before = current.replace(module._DIARY, "")
    assert before != current
    customised = "- Keep answers short."
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(
                text("UPDATE system_prompt_section SET body = :body WHERE title = 'Instructions'"),
                {"body": before},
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

            for _ in range(2):  # a second upgrade adds nothing more
                connection.execute(module._INSERT_ONCE, module._params())
            assert bodies() == [current, customised]

            connection.execute(module._REMOVE, module._params())
            assert bodies() == [before, customised]
        finally:
            transaction.rollback()
