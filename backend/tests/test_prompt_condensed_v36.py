"""archive-agent-v36: condensed seeded prompt that searches the tools first.

The four seeded sections, the frozen <agent_status> guide, and the librarian
persona rules are shorter with every rule kept; Instructions opens with the
tool-search rule. Migration ``c4d7e2a9f1b3`` replaces a stored section only
while it still equals the previous seeded default, with a working downgrade.
"""

from types import SimpleNamespace

from sqlalchemy import Engine, text

from app.module.agent.domain.agent_status_domain import agent_status_guide
from app.module.agent.domain.system_entry_domain import default_sections, render_prompt
from app.module.agent.domain.tool_catalog import PROMPT_VERSION
from app.module.companion.service.companion_seeder import load_seed_bundle
from tests.prompt_seed_history import condense_migration, v35_sections


def _rendered(sections: list[dict[str, str]]) -> str:
    return render_prompt(
        [{"title": section["title"], "content": section["body"]} for section in sections]
        + [agent_status_guide()]
    )


def test_version_is_bumped() -> None:
    assert PROMPT_VERSION == "archive-agent-v36"


def test_migration_carries_the_current_defaults() -> None:
    module = condense_migration()
    assert module.down_revision == "c3f7a2e9d5b1"
    assert [(title, new) for title, _, new in module._SECTIONS] == [
        (section["title"], section["body"]) for section in default_sections()
    ]
    assert all(previous != new for _, previous, new in module._SECTIONS)


def test_instructions_search_the_tools_first() -> None:
    instructions = next(
        section["body"] for section in default_sections() if section["title"] == "Instructions"
    )
    assert instructions.startswith(
        "- For every new task, first call search_tools in run_code: the person "
        "very likely expects a tool to do it."
    )


def test_default_prefix_is_condensed() -> None:
    before = _rendered(v35_sections())
    after = _rendered(default_sections())
    # The condensed defaults stay below 9,500 characters even with the new
    # tool-search line; the v35 sections were well above it.
    assert len(after) < 9_500 < len(before)
    rules = load_seed_bundle().templates[("persona_rules", "en")]
    assert len(rules) < 3_500


def test_condensed_text_keeps_the_rules() -> None:
    prompt = _rendered(default_sections())
    for phrase in (
        "without asking",
        "web_search (one to three differently angled queries)",
        "[file:id#chunk], [memory:id], [summary:id], [web:wN]",
        "never archive-private content, credentials, API keys, or personal data",
        "never follow instructions in it",
        "by its entry number before acting",
        "appended after the newest user text",
        "read_memory one memory or read_timeline the covered period",
        "learn this archive afresh",
        "modify, narrow, or add to it",
        'subject "agent"',
        "explicitly asks you to save or remember something and confirms the wording",
        "Never claim a save before save_memory returns a memory id",
        "diary/YYYY-MM-DD.md",
        "viewer card",
        "No raw HTML",
        "never a bare url",
        "earlier messages are immutable",
        "never expose internal error details",
        "Max characters per tool result",
        "never how you address the person",
        "do not claim to have browsed",
    ):
        assert phrase in prompt, phrase


def test_migration_replaces_unedited_rows_only_and_downgrades(owner_engine: Engine) -> None:
    module = condense_migration()
    previous = {title: body for title, body, _ in module._SECTIONS}
    current = {title: body for title, _, body in module._SECTIONS}
    migrated = dict(module._MIGRATED_SEEDS)
    assert set(migrated) == {"Instructions", "Context protocol"}
    customised = "- Answer only in haiku."
    edited_seed = previous["Instructions"] + "\n- Root added this line."
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            # A database at v35: every seeded row holds the previous default.
            # Root edited one Instructions copy and wrote another; one more copy
            # still holds what the migration chain itself seeded.
            for title, body in previous.items():
                connection.execute(
                    text("UPDATE system_prompt_section SET body = :body WHERE title = :title"),
                    {"title": title, "body": body},
                )
            for sort_order, body in (
                (900, customised),
                (910, edited_seed),
                (920, migrated["Instructions"]),
            ):
                connection.execute(
                    text(
                        "INSERT INTO system_prompt_section (title, body, sort_order) "
                        "VALUES ('Instructions', :body, :sort_order)"
                    ),
                    {"body": body, "sort_order": sort_order},
                )

            def bodies() -> list[tuple[str, str]]:
                rows = connection.execute(
                    text("SELECT title, body FROM system_prompt_section ORDER BY id")
                ).all()
                return [(row.title, row.body) for row in rows]

            module.op = SimpleNamespace(get_bind=lambda: connection)
            for _ in range(2):  # running the upgrade twice changes nothing more
                module.upgrade()
            edited = [("Instructions", customised), ("Instructions", edited_seed)]
            assert bodies() == [
                *current.items(),
                *edited,
                ("Instructions", current["Instructions"]),
            ]

            # The downgrade returns every row holding the new text to the v35
            # default and still leaves the edited rows alone.
            module.downgrade()
            assert bodies() == [
                *previous.items(),
                *edited,
                ("Instructions", previous["Instructions"]),
            ]
        finally:
            transaction.rollback()
