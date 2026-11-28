"""Shared world knowledge, the scope "self" of the archive tools, and attribution.

Covers: world knowledge loaded into every librarian (locale-matched, with era
and years, copy-on-write and reset), the four archive tools with
``scope="self"`` (uncited, labeled, in timeline order), the retired
``recall_my_memories`` labels, memories on a switch turn coming from the new
librarian, and the per-request ``<relationship>`` status child.
"""

from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.companion.domain.story_domain import (
    StoryItem,
    chronological,
    lore_year_start,
)
from app.module.companion.service.preset_lore_catalog import load_presets, load_shared
from app.module.companion.service.seed_catalog import load_seed_bundle
from tests.test_agent_history import index_all

CONVERSATIONS = "/api/v1/agent/conversations"
PREFERENCE = "/api/v1/companions/preference"
STORIES = "/api/v1/companions/stories"


# --- world knowledge in the seed ------------------------------------------------


def test_every_preset_carries_the_shared_world_knowledge_in_each_locale() -> None:
    english = load_shared("en")
    assert len(english) >= 88
    assert all(item.kind == "world" and item.years for item in english)
    for locale in ("en", "zh-TW", "zh-CN"):
        presets = load_presets(locale)
        world = load_shared(locale)
        for preset in presets.values():
            kinds = [item.kind for item in preset.fragments]
            # Personal lore first, then the shared world knowledge.
            assert kinds == sorted(kinds, key=lambda kind: kind != "personal")
            assert [item for item in preset.fragments if item.kind == "world"] == list(world)
    taiwan = {item.key: item.text for item in load_shared("zh-TW")}
    china = {item.key: item.text for item in load_shared("zh-CN")}
    first = english[0].key
    assert taiwan[first] != english[0].text and china[first] != english[0].text
    # Era and years are metadata of the English canon, shared by every locale.
    assert [(item.era, item.years) for item in load_shared("zh-TW")] == [
        (item.era, item.years) for item in english
    ]


def test_seed_rows_store_kind_era_and_years() -> None:
    rows = load_seed_bundle().rows["companion_lore_item"]
    world = [row for row in rows if row["kind"] == "world"]
    personal = [row for row in rows if row["kind"] == "personal"]
    presets = {row["preset_id"] for row in rows}
    assert len(world) == len(load_shared("en")) * len(presets)
    assert all(row["years"] and row["era"] for row in world)
    assert all(row["years"] is None for row in personal)


@pytest.mark.parametrize(
    ("years", "start"),
    [
        ("41", 41),
        ("-900-0", -900),
        ("-1099--53", -1099),
        ("about -460", -460),
        ("before -1099", -1100),
        ("0-212", 0),
        (None, None),
        ("", None),
    ],
)
def test_lore_year_start_reads_the_seed_notation(years: str | None, start: int | None) -> None:
    assert lore_year_start(years) == start


def test_chronological_order_is_dated_then_undated_then_life_stories() -> None:
    items = [
        StoryItem(key="g-1", text="story", themes=(), weight="past", origin="generated"),
        StoryItem(key="v-2", text="heart", themes=(), weight="heart"),
        StoryItem(key="w-2", text="late", themes=(), weight="past", kind="world", years="41"),
        StoryItem(key="v-1", text="day", themes=(), weight="everyday"),
        StoryItem(
            key="w-1", text="early", themes=(), weight="past", kind="world", years="-900-0"
        ),
    ]
    assert [item.key for item in chronological(items)] == ["w-1", "w-2", "v-1", "v-2", "g-1"]


# --- helpers ----------------------------------------------------------------------


