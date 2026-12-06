"""Compaction summaries share the conversation history and its search.

The structured summary prompt (goal and completion criteria, decisions,
results with their sources, dead ends, open questions, next steps) is checked
as text, and the advisory section check is pure. A model-written compaction
summary lives in ``agent_entry`` beside the messages, so the history indexer
windows its ``<summary>`` into the shared chunk table; ``search_knowledge``,
``history_message`` (by id and by grep), and the ``[history:id]`` endpoint
return it labelled as a compaction summary with the entry range it covers. A
deterministic (fallback) summary and the copied request log are never history
text. The summary is the agent's own handoff note, written in a compaction
turn on the main chat model. Offline: fake chat generators.
"""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.domain.agent_domain import KIND_ASSISTANT, KIND_COMPACTION, KIND_USER
from app.module.agent.domain.compaction_summary_domain import (
    SUMMARY_SECTIONS,
    compaction_summary_text,
    missing_summary_sections,
)
from app.module.agent.domain.history_domain import (
    compaction_coverage,
    entry_index_text,
    entry_message_text,
    is_searchable_compaction,
)
from app.module.agent.domain.self_compaction_domain import (
    SELF_COMPACTION_PROMPT_VERSION,
    render_compaction_request,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import UserClient
from tests.test_agent_history import index_all

CONVERSATIONS = "/api/v1/agent/conversations"

STRUCTURED_SUMMARY = (
    "## Goal and completion criteria\n"
    "- Find the quillfeather receipt; done when its date and amount are listed.\n"
    "## Decisions and constraints\n- none\n"
    "## Progress and results\n"
    "- quillfeather receipt dated 2019-04-02, 312 EUR [file:3#1]\n"
    "## Dead ends\n- timeline 2018 returned nothing\n"
    "## Open questions\n- none\n"
    "## Next steps\n- confirm the amount with read_file [file:3#2]\n"
)


# --- prompt and parsing (pure) ----------------------------------------------------------


def test_prompt_asks_for_the_six_sections_in_order() -> None:
    prompt = render_compaction_request(
        display_chars=10_000, max_chars=40_000, max_tokens=33_192, pending_user_turn=True
    )
    positions = [prompt.index(f"## {section}\n") for section in SUMMARY_SECTIONS]
    assert positions == sorted(positions)
    for needle in (
        "definition of done",
        "status (done, in progress, blocked, not started)",
        "[file:12#3]",
        "[memory:7]",
        "[summary:4]",
        "[history:88]",
        "[web:w3]",
        "[history:&lt;entry_id&gt;]",
        "(read_timeline year=2019, entry 412)",
        "Never invent, merge, or renumber an id",
        "earlier compaction summary",
        "keep the sources of what you carry over",
        "language the person mostly writes in",
        "10000 characters",
    ):
        assert needle in prompt, needle


def test_missing_sections_are_reported_not_enforced() -> None:
    assert missing_summary_sections(STRUCTURED_SUMMARY) == []
    # Headings in any Markdown level and case still count.
    relaxed = STRUCTURED_SUMMARY.replace("## Dead ends", "### dead ENDS ##")
    assert missing_summary_sections(relaxed) == []
    assert missing_summary_sections("just prose, no headings") == list(SUMMARY_SECTIONS)
    partial = "## Goal and completion criteria\n- x\n## Next steps\n- y"
    assert missing_summary_sections(partial) == [
        "Decisions and constraints",
        "Progress and results",
        "Dead ends",
        "Open questions",
    ]
    # A heading word inside a line is not a heading.
    assert "Next steps" in missing_summary_sections("see Next steps below")


def test_history_text_of_a_compaction_is_its_summary_only() -> None:
    content = (
        '<compaction><user_requests><request entry_id="4">old ask</request>'
        "</user_requests><summary>a &lt;b&gt; &amp; c</summary>"
        '<last_user_input entry_id="9">latest ask</last_user_input></compaction>'
    )
    messages = [{"role": "user", "content": content}]
    assert compaction_summary_text(content) == "a <b> & c"
    assert entry_message_text(KIND_COMPACTION, messages) == "a <b> & c"
    # A forced compaction prefixes the rendered template.
    forced = [{"role": "user", "content": "Keep it short.\n\n" + content}]
    assert entry_message_text(KIND_COMPACTION, forced) == "a <b> & c"
    model_data = {"summary_source": "auxiliary_model", "source_entry_ids": [7, 3, 5]}
    assert is_searchable_compaction(model_data)
    # The agent's own handoff note is searchable the same way.
    assert is_searchable_compaction({"summary_source": "agent"})
    assert entry_index_text(KIND_COMPACTION, messages, model_data) == "a <b> & c"
    for data in ({"summary_source": "deterministic"}, {}, None, ["x"]):
        assert not is_searchable_compaction(data)
        assert entry_index_text(KIND_COMPACTION, messages, data) == ""
    assert compaction_coverage(model_data) == (3, 7)
    assert compaction_coverage({"source_entry_ids": []}) == (None, None)
    assert compaction_coverage({"source_entry_ids": [True, "x"]}) == (None, None)
    assert compaction_coverage(None) == (None, None)
    # Messages are unchanged and need no data.
    user = [{"role": "user", "content": "hello"}]
    assert entry_index_text(KIND_USER, user, None) == "hello"
    assistant = [{"role": "assistant", "content": "hi"}]
    assert entry_index_text(KIND_ASSISTANT, assistant, None) == "hi"


# --- integration ------------------------------------------------------------------------


def _conversation(client: TestClient, *asks: str, title: str = "Receipts") -> int:
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(
        *[f"Answer {index}." for index in range(len(asks))]
    )
    created = client.post(CONVERSATIONS, json={"title": title})
    assert created.status_code == 201, created.text
    conversation_id = int(created.json()["id"])
    for ask in asks:
        _turn(client, conversation_id, ask)
    return conversation_id


def _turn(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _compact(
    client: TestClient, conversation_id: int, handoff: str | None = None
) -> dict[str, Any]:
    """Compact now; the agent answers the request with ``handoff``.

    Without a handoff the fake model has nothing scripted, the turn fails
    twice, and the boundary falls back to the no-model summary.
    """
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(
        *([handoff] if handoff is not None else [])
    )
    response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _tool_result(
    client: TestClient,
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    conversation_id = _conversation(client, title="Asking")
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [tool_call_result(name, arguments, call_id="call_1"), text_result("ok")]
    )
    turn = _turn(client, conversation_id, "Look it up in our history.")
    result: dict[str, Any] = next(
        entry
        for entry in turn["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == name
    )
    return result


def _model_compaction(client: TestClient, summary: str = STRUCTURED_SUMMARY) -> dict[str, Any]:
    conversation_id = _conversation(
        client,
        "Find the receipt for the pen. Only an earlyrequestword here.",
        "And its amount.",
    )
    entry = _compact(client, conversation_id, summary)
    assert entry["kind"] == KIND_COMPACTION
    return entry


def _history_chunks(engine: Engine, entry_id: int) -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT content FROM chunk WHERE source_kind = 'history' "
                "AND source_id = :entry_id AND is_current ORDER BY chunk_index"
            ),
            {"entry_id": entry_id},
        ).all()
    return [str(row[0]) for row in rows]


def test_a_model_summary_records_its_prompt_version_and_sections(
    client: TestClient,
) -> None:
    entry = _model_compaction(client)
    assert entry["data"]["summary_source"] == "agent"
    assert entry["data"]["summary_prompt_version"] == SELF_COMPACTION_PROMPT_VERSION
    assert entry["data"]["summary_missing_sections"] == []

    loose = _model_compaction(client, "quillfeather: dated 2019-04-02 [file:3#1]")
    assert loose["data"]["summary_missing_sections"] == list(SUMMARY_SECTIONS)
    # The summary is kept as written even without the sections.
    assert "quillfeather: dated 2019-04-02 [file:3#1]" in loose["model"][0]["content"]


def test_the_indexer_windows_only_a_model_written_summary(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    entry = _model_compaction(client)
    deterministic_id = int(_compact(client, _conversation(client, "zz fallback ask"))["id"])
    index_all(client)

    windows = _history_chunks(owner_engine, int(entry["id"]))
    joined = "".join(windows)
    assert windows and "quillfeather receipt dated 2019-04-02" in joined
    # The request log and the verbatim latest request are not history text.
    assert "earlyrequestword" not in joined
    assert "<summary>" not in joined
    assert _history_chunks(owner_engine, deterministic_id) == []


def test_search_returns_a_labelled_compaction_summary(client: TestClient) -> None:
    entry = _model_compaction(client)
    index_all(client)
    first, last = compaction_coverage(entry["data"])
    assert first is not None and last is not None and first < last < int(entry["id"])

    result = _tool_result(client, "search_knowledge", {"query": "quillfeather receipt"})
    content = result["model"][0]["content"]
    assert f'<history_message id="{entry["id"]}"' in content
    assert 'role="compaction"' in content
    assert 'view="display_summary"' in content and 'complete="true"' in content
    assert f'covers="{first}-{last}"' in content
    assert "<compaction_hint>" in content
    hits = [
        item
        for item in result["data"]["history_results"]
        if int(item["entry_id"]) == int(entry["id"])
    ]
    assert hits
    hit = hits[0]
    assert hit["role"] == "compaction"
    assert hit["covers_first_entry_id"] == first
    assert hit["covers_last_entry_id"] == last


def test_history_message_opens_a_compaction_and_the_endpoint_cites_it(
    client: TestClient,
) -> None:
    entry = _model_compaction(client)
    result = _tool_result(
        client,
        "history_message",
        {"message_id": int(entry["id"]), "message_range": 1},
    )
    data = result["data"]
    assert data["status"] == "ok"
    assert data["role"] == "compaction"
    assert data["content"] == STRUCTURED_SUMMARY.strip()
    content = result["model"][0]["content"]
    assert 'focus="true"' in content and 'role="compaction"' in content
    assert "<compaction_hint>" in content
    # Neighbours are the messages around it, never another compaction.
    assert all(item["role"] in {"user", "assistant"} for item in data["neighbors"])

    cited = client.get(f"/api/v1/agent/history/{entry['id']}")
    assert cited.status_code == 200, cited.text
    assert cited.json()["role"] == "compaction"
    assert cited.json()["content"] == STRUCTURED_SUMMARY.strip()


def test_grep_finds_summary_text_but_not_the_copied_request_log(
    client: TestClient,
) -> None:
    entry = _model_compaction(client)

    found = _tool_result(client, "history_message", {"grep": "quillfeather"})
    matches = found["data"]["matches"]
    assert [int(match["message_id"]) for match in matches] == [int(entry["id"])]
    assert matches[0]["role"] == "compaction"
    assert 'role="compaction"' in found["model"][0]["content"]
    assert "<compaction_hint>" in found["model"][0]["content"]

    # The word is in the user message and in the compaction's request log; only
    # the user message is a match.
    copied = _tool_result(client, "history_message", {"grep": "earlyrequestword"})
    copied_ids = [int(match["message_id"]) for match in copied["data"]["matches"]]
    assert int(entry["id"]) not in copied_ids
    assert len(copied_ids) == 1
    assert copied["data"]["matches"][0]["role"] == "user"


def test_a_deterministic_compaction_is_not_grep_searchable(client: TestClient) -> None:
    conversation_id = _conversation(client, "orangewidget inventory")
    deterministic = _compact(client, conversation_id)
    assert deterministic["data"]["summary_source"] == "deterministic"

    found = _tool_result(client, "history_message", {"grep": "orangewidget"})
    roles = {match["role"] for match in found["data"]["matches"]}
    assert roles == {"user"}


def test_compaction_summaries_stay_owner_scoped(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("alice")
    bob = user_client_factory("bob")
    entry = _model_compaction(alice.client)
    index_all(alice.client)

    assert bob.client.get(f"/api/v1/agent/history/{entry['id']}").status_code == 404
    search = _tool_result(bob.client, "search_knowledge", {"query": "quillfeather"})
    assert all(
        int(item["entry_id"]) != int(entry["id"]) for item in search["data"]["history_results"]
    )
    grep = _tool_result(bob.client, "history_message", {"grep": "quillfeather"})
    assert grep["data"]["matches"] == []


def test_deleting_the_conversation_retires_its_compaction_windows(
    client: TestClient,
    owner_engine: Engine,
) -> None:
    entry = _model_compaction(client)
    index_all(client)
    assert _history_chunks(owner_engine, int(entry["id"]))

    deleted = client.delete(f"{CONVERSATIONS}/{entry['conversation_id']}")
    assert deleted.status_code in {200, 204}, deleted.text
    index_all(client)
    assert _history_chunks(owner_engine, int(entry["id"])) == []
