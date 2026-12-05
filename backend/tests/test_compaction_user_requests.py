"""Compaction carries the user's requests mechanically (archive-agent-v31).

After a compaction the model still sees, written by code and never
paraphrased: every earlier user request since the last reset, in order
(``<user_requests>``), and the latest request verbatim, labelled, with its
attachment names (``<last_user_input label=...>``). Requests made before an
earlier compaction boundary are never lost, so a long task survives any
number of compactions. Pure domain tests plus one API round trip; no provider.
"""

from typing import Any
from xml.etree.ElementTree import fromstring as parse

from fastapi.testclient import TestClient

from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_RESET,
    KIND_TOOL_RESULT,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import (
    LATEST_USER_REQUEST_LABEL,
    MAX_USER_REQUESTS_CHARS,
    build_compaction_draft,
)
from app.module.agent.domain.xml_domain import TRUNCATION_MARKER
from app.module.agent.test.fake_chat_generator import FakeChatGenerator

CONVERSATIONS = "/api/v1/agent/conversations"


def _user(entry_id: int, text: str, data: dict[str, Any] | None = None) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_USER,
        messages=({"role": "user", "content": text},),
        data=data,
    )


def _assistant(entry_id: int, text: str) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_ASSISTANT,
        messages=({"role": "assistant", "content": text},),
    )


def _tool(entry_id: int) -> TranscriptEntry:
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_TOOL_RESULT,
        data={"tool": "web_search", "status": "ok", "arguments": {"query": "q"}},
    )


def _as_entry(entry_id: int, entries: list[TranscriptEntry]) -> TranscriptEntry:
    draft = build_compaction_draft(entries, reason="auto_context_threshold", auto=True)
    return TranscriptEntry(
        id=entry_id,
        kind=KIND_COMPACTION,
        messages=tuple(draft.messages),
        data=draft.data,
        head_entry_id=entry_id,
    )


def _content(entries: list[TranscriptEntry], **kwargs: Any) -> str:
    draft = build_compaction_draft(entries, reason="manual", auto=False, **kwargs)
    content = draft.messages[0]["content"]
    assert isinstance(content, str)
    return content


def _requests(content: str) -> list[str]:
    root = parse(content)
    block = root.find("user_requests")
    if block is None:
        return []
    return [item.text or "" for item in block.findall("request")]


def _latest(content: str) -> tuple[str, dict[str, str]]:
    element = parse(content).find("last_user_input")
    assert element is not None
    return element.text or "", dict(element.attrib)


def test_latest_request_is_copied_verbatim_and_labelled() -> None:
    request = "Write the report:\n  1. wrench <history>\n  2. timeline & dates\n\nThanks."
    entries = [
        _user(1, "Hello."),
        _assistant(2, "Hi."),
        _user(3, request),
        _tool(4),
    ]
    content = _content(entries)
    text, attributes = _latest(content)
    assert text == request  # whitespace, line breaks, and markup characters kept
    assert attributes == {"label": LATEST_USER_REQUEST_LABEL, "entry_id": "3"}
    assert LATEST_USER_REQUEST_LABEL == "Latest user request (verbatim)"
    # Earlier requests come first, the latest last; everything is strict XML.
    assert content.index("<user_requests") < content.index("<summary>")
    assert content.index("</summary>") < content.index("<last_user_input")
    assert _requests(content) == ["Hello."]


def test_attachments_are_named_in_the_carried_request() -> None:
    entries = [
        _user(1, "Look at this.", {"attachments": [{"id": 12, "file_name": "plan.png"}]}),
        _user(2, "", {"attachments": [{"id": 13, "file_name": "map.jpg"}]}),
    ]
    content = _content(entries)
    text, _ = _latest(content)
    assert text == "Attached: map.jpg (chat image 13)"
    assert _requests(content) == ["Look at this. Attached: plan.png (chat image 12)"]


def test_an_absurdly_long_request_is_cut_with_a_marker() -> None:
    request = "start " + "x" * 9_000
    content = _content([_user(1, request)], max_last_user_chars=4_000)
    text, _ = _latest(content)
    assert len(text) == 4_000
    assert text.startswith("start ") and text.endswith(TRUNCATION_MARKER)
    short = "y" * 3_999
    assert _latest(_content([_user(1, short)], max_last_user_chars=4_000))[0] == short


