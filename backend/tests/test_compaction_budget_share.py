"""One compaction budget, a latest-request share, and truncation markers.

Root sets the total character budget of one compaction entry and the percent
of it kept verbatim for the latest user request; the earlier-request log and
the summary split the remainder one third to two thirds. A clipped request, earlier or latest,
is marked ``truncated="true"`` next to the entry id that holds the full text,
and the seeded prompt tells the model to read that original when the clipped
meaning is unclear. Offline: pure domain tests, one API round trip, and the
migration's data mapping inside a rolled-back transaction.
"""

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.domain.agent_domain import (
    COMPACTION_BUDGET_CHARS,
    COMPACTION_LAST_USER_PERCENT,
    KIND_USER,
    MAX_COMPACTION_LAST_USER_CHARS,
    MAX_COMPACTION_REQUESTS_CHARS,
    MAX_COMPACTION_SUMMARY_CHARS,
    TranscriptEntry,
    split_compaction_budget,
)
from app.module.agent.domain.compaction_domain import build_compaction_draft
from app.module.agent.domain.system_entry_domain import default_sections
from app.module.agent.domain.tool_catalog import PROMPT_VERSION
from app.module.agent.domain.xml_domain import TRUNCATION_MARKER
from tests.prompt_seed_history import v35_sections

BACKEND = Path(__file__).resolve().parents[1]
BUDGET_MIGRATION = "alembic/versions/b7d3f9a2c5e8_compaction_budget_share.py"
PROMPT_MIGRATION = "alembic/versions/a6c2e8f4d1b7_prompt_defers_to_tool_descriptions.py"
TRUNCATED_RULE = (
    "When a quoted request is marked truncated and its meaning is unclear, read "
    "the full original message from the conversation history by its entry number "
    "before acting."
)


def _load(path: str, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, BACKEND / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _user(entry_id: int, body: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": body},),
    )


def _content(entries: list[TranscriptEntry], **kwargs: Any) -> str:
    draft = build_compaction_draft(entries, reason="manual", auto=False, **kwargs)
    content = draft.messages[0]["content"]
    assert isinstance(content, str)
    return content


def _caps(config: AgentRuntimeConfig) -> dict[str, int]:
    return {
        "max_summary_chars": config.max_compaction_summary_chars,
        "max_last_user_chars": config.max_compaction_last_user_chars,
        "max_requests_chars": config.max_compaction_requests_chars,
    }


def test_defaults_keep_ten_thousand_characters_of_the_latest_request() -> None:
    assert (COMPACTION_BUDGET_CHARS, COMPACTION_LAST_USER_PERCENT) == (25_000, 40)
    assert split_compaction_budget(25_000, 40) == (10_000, 5_000, 10_000)
    assert MAX_COMPACTION_LAST_USER_CHARS == 10_000
    assert MAX_COMPACTION_REQUESTS_CHARS == 5_000
    assert MAX_COMPACTION_SUMMARY_CHARS == 10_000
    config = AgentRuntimeConfig()
    assert config.max_compaction_last_user_chars == 10_000
    assert config.max_compaction_requests_chars == 5_000
    assert config.max_compaction_summary_chars == 10_000


@pytest.mark.parametrize(
    ("budget", "percent", "expected"),
    [
        (8_000, 10, (800, 2_400, 4_800)),
        (8_000, 70, (5_600, 800, 1_600)),
        (30_000, 55, (16_500, 4_500, 9_000)),
        (40_000, 70, (28_000, 4_000, 8_000)),
        (33_333, 33, (10_999, 7_444, 14_890)),
        (9_001, 50, (4_500, 1_500, 3_001)),
    ],
)
def test_slider_values_split_the_whole_budget(
    budget: int, percent: int, expected: tuple[int, int, int]
) -> None:
    caps = split_compaction_budget(budget, percent)
    assert caps == expected
    assert sum(caps) == budget
    config = AgentRuntimeConfig(
        compaction_budget_chars=budget, compaction_last_user_percent=percent
    )
    assert (
        config.max_compaction_last_user_chars,
        config.max_compaction_requests_chars,
        config.max_compaction_summary_chars,
    ) == expected


def test_the_share_sets_how_much_of_the_latest_request_survives() -> None:
    request = "start " + "x" * 30_000
    wide = AgentRuntimeConfig(compaction_budget_chars=30_000, compaction_last_user_percent=55)
    narrow = AgentRuntimeConfig(compaction_budget_chars=10_000, compaction_last_user_percent=20)
    for config, kept in ((wide, 16_500), (narrow, 2_000)):
        element = parse(_content([_user(1, request)], **_caps(config))).find("last_user_input")
        assert element is not None
        assert len(element.text or "") == kept
        assert (element.text or "").endswith(TRUNCATION_MARKER)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("compaction_budget_chars", 7_999),
        ("compaction_budget_chars", 40_001),
        ("compaction_last_user_percent", 9),
        ("compaction_last_user_percent", 71),
    ],
)
def test_runtime_config_rejects_out_of_range_budget(field: str, value: int) -> None:
    with pytest.raises(ValueError, match=field):
        AgentRuntimeConfig(**{field: value})


