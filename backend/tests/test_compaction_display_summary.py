"""A long model summary: soft display target, full summary kept whole in parts.

The summariser is asked to fit the display-summary target
(``compaction_display_summary_chars``, default 15,000). A longer answer is never
cut from the tail: the whole text is stored as ``pi.full-summary`` parts in the
same conversation history (each part names its compaction, its position, and
the parts around it), and the compaction shows a display summary that keeps
the protected sections whole and points to the part holding the rest. A
summary within the target is shown unchanged and is indexed once. Offline:
pure domain tests, a fake summariser, fake chat generators, and the migration
inside a rolled-back transaction.
"""

import importlib.util
import re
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
    COMPACTION_DISPLAY_SUMMARY_CHARS,
    KIND_COMPACTION,
    KIND_FULL_SUMMARY,
    KIND_USER,
    TranscriptEntry,
    full_summary_max_chars,
    full_summary_part_chars,
)
from app.module.agent.domain.history_domain import entry_index_text, summary_labels
from app.module.agent.domain.summary_parts_domain import (
    build_model_compaction_draft,
    display_summary,
    full_summary_part_bodies,
    full_summary_part_text,
)
from app.module.agent.test.fake_chat_generator import FakeChatGenerator
from tests.test_agent_history import index_all
from tests.test_compaction_history import (
    _compact,
    _conversation,
    _history_chunks,
    _tool_result,
    _turn,
)

BACKEND = Path(__file__).resolve().parents[1]
MIGRATION = "alembic/versions/d5e1a7c3f9b2_compaction_display_summary.py"
PROTECTED = (
    "## Goal and completion criteria\n"
    "- Find every 2019 receipt; done when each has date and amount. Status: in progress\n"
    "## Decisions and constraints\n- Only scanned files count\n"
)
TAIL = (
    "## Open questions\n- Which store issued receipt 7?\n"
    "## Next steps\n1. read_file 12 chunk 3\n2. ask the user about store 7\n"
)


def _summary(results: int, dead_ends: int = 2) -> str:
    progress = "\n".join(
        f"- Result {index}: receipt {index} is {index * 3} EUR [file:{index}#2] "
        f"[history:{100 + index}]"
        for index in range(results)
    )
    dead = "\n".join(f"- timeline {2000 + index} returned nothing" for index in range(dead_ends))
    return (
        f"{PROTECTED}## Progress and results\n{progress}\n## Dead ends\n{dead}\n{TAIL}"
    )


def _user(entry_id: int, body: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id, kind=KIND_USER, messages=({"role": "user", "content": body},)
    )


def _draft(full: str, display_chars: int) -> Any:
    return build_model_compaction_draft(
        [_user(1, "first ask"), _user(2, "latest ask")],
        reason="manual",
        auto=False,
        full_summary=full,
        display_chars=display_chars,
        part_chars=full_summary_part_chars(display_chars),
        max_last_user_chars=10_000,
        max_requests_chars=5_000,
        source_entry_ids=[1, 2],
        summary_meta={"summary_source": "auxiliary_model", "summary_model": "fake"},
        prev_summary_id=None,
    )


def _shown(draft: Any) -> str:
    root = parse(draft.messages[0]["content"])
    summary = root.find("summary")
    assert summary is not None
    return summary.text or ""


# --- settings ---------------------------------------------------------------------------


def test_the_display_target_is_its_own_bounded_setting(client: TestClient) -> None:
    assert COMPACTION_DISPLAY_SUMMARY_CHARS == 15_000
    assert AgentRuntimeConfig().compaction_display_summary_chars == 15_000
    # The ceiling is four times the target, never more than 60,000.
    assert full_summary_max_chars(2_000) == 8_000
    assert full_summary_max_chars(15_000) == 60_000
    assert full_summary_max_chars(40_000) == 60_000
    for value in (1_999, 40_001):
        with pytest.raises(ValueError, match="compaction_display_summary_chars"):
            AgentRuntimeConfig(compaction_display_summary_chars=value)
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    assert defaults["compaction_display_summary_chars"] == 15_000
    # The mechanical budget keeps its meaning and defaults.
    assert (defaults["compaction_budget_chars"], defaults["compaction_last_user_percent"]) == (
        25_000,
        40,
    )
    for value in (1_999, 40_001):
        response = client.put(
            "/api/v1/agent/settings",
            json={**defaults, "compaction_display_summary_chars": value},
        )
        assert response.status_code == 400, value
        assert "compaction_display_summary_chars" in response.json()["detail"]
    stored = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_display_summary_chars": 4_000},
    )
    assert stored.status_code == 200, stored.text
    assert stored.json()["config"]["compaction_display_summary_chars"] == 4_000


