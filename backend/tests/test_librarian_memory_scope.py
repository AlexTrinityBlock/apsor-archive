"""The librarian's memory as one pool: seed files, scope "self", and attribution.

The agent memory pool itself (story and own memories, self search, timeline,
reads) is covered in ``test_isomorphic_memory.py``; this module keeps the seed
file rules, the frozen schemas, her past replies, the retired recall tool, the
switch turn, and the relationship status.

Covers: every lore fragment is the librarian's own (the former shared world
knowledge copied into each librarian with her own ids, no categories), the
outfit memories, the four archive tools with ``scope="self"`` reaching all of
her memory together (uncited, labeled, typical questions found through any
tool, the timeline paging through everything, the year-paged timeline kept for
archive-tools-v24), the retired ``recall_my_memories`` labels, memories on a
switch turn coming from the new librarian, and the per-request
``<relationship>`` status child.
"""

from datetime import UTC, datetime
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient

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
from app.module.companion.service.preset_lore_catalog import LORE_DIRECTORY, load_presets
from app.module.companion.service.seed_catalog import load_seed_bundle
from tests.helpers import add_story_memories

CONVERSATIONS = "/api/v1/agent/conversations"
PREFERENCE = "/api/v1/companions/preference"
STORIES = "/api/v1/companions/stories"
PRESETS = ("vellum", "atlas", "herbaria", "horologe", "nocturne", "quill")
OUTFITS = {
    "vellum": "vellum-051",
    "atlas": "atlas-054",
    "herbaria": "herbaria-051",
    "horologe": "horologe-051",
    "nocturne": "nocturne-051",
    "quill": "quill-051",
}


def _world_keys(preset: str) -> list[str]:
    return [f"{preset}-{100 + number:03d}" for number in range(1, 89)]


# --- every memory is hers ---------------------------------------------------------


def test_every_librarian_owns_the_world_she_knows_in_each_locale() -> None:
    assert not (LORE_DIRECTORY / "shared").exists()
    english = load_presets("en")
    for locale in ("en", "zh-TW", "zh-CN"):
        assert not (LORE_DIRECTORY / locale / "shared").exists()
        presets = load_presets(locale)
        for preset_id in PRESETS:
            fragments = {item.key: item for item in presets[preset_id].fragments}
            world = [fragments[key] for key in _world_keys(preset_id)]
            assert all(item.years and item.era for item in world)
            assert all(not hasattr(item, "kind") for item in world)
            assert OUTFITS[preset_id] in fragments
            if locale != "en":
                source = {item.key: item for item in english[preset_id].fragments}
                for key in (_world_keys(preset_id)[0], OUTFITS[preset_id]):
                    assert fragments[key].text != source[key].text
                    assert (fragments[key].era, fragments[key].years) == (
                        source[key].era,
                        source[key].years,
                    )
    # The same passage, word for word, is every librarian's own copy.
    texts = {english[preset_id].fragments[0].key for preset_id in PRESETS}
    assert len(texts) == len(PRESETS)
    first_world = {
        next(item.text for item in english[preset_id].fragments if item.key.endswith("-101"))
        for preset_id in PRESETS
    }
    assert len(first_world) == 1


def test_personas_name_each_librarian_and_her_pronouns() -> None:
    pronouns = {
        "vellum": ("(she/her)", "她"),
        "atlas": ("(he/him)", "他"),
        "herbaria": ("(she/her)", "她"),
        "horologe": ("(he/him)", "他"),
        "nocturne": ("(she/her)", "她"),
        "quill": ("(he/him)", "他"),
    }
    for preset_id, (english, chinese) in pronouns.items():
        name = load_presets("en")[preset_id].name
        assert load_presets("en")[preset_id].persona.startswith(f"You are {name} {english},")
        for locale in ("zh-TW", "zh-CN"):
            persona = load_presets(locale)[preset_id].persona
            assert persona.startswith(f"你是 {name}（")
            assert f"「{chinese}」" in persona[:40]


def test_vellum_answers_first_and_shares_her_memories() -> None:
    persona = load_presets("en")["vellum"].persona
    for removed in (
        "Speak softly",
        "short sentences",
        "Ask which letter",
        "rarely share",
        "threads",
    ):
        assert removed not in persona
    assert "Look, then answer" in persona and "share freely" in persona
    assert "receive it first and stay with it" in persona
    assert "who was loved" in persona and len(persona) <= 4000
    for locale in ("zh-TW", "zh-CN"):
        translated = load_presets(locale)["vellum"].persona
        assert "輕聲" not in translated and "轻声" not in translated
        assert "主人" not in translated and "館主" not in translated and "馆主" not in translated


