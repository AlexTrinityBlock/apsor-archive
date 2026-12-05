"""The auxiliary model writes the compaction summary; the rest stays mechanical.

A persisted compaction asks the account's auxiliary model for a dense working
memory of intermediate results, sized to the summary share of the compaction
budget and hard-clipped to it. The request log and the verbatim latest
request are still built by code. Any failure falls back to the deterministic
summary, and ``data.summary_source`` / ``data.summary_fallback`` record which
path ran. Offline: a fake summariser through the app-state seam, and a fake
metered generator for the auxiliary adapter.
"""

import asyncio
from typing import Any
from xml.etree.ElementTree import fromstring as parse

import pytest
from fastapi.testclient import TestClient

from app.module.agent.dependencies import _AuxCompactionSummarizer
from app.module.agent.domain.agent_domain import (
    KIND_ASSISTANT,
    KIND_COMPACTION,
    KIND_TOOL_RESULT,
    KIND_USER,
    TranscriptEntry,
)
from app.module.agent.domain.compaction_domain import build_compaction_draft
from app.module.agent.domain.compaction_summary_domain import (
    COMPACTION_SUMMARIZER_SYSTEM_PROMPT,
    COMPACTION_SUMMARY_TIMEOUT_SECONDS,
    CompactionSummaryUnavailableError,
    fit_model_summary,
    summarizer_input,
    summarizer_max_tokens,
    summarizer_system_prompt,
)
from app.module.agent.domain.xml_domain import TRUNCATION_MARKER
from app.module.agent.test.fake_chat_generator import FakeChatGenerator
from app.module.knowledge.exception.domain_error import (
    AiProviderError,
    ChatUsageLimitExceededError,
)
from app.module.knowledge.protocol.text_generator_protocol import AiCompletion

CONVERSATIONS = "/api/v1/agent/conversations"


class FakeSummarizer:
    """Records each call and answers with a fixed text or raises."""

    def __init__(
        self,
        text: str = "",
        *,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.text = text
        self.error = error
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    @property
    def model_name(self) -> str:
        return "fake-aux"

    async def summarize(self, system_prompt: str, user_prompt: str, *, max_tokens: int) -> str:
        self.calls.append(
            {"system": system_prompt, "user": user_prompt, "max_tokens": max_tokens}
        )
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.text


def _conversation(client: TestClient, *asks: str) -> int:
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(
        *[f"Answer {index}." for index in range(len(asks))]
    )
    created = client.post(CONVERSATIONS, json={"title": "Long task"})
    assert created.status_code == 201, created.text
    conversation_id = int(created.json()["id"])
    for ask in asks:
        response = client.post(
            f"{CONVERSATIONS}/{conversation_id}/messages",
            json={"content": ask},
            headers={"Accept": "application/json"},
        )
        assert response.status_code == 200, response.text
    return conversation_id


def _compact(client: TestClient, conversation_id: int) -> dict[str, Any]:
    response = client.post(f"{CONVERSATIONS}/{conversation_id}/compact")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _parts(entry: dict[str, Any]) -> tuple[str, list[str], str]:
    root = parse(entry["model"][0]["content"])
    summary = root.find("summary")
    block = root.find("user_requests")
    latest = root.find("last_user_input")
    requests = [item.text or "" for item in block.findall("request")] if block is not None else []
    return (
        summary.text or "" if summary is not None else "",
        requests,
        latest.text or "" if latest is not None else "",
    )


def test_the_auxiliary_model_writes_the_summary(client: TestClient) -> None:
    summarizer = FakeSummarizer("Found: wrench in [file:3#1]; tried timeline 2019, nothing.")
    client.app.state.agent_compaction_summarizer = summarizer
    conversation_id = _conversation(client, "Find the wrench.", "Now the receipt.")
    entry = _compact(client, conversation_id)

    summary, requests, latest = _parts(entry)
    assert summary == "Found: wrench in [file:3#1]; tried timeline 2019, nothing."
    # The mechanical parts are unchanged: built by code, not by the model.
    assert requests == ["Find the wrench."]
    assert latest == "Now the receipt."
    assert entry["data"]["summary_source"] == "auxiliary_model"
    assert entry["data"]["summary_model"] == "fake-aux"
    assert entry["data"]["summary_truncated"] is False
    assert "summary_fallback" not in entry["data"]

    # The summary is within the display target: shown whole, nothing else stored.
    assert entry["data"]["summary_view"] == "display_summary"
    assert entry["data"]["display_summary_condensed"] is False
    assert entry["data"]["full_summary_part_ids"] == []
    assert 'complete="true"' in entry["model"][0]["content"]

    (call,) = summarizer.calls
    assert "15000 characters" in call["system"]  # the default display target
    assert "60000 characters" in call["system"]  # the full-summary ceiling
    assert call["max_tokens"] == summarizer_max_tokens(60_000)
    assert "Find the wrench." in call["user"] and "Answer 0." in call["user"]
    assert "<transcript>" in call["user"]


def test_only_runaway_output_is_clipped_at_the_full_summary_ceiling(
    client: TestClient,
) -> None:
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    stored = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_display_summary_chars": 2_000},
    )
    assert stored.status_code == 200, stored.text
    # 4 x 2,000 = 8,000 characters is the hard ceiling.
    client.app.state.agent_compaction_summarizer = FakeSummarizer("r" * 9_000)
    conversation_id = _conversation(client, "One.", "Two.")
    entry = _compact(client, conversation_id)
    _, _, latest = _parts(entry)
    assert entry["data"]["summary_truncated"] is True
    assert entry["data"]["full_summary_chars"] == 8_000
    assert latest == "Two."