def test_migration_adds_the_target_and_downgrades(owner_engine: Engine) -> None:
    spec = importlib.util.spec_from_file_location("display_summary_migration", BACKEND / MIGRATION)
    assert spec is not None and spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.down_revision == "ab899b4b0a17"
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
                columns = {
                    row[0]
                    for row in connection.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'agent_config'"
                        )
                    )
                }
                assert "compaction_display_summary_chars" not in columns
                module.upgrade()
                row = connection.execute(
                    text(
                        "SELECT compaction_budget_chars, compaction_last_user_percent, "
                        "compaction_display_summary_chars FROM agent_config"
                    )
                ).one()
                # Existing caps are kept; the target takes the 15,000 default.
                assert tuple(row) == (30_000, 55, 15_000)
                with pytest.raises(Exception, match="compaction_display_summary_chars"):
                    with connection.begin_nested():
                        connection.execute(
                            text("UPDATE agent_config SET compaction_display_summary_chars = 1000")
                        )
        finally:
            transaction.rollback()


# --- pure domain ------------------------------------------------------------------------


def test_a_summary_within_the_target_is_shown_unchanged() -> None:
    full = _summary(5)
    draft = _draft(full, 15_000)
    assert draft.reserve_ids == 1
    (boundary,) = draft.finalize([41])
    assert boundary.kind == KIND_COMPACTION
    assert _shown(boundary) == full.strip()
    assert 'view="display_summary" complete="true"' in boundary.messages[0]["content"]
    assert boundary.data["display_summary_condensed"] is False
    assert boundary.data["full_summary_part_ids"] == []


def test_an_over_target_summary_keeps_the_protected_sections_and_points_to_parts() -> None:
    full = _summary(400)
    draft = _draft(full, 4_000)
    assert draft.reserve_ids >= 3  # several parts plus the compaction
    ids = list(range(70, 70 + draft.reserve_ids))
    *parts, boundary = draft.finalize(ids)
    part_ids = ids[:-1]
    shown = _shown(boundary)

    # Never cut from the tail: every protected section is whole.
    assert PROTECTED.strip() in shown
    assert TAIL.strip() in shown
    assert "## Dead ends\n- timeline 2000 returned nothing\n- timeline 2001" in shown
    assert len(shown) <= 4_000
    assert not shown.endswith("[truncated]")
    # Progress keeps whole bullets from the start, then a counted pointer to the
    # part that holds the first omitted result.
    assert "- Result 0: receipt 0 is 0 EUR [file:0#2] [history:100]" in shown
    pointer = re.search(
        r"\[(\d+) more results and their sources: open history_message "
        r"message_id=(\d+) to read them in the full summary\]",
        shown,
    )
    assert pointer is not None
    shown_results = len(re.findall(r"^- Result \d+:", shown, re.M))
    assert int(pointer.group(1)) == 400 - shown_results
    first_omitted = f"- Result {shown_results}:"
    holder = next(part for part in parts if first_omitted in part.data["full_summary"])
    assert int(pointer.group(2)) == part_ids[parts.index(holder)]
    # The display summary names every part.
    assert all(f"[history:{part_id}]" in shown for part_id in part_ids)
    content = boundary.messages[0]["content"]
    assert f'full_summary_ids="{" ".join(map(str, part_ids))}"' in content
    assert 'complete="false"' in content
    assert boundary.data["full_summary_part_ids"] == part_ids
    assert boundary.data["full_summary_chars"] == len(full.strip())

    # The parts hold the whole text, in order, each naming its neighbours.
    assert "\n".join(part.data["full_summary"] for part in parts) == full.strip()
    for number, part in enumerate(parts, start=1):
        assert part.kind == KIND_FULL_SUMMARY and part.messages == []
        header = part.data["part_header"]
        assert f"part {number} of {len(parts)}" in header
        assert f"compaction [history:{ids[-1]}]" in header
        if number > 1:
            assert f"previous part [history:{part_ids[number - 2]}]" in header
        else:
            assert "previous part" not in header
        if number < len(parts):
            assert f"next part [history:{part_ids[number]}]" in header
        else:
            assert "next part" not in header
        text_value = full_summary_part_text(part.data)
        assert text_value.startswith(header)
        assert len(text_value) <= full_summary_part_chars(4_000)
        assert entry_index_text(KIND_FULL_SUMMARY, [], part.data) == text_value
        labels = summary_labels(KIND_FULL_SUMMARY, part.data)
        assert labels["part"] == number and labels["parts"] == len(parts)
        assert labels["compaction_entry_id"] == ids[-1]