def test_every_librarian_looks_before_she_answers() -> None:
    markers = (("en", "before you answer"), ("zh-TW", "之前"), ("zh-CN", "之前"))
    for locale, marker in markers:
        for preset_id in PRESETS:
            persona = load_presets(locale)[preset_id].persona
            assert marker in persona and ("先" in persona or locale == "en"), (locale, preset_id)
            assert "rarely share" not in persona and "偶爾" not in persona
            assert "偶尔" not in persona and len(persona) <= 4000


def test_persona_rules_send_her_to_her_memory_first() -> None:
    rules = load_seed_bundle().templates[("persona_rules", "en")]
    assert "your memory is where your life is kept" in rules
    assert 'always look it up first with search_knowledge using scope "self"' in rules
    assert "trust your memory" in rules
    assert "Look first, always: before you answer anything" in rules
    assert "Never answer from assumption when a look is possible." in rules
    assert "Looking is not asking" in rules
    assert "world knowledge" not in rules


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
        StoryItem(key="v-9", text="late", themes=(), weight="past", years="41"),
        StoryItem(key="v-1", text="day", themes=(), weight="everyday"),
        StoryItem(key="v-8", text="early", themes=(), weight="past", years="-900-0"),
    ]
    assert [item.key for item in chronological(items)] == ["v-8", "v-9", "v-1", "v-2", "g-1"]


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

    # From archive-tools-v29 the plain assistant has its own memory too.
    client.patch(PREFERENCE, json={"enabled": False})
    _turn(client, _new_conversation(client), "hello")
    plain = {tool["function"]["name"]: tool for tool in generator.requests[1].tools}
    assert "scope" in plain["search_knowledge"]["function"]["parameters"]["properties"]


# --- scope "self" -------------------------------------------------------------------


def test_her_reply_is_found_by_its_words_without_the_history_index(client: TestClient) -> None:
    # The history indexer has not run: the lexical lane over her replies finds it.
    _reply(client, "Vellum here: the heron nests above the east gutter.")
    root = _inner(_tool(client, "search_knowledge", {"query": "heron nests", "scope": "self"}))
    replies = root.findall("past_reply")
    assert [item.get("own") for item in replies] == ["true"]
    assert "heron" in (replies[0].text or "")


def test_what_she_said_yesterday_is_in_her_timeline_window(client: TestClient) -> None:
    _reply(client, "Vellum here: the night watch begins at dusk.")
    today = datetime.now(UTC)
    root = _inner(
        _tool(
            client,
            "read_timeline",
            {
                "year": today.year,
                "month": today.month,
                "day": today.day,
                "day_range": 2,
                "scope": "self",
            },
        )
    )
    window = root.find("in_window")
    assert window is not None
    replies = window.findall("past_reply")
    assert any("night watch" in (item.text or "") for item in replies)
    assert all(item.get("own") == "true" for item in replies)


def test_self_read_memory_rejects_unknown_ids_and_archive_scope_needs_numbers(
    client: TestClient,
) -> None:
    missing = _tool(client, "read_memory", {"memory_id": 987_654, "scope": "self"})
    assert missing["data"]["status"] == "error"
    assert missing["data"]["error_code"] == "memory_not_found"
    assert 'no memory 987654 in scope "self"' in missing["data"]["detail"]
    # Only an integer is an id, in both scopes; the message says what to pass.
    for scope in ("self", "archive"):
        wrong = _tool(client, "read_memory", {"memory_id": "vellum-001", "scope": scope})
        assert wrong["data"]["error_code"] == "memory_id_type_error"
    # The retired life story id is answered with a hint, never translated.
    for tool, key in (("read_memory", "memory_id"), ("history_message", "message_id")):
        story = _tool(client, tool, {key: "g-12", "scope": "self"})
        assert story["data"]["error_code"] == "legacy_ref_unmapped"
        assert "read_memory" in story["data"]["detail"]
        assert "life_story" in story["data"]["detail"]
    archive = _tool(client, "history_message", {"message_id": "vellum-001"})
    assert archive["data"]["error_code"] == "invalid_tool_arguments"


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
    [story_id] = add_story_memories(
        client,
        [("en", "Atlas — About myself", "Tell me about yourself, the stars used to ask me.")],
    )
    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    turn = _turn(client, conversation_id, "Tell me about yourself.")
    user = next(entry for entry in turn["entries"] if entry["kind"] == "pi.user")
    assert user["data"]["companion_switch"]["ref"] == "preset:atlas"
    ids = user["data"].get("companion_context_ids") or []
    assert ids == [str(story_id)]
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


# --- copy-on-write keeps every memory editable and resettable ------------------------
