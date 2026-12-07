"""history_message grep (archive-tools-v27) and the curiosity rule (archive-agent-v30).

Covers the argument contract (exactly one of message_id or grep), the frozen
schema and version gating, the literal multi-term search over the account's
own past messages (OR, quoted phrases, escaping, newest first, limits, the
exclusions history reads apply, RLS), the librarian's ``scope="self"`` grep
over her own replies, and the seeded-prompt migration.
"""

import asyncio
import importlib.util
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Engine, text

from app.module.agent.domain.history_domain import (
    HistoryGrepMatch,
    HistoryGrepResult,
    HistoryMessage,
)
from app.module.agent.domain.system_entry_domain import default_sections
from app.module.agent.domain.tool_args import HistoryMessageArgs, HistoryMessageScopedArgs
from app.module.agent.domain.tool_catalog import (
    PROMPT_VERSION,
    TOOLS_VERSION,
    tool_definitions,
)
from app.module.agent.repository.history_repository import AgentHistoryRepository
from app.module.agent.service.tool_registry import AgentToolRegistry
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.shared.text_grep import GREP_MAX_MATCHES, parse_grep_terms
from tests.conftest import UserClient
from tests.test_prompt_tools_v31 import seed_at_v30

CONVERSATIONS = "/api/v1/agent/conversations"
PREFERENCE = "/api/v1/companions/preference"
BACKEND = Path(__file__).resolve().parents[1]


# --- arguments and schema -------------------------------------------------------------


def test_exactly_one_of_message_id_or_grep_is_required() -> None:
    assert HistoryMessageArgs.model_validate({"message_id": 4}).grep is None
    assert HistoryMessageArgs.model_validate({"grep": 'plum "apple tree"'}).message_id is None
    for bad in (
        {},
        {"message_range": 2},
        {"message_id": 4, "grep": "plum"},
        {"grep": "a"},
        {"grep": "  x  "},
        {"grep": "x" * 201},
        {"message_id": 0},
    ):
        with pytest.raises(ValidationError):
            HistoryMessageArgs.model_validate(bad)
    with pytest.raises(ValidationError, match="exactly one of message_id"):
        HistoryMessageArgs.model_validate({})
    with pytest.raises(ValidationError, match="exactly one of message_id"):
        HistoryMessageScopedArgs.model_validate({"message_id": 3, "grep": "plum"})


def test_scoped_arguments_keep_self_ids_and_take_grep() -> None:
    scoped = HistoryMessageScopedArgs.model_validate({"grep": "lamp", "scope": "self"})
    assert scoped.grep == "lamp" and scoped.message_id is None
    # A self id is the number of one of her past replies; life stories are
    # memories now. Like read_memory's memory_id, a message id is a JSON
    # integer in both scopes, refused before coercion: "12" and true are
    # not entry 12 or entry 1.
    assert (
        HistoryMessageScopedArgs.model_validate({"message_id": 12, "scope": "self"}).message_id
        == 12
    )
    assert HistoryMessageScopedArgs.model_validate({"message_id": 12}).message_id == 12
    for scope in ("self", "archive"):
        for refused in ("12", "vellum-012", True, 1.5, 0, -3):
            with pytest.raises(ValidationError):
                HistoryMessageScopedArgs.model_validate({"message_id": refused, "scope": scope})
    for refused in ("12", True):
        with pytest.raises(ValidationError, match="JSON integer"):
            HistoryMessageArgs.model_validate({"message_id": refused})
    with pytest.raises(ValidationError):
        HistoryMessageScopedArgs.model_validate({"scope": "self"})


def test_new_schemas_offer_grep_in_both_forms() -> None:
    assert TOOLS_VERSION == "archive-tools-v41"
    for companion in (False, True):
        function = next(
            item["function"]
            for item in tool_definitions(companion=companion)
            if item["function"]["name"] == "history_message"
        )
        properties = function["parameters"]["properties"]
        assert "grep" in properties and '"maxLength": 200' in json.dumps(properties["grep"])
        assert "required" not in function["parameters"]
        # From archive-tools-v29 every conversation offers scope "self".
        assert "scope" in properties
        description = function["description"]
        assert "pass grep instead" in description and "not this one" in description
        assert "integer message_id" in description
        assert "only your own past replies" in description
        # The term rules are stated once, on read_file's grep.
        assert "read_file grep" in properties["grep"]["description"]
        assert "Not with grep" in properties["message_id"]["description"]


# --- registry dispatch with a fake history service ----------------------------------