def test_parts_split_on_bullets_never_inside_a_citation() -> None:
    full = _summary(300)
    for body in full_summary_part_bodies(full, 3_000):
        # Every part starts at a heading or a bullet and ends a whole line.
        assert body.startswith(("- ", "## ")), body[:40]
        assert body.count("[") == body.count("]")
    long_line = "- " + " ".join(f"fact {index} [file:{index}#1]" for index in range(800))
    for body in full_summary_part_bodies(long_line, 2_000):
        assert body.count("[") == body.count("]")


def test_protected_sections_over_the_target_are_clipped_with_every_heading() -> None:
    huge = "- Which store issued receipt 7?" + " detail" * 2_000
    full = _summary(20).replace("- Which store issued receipt 7?", huge)
    shown = display_summary(full, 2_000, part_ids=[5, 6], part_bodies=[full[:20_000], "x"])
    for heading in (
        "## Goal and completion criteria",
        "## Decisions and constraints",
        "## Progress and results",
        "## Dead ends",
        "## Open questions",
        "## Next steps",
    ):
        assert heading in shown
    # Short protected sections stay whole; the long one is clipped with a pointer.
    assert PROTECTED.strip() in shown
    assert "## Next steps\n1. read_file 12 chunk 3\n2. ask the user about store 7" in shown
    assert "[section shortened: open history_message message_id=5" in shown
    assert "more results and their sources" in shown
    assert len(shown) <= 2_200


def test_a_summary_without_the_headings_keeps_head_and_tail_and_points() -> None:
    full = "\n".join(f"note {index}: something [file:{index}#1]" for index in range(600))
    bodies = full_summary_part_bodies(full, 4_000)
    ids = list(range(10, 10 + len(bodies)))
    shown = display_summary(full, 4_000, part_ids=ids, part_bodies=bodies)
    assert shown.splitlines()[1] == "note 0: something [file:0#1]"
    assert shown.endswith("note 599: something [file:599#1]")
    marker = re.search(r"\[(\d+) characters omitted: open history_message message_id=(\d+)", shown)
    assert marker is not None and int(marker.group(2)) in ids
    assert len(shown) <= 4_000


# --- integration ------------------------------------------------------------------------


def _small_target(client: TestClient, chars: int = 2_000) -> None:
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    stored = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_display_summary_chars": chars},
    )
    assert stored.status_code == 200, stored.text


def _long_compaction(client: TestClient) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    _small_target(client)
    summary = _summary(60).replace("Result 59: receipt 59", "Result 59: zebrawood receipt 59")
    conversation_id = _conversation(client, "Find the receipts.", "And the amounts.")
    entry = _compact(client, conversation_id, summary)
    detail = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    parts = [item for item in detail["entries"] if item["kind"] == KIND_FULL_SUMMARY]
    return entry, parts


