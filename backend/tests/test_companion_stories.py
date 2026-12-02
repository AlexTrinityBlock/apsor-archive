"""Companion personas, recall of her own memories, pacing, and isolation.

Her memories are the account's agent memory pool (story memories plus the
memories the agent saved itself); the lore editor and told tracking are retired.
"""

import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.companion.domain.recall_domain import is_self_query, story_moment_due
from app.module.companion.domain.story_domain import Bond, normalize_locale
from app.module.companion.service.preset_lore_catalog import load_presets
from app.module.companion.service.seed_catalog import seed_runtime_config
from tests.conftest import UserClient, rls_connection
from tests.helpers import (
    KeywordEmbedder,
    add_story_memories,
    create_memory,
    use_keyword_embedder,
)

# The live values come from the seed; tests read them instead of constants.
SEED = seed_runtime_config()
STORY_MOMENT_EVERY_RUNS = SEED.story_moment_every_runs
TOPICAL_MIN_SIMILARITY = SEED.topical_min_similarity
PERSONA_RULES = SEED.persona_rules


def _config(**changes: Any) -> Any:
    return dataclasses.replace(SEED, **changes)


STORIES = "/api/v1/companions/stories"
VELLUM = "preset:vellum"
CONVERSATIONS = "/api/v1/agent/conversations"


def _system_entry(client: TestClient, conversation_id: int) -> dict[str, Any]:
    response = client.get(f"{CONVERSATIONS}/{conversation_id}")
    assert response.status_code == 200, response.text
    entries = [entry for entry in response.json()["entries"] if entry["kind"] == "pi.system"]
    assert len(entries) == 1
    return entries[0]


def _new_conversation(client: TestClient, **extra: Any) -> int:
    response = client.post(CONVERSATIONS, json={"title": "Story", **extra})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _turn(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _search_results(turn: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "search_knowledge"
    ]


def _search_turn(
    client: TestClient,
    query: str,
    message: str | None = None,
) -> dict[str, Any]:
    """Run one turn (``message``, default the query) that calls search_knowledge(query)."""
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result("search_knowledge", {"query": query}, call_id="call_search"),
            text_result("Here is what I found."),
        ]
    )
    conversation_id = _new_conversation(client)
    return _turn(client, conversation_id, message if message is not None else query)


def _search_once(client: TestClient, query: str, message: str | None = None) -> dict[str, Any]:
    """Run one search turn and return its only search_knowledge result."""
    results = _search_results(_search_turn(client, query, message))
    assert len(results) == 1
    return results[0]


def _user_entry(turn: dict[str, Any]) -> dict[str, Any]:
    users = [entry for entry in turn["entries"] if entry["kind"] == "pi.user"]
    assert len(users) == 1
    return users[0]


# --- persona -----------------------------------------------------------------


def test_default_persona_is_frozen_and_disabled_companion_has_none(
    client: TestClient,
) -> None:
    """A new conversation speaks as the flagship preset until disabled."""
    client.app.state.agent_chat_generator = FakeChatGenerator([])
    system = _system_entry(client, _new_conversation(client))
    assert system["data"]["companion"] == {"ref": VELLUM, "name": "Vellum", "locale": "en"}
    section = system["data"]["sections"][-1]
    assert section["name"] == "companion_persona"
    assert section["title"] == "Companion persona: Vellum"
    persona = load_presets()["vellum"].persona
    # The persona comes first; the rules that outrank it follow.
    assert section["content"].index(persona) < section["content"].index(PERSONA_RULES)
    assert system["data"]["prompt_version"] == "archive-agent-v33"

    zh = _system_entry(client, _new_conversation(client, locale="zh-TW"))
    assert zh["data"]["companion"]["locale"] == "zh-TW"

    picked = client.patch("/api/v1/companions/preference", json={"selected": "preset:atlas"})
    assert picked.status_code == 200, picked.text
    atlas = _system_entry(client, _new_conversation(client))
    assert atlas["data"]["companion"]["ref"] == "preset:atlas"

    disabled = client.patch("/api/v1/companions/preference", json={"enabled": False})
    assert disabled.status_code == 200, disabled.text
    plain = _system_entry(client, _new_conversation(client))
    assert "companion" not in plain["data"]
    assert all(item["name"] != "companion_persona" for item in plain["data"]["sections"])

    invalid = client.post(CONVERSATIONS, json={"title": "Bad", "locale": "fr"})
    assert invalid.status_code == 400
    assert invalid.json()["error"] == "invalid_request"