class _FakeHistory:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def grep_messages(self, query: str, **kwargs: Any) -> HistoryGrepResult:
        self.calls.append({"query": query, **kwargs})
        message = HistoryMessage(
            entry_id=41,
            conversation_id=7,
            conversation_title="Orchard <plans>",
            role="user",
            created_at=datetime(2026, 5, 1, tzinfo=UTC),
            content="the plum tree by the gate",
        )
        return HistoryGrepResult(
            query=query,
            terms=parse_grep_terms(query),
            matches=[
                HistoryGrepMatch(
                    message=message,
                    terms=["plum"],
                    match_count=1,
                    snippet="the plum tree by the gate",
                )
            ],
            has_more=True,
        )


def _grep_outcome(arguments: dict[str, Any]) -> tuple[Any, Any]:
    history = _FakeHistory()

    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(history_service=history)

    outcome = asyncio.run(
        AgentToolRegistry(scope).execute(
            "history_message",
            arguments,
            call_id="call-1",
            max_chars=8000,
        )
    )
    return outcome, history


def test_every_conversation_may_grep_history() -> None:
    """Tools are always the latest (archive-tools-v38): no frozen-version gate."""
    outcome, history = _grep_outcome({"grep": "plum"})
    assert outcome.status == "ok"
    assert history.calls == [{"query": "plum", "limit": GREP_MAX_MATCHES}]


def test_archive_grep_renders_matches_with_entry_ids() -> None:
    outcome, history = _grep_outcome({"grep": 'plum "gate post"'})
    assert outcome.status == "ok"
    assert history.calls == [{"query": 'plum "gate post"', "limit": GREP_MAX_MATCHES}]
    grep = parse(outcome.content)
    assert grep.tag == "history_grep"
    assert grep.get("has_more") == "true" and grep.get("terms") == "2"
    match = grep.find("match")
    assert match is not None
    assert match.get("id") == "41" and match.get("title") == "Orchard <plans>"
    assert match.get("speaker") == "the person"
    assert [term.text for term in match.findall("term")] == ["plum"]
    hint = grep.findtext("grep_hint") or ""
    assert "[history:id]" in hint and "message_range" in hint and "More messages" in hint
    data = outcome.data
    assert data["grep"] == 'plum "gate post"' and data["terms"] == ["plum", "gate post"]
    assert data["matches"][0]["message_id"] == 41
    assert data["matches"][0]["conversation_title"] == "Orchard <plans>"


# --- the database search ------------------------------------------------------------


def _conversation(client: TestClient, title: str = "Grep") -> int:
    response = client.post(CONVERSATIONS, json={"title": title})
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


def _say(client: TestClient, words: str, reply: str = "Noted.") -> tuple[int, dict[str, Any]]:
    """Start a conversation with ``words``; return its id and the user entry."""
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(reply)
    conversation_id = _conversation(client)
    turn = _turn(client, conversation_id, words)
    user = next(entry for entry in turn["entries"] if entry["kind"] == "pi.user")
    return conversation_id, user


def _grep(
    client: TestClient,
    grep: str,
    *,
    conversation_id: int | None = None,
    scope: str | None = None,
) -> tuple[dict[str, Any], FakeChatGenerator]:
    arguments: dict[str, Any] = {"grep": grep}
    if scope is not None:
        arguments["scope"] = scope
    generator = FakeChatGenerator(
        [tool_call_result("history_message", arguments, call_id="call_grep"), text_result("ok")]
    )
    client.app.state.agent_chat_generator = generator
    target = conversation_id if conversation_id is not None else _conversation(client)
    turn = _turn(client, target, "Find it in our old conversations.")
    result = next(
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == "history_message"
    )
    return result, generator


def _ids(result: dict[str, Any]) -> list[int]:
    return [int(match["message_id"]) for match in result["data"]["matches"]]


def test_grep_ors_terms_keeps_phrases_and_lists_newest_first(client: TestClient) -> None:
    _, plum = _say(client, "We planted a Plum tree by the gate.")
    _, apple = _say(client, "The apple orchard needs pruning.")
    _, other = _say(client, "Nothing about fruit here, only the gate tree.")
    _, apples = _say(client, "apples and PLUMS for the jam")

    result, generator = _grep(client, 'plum apple "tree by"')
    data = result["data"]
    assert data["status"] == "ok"
    assert data["terms"] == ["plum", "apple", "tree by"]
    ids = _ids(result)
    assert ids == sorted(ids, reverse=True)
    assert set(ids) == {int(plum["id"]), int(apple["id"]), int(apples["id"])}
    assert int(other["id"]) not in ids
    by_id = {int(match["message_id"]): match for match in data["matches"]}
    assert by_id[int(plum["id"])]["terms"] == ["plum", "tree by"]
    assert by_id[int(apples["id"])]["terms"] == ["plum", "apple"]
    assert "Plum tree" in by_id[int(plum["id"])]["excerpt"]
    assert data["has_more"] is False
    text_for_model = next(
        message["content"]
        for message in generator.requests[1].messages
        if message.get("role") == "tool"
    )
    assert "<history_grep" in text_for_model and "<term>tree by</term>" in text_for_model

    # A quoted phrase is never split into words.
    phrase, _ = _grep(client, '"gate plum"')
    assert phrase["data"]["matches"] == []