def _new_conversation(client: TestClient) -> int:
    response = client.post(CONVERSATIONS, json={"title": "Memory scope"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _turn(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content, "client_timezone": "Asia/Taipei"},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _tool(
    client: TestClient,
    name: str,
    arguments: dict[str, Any],
    conversation_id: int | None = None,
) -> dict[str, Any]:
    generator = FakeChatGenerator(
        [tool_call_result(name, arguments, call_id="call_self"), text_result("I remember.")]
    )
    client.app.state.agent_chat_generator = generator
    target = conversation_id if conversation_id is not None else _new_conversation(client)
    turn = _turn(client, target, "Do you remember?")
    results = [
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == name
    ]
    assert len(results) == 1
    return results[0]


def _reply(client: TestClient, words: str) -> tuple[int, dict[str, Any]]:
    client.app.state.agent_chat_generator = FakeChatGenerator([text_result(words)])
    conversation_id = _new_conversation(client)
    turn = _turn(client, conversation_id, "Hello there.")
    reply = next(entry for entry in turn["entries"] if entry["kind"] == "pi.assistant")
    return conversation_id, reply


def _content(result: dict[str, Any]) -> str:
    return str(result["model"][0]["content"])


def _inner(result: dict[str, Any]) -> Any:
    root = parse(_content(result))
    assert root.tag == "tool_result"
    return root[0]


# --- the frozen schema --------------------------------------------------------------


def test_new_librarian_conversations_offer_scope_and_no_recall_tool(client: TestClient) -> None:
    generator = FakeChatGenerator([text_result("ok."), text_result("ok.")])
    client.app.state.agent_chat_generator = generator
    _turn(client, _new_conversation(client), "hello")
    tools = {tool["function"]["name"]: tool for tool in generator.requests[0].tools}
    assert "recall_my_memories" not in tools
    assert "scope" in tools["search_knowledge"]["function"]["parameters"]["properties"]

    client.patch(PREFERENCE, json={"enabled": False})
    _turn(client, _new_conversation(client), "hello")
    plain = {tool["function"]["name"]: tool for tool in generator.requests[1].tools}
    assert "scope" not in plain["search_knowledge"]["function"]["parameters"]["properties"]


# --- scope "self" -------------------------------------------------------------------


def test_self_search_reads_her_memories_and_own_replies_uncited(client: TestClient) -> None:
    _reply(client, "Vellum here: the lighthouse keeps its own hours.")
    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    _reply(client, "Atlas here: the lighthouse road bends left at the mill.")
    client.patch(PREFERENCE, json={"selected": "preset:vellum"})
    index_all(client)
    world = load_shared("en")[0]
    words = " ".join(world.text.split()[:10])

    result = _tool(client, "search_knowledge", {"query": f"lighthouse {words}", "scope": "self"})
    root = _inner(result)
    assert root.tag == "self_memories"
    assert root.get("owner") == "Vellum" and root.get("scope") == "self"
    content = _content(result)
    assert "[file:" not in content and 'kind="file"' not in content
    memories = root.findall("librarian_memory")
    assert memories, content
    kinds = {item.get("memory_kind") for item in memories}
    assert kinds <= {"personal_memory", "world_knowledge", "life_story"}
    for item in memories:
        if item.get("memory_kind") == "world_knowledge":
            assert item.get("known_by") == "every librarian" and item.get("archive_years")
        else:
            assert item.get("owner") == "Vellum"
    replies = root.findall("past_reply")
    assert replies and all(
        item.get("said_by") == "Vellum" and item.get("own") == "true" for item in replies
    )
    assert "Atlas here" not in content
    assert root.find("self_scope_note") is not None
    # Her own look-up draws no further aside.
    assert "<librarian_memories" not in content


def test_self_timeline_lists_lore_by_archive_year_and_pages(client: TestClient) -> None:
    _reply(client, "Vellum here: the night watch begins at dusk.")
    result = _tool(
        client,
        "read_timeline",
        {"year": 2030, "month": 1, "day": 1, "day_range": 366, "scope": "self"},
    )
    root = _inner(result)
    assert root.tag == "self_timeline"
    lore = root.find("lore_timeline")
    assert lore is not None
    starts = [
        lore_year_start(item.get("archive_years"))
        for item in lore.findall("librarian_memory")
        if item.get("archive_years")
    ]
    assert starts == sorted(starts) and len(starts) >= 2
    assert lore.get("lore_truncated") == "true"
    next_start = int(lore.get("next_archive_year_start") or 0)

    paged = _inner(
        _tool(
            client,
            "read_timeline",
            {
                "year": 2030,
                "month": 1,
                "day": 1,
                "archive_year_start": next_start,
                "scope": "self",
            },
        )
    ).find("lore_timeline")
    assert paged is not None
    later = [
        lore_year_start(item.get("archive_years")) for item in paged.findall("librarian_memory")
    ]
    assert later and all(start is not None and start >= next_start for start in later)


def test_self_timeline_window_holds_her_own_replies(client: TestClient) -> None:
    _reply(client, "Vellum here: the night watch begins at dusk.")
    from datetime import UTC, datetime

    today = datetime.now(UTC)
    root = _inner(
        _tool(
            client,
            "read_timeline",
            {"year": today.year, "month": today.month, "day": today.day, "scope": "self"},
        )
    )
    dated = root.find("dated_memories")
    assert dated is not None
    replies = dated.findall("past_reply")
    assert any("night watch" in (item.text or "") for item in replies)
    assert all(item.get("own") == "true" for item in replies)


def test_self_read_memory_reads_world_knowledge_with_neighbours(client: TestClient) -> None:
    world = load_shared("en")
    key = world[1].key
    result = _tool(client, "read_memory", {"memory_id": key, "memory_range": 1, "scope": "self"})
    root = _inner(result)
    assert root.tag == "self_memory" and root.get("focus_id") == key
    focus = [item for item in root.findall("librarian_memory") if item.get("focus") == "true"]
    assert len(focus) == 1 and focus[0].get("id") == key
    relations = [item.get("relation") for item in root.findall("librarian_memory")]
    assert "before" in relations or "after" in relations


def test_self_read_memory_rejects_unknown_ids_and_archive_scope_needs_numbers(
    client: TestClient,
) -> None:
    missing = _tool(client, "read_memory", {"memory_id": "nobody-999", "scope": "self"})
    assert missing["data"]["status"] == "error"
    assert missing["data"]["error_code"] == "agent_self_memory_not_found_error"
    wrong = _tool(client, "read_memory", {"memory_id": "world-001"})
    assert wrong["data"]["error_code"] == "invalid_tool_arguments"


def test_self_history_message_reads_only_her_own_replies(client: TestClient) -> None:
    _, vellum = _reply(client, "Vellum here: the lighthouse keeps its own hours.")
    own = _tool(client, "history_message", {"message_id": vellum["id"], "scope": "self"})
    root = _inner(own)
    assert root.tag == "self_exchange"
    focus = next(item for item in root if item.get("focus") == "true")
    assert focus.get("said_by") == "Vellum" and focus.get("own") == "true"
    person = [item for item in root if item.tag == "past_message"]
    assert all(item.get("said_by") == "the person" for item in person)

    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    other = _tool(client, "history_message", {"message_id": vellum["id"], "scope": "self"})
    assert other["data"]["error_code"] == "agent_not_own_reply_error"


def test_self_scope_without_a_librarian_is_a_clear_error(client: TestClient) -> None:
    client.patch(PREFERENCE, json={"enabled": False})
    result = _tool(client, "search_knowledge", {"query": "rain", "scope": "self"})
    assert result["data"]["error_code"] == "agent_self_scope_unavailable_error"
    archive = _tool(client, "search_knowledge", {"query": "rain"})
    assert archive["data"]["status"] == "ok"


# --- fix 1: the retired tool labels speakers by name -------------------------------


def test_retired_recall_tool_names_every_speaker(client: TestClient) -> None:
    _reply(client, "Vellum here: the lighthouse keeps its own hours.")
    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    _reply(client, "Atlas here: the road bends left at the old mill.")
    result = _tool(client, "recall_my_memories", {"scope": "all", "limit": 5})
    root = _inner(result)
    assert root.get("days_known") is None and root.get("conversations_together") is None
    replies = root.findall("past_reply")
    labels = {(item.get("said_by"), item.get("own")) for item in replies}
    assert ("Atlas", "true") in labels and ("Vellum", "false") in labels
    assert "you" not in {item.get("said_by") for item in replies}
    assert all(item.get("owner") for item in root.findall("librarian_memory"))


# --- fix 2: a switch turn's memories come from the new librarian -------------------


def test_switch_turn_memories_come_from_the_new_librarian(client: TestClient) -> None:
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [text_result("hi."), text_result("hi.")]
    )
    conversation_id = _new_conversation(client)
    _turn(client, conversation_id, "hello")
    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    turn = _turn(client, conversation_id, "Tell me about yourself.")
    user = next(entry for entry in turn["entries"] if entry["kind"] == "pi.user")
    assert user["data"]["companion_switch"]["ref"] == "preset:atlas"
    ids = user["data"].get("companion_context_ids") or []
    assert ids and all(item.startswith("atlas-") for item in ids)
    block = parse(user["data"]["companion_context"])
    assert block.get("owner") == "Atlas"
    assert block.get("days_known") is None


# --- fix 3: the relationship rides the per-request status ---------------------------


def test_relationship_is_recomputed_in_every_request_status(client: TestClient) -> None:
    generator = FakeChatGenerator([text_result("one."), text_result("two.")])
    client.app.state.agent_chat_generator = generator
    conversation_id = _new_conversation(client)
    _turn(client, conversation_id, "hello")
    _turn(client, conversation_id, "again")
    first = parse(generator.requests[0].messages[-1]["content"]).find("relationship")
    second = parse(generator.requests[1].messages[-1]["content"]).find("relationship")
    assert first is not None and second is not None
    assert first.get("of") == "Vellum" and first.get("conversation_count") == "0"
    assert first.get("first_met_date") is None
    assert second.get("conversation_count") == "1" and second.get("days_known") == "0"
    assert second.get("first_met_date")


# --- copy-on-write keeps world knowledge editable and resettable --------------------


def test_copy_on_write_copies_world_knowledge_and_reset_restores_it(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    personal = next(item for item in load_presets()["vellum"].fragments if item.kind == "personal")
    world = load_shared("en")[0]
    # Hear both so the account may see and edit them.
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "read_memory",
                {"memory_id": world.key, "memory_range": 0, "scope": "self"},
                call_id="c1",
            ),
            text_result("ok."),
        ]
    )
    _turn(client, _new_conversation(client), "remember")
    edited = client.patch(
        f"{STORIES}/preset:vellum/lore/{world.key}",
        params={"locale": "en"},
        json={"text": "My own telling of the old world."},
    )
    assert edited.status_code == 200, edited.text
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT fragment_key, kind, era, years, edited FROM companion_lore_fragment "
                "WHERE fragment_key IN (:world, :personal)"
            ),
            {"world": world.key, "personal": personal.key},
        ).all()
    by_key = {row.fragment_key: row for row in rows}
    assert by_key[world.key].kind == "world" and by_key[world.key].years == world.years
    assert by_key[world.key].edited is True
    assert by_key[personal.key].kind == "personal"

    reset = client.post(f"{STORIES}/preset:vellum/lore/reset", params={"locale": "en"})
    assert reset.status_code == 200, reset.text
    with owner_engine.connect() as connection:
        remaining = connection.execute(
            text("SELECT count(*) FROM companion_lore_fragment")
        ).scalar_one()
    assert remaining == 0
    again = _tool(client, "read_memory", {"memory_id": world.key, "scope": "self"})
    focus = next(item for item in _inner(again) if item.get("focus") == "true")
    assert (focus.text or "").startswith(world.text[:40])