def test_the_full_summary_is_stored_in_parts_beside_the_compaction(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    entry, parts = _long_compaction(client)
    compaction_id = int(entry["id"])
    part_ids = [int(part["id"]) for part in parts]
    assert parts and all(part_id < compaction_id for part_id in part_ids)
    assert entry["data"]["full_summary_part_ids"] == part_ids
    assert entry["data"]["display_summary_condensed"] is True
    shown = parse(entry["model"][0]["content"]).find("summary")
    assert shown is not None and "zebrawood" not in (shown.text or "")
    assert all(f"[history:{part_id}]" in (shown.text or "") for part_id in part_ids)
    # The parts never join the context: the compaction starts the new segment.
    assert all(part["model"] == [] and part["head_entry_id"] is None for part in parts)

    # Both texts are history records, each indexed under its own id.
    index_all(client)
    assert _history_chunks(owner_engine, compaction_id)
    joined = "".join(
        "".join(_history_chunks(owner_engine, part_id)) for part_id in part_ids
    )
    assert "zebrawood" in joined and "Full summary of compaction" in joined


def test_history_message_and_the_endpoint_read_parts_with_their_neighbours(
    client: TestClient,
) -> None:
    entry, parts = _long_compaction(client)
    compaction_id = int(entry["id"])
    part_ids = [int(part["id"]) for part in parts]
    last = part_ids[-1]

    opened = _tool_result(client, "history_message", {"message_id": last, "message_range": 0})
    content = opened["model"][0]["content"]
    assert 'view="full_summary"' in content
    assert f'compaction_id="{compaction_id}"' in content
    assert f'part="{len(part_ids)}" parts="{len(part_ids)}"' in content
    if len(part_ids) > 1:
        assert f'previous_part_id="{part_ids[-2]}"' in content
    assert "zebrawood" in opened["data"]["content"]
    assert opened["data"]["content"].startswith("[Full summary of compaction")
    assert "<compaction_hint>" in content

    display = _tool_result(
        client, "history_message", {"message_id": compaction_id, "message_range": 0}
    )
    shown = display["model"][0]["content"]
    assert 'view="display_summary"' in shown and 'complete="false"' in shown
    assert f'full_summary_ids="{" ".join(map(str, part_ids))}"' in shown

    cited = client.get(f"/api/v1/agent/history/{part_ids[0]}")
    assert cited.status_code == 200, cited.text
    body = cited.json()
    assert body["role"] == "compaction"
    assert body["summary_view"] == "full_summary"
    assert body["compaction_entry_id"] == compaction_id
    assert (body["part"], body["parts"]) == (1, len(part_ids))
    assert body["previous_part_id"] is None
    assert body["next_part_id"] == (part_ids[1] if len(part_ids) > 1 else None)
    assert body["full_summary_part_ids"] == part_ids
    cited_display = client.get(f"/api/v1/agent/history/{compaction_id}").json()
    assert cited_display["summary_view"] == "display_summary"
    assert cited_display["complete"] is False
    assert cited_display["full_summary_part_ids"] == part_ids


def test_grep_and_search_find_the_result_only_in_the_full_summary(
    client: TestClient,
) -> None:
    _, parts = _long_compaction(client)
    holder = next(
        int(part["id"]) for part in parts if "zebrawood" in part["data"]["full_summary"]
    )
    found = _tool_result(client, "history_message", {"grep": "zebrawood"})
    matches = found["data"]["matches"]
    assert [int(match["message_id"]) for match in matches] == [holder]
    assert 'view="full_summary"' in found["model"][0]["content"]

    index_all(client)
    search = _tool_result(client, "search_knowledge", {"query": "zebrawood receipt"})
    assert f'<history_message id="{holder}"' in search["model"][0]["content"]
    assert 'view="full_summary"' in search["model"][0]["content"]


def test_the_next_compaction_sees_the_previous_display_summary_and_its_parts(
    client: TestClient,
) -> None:
    entry, parts = _long_compaction(client)
    conversation_id = int(entry["conversation_id"])
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Answer.")
    _turn(client, conversation_id, "One more question.")
    generator = FakeChatGenerator.from_texts(_summary(3))
    client.app.state.agent_chat_generator = generator
    response = client.post(f"/api/v1/agent/conversations/{conversation_id}/compact")
    assert response.status_code == 200, response.text
    second = response.json()
    # The agent answers the request in its own context, which starts with the
    # previous display summary; that summary names every full-summary part,
    # which the agent can open with history_message.
    (request,) = generator.requests
    joined = "\n".join(str(message.get("content")) for message in request.messages)
    assert "<compaction_request" in joined
    assert all(f"[history:{part['id']}]" in joined for part in parts)
    assert second["data"]["prev_summary_id"] == int(entry["id"])