def test_persona_override_is_per_locale_and_resettable(client: TestClient) -> None:
    """An edit changes one locale; reset restores that locale's default."""
    client.app.state.agent_chat_generator = FakeChatGenerator([])
    default = client.get(f"{STORIES}/{VELLUM}/persona").json()
    assert default["is_default"] is True
    assert default["persona"] == default["default_persona"]

    custom_voice = "You are Vellum, but today you speak only in short haiku."
    updated = client.put(
        f"{STORIES}/{VELLUM}/persona",
        params={"locale": "en"},
        json={"persona": custom_voice},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["is_default"] is False
    assert updated.json()["persona"] == custom_voice
    assert client.get(f"{STORIES}/{VELLUM}/persona", params={"locale": "zh-TW"}).json()[
        "is_default"
    ]

    system = _system_entry(client, _new_conversation(client))
    assert custom_voice in system["data"]["sections"][-1]["content"]

    reset = client.delete(f"{STORIES}/{VELLUM}/persona", params={"locale": "en"})
    assert reset.status_code == 200, reset.text
    assert reset.json()["is_default"] is True
    assert reset.json()["persona"] == default["persona"]

    too_long = client.put(f"{STORIES}/{VELLUM}/persona", json={"persona": "x" * 4001})
    assert too_long.status_code == 400
    assert client.get(f"{STORIES}/preset:nobody/persona").json()["error"] == ("companion_not_found")
    assert client.get(f"{STORIES}/not-a-ref/persona").status_code == 404


# --- lore editing ---------------------------------------------------------------


def test_custom_companion_story_and_cascade(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    """A custom companion owns its story; deleting it removes every story row."""
    created = client.post("/api/v1/companions", json={"name": "Moth", "gender": None})
    assert created.status_code == 201, created.text
    companion_id = created.json()["id"]
    ref = f"custom:{companion_id}"

    persona = client.get(f"{STORIES}/{ref}/persona").json()
    assert persona["is_default"] is True
    assert "Moth" in persona["persona"]
    # The lore editor is retired.
    assert client.get(f"{STORIES}/{ref}/lore").status_code in (404, 405)

    client.put(f"{STORIES}/{ref}/persona", json={"persona": "You are Moth."})
    # Another locale falls back to what the owner wrote.
    assert (
        client.get(f"{STORIES}/{ref}/persona", params={"locale": "zh-TW"}).json()["persona"]
        == "You are Moth."
    )

    assert client.delete(f"/api/v1/companions/{companion_id}").status_code == 204
    assert client.get(f"{STORIES}/{ref}/persona").status_code == 404
    with owner_engine.connect() as connection:
        count = connection.execute(text("SELECT count(*) FROM companion_story")).scalar_one()
        assert count == 0


# --- recall in search -----------------------------------------------------------


@pytest.fixture()
def story_pool(client: TestClient) -> tuple[KeywordEmbedder, list[int]]:
    """A semantic stand-in embedder and three English story memories."""
    embedder = use_keyword_embedder(client)
    ids = add_story_memories(
        client,
        [
            ("en", "Vellum — The rain", "I listen to the rain on the dome every night."),
            ("en", "Vellum — The seed tin", "Herbaria gave me a seed tin to keep."),
            ("en", "Vellum — The star chart", "Atlas once showed me a star chart."),
        ],
    )
    return embedder, ids


def test_self_query_in_the_message_answers_from_the_pool(
    client: TestClient,
    story_pool: tuple[KeywordEmbedder, list[int]],
) -> None:
    """Asking the librarian about itself brings its own memories with the message."""
    turn = _search_turn(client, "rain", "Vellum, tell me about the rain at night")
    data = _user_entry(turn)["data"]
    ids = data["companion_context_ids"]
    assert ids and ids[0] == str(story_pool[1][0])
    block = data["companion_context"]
    assert block.startswith('<librarian_memories owner="Vellum" moment="self"')
    assert 'title="Vellum — The rain"' in block and 'story="true"' in block
    assert SEED.lore_guidance in block
    # The run never repeats a memory: anything beside the search is new.
    result = _search_results(turn)[0]
    assert set(ids).isdisjoint({item["id"] for item in result["data"].get("lore", [])})


def test_topical_recall_surfaces_a_story_memory_beside_a_read(
    client: TestClient,
    story_pool: tuple[KeywordEmbedder, list[int]],
) -> None:
    """A story memory near what was read surfaces with its number and title."""
    memory = create_memory(client, "Rain at night on the tin roof.", "2026-01-20T10:00:00+08:00")
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "read_memory",
                {"memory_id": memory["memory"]["memory_id"]},
                call_id="call_read",
            ),
            text_result("Here it is."),
        ]
    )
    turn = _turn(client, _new_conversation(client), "What did I write about that night?")
    result = next(
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "read_memory"
    )
    lore = result["data"]["lore"]
    assert [item["id"] for item in lore] == [str(story_pool[1][0])]
    content = result["model"][0]["content"]
    assert 'title="Vellum — The rain"' in content
    # Relationship counts ride the per-request agent_status, never this block.
    assert "days_known=" not in content and "conversations_together=" not in content
    assert 'owner="Vellum"' in content
    assert story_pool[0].calls >= 1