def test_a_copy_made_before_world_knowledge_still_knows_the_world(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    personal = next(item for item in load_presets()["vellum"].fragments if item.kind == "personal")
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "read_memory",
                {"memory_id": personal.key, "memory_range": 0, "scope": "self"},
                call_id="c1",
            ),
            text_result("ok."),
        ]
    )
    _turn(client, _new_conversation(client), "remember")
    edited = client.patch(
        f"{STORIES}/preset:vellum/lore/{personal.key}",
        params={"locale": "en"},
        json={"text": "My own words."},
    )
    assert edited.status_code == 200, edited.text
    world = load_shared("en")[2]
    with owner_engine.begin() as connection:
        # What a copy taken before this change looks like: no world rows.
        connection.execute(text("DELETE FROM companion_lore_fragment WHERE kind = 'world'"))
    result = _tool(client, "read_memory", {"memory_id": world.key, "scope": "self"})
    assert result["data"]["status"] == "ok"
    # The next edit upgrades the copy with the world rows.
    client.patch(
        f"{STORIES}/preset:vellum/lore/{personal.key}",
        params={"locale": "en"},
        json={"text": "My own words, again."},
    )
    with owner_engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM companion_lore_fragment WHERE kind = 'world'")
        ).scalar_one()
    assert count == len(load_shared("en"))