@pytest.mark.parametrize(
    ("summarizer", "reason"),
    [
        (FakeSummarizer(error=CompactionSummaryUnavailableError("quota")), "quota"),
        (
            FakeSummarizer(error=CompactionSummaryUnavailableError("not_configured")),
            "not_configured",
        ),
        (FakeSummarizer(error=RuntimeError("boom")), "provider_error"),
        (FakeSummarizer("   "), "empty"),
        (None, "not_configured"),
    ],
)
def test_any_failure_falls_back_to_the_deterministic_summary(
    client: TestClient, summarizer: FakeSummarizer | None, reason: str
) -> None:
    client.app.state.agent_compaction_summarizer = summarizer
    conversation_id = _conversation(client, "Find the wrench.", "Now the receipt.")
    entry = _compact(client, conversation_id)
    summary, requests, latest = _parts(entry)
    assert "User: Find the wrench." in summary  # the deterministic lines
    assert requests == ["Find the wrench."]
    assert latest == "Now the receipt."
    assert entry["data"]["summary_source"] == "deterministic"
    assert entry["data"]["summary_fallback"] == reason


def test_a_slow_model_times_out_into_the_fallback(client: TestClient) -> None:
    client.app.state.agent_compaction_summarizer = FakeSummarizer("late", delay=5.0)
    client.app.state.agent_compaction_summary_timeout_seconds = 0.05
    conversation_id = _conversation(client, "One.", "Two.")
    entry = _compact(client, conversation_id)
    assert entry["data"]["summary_source"] == "deterministic"
    assert entry["data"]["summary_fallback"] == "timeout"


def test_summary_timeout_leaves_room_under_the_proxy_request_limit() -> None:
    """The summariser runs before the stream starts; Cloudflare closes at 100 s."""
    assert COMPACTION_SUMMARY_TIMEOUT_SECONDS == 60.0
    assert COMPACTION_SUMMARY_TIMEOUT_SECONDS <= 100 - 30


def test_a_stored_compaction_is_never_rewritten(client: TestClient) -> None:
    client.app.state.agent_compaction_summarizer = FakeSummarizer("first summary")
    conversation_id = _conversation(client, "One.", "Two.")
    first = _compact(client, conversation_id)
    client.app.state.agent_compaction_summarizer = FakeSummarizer("second summary")
    second = _compact(client, conversation_id)
    assert _parts(second)[0] == "second summary"
    detail = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    stored = next(entry for entry in detail["entries"] if entry["id"] == first["id"])
    assert stored["model"] == first["model"]


def test_a_refused_turn_never_pays_for_the_summary(client: TestClient) -> None:
    """A duplicate request id is refused before the auxiliary model is called."""
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    stored = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_threshold_tokens": 1_000},
    )
    assert stored.status_code == 200, stored.text
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Answer.")
    created = client.post(CONVERSATIONS, json={"title": "Long task"})
    conversation_id = int(created.json()["id"])
    message = {"content": "long request " * 600, "request_id": "dup-request-1"}
    first = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json=message,
        headers={"Accept": "application/json"},
    )
    assert first.status_code == 200, first.text

    summarizer = FakeSummarizer("should not be written")
    client.app.state.agent_compaction_summarizer = summarizer
    again = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json=message,
        headers={"Accept": "application/json"},
    )
    assert again.status_code == 409, again.text
    assert again.json()["error"] == "agent_request_duplicate"
    assert summarizer.calls == []

    # A new request id on the same over-threshold context does compact.
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts("Answer 2.")
    fresh = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "next", "request_id": "dup-request-2"},
        headers={"Accept": "application/json"},
    )
    assert fresh.status_code == 200, fresh.text
    assert len(summarizer.calls) == 1


def _entry(entry_id: int, kind: str, **fields: Any) -> TranscriptEntry:
    return TranscriptEntry(id=entry_id, kind=kind, **fields)