def test_story_moments_offer_the_closest_memory_every_few_runs(
    client: TestClient,
    story_pool: tuple[KeywordEmbedder, list[int]],
) -> None:
    """A run may open with a story moment, every few completed runs."""
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [text_result("ok.") for _ in range(2 + STORY_MOMENT_EVERY_RUNS)]
    )
    conversation_id = _new_conversation(client)
    users: list[dict[str, Any]] = []
    for index in range(2 + STORY_MOMENT_EVERY_RUNS):
        turn = _turn(client, conversation_id, f"I found a seed packet today ({index}).")
        users.extend(entry for entry in turn["entries"] if entry["kind"] == "pi.user")
    moments = [(entry["data"].get("companion_context_ids") or [None])[0] for entry in users]
    # Run 1 has no completed run yet; run 2 opens the first moment; the next
    # waits until STORY_MOMENT_EVERY_RUNS more runs have completed.
    assert moments[0] is None
    assert moments[1] == str(story_pool[1][1])
    assert all(value is None for value in moments[2:-1])
    assert moments[-1] == str(story_pool[1][1])
    block = users[1]["data"]["companion_context"]
    assert block.startswith('<librarian_memories owner="Vellum" moment="story"')
    assert "keep it for another time" in block


def test_pacing_rules() -> None:
    assert not story_moment_due(Bond(completed_runs=0), SEED)
    assert story_moment_due(Bond(completed_runs=1), SEED)
    assert not story_moment_due(Bond(completed_runs=3, last_story_run=1), SEED)
    assert story_moment_due(
        Bond(completed_runs=1 + STORY_MOMENT_EVERY_RUNS, last_story_run=1), SEED
    )
    slower = _config(story_moment_every_runs=10)
    assert not story_moment_due(Bond(completed_runs=8, last_story_run=1), slower)
    never = _config(story_moment_every_runs=0)
    assert not story_moment_due(Bond(completed_runs=8), never)