def test_grep_terms_are_literal(client: TestClient) -> None:
    _, percent = _say(client, "The discount was 50% off on Tuesday.")
    _, underscore = _say(client, "The file is named pears_ripe.txt.")
    _, backslash = _say(client, "Saved under C:\\temp\\harvest today.")
    _say(client, "We sold 500 boxes of pearsXripe.")

    escaped, _ = _grep(client, "pear_ 5%f")
    assert escaped["data"]["matches"] == []
    literal, _ = _grep(client, "pears_ripe")
    assert _ids(literal) == [int(underscore["id"])]
    percent_hit, _ = _grep(client, "50%")
    assert _ids(percent_hit) == [int(percent["id"])]
    slash, _ = _grep(client, "temp\\harvest")
    assert _ids(slash) == [int(backslash["id"])]


def test_grep_reads_message_text_only_and_skips_the_current_conversation(
    client: TestClient,
) -> None:
    # The assistant reply is searched; the tool call's arguments are not.
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result("search_knowledge", {"query": "quinceglow"}, call_id="call_q"),
            text_result("The quince jelly recipe is ready."),
        ]
    )
    conversation_id = _conversation(client)
    turn = _turn(client, conversation_id, "Any recipes?")
    reply = next(
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.assistant" and entry["model"][0].get("content")
    )
    assert int(reply["id"])
    nothing, _ = _grep(client, "quinceglow")
    assert nothing["data"]["matches"] == []
    found, _ = _grep(client, "quince jelly")
    assert _ids(found) == [int(reply["id"])]
    assert found["data"]["matches"][0]["role"] == "assistant"

    # The asking conversation is already in context and is left out.
    current, _ = _grep(client, "quince", conversation_id=conversation_id)
    assert current["data"]["matches"] == []
    # Its own grep request ("Find it in our old conversations.") is not a hit elsewhere.
    _, marker = _say(client, "lanternmoss was the old codeword")
    later, _ = _grep(client, "lanternmoss")
    assert _ids(later) == [int(marker["id"])]


def test_grep_hides_deleted_conversations(client: TestClient) -> None:
    conversation_id, user = _say(client, "saffronquill is retired")
    before, _ = _grep(client, "saffronquill")
    assert _ids(before) == [int(user["id"])]
    deleted = client.delete(f"{CONVERSATIONS}/{conversation_id}")
    assert deleted.status_code == 204, deleted.text
    after, _ = _grep(client, "saffronquill")
    assert after["data"]["matches"] == []


def test_grep_lists_at_most_twenty_and_says_when_more_match(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    conversation_id, first = _say(client, "cobaltfern note 0")
    with owner_engine.begin() as connection:
        # Test fixture only: 24 more matching user messages in one conversation.
        template = (
            connection.execute(
                text("SELECT * FROM agent_entry WHERE id = :id"), {"id": int(first["id"])}
            )
            .mappings()
            .one()
        )
        for number in range(1, 25):
            connection.execute(
                text(
                    "INSERT INTO agent_entry (user_id, conversation_id, commit_seq, kind, "
                    "model, data, created_at) VALUES (:user_id, :conversation_id, "
                    ":commit_seq, 'pi.user', CAST(:model AS jsonb), '{}'::jsonb, now())"
                ),
                {
                    "user_id": template["user_id"],
                    "conversation_id": conversation_id,
                    "commit_seq": int(template["commit_seq"]) + 100 + number,
                    "model": json.dumps([{"role": "user", "content": f"cobaltfern note {number}"}]),
                },
            )
    result, _ = _grep(client, "cobaltfern")
    data = result["data"]
    assert len(data["matches"]) == GREP_MAX_MATCHES
    assert data["has_more"] is True
    ids = _ids(result)
    assert ids == sorted(ids, reverse=True) and int(first["id"]) not in ids


def test_grep_never_sees_another_account(
    user_client_factory: Any,
) -> None:
    alice: UserClient = user_client_factory("alice")
    bob: UserClient = user_client_factory("bob")
    _, alice_entry = _say(alice.client, "alicecobalt private note")
    _, bob_entry = _say(bob.client, "bobgarnet private note")

    mine, _ = _grep(alice.client, "alicecobalt bobgarnet")
    assert _ids(mine) == [int(alice_entry["id"])]
    theirs, _ = _grep(bob.client, "alicecobalt")
    assert theirs["data"]["matches"] == []

    # Row-level security, not only the query's owner filter: Bob's session
    # asking for Alice's rows by her id still sees nothing.
    database = bob.client.app.state.db

    async def cross_account() -> int:
        async with database.user_session(bob.user_id, bob.role) as session:
            rows = await AgentHistoryRepository(session, user_id=alice.user_id).grep_messages(
                ["alicecobalt"], limit=5
            )
            return len(rows)

    assert bob.client.portal.call(cross_account) == 0
    assert int(bob_entry["id"]) not in _ids(mine)


# --- scope "self": her own replies only -------------------------------------------


def test_self_grep_finds_only_her_own_replies(client: TestClient) -> None:
    _, person = _say(client, "The lighthouse keeper told me a story.")
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [text_result("Vellum here: the lighthouse keeps its own hours.")]
    )
    conversation_id = _conversation(client)
    turn = _turn(client, conversation_id, "Tell me about it.")
    vellum = next(entry for entry in turn["entries"] if entry["kind"] == "pi.assistant")

    result, _ = _grep(client, "lighthouse", scope="self")
    data = result["data"]
    assert data["status"] == "ok" and data["scope"] == "self"
    assert _ids(result) == [int(vellum["id"])]
    assert int(person["id"]) not in _ids(result)
    root = parse(result["model"][0]["content"])[0]
    assert root.tag == "self_grep"
    reply = root.find("past_reply")
    assert reply is not None and reply.get("own") == "true"
    assert reply.get("said_by") == "Vellum"
    assert "do not cite" in (root.findtext("grep_hint") or "")

    # Archive scope sees both the person's words and her reply.
    archive, _ = _grep(client, "lighthouse")
    assert set(_ids(archive)) >= {int(person["id"]), int(vellum["id"])}

    # Another librarian does not find Vellum's words as her own.
    client.patch(PREFERENCE, json={"selected": "preset:atlas"})
    other, _ = _grep(client, "lighthouse", scope="self")
    assert other["data"]["matches"] == []