def test_summarizer_input_carries_results_and_the_previous_summary() -> None:
    previous = build_compaction_draft(
        [_entry(1, KIND_USER, messages=({"role": "user", "content": "Old ask."},))],
        reason="manual",
        auto=False,
        model_summary="Earlier: plum tree planted 1987 [memory:4] & kept.",
    )
    entries = [
        _entry(5, KIND_COMPACTION, messages=tuple(previous.messages), head_entry_id=5),
        _entry(6, KIND_USER, messages=({"role": "user", "content": "Check 1990."},)),
        _entry(
            7,
            KIND_ASSISTANT,
            messages=(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "read_timeline"}}],
                },
            ),
        ),
        _entry(
            8,
            KIND_TOOL_RESULT,
            messages=({"role": "tool", "content": "1990: no events." + "x" * 9_000},),
            data={"tool": "read_timeline", "status": "ok", "arguments": {"year": 1990}},
        ),
    ]
    prompt, ids = summarizer_input(entries)
    assert ids == [5, 6, 7, 8]
    assert prompt.startswith(
        "<previous_summary>Earlier: plum tree planted 1987 [memory:4] &amp; kept."
        "</previous_summary>"
    )
    root = parse(f"<root>{prompt}</root>")
    tool = root.find("transcript/tool_result")
    assert tool is not None and tool.get("tool") == "read_timeline"
    assert (tool.text or "").startswith("1990: no events.")
    assert len(tool.text or "") <= 3_000
    assistant = root.find("transcript/assistant")
    assert assistant is not None and assistant.get("tool_calls") == "read_timeline"

    small, kept_ids = summarizer_input(entries, max_chars=900)
    assert "<omitted_entries" in small
    assert kept_ids[0] == 5 and len(small) <= 900 + 200


def test_summarizer_prompt_stresses_dense_intermediate_results() -> None:
    prompt = summarizer_system_prompt(10_000, 40_000)
    assert "{max_chars}" in COMPACTION_SUMMARIZER_SYSTEM_PROMPT
    assert "{display_chars}" in COMPACTION_SUMMARIZER_SYSTEM_PROMPT
    assert "fit everything within 10000 characters" in prompt
    assert "Never write more than 40000 characters" in prompt
    for needle in (
        "intermediate result",
        "densest complete form",
        "exact numbers",
        "tried and failed",
        "## Next steps",
        "<previous_summary>",
        "Do not copy the user's requests word for word",
        "language the user mostly writes in",
        "kept only in the full summary",
        "put the most important results first within the target",
        "Open questions, and Next steps complete",
    ):
        assert needle in prompt, needle
    # 10,000 characters of CJK at 1.6 characters per token, plus 50% headroom.
    assert summarizer_max_tokens(10_000) == 9_375
    assert fit_model_summary("  ok  ", 10) == ("ok", False)
    clipped, cut = fit_model_summary("z" * 50, 20)
    assert cut and len(clipped) == 20 and clipped.endswith(TRUNCATION_MARKER)


class _FakeMetered:
    def __init__(self, *, configured: bool = True, error: Exception | None = None) -> None:
        self.configured = configured
        self.error = error
        self.max_tokens: int | None = None

    async def complete_brief(
        self, system_prompt: str, user_prompt: str, *, max_tokens: int
    ) -> AiCompletion:
        self.max_tokens = max_tokens
        if self.error is not None:
            raise self.error
        return AiCompletion(text="dense notes", model="aux", usage={})


@pytest.mark.parametrize(
    ("generator", "reason"),
    [
        (_FakeMetered(configured=False), "not_configured"),
        (_FakeMetered(error=ChatUsageLimitExceededError()), "quota"),
        (_FakeMetered(error=AiProviderError("down")), "provider_error"),
    ],
)
def test_aux_adapter_maps_failures_to_reasons(generator: _FakeMetered, reason: str) -> None:
    adapter = _AuxCompactionSummarizer(generator, model_name="aux")  # type: ignore[arg-type]
    with pytest.raises(CompactionSummaryUnavailableError) as raised:
        asyncio.run(adapter.summarize("s", "u", max_tokens=600))
    assert raised.value.reason == reason


def test_aux_adapter_returns_the_capped_completion() -> None:
    generator = _FakeMetered()
    adapter = _AuxCompactionSummarizer(generator, model_name="aux")  # type: ignore[arg-type]
    assert asyncio.run(adapter.summarize("s", "u", max_tokens=600)) == "dense notes"
    assert generator.max_tokens == 600
    assert adapter.model_name == "aux"


def test_lazy_aux_summarizer_builds_only_on_first_use() -> None:
    from app.module.agent.dependencies import _LazyAuxCompactionSummarizer

    builds: list[int] = []

    def factory() -> _AuxCompactionSummarizer:
        builds.append(1)
        return _AuxCompactionSummarizer(_FakeMetered(), model_name="aux")  # type: ignore[arg-type]

    lazy = _LazyAuxCompactionSummarizer(factory)
    assert builds == []
    assert asyncio.run(lazy.summarize("s", "u", max_tokens=600)) == "dense notes"
    assert lazy.model_name == "aux"
    assert builds == [1]