def test_every_earlier_request_survives_repeated_compaction() -> None:
    first = [_user(1, "Task: audit every prompt."), _assistant(2, "Starting."), _user(3, "Also B.")]
    one = _as_entry(4, first)
    # A long tool loop after the first compaction: no user entry in the segment.
    second_log = [*first, one, _tool(5), _tool(6)]
    content = _content(second_log)
    assert _requests(content) == ["Task: audit every prompt."]
    text, attributes = _latest(content)
    assert text == "Also B." and attributes["entry_id"] == "3"

    two = _as_entry(7, second_log)
    third_log = [*second_log, two, _user(8, "Now C."), _tool(9)]
    content = _content(third_log)
    assert _requests(content) == ["Task: audit every prompt.", "Also B."]
    assert _latest(content)[0] == "Now C."
    # An earlier compaction contributes its summary only, never its request list.
    summary = parse(content).find("summary")
    assert summary is not None and "user_requests" not in (summary.text or "")
    assert "Previous compaction:" in (summary.text or "")


def test_a_reset_starts_the_request_list_over() -> None:
    entries = [
        _user(1, "Old task."),
        TranscriptEntry(id=2, kind=KIND_RESET, data={"reason": "manual_clear"}, head_entry_id=2),
        _user(3, "New task."),
        _assistant(4, "Ok."),
        _user(5, "Detail."),
    ]
    content = _content(entries)
    assert _requests(content) == ["New task."]
    assert "Old task." not in "".join(_requests(content))


def test_many_requests_shrink_before_any_is_folded() -> None:
    entries = [_user(index, f"Request {index:03d} " + "z" * 400) for index in range(1, 31)]
    content = _content(entries)
    requests = _requests(content)
    assert len(requests) == 29  # all earlier requests, in order
    assert [item[:11] for item in requests] == [f"Request {i:03d}" for i in range(1, 30)]
    block = content[content.index("<user_requests") : content.index("</user_requests>")]
    assert len(block) <= MAX_USER_REQUESTS_CHARS

    many = [_user(index, f"Request {index:03d} " + "z" * 400) for index in range(1, 201)]
    content = _content(many)
    root = parse(content)
    block_element = root.find("user_requests")
    assert block_element is not None and block_element.get("count") == "199"
    omitted = block_element.find("omitted_requests")
    assert omitted is not None
    kept = _requests(content)
    assert kept[0].startswith("Request 001")
    assert kept[-1].startswith("Request 199")
    assert len(kept) + int(omitted.get("count", "0")) == 199


def test_forced_compaction_lists_requests_from_the_whole_log_within_budget() -> None:
    first = [_user(1, "Original goal."), _assistant(2, "Ok."), _user(3, "Second ask.")]
    one = _as_entry(4, first)
    earlier = [one, _tool(5), _assistant(6, "Progress.")]
    log = [*first, *earlier]
    draft = build_compaction_draft(
        earlier,
        reason="forced_context_budget",
        auto=True,
        target_tokens=300,
        request_log=log,
    )
    content = draft.messages[0]["content"]
    assert len(content) <= 300 * 3
    assert _requests(content) == ["Original goal."]
    assert _latest(content)[0] == "Second ask."
    assert draft.data["user_request_entry_ids"] == [1]
    assert draft.data["last_user_entry_id"] == 3


def test_manual_compaction_carries_every_request(client: TestClient) -> None:
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("One.", "Two.")
    created = client.post(CONVERSATIONS, json={"title": "Long task"})
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    asks = ["Plan the move.", "List the boxes.\n- books\n- lamps", "Now the budget."]

    def send(content: str) -> None:
        response = client.post(
            f"{CONVERSATIONS}/{conversation_id}/messages",
            json={"content": content},
            headers={"Accept": "application/json"},
        )
        assert response.status_code == 200, response.text

    def compact() -> dict[str, Any]:
        response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    send(asks[0])
    send(asks[1])
    first = compact()
    content = first["model"][0]["content"]
    assert _requests(content) == [asks[0]]
    assert _latest(content)[0] == asks[1]

    # Answered, so the next manual compaction folds it instead of carrying it.
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Three.")
    send(asks[2])
    second = compact()
    content = second["model"][0]["content"]
    assert _requests(content) == [asks[0], "List the boxes. - books - lamps"]
    text, attributes = _latest(content)
    assert text == asks[2]
    assert attributes["label"] == LATEST_USER_REQUEST_LABEL
    assert second["data"]["user_request_count"] == 2
    # The earlier compaction entry is stored once and never rewritten.
    detail = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    stored = next(entry for entry in detail["entries"] if entry["id"] == first["id"])
    assert stored["model"] == first["model"]