def test_self_grep_without_a_librarian_is_a_clear_error(client: TestClient) -> None:
    client.patch(PREFERENCE, json={"enabled": False})
    result, _ = _grep(client, "lighthouse", scope="self")
    assert result["data"]["error_code"] == "agent_self_scope_unavailable_error"


# --- archive-agent-v30: the curiosity rule ------------------------------------------


def _migration() -> ModuleType:
    path = BACKEND / "alembic/versions/f3a7c1d9b2e4_curiosity_instruction.py"
    spec = importlib.util.spec_from_file_location("curiosity_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_curiosity_rule_is_seeded_after_the_check_rule() -> None:
    assert PROMPT_VERSION == "archive-agent-v35"
    module = _migration()
    # archive-agent-v31 rewrote the check rule (a6c2e8f4d1b7); compare with the
    # seed as it stood at v30.
    assert default_sections()
    instructions = seed_at_v30()["Instructions"]
    for title, old, new in module._REPLACEMENTS:
        assert title == "Instructions"
        assert new in instructions and new.startswith(old)
    assert "- Be curious." in instructions
    assert instructions.index("do not stop at the first hit") < instructions.index("- Be curious.")


def test_curiosity_migration_round_trips_and_spares_edited_rows(owner_engine: Engine) -> None:
    module = _migration()
    ((title, old, new),) = module._REPLACEMENTS
    seeded = seed_at_v30()[title]
    previous = seeded.replace(new, old)
    assert previous != seeded
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(
                text("UPDATE system_prompt_section SET body = :body WHERE title = :title"),
                {"title": title, "body": seeded},
            )
            rows = connection.execute(
                text("SELECT id, body FROM system_prompt_section WHERE title = :title"),
                {"title": title},
            ).all()
            assert [row.body for row in rows] == [seeded]
            connection.execute(
                text(
                    "INSERT INTO system_prompt_section (title, body, sort_order) "
                    "SELECT :title, :body, sort_order + 100 "
                    "FROM system_prompt_section WHERE id = :id"
                ),
                {"title": title, "body": "root's own words", "id": rows[0].id},
            )
            params = {"title": title}
            connection.execute(
                module._SECTION_REPLACE, {**params, "from_text": new, "to_text": old}
            )
            bodies = (
                connection.execute(
                    text("SELECT body FROM system_prompt_section WHERE title = :title ORDER BY id"),
                    params,
                )
                .scalars()
                .all()
            )
            assert bodies == [previous, "root's own words"]
            for _ in range(2):  # upgrade adds the rule once, even if run again
                connection.execute(
                    module._SECTION_REPLACE_ONCE, {**params, "from_text": old, "to_text": new}
                )
            bodies = (
                connection.execute(
                    text("SELECT body FROM system_prompt_section WHERE title = :title ORDER BY id"),
                    params,
                )
                .scalars()
                .all()
            )
            assert bodies == [seeded, "root's own words"]
        finally:
            transaction.rollback()