def test_search_knowledge_never_carries_lore(
    client: TestClient,
    story_pool: tuple[KeywordEmbedder, list[int]],
) -> None:
    """search_knowledge searches only the person's archive, even for a self question."""
    create_memory(client, "Rain at night on the tin roof.", "2026-01-20T10:00:00+08:00")
    about_self = _search_once(client, "Vellum, tell me about your past", "Please look it up.")
    assert "lore" not in about_self["data"]
    assert "<librarian_memories" not in about_self["model"][0]["content"]
    topical = _search_once(client, "rain at night", "Please look it up.")
    assert "lore" not in topical["data"]
    assert "<librarian_memories" not in topical["model"][0]["content"]
    # The archive search never returns a story memory as a memory result.
    assert all(item["memory_id"] not in story_pool[1] for item in topical["data"]["memory_results"])


def test_topical_recall_is_semantic_only(client: TestClient) -> None:
    """The offline hash never gates lore by keywords: topical recall needs meaning."""
    create_memory(client, "It rained all evening; I stayed in.", "2026-01-20T10:00:00+08:00")
    plain = _search_once(client, "rained all evening")
    assert "lore" not in plain["data"]
    assert plain["data"]["memory_results"], "the archive memory is still found"


# --- pacing (pure) --------------------------------------------------------------


def test_no_lore_without_a_frozen_companion(client: TestClient) -> None:
    """A conversation created while the companion is disabled gets no lore."""
    client.patch("/api/v1/companions/preference", json={"enabled": False})
    result = _search_once(client, "Vellum, tell me about your past")
    assert "lore" not in result["data"]
    assert "<librarian_memories>" not in result["model"][0]["content"]


# --- isolation ----------------------------------------------------------------


def test_stories_and_bonds_are_private_per_account(
    client: TestClient,
    user_client_factory: Callable[..., UserClient],
    owner_engine: Engine,
) -> None:
    """Another account never sees persona overrides or bonds."""
    client.put(f"{STORIES}/{VELLUM}/persona", json={"persona": "Owner-only voice."})
    client.app.state.agent_chat_generator = FakeChatGenerator([text_result("ok.")])
    _turn(client, _new_conversation(client), "hello")
    companion = client.post("/api/v1/companions", json={"name": "Private"}).json()

    other = user_client_factory().client
    assert other.get(f"{STORIES}/{VELLUM}/persona").json()["is_default"] is True
    foreign = other.get(f"{STORIES}/custom:{companion['id']}/persona")
    assert foreign.status_code == 404
    assert foreign.json()["error"] == "companion_not_found"

    with owner_engine.connect() as connection:
        owner_id = connection.execute(
            text("SELECT user_id FROM companion_story LIMIT 1")
        ).scalar_one()
        other_id = connection.execute(
            text("SELECT id FROM app_user WHERE id <> :owner ORDER BY id DESC LIMIT 1"),
            {"owner": owner_id},
        ).scalar_one()
    for table in ("companion_story", "companion_bond"):
        with rls_connection(owner_engine, user_id=other_id, role="user") as connection:
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        with rls_connection(owner_engine, user_id=owner_id, role="root") as connection:
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() >= 1


# --- pure rules -----------------------------------------------------------------


def test_locale_and_selection_rules() -> None:
    assert normalize_locale(None) == "en"
    assert normalize_locale("zh_TW") == "zh-TW"
    assert normalize_locale("zh-Hant-HK") == "zh-TW"
    assert normalize_locale("zh-Hans") == "zh-CN"
    assert normalize_locale("fr-FR") == "en"
    assert is_self_query("Tell me about Atlas", ["Vellum", "Atlas"], SEED)
    assert is_self_query("說說你的過去", ["Vellum"], SEED)
    assert is_self_query("What happened at your Vespers?", [], SEED)
    assert not is_self_query("What did I eat on Tuesday?", ["Vellum"], SEED)
    # Everyday phrasing about one's own archive is not a question about the librarian.
    assert not is_self_query("What is in the archive about my trip?", ["Vellum"], SEED)
    assert not is_self_query("我的檔案館裡有外婆的食譜嗎", ["Vellum"], SEED)
    assert not is_self_query("Ask the curator of the museum", ["Vellum"], SEED)
    custom = _config(self_query_phrases=("old friend",), self_canon_terms=())
    assert is_self_query("hello old friend", [], custom)
    assert not is_self_query("tell me about your past", [], custom)