def test_settings_api_validates_and_stores_the_budget(client: TestClient) -> None:
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    assert defaults["compaction_budget_chars"] == 25_000
    assert defaults["compaction_last_user_percent"] == 40
    assert "max_compaction_last_user_chars" not in defaults
    assert "max_compaction_summary_chars" not in defaults
    for field, value in (
        ("compaction_budget_chars", 7_999),
        ("compaction_budget_chars", 40_001),
        ("compaction_last_user_percent", 9),
        ("compaction_last_user_percent", 71),
        ("compaction_last_user_percent", 40.5),
    ):
        response = client.put("/api/v1/agent/settings", json={**defaults, field: value})
        assert response.status_code == 400, (field, value)
        body = response.json()
        assert body["error"] == "invalid_request"
        assert field in body["detail"]
    stored = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_budget_chars": 40_000, "compaction_last_user_percent": 70},
    )
    assert stored.status_code == 200, stored.text
    config = stored.json()["config"]
    assert (config["compaction_budget_chars"], config["compaction_last_user_percent"]) == (
        40_000,
        70,
    )


def test_a_clipped_latest_request_is_marked_with_its_entry_id() -> None:
    clipped = parse(_content([_user(7, "a" * 600)], max_last_user_chars=500))
    element = clipped.find("last_user_input")
    assert element is not None
    assert element.get("truncated") == "true"
    assert element.get("entry_id") == "7"
    whole = parse(_content([_user(7, "a" * 500)], max_last_user_chars=500))
    element = whole.find("last_user_input")
    assert element is not None
    assert element.get("truncated") is None
    assert element.text == "a" * 500


def test_a_clipped_earlier_request_is_marked_and_a_short_one_is_not() -> None:
    entries = [_user(3, "short ask"), _user(5, "long " + "y" * 600), _user(9, "latest")]
    root = parse(_content(entries))
    block = root.find("user_requests")
    assert block is not None
    items = block.findall("request")
    assert [item.get("entry_id") for item in items] == ["3", "5"]
    assert items[0].get("truncated") is None
    assert items[1].get("truncated") == "true"
    assert (items[1].text or "").endswith("…")


def test_folded_requests_name_their_entry_span() -> None:
    many = [_user(index, f"Request {index:03d} " + "z" * 400) for index in range(1, 201)]
    root = parse(_content(many, max_requests_chars=2_000))
    block = root.find("user_requests")
    assert block is not None
    omitted = block.find("omitted_requests")
    assert omitted is not None
    kept_ids = [int(item.get("entry_id", "0")) for item in block.findall("request")]
    first, last = int(omitted.get("first_entry_id", "0")), int(omitted.get("last_entry_id", "0"))
    assert first == 2 and kept_ids[0] == 1
    assert last == kept_ids[1] - 1
    assert int(omitted.get("count", "0")) == last - first + 1
    assert len(block.findall("request")) + int(omitted.get("count", "0")) == 199


def test_compaction_marks_a_clipped_latest_request() -> None:
    draft = build_compaction_draft(
        [_user(1, "goal"), _user(2, "z" * 5_000)],
        reason="auto_context_threshold",
        auto=True,
        max_last_user_chars=600,
    )
    element = parse(draft.messages[0]["content"]).find("last_user_input")
    assert element is not None
    assert element.get("truncated") == "true"
    assert element.get("entry_id") == "2"


def test_prompt_tells_the_model_to_read_a_truncated_original() -> None:
    assert PROMPT_VERSION == "archive-agent-v36"
    # archive-agent-v36 condensed the line; the seed before it carried it verbatim.
    previous = next(
        section["body"] for section in v35_sections() if section["title"] == "Instructions"
    )
    assert TRUNCATED_RULE in previous
    instructions = next(
        section["body"] for section in default_sections() if section["title"] == "Instructions"
    )
    assert (
        "If a quoted request is marked truncated and unclear, read the original from the "
        "conversation history by its entry number before acting." in instructions
    )
    replacements = _load(PROMPT_MIGRATION, "prompt_v31_rule")._REPLACEMENTS
    assert any(TRUNCATED_RULE in new for _title, _old, new in replacements)


def test_budget_migration_maps_custom_caps_and_back(owner_engine: Engine) -> None:
    module = _load(BUDGET_MIGRATION, "budget_share_migration")
    assert module.down_revision == "a6c2e8f4d1b7"
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            context = MigrationContext.configure(connection)
            with Operations.context(context):
                connection.execute(text("DELETE FROM agent_config"))
                connection.execute(
                    text(
                        "INSERT INTO agent_config (id, compaction_budget_chars, "
                        "compaction_last_user_percent) VALUES (1, 30000, 55)"
                    )
                )
                module.downgrade()
                row = connection.execute(
                    text(
                        "SELECT max_compaction_summary_chars, max_compaction_last_user_chars "
                        "FROM agent_config"
                    )
                ).one()
                assert tuple(row) == (9_000, 10_000)  # 16,500 clamped to the old 10,000

                connection.execute(
                    text(
                        "UPDATE agent_config SET max_compaction_summary_chars = 5000, "
                        "max_compaction_last_user_chars = 3000"
                    )
                )
                module.upgrade()
                row = connection.execute(
                    text(
                        "SELECT compaction_budget_chars, compaction_last_user_percent "
                        "FROM agent_config"
                    )
                ).one()
                assert tuple(row) == (11_000, 27)

                module.downgrade()
                connection.execute(
                    text(
                        "UPDATE agent_config SET max_compaction_summary_chars = 6000, "
                        "max_compaction_last_user_chars = 4000"
                    )
                )
                module.upgrade()
                row = connection.execute(
                    text(
                        "SELECT compaction_budget_chars, compaction_last_user_percent "
                        "FROM agent_config"
                    )
                ).one()
                assert tuple(row) == (25_000, 40)  # the former defaults take the new ones
        finally:
            transaction.rollback()