def test_translation_overlay_falls_back_per_item(tmp_path: Path) -> None:
    base = {
        "schema": 1,
        "id": "demo",
        "name": "Demo",
        "persona": "English persona.",
        "fragments": [
            {"id": "a", "text": "English A.", "themes": ["x"], "tier": "first"},
            {"id": "b", "text": "English B.", "themes": [], "tier": "rare"},
        ],
    }
    (tmp_path / "demo.json").write_text(json.dumps(base), encoding="utf-8")
    (tmp_path / "zh-TW").mkdir()
    (tmp_path / "zh-TW" / "demo.json").write_text(
        json.dumps(
            {
                "id": "demo",
                "persona": "Translated persona.",
                "fragments": [{"id": "a", "text": "A2."}],
            }
        ),
        encoding="utf-8",
    )
    load_presets.cache_clear()
    try:
        translated = load_presets("zh-TW", tmp_path)["demo"]
        assert translated.persona == "Translated persona."
        assert translated.name == "Demo"
        assert [fragment.text for fragment in translated.fragments] == ["A2.", "English B."]
        # Seed files written with tiers read as weights.
        assert [fragment.weight for fragment in translated.fragments] == ["everyday", "heart"]
        assert load_presets("zh-CN", tmp_path)["demo"].persona == "English persona."
    finally:
        load_presets.cache_clear()


def test_shipped_lore_files_are_valid() -> None:
    presets = load_presets()
    assert "vellum" in presets
    for preset in presets.values():
        assert preset.fragments
        assert len({fragment.key for fragment in preset.fragments}) == len(preset.fragments)


@pytest.mark.parametrize("locale", ["en", "zh-TW", "zh-CN"])
def test_every_locale_loads(locale: str) -> None:
    assert load_presets(locale).keys() == load_presets("en").keys()


# --- shipped lore content ----------------------------------------------------------


def test_shipped_lore_loads_in_every_locale() -> None:
    """All six presets load in en, zh-TW, and zh-CN with identical fragment ids."""
    from app.module.companion.service.preset_lore_catalog import load_presets

    english = load_presets("en")
    assert sorted(english) == ["atlas", "herbaria", "horologe", "nocturne", "quill", "vellum"]
    english_ids = {
        preset_id: [fragment.key for fragment in story.fragments]
        for preset_id, story in english.items()
    }
    from app.module.companion.service.preset_lore_catalog import LORE_DIRECTORY as seed_dir

    for preset_id, ids in english_ids.items():
        seed = json.loads((seed_dir / f"{preset_id}.json").read_text(encoding="utf-8"))
        # Every fragment in her file is hers, in file order.
        assert ids == [fragment["id"] for fragment in seed["fragments"]]
    for locale in ("zh-TW", "zh-CN"):
        translated = load_presets(locale)
        for preset_id, story in translated.items():
            assert [fragment.key for fragment in story.fragments] == english_ids[preset_id]
            assert story.persona != english[preset_id].persona
            translated_texts = {fragment.text for fragment in story.fragments}
            assert translated_texts.isdisjoint(
                {fragment.text for fragment in english[preset_id].fragments}
            )


def test_shipped_lore_refs_point_at_canon() -> None:
    """Every fragment's refs name a canon entity; Vellum's first passage has refs."""
    import json

    from app.module.companion.service.preset_lore_catalog import LORE_DIRECTORY, load_presets

    canon = json.loads((LORE_DIRECTORY / "canon.json").read_text(encoding="utf-8"))
    entities = set(canon["entities"])
    presets = load_presets("en")
    for story in presets.values():
        for fragment in story.fragments:
            assert set(fragment.refs) <= entities
    assert presets["vellum"].fragments[0].refs
