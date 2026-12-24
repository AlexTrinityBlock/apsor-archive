"""Pi-shaped agent transcript, tool loop, cache usage, and lifecycle."""

import json
import re
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from app.infrastructure.ai.deepseek_client import DeepSeekClient, _is_context_window_error
from app.infrastructure.ai.model_catalog import chars_per_token_for, chat_output_cap
from app.infrastructure.config.settings import Settings
from app.main import create_app
from app.module.agent.domain.agent_domain import (
    ProviderContext,
)
from app.module.agent.domain.agent_status_domain import (
    AgentStatus,
    render_agent_status,
)
from app.module.agent.domain.compaction_domain import (
    estimate_messages_tokens,
    estimate_provider_context_tokens,
)
from app.module.agent.domain.context_domain import _prefix_hash
from app.module.agent.domain.image_tokens_domain import UNKNOWN_IMAGE_TOKENS
from app.module.agent.protocol.chat_generator_protocol import (
    ChatStreamListener,
)
from app.module.agent.service import agent_service as agent_service_module
from app.module.agent.service.agent_service import (
    _estimated_provider_request_tokens,
    _provider_messages,
)
from app.module.agent.service.tool_registry import (
    WEB_RESULT_CONTENT_LIMIT,
    _web_fetch_footer,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
    tool_calls_result,
)
from app.module.knowledge.exception.domain_error import AiContextWindowError
from app.module.web_research.schema.web_research_schema import (
    WebFetchResponse,
    WebSearchHit,
    WebSearchResponse,
)
from tests.conftest import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    TEST_DATABASE_URL,
    UserClient,
)
from tests.helpers import create_memory, create_text

TOOL_USAGE = {
    "prompt_tokens": 21,
    "completion_tokens": 6,
    "total_tokens": 27,
    "prompt_cache_hit_tokens": 16,
    "prompt_cache_miss_tokens": 5,
}
ANSWER_USAGE = {
    "prompt_tokens": 40,
    "completion_tokens": 9,
    "total_tokens": 49,
    "prompt_cache_hit_tokens": 32,
    "prompt_cache_miss_tokens": 8,
}
SECOND_USAGE = {
    "prompt_tokens": 64,
    "completion_tokens": 7,
    "total_tokens": 71,
    "prompt_cache_hit_tokens": 56,
    "prompt_cache_miss_tokens": 8,
}
READ_USAGE = {
    "prompt_tokens": 29,
    "completion_tokens": 8,
    "total_tokens": 37,
    "prompt_cache_hit_tokens": 22,
    "prompt_cache_miss_tokens": 7,
}
PROMPT_VERSION = "archive-agent-v36"
TOOLS_VERSION = "archive-tools-v51"
PAGE_KEY = "/library"
PAGE_PATH = "/library"
PAGE_TITLE = "File Library"
PAGE_TEXT = "File Library\nWrench notes and the archive overview."
SECOND_PAGE_KEY = "/timeline"
SECOND_PAGE_TEXT = "Timeline\nA sparse chronology."
TOOL_NAMES = [
    "search_knowledge",
    "read_file",
    "read_timeline",
    "read_path",
    "read_memory",
    "read_summary",
    "history_message",
    "save_memory",
    "text_edit",
    "move_file_directory",
    "trash",
    "download_url",
    "calculate",
    "render_plot",
    "web_search",
    "web_fetch",
    "companion_action",
    "mcp",
    "manage_schedule",
    "gmail_search",
    "gmail_read",
    "gmail_draft",
    "gmail_send",
    "gmail_modify",
    "gmail_trash",
    "calendar_list_events",
    "calendar_create_event",
    "calendar_update_event",
    "calendar_delete_event",
    "contacts_search",
    "contacts_list",
    "contacts_read",
    "contacts_create",
    "contacts_update",
    "contacts_delete",
]


DEFAULT_FETCH_DOCUMENT = "# Extracted page\n\nMarkdown body for the fetched page."
# Smaller than the service default (12,000) so the two-call agent test can walk
# two pages over a compact fake document.
FAKE_FETCH_PAGE_CHARS = 3_600


def _context_messages(request: Any) -> list[dict[str, Any]]:
    """Return provider messages without the trailing agent status system block."""
    messages = list(request.messages)
    if messages and messages[-1].get("role") == "system":
        content = messages[-1].get("content")
        if isinstance(content, str) and content.startswith("<agent_status"):
            messages.pop()
    return messages


def _agent_status_attributes(request: Any) -> dict[str, str]:
    """Parse the attributes of the trailing provider-only status block."""
    content = request.messages[-1]["content"]
    opening = content.split(">", 1)[0]
    return dict(re.findall(r'([a-z_]+)="([^"]*)"', opening))


def _agent_status_snapshot(*, retry_notice: str | None = None) -> AgentStatus:
    """Build a fixed status snapshot so two renders can be compared byte for byte."""
    return AgentStatus(
        tool_result_text_max_chars=100_000,
        user_viewed_app_page_text_max_chars=6_000,
        reply_output_max_tokens=10_000,
        retry_notice=retry_notice,
        context_window_used_estimated_tokens=42_000,
        context_window_limit_tokens=1_000_000,
        context_window_remaining_tokens=958_000,
        auto_compaction_threshold_tokens=75_000,
        tokens_until_auto_compaction=33_000,
    )


class FakeWebResearchService:
    """Deterministic web service injected through ``app.state``."""

    def __init__(
        self,
        fetch_document: str | None = None,
        *,
        search_results: list[WebSearchHit] | None = None,
        search_truncated: bool = False,
    ) -> None:
        self.retrieved_at = datetime(2026, 10, 25, 0, 0, tzinfo=UTC)
        self.searches: list[dict[str, Any]] = []
        self.fetches: list[dict[str, Any]] = []
        self.fetch_document = DEFAULT_FETCH_DOCUMENT if fetch_document is None else fetch_document
        self.search_results = search_results
        self.search_truncated = search_truncated

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        search_depth: str,
        include_domains: list[str],
        exclude_domains: list[str],
        objective: str = "",
    ) -> WebSearchResponse:
        self.searches.append(
            {
                "query": query,
                "objective": objective,
                "max_results": max_results,
                "search_depth": search_depth,
                "include_domains": include_domains,
                "exclude_domains": exclude_domains,
            }
        )
        return WebSearchResponse(
            provider="tavily",
            query=query,
            results=(
                self.search_results
                if self.search_results is not None
                else [
                    WebSearchHit(
                        title="Tavily search guide",
                        url="https://example.com/tavily-search",
                        content="Tavily is a search API for agents.",
                        score=0.93,
                    ),
                    WebSearchHit(
                        title="Research notes",
                        url="https://example.com/search-notes",
                        content="Use web_fetch when the excerpt is insufficient.",
                        score=0.71,
                    ),
                ]
            )[:max_results],
            elapsed_ms=3,
            truncated=self.search_truncated,
            cached=False,
            retrieved_at=self.retrieved_at,
        )

    def _page_ranges(self) -> list[tuple[int, int]]:
        """Pack whole lines under the fake page budget."""
        lines = self.fetch_document.split("\n")
        ranges: list[tuple[int, int]] = []
        start = 0
        used = 0
        index = 0
        while index < len(lines):
            added = len(lines[index]) + (1 if index > start else 0)
            if index > start and used + added > FAKE_FETCH_PAGE_CHARS:
                ranges.append((start, index))
                start = index
                used = 0
                continue
            used += added
            index += 1
        ranges.append((start, len(lines)))
        return ranges

    @staticmethod
    def _page_for_offset(ranges: list[tuple[int, int]], offset: int) -> int:
        line_index = offset - 1
        for page_index, (start, end) in enumerate(ranges, start=1):
            if start <= line_index < end:
                return page_index
        return len(ranges) + 1

    async def fetch(
        self,
        url: str,
        *,
        page: int | None = None,
        offset: int | None = None,
    ) -> WebFetchResponse:
        self.fetches.append({"url": url, "page": page, "offset": offset})
        lines = self.fetch_document.split("\n")
        ranges = self._page_ranges()
        total_pages = len(ranges)
        if page is not None:
            requested_page = page
        elif offset is not None:
            requested_page = self._page_for_offset(ranges, offset)
        else:
            requested_page = 1
        if requested_page < 1 or requested_page > total_pages:
            return WebFetchResponse(
                provider="tavily",
                url=url,
                content="",
                elapsed_ms=4,
                truncated=False,
                cached=False,
                retrieved_at=self.retrieved_at,
                page=requested_page,
                total_pages=total_pages,
                page_chars=0,
                total_chars=len(self.fetch_document),
                has_more=False,
                next_page=None,
                source_truncated=False,
            )
        start, end = ranges[requested_page - 1]
        content = "\n".join(lines[start:end])
        has_more = requested_page < total_pages
        return WebFetchResponse(
            provider="tavily",
            url=url,
            content=content,
            elapsed_ms=4,
            truncated=has_more,
            cached=False,
            retrieved_at=self.retrieved_at,
            page=requested_page,
            total_pages=total_pages,
            page_chars=len(content),
            total_chars=len(self.fetch_document),
            has_more=has_more,
            next_page=requested_page + 1 if has_more else None,
            source_truncated=False,
        )


def _web_fetch_body(xml: str) -> str:
    """Return the Markdown body between the <web_fetch> tag and its <fetch_hint>."""
    open_start = xml.index("<web_fetch ")
    body_start = xml.index(">", open_start) + 1
    footer_start = xml.rindex("\n<fetch_hint>")
    return xml[body_start:footer_start]


@contextmanager
def _direct_engine() -> Iterator[Engine]:
    """Own a maintenance engine so a failed assertion cannot leak a connection."""
    engine = create_engine(TEST_DATABASE_URL)
    try:
        yield engine
    finally:
        engine.dispose()


def test_agent_entry_log_tool_loop_and_cache_usage(
    client: TestClient,
    settings: Settings,
    root_account: UserClient,
) -> None:
    created_file = create_text(
        client,
        "/agent/wrench.md",
        "The wrench is a hand tool used for chassis repair.",
        "2026-09-05T09:00:00Z",
    )
    file_id = int(created_file["id"])

    settings_response = client.get("/api/v1/agent/settings")
    assert settings_response.status_code == 200, settings_response.text
    settings_body = settings_response.json()
    assert settings_body["source"] == "default"
    defaults = settings_body["defaults"]
    assert settings_body["config"] == defaults
    assert defaults == {
        "compaction_threshold_tokens": 75_000,
        "max_parallel_tools": 6,
        "max_page_context_chars": 6_000,
        "compaction_budget_chars": 25_000,
        "compaction_last_user_percent": 40,
        "compaction_display_summary_chars": 15_000,
        "compaction_trigger_percent": 80,
        "model_escalation_enabled": True,
        "auto_compaction_enabled": True,
        "parallel_tools_enabled": True,
        "save_memory_requires_approval": True,
        "max_plot_points": 10_000,
        "max_plot_bytes": 600_000,
        "max_plot_nodes": 100_000,
        "schedule_instruction_max_chars": 10_000,
    }

    invalid_threshold_cap = client.put(
        "/api/v1/agent/settings",
        json={
            **defaults,
            "compaction_threshold_tokens": 1_000_001,
        },
    )
    assert invalid_threshold_cap.status_code == 400
    assert invalid_threshold_cap.json()["error"] == "invalid_request"
    assert "compaction_threshold_tokens" in invalid_threshold_cap.json()["detail"]
    invalid_parallel = client.put(
        "/api/v1/agent/settings",
        json={
            **defaults,
            "max_parallel_tools": 25,
        },
    )
    assert invalid_parallel.status_code == 400
    assert invalid_parallel.json()["error"] == "invalid_request"

    for plot_field, invalid_value in (
        ("max_plot_points", 99),
        ("max_plot_points", 50_001),
        ("max_plot_bytes", 9_999),
        ("max_plot_bytes", 2_000_001),
        ("max_plot_nodes", 999),
        ("max_plot_nodes", 500_001),
        ("schedule_instruction_max_chars", 999),
        ("schedule_instruction_max_chars", 100_001),
    ):
        invalid_plot_budget = client.put(
            "/api/v1/agent/settings",
            json={**defaults, plot_field: invalid_value},
        )
        assert invalid_plot_budget.status_code == 400
        assert invalid_plot_budget.json()["error"] == "invalid_request"
        assert plot_field in invalid_plot_budget.json()["detail"]

    invalid_plot_relation = client.put(
        "/api/v1/agent/settings",
        json={
            **defaults,
            "max_plot_points": 5_000,
            "max_plot_nodes": 1_000,
        },
    )
    assert invalid_plot_relation.status_code == 400
    assert invalid_plot_relation.json()["error"] == "invalid_request"
    assert (
        "max_plot_nodes must be greater than or equal to max_plot_points"
        in invalid_plot_relation.json()["detail"]
    )

    # The removed limits are rejected as unknown fields.
    for removed in (
        "context_window_tokens",
        "max_tool_result_chars",
        "chat_attachment_staged_ttl_hours",
    ):
        unknown = client.put(
            "/api/v1/agent/settings",
            json={**defaults, removed: 100_000},
        )
        assert unknown.status_code == 400
        assert unknown.json()["error"] == "invalid_request"

    non_default_settings = {
        **defaults,
        "compaction_threshold_tokens": 1_000_000,
        "max_parallel_tools": 2,
        "max_page_context_chars": 5_000,
        "compaction_budget_chars": 30_000,
        "compaction_last_user_percent": 55,
        "save_memory_requires_approval": False,
        "max_plot_points": 2_000,
        "max_plot_bytes": 400_000,
        "max_plot_nodes": 20_000,
    }
    stored_settings = client.put(
        "/api/v1/agent/settings",
        json=non_default_settings,
    )
    assert stored_settings.status_code == 200, stored_settings.text
    stored_body = stored_settings.json()
    assert stored_body["source"] == "database"
    assert stored_body["config"] == non_default_settings
    assert stored_body["config"]["save_memory_requires_approval"] is False
    assert stored_body["updated_at"] is not None
    persisted_settings = client.get("/api/v1/agent/settings")
    assert persisted_settings.status_code == 200
    assert persisted_settings.json()["source"] == "database"
    assert persisted_settings.json()["config"] == non_default_settings

    reset_settings = client.post("/api/v1/agent/settings/reset")
    assert reset_settings.status_code == 200, reset_settings.text
    reset_body = reset_settings.json()
    assert reset_body["source"] == "database"
    assert reset_body["config"] == defaults
    assert reset_body["config"]["save_memory_requires_approval"] is True

    first_question = "What do we know about the wrench?"
    final_answer = f"The archive documents the wrench [file:{file_id}#1]."
    second_question = "Summarize that for the timeline."
    second_answer = f"The wrench remains a hand tool [file:{file_id}#1]."
    third_question = "What changed on the timeline?"
    third_answer = "The timeline remains sparse."

    fake = FakeChatGenerator(
        [
            tool_call_result(
                "search_knowledge",
                {"query": "wrench", "result_number": 2},
                call_id="call_search_1",
                usage=TOOL_USAGE,
            ),
            tool_call_result(
                "read_file",
                {"file_id": file_id, "chunk": 1},
                call_id="call_read_1",
                usage=READ_USAGE,
            ),
            text_result(final_answer, usage=ANSWER_USAGE),
            text_result(second_answer, usage=SECOND_USAGE),
            text_result(third_answer, usage=SECOND_USAGE),
        ]
    )
    client.app.state.agent_chat_generator = fake

    created = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Wrench research"},
    )
    assert created.status_code == 201, created.text
    conversation = created.json()
    conversation_id = conversation["id"]
    assert conversation["status"] == "active"
    assert conversation["title"] == "Wrench research"

    detail = client.get(f"/api/v1/agent/conversations/{conversation_id}")
    assert detail.status_code == 200
    system_entries = [entry for entry in detail.json()["entries"] if entry["kind"] == "pi.system"]
    assert len(system_entries) == 1
    system_entry = system_entries[0]
    assert system_entry["model"][0]["role"] == "system"
    prompt = system_entry["model"][0]["content"]
    assert "You are Apsor Archive" in prompt
    assert "# Identity" in prompt
    assert "# Instructions" in prompt
    assert "# Context protocol" in prompt
    assert "<page_context>" in prompt
    assert "<compaction>" in prompt

    system_data = system_entry["data"]
    assert system_data["prompt_version"] == PROMPT_VERSION
    assert system_data["tools_version"] == TOOLS_VERSION
    # The code-defined agent_status guide follows the four seeded rows, and the
    # account's default companion persona comes last.
    assert [section["name"] for section in system_data["sections"]] == [
        "system_prompt:1",
        "system_prompt:2",
        "system_prompt:3",
        "system_prompt:4",
        "agent_status_guide",
        "companion_persona",
    ]
    assert system_data["companion"]["ref"] == "preset:vellum"
    assert [tool["function"]["name"] for tool in system_data["tools"]] == TOOL_NAMES

    first_turn = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={
            "content": first_question,
            "request_id": "turn-1",
            "client_timezone": "Asia/Taipei",
            "client_utc_offset_minutes": 480,
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert first_turn.status_code == 200, first_turn.text
    assert first_turn.headers["content-type"].startswith("application/json")
    turn = first_turn.json()
    assert turn["run"]["status"] == "completed"
    assert turn["error_code"] is None
    assert turn["answer"] == final_answer

    entries = turn["entries"]
    assert [entry["kind"] for entry in entries] == [
        "pi.page-context",
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.assistant",
        "pi.tool-result",
        "pi.assistant",
    ]
    ids = [entry["id"] for entry in entries]
    assert ids == sorted(ids)
    assert ids[1] == turn["user_entry"]["id"]
    assert entries[0]["kind"] == "pi.page-context"
    assert entries[0]["commit_seq"] == entries[1]["commit_seq"]
    assert entries[0]["data"] == {
        "page_key": PAGE_KEY,
        "path": PAGE_PATH,
        "title": PAGE_TITLE,
        "text_chars": len(PAGE_TEXT),
        "truncated": False,
    }
    assert entries[0]["model"] == [
        {
            "role": "user",
            "content": (
                f'<page_context key="{PAGE_KEY}" path="{PAGE_PATH}" '
                f'title="{PAGE_TITLE}" source="page_the_user_is_viewing_in_the_app" '
                f'truncated="false"><text>{PAGE_TEXT}</text></page_context>'
            ),
        }
    ]
    assert entries[1]["model"] == [{"role": "user", "content": first_question}]
    assert entries[1]["data"]["client_timezone"] == "Asia/Taipei"
    assert entries[1]["data"]["client_utc_offset_minutes"] == 480
    assert "<current_time>" in entries[1]["data"]["time_context"]

    tool_call_entry = entries[2]
    tool_calls = tool_call_entry["model"][0]["tool_calls"]
    assert tool_calls[0]["id"] == "call_search_1"
    assert tool_calls[0]["function"]["name"] == "search_knowledge"

    tool_result_entry = entries[3]
    assert tool_result_entry["kind"] == "pi.tool-result"
    tool_message = tool_result_entry["model"][0]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "call_search_1"
    assert tool_message["name"] == "search_knowledge"
    assert tool_message["content"].startswith(
        '<tool_result name="search_knowledge" call_id="call_search_1">'
    )
    assert f'ref="file:{file_id} ' in tool_message["content"]
    assert tool_result_entry["data"]["tool"] == "search_knowledge"
    assert tool_result_entry["data"]["status"] == "ok"
    assert tool_result_entry["data"]["arguments"] == {
        "query": "wrench",
        "result_number": 2,
    }
    file_results = tool_result_entry["data"]["file_results"]
    assert file_results[0]["viewer_url"] == f"/viewer/file/{file_id}?chunk=1"
    assert file_results[0]["excerpt"].startswith("The wrench is a hand tool")

    read_call_entry = entries[4]
    read_calls = read_call_entry["model"][0]["tool_calls"]
    assert read_calls[0]["id"] == "call_read_1"
    assert read_calls[0]["function"]["name"] == "read_file"
    read_result_entry = entries[5]
    assert read_result_entry["data"]["tool"] == "read_file"
    assert read_result_entry["data"]["viewer_url"] == (f"/viewer/file/{file_id}?chunk=1")
    assert read_result_entry["data"]["content"].startswith("The wrench is a hand tool")
    assert turn["tool_results"] == [tool_result_entry, read_result_entry]

    final_entry = entries[6]
    assert final_entry["model"][0]["content"] == final_answer
    assert turn["assistant_entry"] == final_entry

    assistant_entries = [entry for entry in entries if entry["kind"] == "pi.assistant"]
    assert [entry["data"]["step"] for entry in assistant_entries] == [1, 2, 3]
    assert assistant_entries[0]["data"]["usage"] == TOOL_USAGE
    assert assistant_entries[1]["data"]["usage"] == READ_USAGE
    assert assistant_entries[2]["data"]["usage"] == ANSWER_USAGE
    assert (
        assistant_entries[0]["data"]["usage"]["prompt_cache_hit_tokens"]
        == TOOL_USAGE["prompt_cache_hit_tokens"]
    )
    assert (
        assistant_entries[2]["data"]["usage"]["prompt_cache_miss_tokens"]
        == ANSWER_USAGE["prompt_cache_miss_tokens"]
    )
    assert (
        assistant_entries[0]["data"]["cache_prefix_hash"]
        == assistant_entries[2]["data"]["cache_prefix_hash"]
    )
    assert turn["usage"] == {
        key: TOOL_USAGE[key] + READ_USAGE[key] + ANSWER_USAGE[key] for key in TOOL_USAGE
    }

    first_request = fake.requests[0]
    assert [message["role"] for message in _context_messages(first_request)] == [
        "system",
        "user",
        "user",
    ]
    assert first_request.messages[1]["content"].startswith(f'<page_context key="{PAGE_KEY}"')
    assert PAGE_TEXT in first_request.messages[1]["content"]
    timed_question = first_request.messages[2]["content"]
    assert timed_question.startswith(first_question)
    assert "<utc>" in timed_question
    assert (
        '<timezone utc_offset="UTC+08:00" source="browser">Asia/Taipei</timezone>'
    ) in timed_question
    assert "<local>" in timed_question
    assert "<current_time>" in timed_question

    first_detail = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    assert first_detail["last_page_context_key"] == PAGE_KEY
    assert [entry["id"] for entry in first_detail["entries"]] == [
        system_entry["id"],
        *ids,
    ]

    latest_detail = client.get(
        f"/api/v1/agent/conversations/{conversation_id}",
        params={"limit": 2},
    ).json()
    assert [entry["id"] for entry in latest_detail["entries"]] == [ids[-2], ids[-1]]
    assert latest_detail["entries_has_previous"] is True
    assert latest_detail["entries_previous_before_id"] == ids[-2]
    assert latest_detail["entries_has_more"] is False
    assert latest_detail["entries_next_after_id"] is None

    first_page = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"limit": 2},
    )
    assert first_page.status_code == 200
    page = first_page.json()
    assert page["total_results"] == 8
    assert page["has_more"] is True
    assert [entry["id"] for entry in page["entries"]] == [
        system_entry["id"],
        ids[0],
    ]
    cursor = page["next_after_id"]
    assert cursor == ids[0]

    second_page = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"after_id": cursor, "limit": 2},
    )
    assert second_page.status_code == 200
    assert [entry["id"] for entry in second_page.json()["entries"]] == [
        ids[1],
        ids[2],
    ]
    assert second_page.json()["next_after_id"] == ids[2]
    assert second_page.json()["has_more"] is True

    third_page = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"after_id": second_page.json()["next_after_id"], "limit": 2},
    )
    assert third_page.status_code == 200
    assert [entry["id"] for entry in third_page.json()["entries"]] == [
        ids[3],
        ids[4],
    ]
    assert third_page.json()["next_after_id"] == ids[4]
    assert third_page.json()["has_more"] is True

    fourth_page = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"after_id": third_page.json()["next_after_id"], "limit": 2},
    )
    assert fourth_page.status_code == 200
    assert [entry["id"] for entry in fourth_page.json()["entries"]] == [
        ids[5],
        ids[6],
    ]
    assert fourth_page.json()["has_more"] is False
    assert fourth_page.json()["next_after_id"] is None

    full_page = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"limit": 50},
    )
    assert full_page.status_code == 200
    all_entries = full_page.json()["entries"]
    assert [entry["id"] for entry in all_entries] == [system_entry["id"], *ids]
    assert [entry["kind"] for entry in all_entries] == [
        "pi.system",
        "pi.page-context",
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.assistant",
        "pi.tool-result",
        "pi.assistant",
    ]

    previous_page = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"before_id": ids[3], "limit": 2},
    )
    assert previous_page.status_code == 200
    previous = previous_page.json()
    assert [entry["id"] for entry in previous["entries"]] == [ids[1], ids[2]]
    assert previous["has_previous"] is True
    assert previous["previous_before_id"] == ids[1]
    assert previous["has_more"] is False
    assert previous["next_after_id"] is None

    repeated = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"limit": 50},
    )
    assert repeated.status_code == 200
    assert repeated.json()["entries"] == all_entries

    assert (
        client.patch(
            f"/api/v1/agent/conversations/{conversation_id}/entries",
            json={},
        ).status_code
        == 405
    )

    with _direct_engine() as engine, engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT to_regclass('public.agent_message')")
            ).scalar_one_or_none()
            is None
        )
        assert (
            connection.execute(
                text("SELECT to_regclass('public.agent_entry')")
            ).scalar_one_or_none()
            is not None
        )

    second_turn = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={
            "content": second_question,
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert second_turn.status_code == 200, second_turn.text
    second_body = second_turn.json()
    assert second_body["run"]["status"] == "completed"
    assert second_body["answer"] == second_answer
    assert [entry["kind"] for entry in second_body["entries"]] == [
        "pi.user",
        "pi.assistant",
    ]
    assert all(entry["kind"] != "pi.page-context" for entry in second_body["entries"])
    assert len(fake.requests) == 4
    same_page_request = fake.requests[3]
    same_page_context_messages = [
        message
        for message in same_page_request.messages
        if message.get("role") == "user"
        and str(message.get("content", "")).startswith("<page_context")
    ]
    assert len(same_page_context_messages) == 1
    assert same_page_context_messages[0]["content"].startswith(f'<page_context key="{PAGE_KEY}"')
    assert PAGE_TEXT in same_page_context_messages[0]["content"]

    after_same_page = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    assert after_same_page["last_page_context_key"] == PAGE_KEY
    assert after_same_page["entries_total"] == 10

    third_turn = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={
            "content": third_question,
            "page_context": {
                "key": SECOND_PAGE_KEY,
                "path": "/timeline",
                "title": "Timeline",
                "text": SECOND_PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert third_turn.status_code == 200, third_turn.text
    third_body = third_turn.json()
    assert third_body["run"]["status"] == "completed"
    assert third_body["answer"] == third_answer
    assert [entry["kind"] for entry in third_body["entries"]] == [
        "pi.page-context",
        "pi.user",
        "pi.assistant",
    ]
    assert third_body["entries"][0]["data"]["page_key"] == SECOND_PAGE_KEY
    assert third_body["entries"][0]["commit_seq"] == third_body["entries"][1]["commit_seq"]
    assert third_body["entries"][0]["id"] < third_body["entries"][1]["id"]

    after_second_page = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    assert after_second_page["last_page_context_key"] == SECOND_PAGE_KEY
    assert after_second_page["entries_total"] == 13

    assert fake.remaining == 0
    assert len(fake.requests) == 5

    final_request = fake.requests[-1]
    assert first_request.messages[0] == final_request.messages[0]
    assert first_request.tools == final_request.tools
    assert [message["role"] for message in _context_messages(final_request)] == [
        "system",
        "user",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
        "user",
        "assistant",
        "user",
        "user",
    ]
    final_page_context_messages = [
        message
        for message in final_request.messages
        if message.get("role") == "user"
        and str(message.get("content", "")).startswith("<page_context")
    ]
    assert len(final_page_context_messages) == 2
    assert final_page_context_messages[0]["content"].startswith(f'<page_context key="{PAGE_KEY}"')
    assert final_page_context_messages[1]["content"].startswith(
        f'<page_context key="{SECOND_PAGE_KEY}"'
    )
    assert PAGE_TEXT in final_request.messages[1]["content"]
    assert final_request.messages[2]["content"].startswith(first_question)
    assert final_request.messages[2]["content"] == fake.requests[0].messages[2]["content"]
    assert final_request.messages[3]["tool_calls"][0]["id"] == "call_search_1"
    assert final_request.messages[4]["tool_call_id"] == "call_search_1"
    assert final_request.messages[5]["tool_calls"][0]["id"] == "call_read_1"
    assert final_request.messages[6]["tool_call_id"] == "call_read_1"
    # The conversation froze the default companion, so every replayed reply
    # carries who said it.
    assert final_request.messages[7]["content"] == (
        f'<reply speaker="Vellum">\n{final_answer}\n</reply>'
    )
    assert final_request.messages[8]["content"].startswith(second_question)
    assert final_request.messages[9]["content"] == (
        f'<reply speaker="Vellum">\n{second_answer}\n</reply>'
    )
    assert final_request.messages[10]["content"].startswith(
        f'<page_context key="{SECOND_PAGE_KEY}"'
    )
    assert SECOND_PAGE_TEXT in final_request.messages[10]["content"]
    assert final_request.messages[11]["content"].startswith(third_question)
    assert "<current_time>" in final_request.messages[11]["content"]
    assert final_request.model == conversation["model"]

    cleared = client.post(f"/api/v1/agent/conversations/{conversation_id}/clear")
    assert cleared.status_code == 200, cleared.text
    clear_entry = cleared.json()
    assert clear_entry["kind"] == "pi.reset"
    assert clear_entry["head_entry_id"] == clear_entry["id"]

    source_detail = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    source_entries = source_detail["entries"]
    assert source_entries[-1]["id"] == clear_entry["id"]
    first_user_entry = next(entry for entry in source_entries if entry["kind"] == "pi.user")
    first_page_context = next(
        entry for entry in source_entries if entry["kind"] == "pi.page-context"
    )

    # Store one valid and one out-of-range edit to exercise fork remapping.
    with _direct_engine() as engine, engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_entry SET edits = CAST(:edits AS jsonb) "
                "WHERE id = :entry_id AND user_id = :user_id"
            ),
            {
                "edits": json.dumps(
                    [
                        {
                            "target_entry_id": first_page_context["id"],
                            "action": "omit",
                        },
                        {"target_entry_id": 999_999, "action": "omit"},
                    ]
                ),
                "entry_id": source_entries[0]["id"],
                "user_id": root_account.user_id,
            },
        )

    source_detail = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    source_entries = source_detail["entries"]
    source_entry_ids = {entry["id"] for entry in source_entries}
    first_user_index = next(
        index for index, entry in enumerate(source_entries) if entry["kind"] == "pi.user"
    )
    source_updated_at = source_detail["updated_at"]
    source_last_entry_at = source_detail["last_entry_at"]

    forked_latest_response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={"title": "  Forked latest  "},
    )
    assert forked_latest_response.status_code == 201, forked_latest_response.text
    forked_latest = forked_latest_response.json()
    assert forked_latest["id"] != conversation_id
    assert forked_latest["parent_conversation_id"] == conversation_id
    assert forked_latest["fork_at_entry_id"] == clear_entry["id"]
    assert forked_latest["title"] == "Forked latest"
    assert forked_latest["status"] == "active"
    assert forked_latest["provider"] == source_detail["provider"]
    assert forked_latest["model"] == source_detail["model"]
    assert forked_latest["provider_session_id"] != source_detail["provider_session_id"]
    assert forked_latest["archived_at"] is None
    assert forked_latest["deleted_at"] is None

    forked_at_response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={"at_entry_id": first_user_entry["id"]},
    )
    assert forked_at_response.status_code == 201, forked_at_response.text
    forked_at = forked_at_response.json()
    assert forked_at["id"] != forked_latest["id"]
    assert forked_at["parent_conversation_id"] == conversation_id
    assert forked_at["fork_at_entry_id"] == first_user_entry["id"]
    assert forked_at["title"] == "Fork of Wrench research"
    assert forked_at["provider_session_id"] != source_detail["provider_session_id"]

    forked_latest_detail = client.get(f"/api/v1/agent/conversations/{forked_latest['id']}").json()
    forked_latest_entries = forked_latest_detail["entries"]
    assert len(forked_latest_entries) == len(source_entries)
    assert [entry["kind"] for entry in forked_latest_entries] == [
        entry["kind"] for entry in source_entries
    ]
    assert all(entry["id"] not in source_entry_ids for entry in forked_latest_entries)
    assert len({entry["id"] for entry in forked_latest_entries}) == len(forked_latest_entries)
    assert all(entry["by_run_id"] is None for entry in forked_latest_entries)
    assert [entry["commit_seq"] for entry in forked_latest_entries] == sorted(
        entry["commit_seq"] for entry in forked_latest_entries
    )
    for source_entry, copied_entry in zip(source_entries, forked_latest_entries, strict=True):
        assert copied_entry["kind"] == source_entry["kind"]
        assert copied_entry["model"] == source_entry["model"]
        assert copied_entry["data"] == source_entry["data"]

    copied_page_context = next(
        entry for entry in forked_latest_entries if entry["kind"] == "pi.page-context"
    )
    assert forked_latest_entries[0]["edits"] == [
        {"target_entry_id": copied_page_context["id"], "action": "omit"}
    ]
    copied_clear = forked_latest_entries[-1]
    assert copied_clear["kind"] == "pi.reset"
    assert copied_clear["head_entry_id"] == copied_clear["id"]
    assert source_entries[-1]["head_entry_id"] == source_entries[-1]["id"]

    forked_at_detail = client.get(f"/api/v1/agent/conversations/{forked_at['id']}").json()
    forked_at_entries = forked_at_detail["entries"]
    assert len(forked_at_entries) == first_user_index + 1
    assert [entry["kind"] for entry in forked_at_entries] == [
        entry["kind"] for entry in source_entries[: first_user_index + 1]
    ]
    assert forked_at_entries[-1]["kind"] == "pi.user"
    assert forked_at_entries[-1]["model"] == first_user_entry["model"]
    assert all(entry["id"] not in source_entry_ids for entry in forked_at_entries)

    fork_fake = FakeChatGenerator.from_texts("The fork continues.")
    client.app.state.agent_chat_generator = fork_fake
    fork_turn = client.post(
        f"/api/v1/agent/conversations/{forked_at['id']}/messages",
        json={"content": "Continue in the fork."},
        headers={"Accept": "application/json"},
    )
    assert fork_turn.status_code == 200, fork_turn.text
    fork_turn_body = fork_turn.json()
    assert fork_turn_body["run"]["status"] == "completed"
    assert fork_turn_body["assistant_entry"]["conversation_id"] == forked_at["id"]
    assert fork_turn_body["user_entry"]["conversation_id"] == forked_at["id"]
    assert len(fork_fake.requests) == 1
    fork_request = fork_fake.requests[0]
    assert fork_request.messages[0]["role"] == "system"
    assert "You are Apsor Archive" in fork_request.messages[0]["content"]
    assert any(
        message.get("role") == "user"
        and isinstance(message.get("content"), str)
        and message["content"].startswith(first_question)
        for message in fork_request.messages
    )
    assert _context_messages(fork_request)[-1]["content"].startswith("Continue in the fork.")

    source_after = client.get(f"/api/v1/agent/conversations/{conversation_id}").json()
    assert source_after["entries"] == source_entries
    assert source_after["updated_at"] == source_updated_at
    assert source_after["last_entry_at"] == source_last_entry_at
    assert source_after["title"] == source_detail["title"]

    cutoff_helper = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Fork cutoff helper"},
    )
    assert cutoff_helper.status_code == 201, cutoff_helper.text
    cutoff_helper_id = cutoff_helper.json()["id"]
    cutoff_helper_entry_id = client.get(f"/api/v1/agent/conversations/{cutoff_helper_id}").json()[
        "entries"
    ][0]["id"]
    foreign_cutoff = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={"at_entry_id": cutoff_helper_entry_id},
    )
    assert foreign_cutoff.status_code == 400
    assert foreign_cutoff.json()["error"] == "agent_fork_entry_invalid"
    missing_cutoff = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={"at_entry_id": 999_999},
    )
    assert missing_cutoff.status_code == 400
    assert missing_cutoff.json()["error"] == "agent_fork_entry_invalid"
    assert client.delete(f"/api/v1/agent/conversations/{cutoff_helper_id}").status_code == 204

    with _direct_engine() as engine:
        with engine.begin() as connection:
            busy_run_id = connection.execute(
                text(
                    "INSERT INTO agent_run (user_id, conversation_id, user_entry_id, status, "
                    "abort_requested, last_entry_id, started_at, created_at) "
                    "VALUES (:user_id, :conversation_id, :user_entry_id, 'running', false, "
                    ":user_entry_id, now(), now()) RETURNING id"
                ),
                {
                    "user_id": root_account.user_id,
                    "conversation_id": conversation_id,
                    "user_entry_id": first_user_entry["id"],
                },
            ).scalar_one()
        busy_fork = client.post(
            f"/api/v1/agent/conversations/{conversation_id}/fork",
            json={},
        )
        assert busy_fork.status_code == 409
        assert busy_fork.json()["error"] == "agent_conversation_busy"
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM agent_run WHERE id = :run_id AND user_id = :user_id"),
                {"run_id": busy_run_id, "user_id": root_account.user_id},
            )

    long_title = "W" * 200
    renamed_source = client.patch(
        f"/api/v1/agent/conversations/{conversation_id}",
        json={"title": long_title},
    )
    assert renamed_source.status_code == 200
    clipped_fork = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={},
    )
    assert clipped_fork.status_code == 201, clipped_fork.text
    assert clipped_fork.json()["title"] == f"Fork of {long_title}"[:200]
    assert len(clipped_fork.json()["title"]) == 200
    restored_title = client.patch(
        f"/api/v1/agent/conversations/{conversation_id}",
        json={"title": "Wrench research"},
    )
    assert restored_title.status_code == 200

    archived = client.patch(
        f"/api/v1/agent/conversations/{conversation_id}",
        json={"title": "Wrench archive", "status": "archived"},
    )
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert archived.json()["archived_at"] is not None
    assert archived.json()["title"] == "Wrench archive"

    archived_fork = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={},
    )
    assert archived_fork.status_code == 409
    assert archived_fork.json()["error"] == "agent_conversation_archived"

    blocked = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Can this archived conversation still run?"},
        headers={"Accept": "application/json"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"] == "agent_conversation_archived"

    restored = client.patch(
        f"/api/v1/agent/conversations/{conversation_id}",
        json={"status": "active"},
    )
    assert restored.status_code == 200
    assert restored.json()["status"] == "active"
    assert restored.json()["archived_at"] is None

    deleted = client.delete(f"/api/v1/agent/conversations/{conversation_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/agent/conversations/{conversation_id}").status_code == 404
    assert client.get(f"/api/v1/agent/conversations/{conversation_id}/entries").status_code == 404
    missing_source_fork = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/fork",
        json={},
    )
    assert missing_source_fork.status_code == 404
    assert missing_source_fork.json()["error"] == "agent_conversation_not_found"
    listed = client.get("/api/v1/agent/conversations")
    assert listed.status_code == 200
    assert all(item["id"] != conversation_id for item in listed.json()["resources"])

    failing = FakeChatGenerator([])
    client.app.state.agent_chat_generator = failing
    retry_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Retry path"},
    )
    assert retry_conversation.status_code == 201, retry_conversation.text
    retry_conversation_id = retry_conversation.json()["id"]

    failed = client.post(
        f"/api/v1/agent/conversations/{retry_conversation_id}/messages",
        json={"content": "Please fail once."},
        headers={"Accept": "application/json"},
    )
    assert failed.status_code == 200, failed.text
    failed_body = failed.json()
    assert failed_body["run"]["status"] == "failed"
    assert failed_body["error_code"] == "provider_error"
    assert failed_body["assistant_entry"]["data"]["finish_reason"] == "error"
    assert failed_body["answer"] is None
    assert failing.remaining == 0

    retry_fake = FakeChatGenerator.from_texts("The retried answer [file:1#1].")
    client.app.state.agent_chat_generator = retry_fake
    retried = client.post(
        f"/api/v1/agent/conversations/{retry_conversation_id}/retry",
        json={},
        headers={"Accept": "application/json"},
    )
    assert retried.status_code == 200, retried.text
    retried_body = retried.json()
    assert retried_body["run"]["status"] == "completed"
    assert retried_body["user_entry"]["id"] == failed_body["user_entry"]["id"]
    assert retried_body["answer"] == "The retried answer [file:1#1]."
    retry_messages = _context_messages(retry_fake.requests[0])
    # The failed reply is left out; the permanent failure record stays.
    assert [message["role"] for message in retry_messages] == ["system", "user", "user"]
    assert retry_messages[-1]["content"].startswith("<provider_failure")
    assert 'action="stopped"' in retry_messages[-1]["content"]

    not_retryable = client.post(
        f"/api/v1/agent/conversations/{retry_conversation_id}/retry",
        json={},
        headers={"Accept": "application/json"},
    )
    assert not_retryable.status_code == 409
    assert not_retryable.json()["error"] == "agent_run_not_retryable"

    retry_entries = client.get(
        f"/api/v1/agent/conversations/{retry_conversation_id}/entries",
        params={"limit": 50},
    )
    assert retry_entries.status_code == 200
    retry_kinds = [entry["kind"] for entry in retry_entries.json()["entries"]]
    assert retry_kinds.count("pi.user") == 1
    assert retry_kinds == [
        "pi.system",
        "pi.user",
        "pi.assistant",
        "ui.notice",
        "pi.assistant",
    ]

    parallel_fake = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    ("search_knowledge", {"query": "wrench", "result_number": 1}),
                    ("read_file", {"file_id": file_id, "chunk": 1}),
                ],
                call_ids=["call_parallel_search", "call_parallel_read"],
                usage=TOOL_USAGE,
            ),
            text_result("Parallel tool batch complete.", usage=ANSWER_USAGE),
        ]
    )
    client.app.state.agent_chat_generator = parallel_fake
    parallel_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Parallel tools"},
    ).json()
    parallel_turn = client.post(
        f"/api/v1/agent/conversations/{parallel_conversation['id']}/messages",
        json={"content": "Search and read the wrench in parallel."},
        headers={"Accept": "application/json"},
    )
    assert parallel_turn.status_code == 200, parallel_turn.text
    parallel_body = parallel_turn.json()
    assert [entry["kind"] for entry in parallel_body["entries"]] == [
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.tool-result",
        "pi.assistant",
    ]
    parallel_calls = parallel_body["entries"][1]["model"][0]["tool_calls"]
    assert [call["id"] for call in parallel_calls] == [
        "call_parallel_search",
        "call_parallel_read",
    ]
    assert [entry["model"][0]["tool_call_id"] for entry in parallel_body["tool_results"]] == [
        "call_parallel_search",
        "call_parallel_read",
    ]
    assert [entry["data"]["tool"] for entry in parallel_body["tool_results"]] == [
        "search_knowledge",
        "read_file",
    ]

    sequential_settings = {**defaults, "parallel_tools_enabled": False}
    sequential_update = client.put(
        "/api/v1/agent/settings",
        json=sequential_settings,
    )
    assert sequential_update.status_code == 200, sequential_update.text
    assert sequential_update.json()["config"]["parallel_tools_enabled"] is False

    sequential_fake = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    ("search_knowledge", {"query": "wrench", "result_number": 1}),
                    ("read_file", {"file_id": file_id, "chunk": 1}),
                ],
                call_ids=["call_sequential_search", "call_sequential_read"],
                usage=TOOL_USAGE,
            ),
            text_result("Sequential tool batch complete.", usage=ANSWER_USAGE),
        ]
    )
    client.app.state.agent_chat_generator = sequential_fake
    sequential_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Sequential tools"},
    ).json()
    sequential_turn = client.post(
        f"/api/v1/agent/conversations/{sequential_conversation['id']}/messages",
        json={"content": "Search and read the wrench sequentially."},
        headers={"Accept": "application/json"},
    )
    assert sequential_turn.status_code == 200, sequential_turn.text
    sequential_body = sequential_turn.json()
    assert [entry["kind"] for entry in sequential_body["entries"]] == [
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.tool-result",
        "pi.assistant",
    ]
    assert [entry["model"][0]["tool_call_id"] for entry in sequential_body["tool_results"]] == [
        "call_sequential_search",
        "call_sequential_read",
    ]
    assert [entry["data"]["tool"] for entry in sequential_body["tool_results"]] == [
        "search_knowledge",
        "read_file",
    ]
    assert sequential_body["answer"] == "Sequential tool batch complete."

    restore_settings = client.post("/api/v1/agent/settings/reset")
    assert restore_settings.status_code == 200, restore_settings.text
    assert restore_settings.json()["config"] == defaults

    compact_fake = FakeChatGenerator.from_texts(
        "First compact answer.",
        "Handoff: the first compact question was answered; continue with the next.",
        "Second compact answer.",
        "Handoff: both compact questions were answered; nothing is open.",
        "Third compact answer.",
        "Answer after clear.",
        "Answer with compaction disabled.",
    )
    # The compaction trigger starts from the provider's reported input count,
    # so this fake reports each request at its real size.
    compact_fake.report_request_tokens = True
    client.app.state.agent_chat_generator = compact_fake
    compact_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Compaction path"},
    ).json()
    compact_conversation_id = compact_conversation["id"]
    first_compact_question = "First compact question."
    second_compact_question = "Second compact question."
    third_compact_question = "Third compact question."
    fourth_compact_question = "Question after clear."

    first_compact_turn = client.post(
        f"/api/v1/agent/conversations/{compact_conversation_id}/messages",
        json={
            "content": first_compact_question,
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert first_compact_turn.status_code == 200, first_compact_turn.text
    first_compact_body = first_compact_turn.json()
    first_compact_user_id = first_compact_body["user_entry"]["id"]

    compact_runtime = {
        **defaults,
        "compaction_threshold_tokens": 1_000,
    }
    compact_update = client.put(
        "/api/v1/agent/settings",
        json=compact_runtime,
    )
    assert compact_update.status_code == 200, compact_update.text
    assert compact_update.json()["source"] == "database"
    assert compact_update.json()["config"]["compaction_threshold_tokens"] == 1_000

    second_compact_turn = client.post(
        f"/api/v1/agent/conversations/{compact_conversation_id}/messages",
        json={
            "content": second_compact_question,
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert second_compact_turn.status_code == 200, second_compact_turn.text
    second_compact_body = second_compact_turn.json()
    # The person's message is saved first; the agent then writes its own
    # handoff note in the same run, and the turn continues after the boundary
    # with a copy of the waiting message (never folded) and of the page
    # context it folded (the same page was already in the context, so this
    # message did not send it again).
    assert [entry["kind"] for entry in second_compact_body["entries"]] == [
        "pi.user",
        "pi.compaction-request",
        "pi.assistant",
        "pi.compaction",
        "pi.user",
        "pi.page-context",
        "pi.assistant",
    ]
    auto_page_context = next(
        entry for entry in first_compact_body["entries"] if entry["kind"] == "pi.page-context"
    )
    second_compact_user = second_compact_body["entries"][0]
    auto_compaction = second_compact_body["entries"][3]
    carried_user = second_compact_body["entries"][4]
    carried_page_context = second_compact_body["entries"][5]
    assert carried_user["data"]["carried_from_entry_id"] == second_compact_user["id"]
    assert carried_user["model"] == second_compact_user["model"]
    assert second_compact_body["answer"] == "Second compact answer."
    assert auto_compaction["head_entry_id"] == auto_compaction["id"]
    assert auto_compaction["data"]["auto"] is True
    assert auto_compaction["data"]["reason"] == "auto_context_threshold"
    assert auto_compaction["data"]["summary_source"] == "agent"
    assert auto_compaction["data"]["summary_chars"] > 0
    assert auto_compaction["data"]["last_user_entry_id"] == first_compact_user_id
    assert auto_compaction["data"]["source_entry_ids"]
    assert first_compact_user_id in auto_compaction["data"]["source_entry_ids"]
    assert carried_page_context["data"]["carried_from_entry_id"] == auto_page_context["id"]
    assert (
        auto_compaction["by_run_id"]
        == second_compact_user["by_run_id"]
        == carried_page_context["by_run_id"]
    )
    auto_content = auto_compaction["model"][0]["content"]
    assert auto_compaction["model"][0]["role"] == "user"
    assert auto_content.startswith("<compaction>")
    assert first_compact_question in auto_content
    assert second_compact_question not in auto_content

    auto_request = compact_fake.requests[2]
    assert [message["role"] for message in _context_messages(auto_request)] == [
        "system",
        "user",
        "user",
        "user",
    ]
    assert auto_request.messages[1]["content"].startswith("<compaction>")
    assert first_compact_question in auto_request.messages[1]["content"]
    assert second_compact_question not in auto_request.messages[1]["content"]
    assert second_compact_question in auto_request.messages[2]["content"]
    assert auto_page_context["model"][0]["content"].startswith("<page_context")
    assert auto_request.messages[3]["content"] == auto_page_context["model"][0]["content"]

    manual_compaction = client.post(
        f"/api/v1/agent/conversations/{compact_conversation_id}/compact"
    )
    assert manual_compaction.status_code == 200, manual_compaction.text
    manual_compaction_entry = manual_compaction.json()
    assert manual_compaction_entry["kind"] == "pi.compaction"
    assert manual_compaction_entry["head_entry_id"] == manual_compaction_entry["id"]
    assert manual_compaction_entry["data"]["auto"] is False
    assert manual_compaction_entry["data"]["reason"] == "manual"
    assert manual_compaction_entry["data"]["last_user_entry_id"] == second_compact_user["id"]
    assert second_compact_question in manual_compaction_entry["model"][0]["content"]

    compacted_detail = client.get(f"/api/v1/agent/conversations/{compact_conversation_id}").json()
    assert compacted_detail["last_page_context_key"] is None

    restored_compact_settings = client.post("/api/v1/agent/settings/reset")
    assert restored_compact_settings.status_code == 200
    assert restored_compact_settings.json()["config"] == defaults

    third_compact_turn = client.post(
        f"/api/v1/agent/conversations/{compact_conversation_id}/messages",
        json={
            "content": third_compact_question,
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert third_compact_turn.status_code == 200, third_compact_turn.text
    third_compact_body = third_compact_turn.json()
    assert [entry["kind"] for entry in third_compact_body["entries"]] == [
        "pi.page-context",
        "pi.user",
        "pi.assistant",
    ]
    fresh_page_context = third_compact_body["entries"][0]
    assert fresh_page_context["data"]["page_key"] == PAGE_KEY
    assert fresh_page_context["id"] > manual_compaction_entry["id"]
    assert fresh_page_context["commit_seq"] == third_compact_body["entries"][1]["commit_seq"]
    assert (
        client.get(f"/api/v1/agent/conversations/{compact_conversation_id}").json()[
            "last_page_context_key"
        ]
        == PAGE_KEY
    )
    post_compaction_request = compact_fake.requests[4]
    assert post_compaction_request.messages[1]["content"].startswith("<compaction>")
    assert second_compact_question in post_compaction_request.messages[1]["content"]
    assert post_compaction_request.messages[2]["content"].startswith("<page_context")
    assert post_compaction_request.messages[3]["content"].startswith(third_compact_question)

    cleared = client.post(f"/api/v1/agent/conversations/{compact_conversation_id}/clear")
    assert cleared.status_code == 200, cleared.text
    clear_entry = cleared.json()
    assert clear_entry["kind"] == "pi.reset"
    assert clear_entry["head_entry_id"] == clear_entry["id"]
    assert clear_entry["data"] == {"reason": "manual_clear"}
    assert clear_entry["model"] == []
    cleared_detail = client.get(f"/api/v1/agent/conversations/{compact_conversation_id}").json()
    assert cleared_detail["last_page_context_key"] is None

    fourth_compact_turn = client.post(
        f"/api/v1/agent/conversations/{compact_conversation_id}/messages",
        json={
            "content": fourth_compact_question,
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert fourth_compact_turn.status_code == 200, fourth_compact_turn.text
    fourth_compact_body = fourth_compact_turn.json()
    assert [entry["kind"] for entry in fourth_compact_body["entries"]] == [
        "pi.page-context",
        "pi.user",
        "pi.assistant",
    ]
    assert fourth_compact_body["entries"][0]["id"] > clear_entry["id"]
    assert fourth_compact_body["entries"][0]["data"]["page_key"] == PAGE_KEY
    after_clear_request = compact_fake.requests[5]
    assert [message["role"] for message in _context_messages(after_clear_request)] == [
        "system",
        "user",
        "user",
    ]
    assert after_clear_request.messages[1]["content"].startswith("<page_context")
    assert after_clear_request.messages[2]["content"].startswith(fourth_compact_question)
    history = [
        message.get("content")
        for message in after_clear_request.messages[1:]
        if isinstance(message.get("content"), str)
    ]
    assert all("First compact answer." not in item for item in history)

    disabled_compaction_settings = {
        **defaults,
        "compaction_threshold_tokens": 1_000,
        "auto_compaction_enabled": False,
    }
    disabled_update = client.put(
        "/api/v1/agent/settings",
        json=disabled_compaction_settings,
    )
    assert disabled_update.status_code == 200, disabled_update.text
    assert disabled_update.json()["config"]["auto_compaction_enabled"] is False

    disabled_turn = client.post(
        f"/api/v1/agent/conversations/{compact_conversation_id}/messages",
        json={
            "content": "Do not compact this turn.",
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": PAGE_TEXT,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert disabled_turn.status_code == 200, disabled_turn.text
    disabled_body = disabled_turn.json()
    assert [entry["kind"] for entry in disabled_body["entries"]] == [
        "pi.user",
        "pi.assistant",
    ]
    assert disabled_body["answer"] == "Answer with compaction disabled."

    final_reset = client.post("/api/v1/agent/settings/reset")
    assert final_reset.status_code == 200, final_reset.text
    assert final_reset.json()["config"] == defaults

    # Saved-question library: capture, ask, edit/reset, failure, pagination,
    # deletion, and FK SET NULL when the source conversation row is removed.
    saved_first_question = (
        "What do we know about the wrench and the chassis repair notes "
        "that were captured in the archive for later review?"
    )
    saved_second_question = "How should I recall a stored memory?"
    saved_third_question = "Which image files mention the wrench?"
    saved_answer = f"The saved archive answer cites the wrench [file:{file_id}#1]."
    saved_fake = FakeChatGenerator.from_texts(saved_answer)
    client.app.state.agent_chat_generator = saved_fake

    invalid_saved_question = client.post(
        "/api/v1/agent/questions",
        json={"question": "   "},
    )
    assert invalid_saved_question.status_code == 400
    assert invalid_saved_question.json()["error"] == "invalid_request"
    client_supplied_answer = client.post(
        "/api/v1/agent/questions",
        json={"question": "Do not accept this answer.", "answer": "client answer"},
    )
    assert client_supplied_answer.status_code == 400
    assert client_supplied_answer.json()["error"] == "invalid_request"

    created_saved_first = client.post(
        "/api/v1/agent/questions",
        json={"question": f"  {saved_first_question}  "},
    )
    assert created_saved_first.status_code == 201, created_saved_first.text
    saved_first = created_saved_first.json()
    saved_first_id = saved_first["id"]
    assert saved_first["question"] == saved_first_question
    assert saved_first["answer"] is None
    assert saved_first["citations"] == []
    assert saved_first["conversation_id"] is None
    assert saved_first["run_status"] is None
    assert saved_first["error_code"] is None
    assert saved_first["error_detail"] is None
    assert saved_first["last_asked_at"] is None
    assert saved_first["updated_at"] >= saved_first["created_at"]

    created_saved_second = client.post(
        "/api/v1/agent/questions",
        json={"question": saved_second_question},
    )
    assert created_saved_second.status_code == 201, created_saved_second.text
    saved_second_id = created_saved_second.json()["id"]

    created_saved_third = client.post(
        "/api/v1/agent/questions",
        json={"question": saved_third_question},
    )
    assert created_saved_third.status_code == 201, created_saved_third.text
    saved_third_id = created_saved_third.json()["id"]

    saved_page_one = client.get(
        "/api/v1/agent/questions",
        params={"limit": 2, "offset": 0},
    )
    assert saved_page_one.status_code == 200, saved_page_one.text
    saved_page_one_body = saved_page_one.json()
    assert saved_page_one_body["total"] == 3
    assert saved_page_one_body["limit"] == 2
    assert saved_page_one_body["offset"] == 0
    assert [item["id"] for item in saved_page_one_body["resources"]] == [
        saved_third_id,
        saved_second_id,
    ]
    assert all(item["answer"] is None for item in saved_page_one_body["resources"])

    saved_page_two = client.get(
        "/api/v1/agent/questions",
        params={"limit": 2, "offset": 2},
    )
    assert saved_page_two.status_code == 200
    assert saved_page_two.json()["total"] == 3
    assert saved_page_two.json()["limit"] == 2
    assert saved_page_two.json()["offset"] == 2
    assert [item["id"] for item in saved_page_two.json()["resources"]] == [saved_first_id]

    saved_empty_page = client.get(
        "/api/v1/agent/questions",
        params={"limit": 50, "offset": 10},
    )
    assert saved_empty_page.status_code == 200
    assert saved_empty_page.json()["total"] == 3
    assert saved_empty_page.json()["resources"] == []

    conversations_before_ask = client.get(
        "/api/v1/agent/conversations",
        params={"limit": 100},
    ).json()
    asked_saved_first = client.post(f"/api/v1/agent/questions/{saved_first_id}/ask")
    assert asked_saved_first.status_code == 200, asked_saved_first.text
    asked_first = asked_saved_first.json()
    assert asked_first["id"] == saved_first_id
    assert asked_first["question"] == saved_first_question
    assert asked_first["answer"] == saved_answer
    assert asked_first["citations"] == [f"[file:{file_id}#1]"]
    assert asked_first["conversation_id"] is not None
    assert asked_first["run_status"] == "completed"
    assert asked_first["error_code"] is None
    assert asked_first["error_detail"] is None
    assert asked_first["last_asked_at"] is not None
    assert saved_fake.remaining == 0

    conversations_after_ask = client.get(
        "/api/v1/agent/conversations",
        params={"limit": 100},
    ).json()
    assert conversations_after_ask["total_results"] == conversations_before_ask["total_results"] + 1
    asked_conversation_id = asked_first["conversation_id"]
    asked_conversation = client.get(f"/api/v1/agent/conversations/{asked_conversation_id}")
    assert asked_conversation.status_code == 200
    assert asked_conversation.json()["title"] == saved_first_question[:80].strip()
    asked_conversation_entries = client.get(
        f"/api/v1/agent/conversations/{asked_conversation_id}/entries",
        params={"limit": 50},
    ).json()["entries"]
    asked_user_entries = [
        entry for entry in asked_conversation_entries if entry["kind"] == "pi.user"
    ]
    assert [entry["model"][0]["content"] for entry in asked_user_entries] == [saved_first_question]
    assert _context_messages(saved_fake.requests[0])[-1]["content"].startswith(saved_first_question)

    after_ask_library = client.get(
        "/api/v1/agent/questions",
        params={"limit": 100},
    ).json()
    assert after_ask_library["total"] == 3
    assert sum(1 for item in after_ask_library["resources"] if item["id"] == saved_first_id) == 1
    stored_first = next(
        item for item in after_ask_library["resources"] if item["id"] == saved_first_id
    )
    assert stored_first["answer"] == saved_answer
    assert stored_first["citations"] == [f"[file:{file_id}#1]"]

    edited_saved_first = client.patch(
        f"/api/v1/agent/questions/{saved_first_id}",
        json={"question": "  Edited wrench question.  "},
    )
    assert edited_saved_first.status_code == 200, edited_saved_first.text
    edited_first = edited_saved_first.json()
    assert edited_first["question"] == "Edited wrench question."
    assert edited_first["answer"] is None
    assert edited_first["citations"] == []
    assert edited_first["conversation_id"] is None
    assert edited_first["run_status"] is None
    assert edited_first["error_code"] is None
    assert edited_first["error_detail"] is None
    assert edited_first["last_asked_at"] is None

    client.app.state.agent_chat_generator = FakeChatGenerator([])
    failed_saved_ask = client.post(f"/api/v1/agent/questions/{saved_second_id}/ask")
    assert failed_saved_ask.status_code == 200, failed_saved_ask.text
    failed_saved = failed_saved_ask.json()
    assert failed_saved["id"] == saved_second_id
    assert failed_saved["question"] == saved_second_question
    assert failed_saved["answer"] is None
    assert failed_saved["citations"] == []
    assert failed_saved["conversation_id"] is not None
    assert failed_saved["run_status"] == "failed"
    assert failed_saved["error_code"] == "provider_error"
    assert failed_saved["error_detail"]
    assert failed_saved["last_asked_at"] is not None

    after_failure_library = client.get(
        "/api/v1/agent/questions",
        params={"limit": 100},
    ).json()
    assert after_failure_library["total"] == 3
    retained_failure = next(
        item for item in after_failure_library["resources"] if item["id"] == saved_second_id
    )
    assert retained_failure["question"] == saved_second_question
    assert retained_failure["run_status"] == "failed"
    assert retained_failure["error_detail"]

    saved_third_answer = "The wrench appears in an image file [file:9#2]."
    client.app.state.agent_chat_generator = FakeChatGenerator.from_texts(saved_third_answer)
    asked_saved_third = client.post(f"/api/v1/agent/questions/{saved_third_id}/ask")
    assert asked_saved_third.status_code == 200, asked_saved_third.text
    asked_third = asked_saved_third.json()
    assert asked_third["answer"] == saved_third_answer
    assert asked_third["citations"] == ["[file:9#2]"]
    assert asked_third["conversation_id"] is not None
    doomed_conversation_id = asked_third["conversation_id"]

    with _direct_engine() as engine, engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM agent_run "
                "WHERE conversation_id = :conversation_id AND user_id = :user_id"
            ),
            {"conversation_id": doomed_conversation_id, "user_id": root_account.user_id},
        )
        connection.execute(
            text(
                "DELETE FROM agent_entry "
                "WHERE conversation_id = :conversation_id AND user_id = :user_id"
            ),
            {"conversation_id": doomed_conversation_id, "user_id": root_account.user_id},
        )
        connection.execute(
            text(
                "DELETE FROM agent_conversation WHERE id = :conversation_id AND user_id = :user_id"
            ),
            {"conversation_id": doomed_conversation_id, "user_id": root_account.user_id},
        )

    preserved_library = client.get(
        "/api/v1/agent/questions",
        params={"limit": 100},
    ).json()
    preserved_third = next(
        item for item in preserved_library["resources"] if item["id"] == saved_third_id
    )
    assert preserved_third["conversation_id"] is None
    assert preserved_third["question"] == saved_third_question
    assert preserved_third["answer"] == saved_third_answer
    assert preserved_third["citations"] == ["[file:9#2]"]
    assert preserved_library["total"] == 3

    missing_question_id = 999_999
    missing_update = client.patch(
        f"/api/v1/agent/questions/{missing_question_id}",
        json={"question": "Missing question"},
    )
    assert missing_update.status_code == 404
    assert missing_update.json()["error"] == "saved_question_not_found"
    missing_ask = client.post(f"/api/v1/agent/questions/{missing_question_id}/ask")
    assert missing_ask.status_code == 404
    assert missing_ask.json()["error"] == "saved_question_not_found"
    missing_delete = client.delete(f"/api/v1/agent/questions/{missing_question_id}")
    assert missing_delete.status_code == 404
    assert missing_delete.json()["error"] == "saved_question_not_found"

    deleted_saved_second = client.delete(f"/api/v1/agent/questions/{saved_second_id}")
    assert deleted_saved_second.status_code == 204
    deleted_saved_second_again = client.delete(f"/api/v1/agent/questions/{saved_second_id}")
    assert deleted_saved_second_again.status_code == 404
    after_delete_library = client.get(
        "/api/v1/agent/questions",
        params={"limit": 100},
    ).json()
    assert after_delete_library["total"] == 2
    assert all(item["id"] != saved_second_id for item in after_delete_library["resources"])

    # ------------------------------------------------------------------
    # save_memory requires a durable human approval. The model-supplied
    # user_confirmed flag is deliberately true here and must not bypass it.
    # ------------------------------------------------------------------
    def memory_count() -> int:
        with _direct_engine() as engine, engine.connect() as connection:
            total = connection.execute(
                text("SELECT count(*) FROM memory WHERE user_id = :user_id"),
                {"user_id": root_account.user_id},
            ).scalar_one()
        return int(total)

    approval_content = "The wrench approval memory."
    approval_fake = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    ("search_knowledge", {"query": "wrench", "result_number": 1}),
                    (
                        "save_memory",
                        {
                            "content": approval_content,
                            "supersedes": [],
                            "user_confirmed": True,
                        },
                    ),
                ],
                call_ids=["call_approval_search", "call_approval_memory"],
                usage=TOOL_USAGE,
            ),
            text_result("The approved memory is now archived.", usage=ANSWER_USAGE),
        ]
    )
    client.app.state.agent_chat_generator = approval_fake
    approval_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Memory approval"},
    ).json()
    approval_conversation_id = approval_conversation["id"]

    before_approval_memories = memory_count()
    waiting_turn = client.post(
        f"/api/v1/agent/conversations/{approval_conversation_id}/messages",
        json={"content": "Save the wrench note."},
        headers={"Accept": "application/json"},
    )
    assert waiting_turn.status_code == 200, waiting_turn.text
    waiting_body = waiting_turn.json()
    assert waiting_body["run"]["status"] == "waiting"
    assert waiting_body["answer"] is None
    assert [entry["kind"] for entry in waiting_body["entries"]] == [
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
    ]
    assert waiting_body["tool_results"][0]["data"]["tool"] == "search_knowledge"
    assert len(waiting_body["pending_approvals"]) == 1
    approval = waiting_body["pending_approvals"][0]
    approval_id = approval["id"]
    assert approval["conversation_id"] == approval_conversation_id
    assert approval["run_id"] == waiting_body["run"]["id"]
    assert approval["tool_call_id"] == "call_approval_memory"
    assert approval["tool_name"] == "save_memory"
    assert approval["status"] == "pending"
    assert approval["arguments"]["user_confirmed"] is True
    assert approval["preview"]["content"] == approval_content
    assert approval["preview"]["content_chars"] == len(approval_content)
    assert approval["preview"]["supersedes"] == []
    assert memory_count() == before_approval_memories

    # The transcript stays readable: the assistant tool call is not dropped.
    reloaded_detail = client.get(f"/api/v1/agent/conversations/{approval_conversation_id}")
    assert reloaded_detail.status_code == 200
    reloaded_entries = reloaded_detail.json()["entries"]
    assert [entry["kind"] for entry in reloaded_entries] == [
        "pi.system",
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
    ]
    assert reloaded_entries[-2]["model"][0]["tool_calls"][0]["id"] == ("call_approval_search")
    assert [call["id"] for call in reloaded_entries[-2]["model"][0]["tool_calls"]] == [
        "call_approval_search",
        "call_approval_memory",
    ]
    pending_list = client.get(f"/api/v1/agent/conversations/{approval_conversation_id}/approvals")
    assert pending_list.status_code == 200, pending_list.text
    assert [item["id"] for item in pending_list.json()["resources"]] == [approval_id]

    # A fresh app lifespan (API restart) keeps a waiting run with a valid
    # pending approval resumable.
    with TestClient(create_app(settings)) as restarted_client:
        login = restarted_client.post(
            "/api/v1/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert login.status_code == 200, login.text
        restarted_approvals = restarted_client.get(
            f"/api/v1/agent/conversations/{approval_conversation_id}/approvals"
        )
        assert restarted_approvals.status_code == 200, restarted_approvals.text
        assert [item["id"] for item in restarted_approvals.json()["resources"]] == [approval_id]
        with _direct_engine() as engine, engine.connect() as connection:
            restarted_run = connection.execute(
                text("SELECT status FROM agent_run WHERE id = :run_id AND user_id = :user_id"),
                {"run_id": waiting_body["run"]["id"], "user_id": root_account.user_id},
            ).scalar_one()
        assert restarted_run == "waiting"

    approved_turn = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve",
        headers={"Accept": "application/json"},
    )
    assert approved_turn.status_code == 200, approved_turn.text
    approved_body = approved_turn.json()
    assert approved_body["run"]["status"] == "completed"
    assert approved_body["answer"] == "The approved memory is now archived."
    approved_results = [
        entry for entry in approved_body["tool_results"] if entry["data"]["tool"] == "save_memory"
    ]
    assert len(approved_results) == 1
    assert approved_results[0]["data"]["status"] == "ok"
    assert approved_results[0]["data"]["memory_id"] > 0
    assert approved_results[0]["model"][0]["tool_call_id"] == "call_approval_memory"
    assert memory_count() == before_approval_memories + 1
    approved_memories = memory_count()

    duplicate_approve = client.post(
        f"/api/v1/agent/approvals/{approval_id}/approve",
        headers={"Accept": "application/json"},
    )
    assert duplicate_approve.status_code == 409
    assert duplicate_approve.json()["error"] == "agent_approval_not_pending"
    assert memory_count() == approved_memories

    # Deprecation-only reuses save_memory: no content, one supersedes id, and
    # no replacement row. The same human approval gate still applies.
    approved_memory_id = int(approved_results[0]["data"]["memory_id"])
    deprecate_fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {
                    "supersedes": [approved_memory_id],
                    "reason": "Already handled.",
                    "user_confirmed": True,
                },
                call_id="call_deprecate_memory",
            ),
            text_result("The memory was retired without a replacement."),
        ]
    )
    client.app.state.agent_chat_generator = deprecate_fake
    deprecate_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Memory deprecation"},
    ).json()
    deprecate_waiting = client.post(
        f"/api/v1/agent/conversations/{deprecate_conversation['id']}/messages",
        json={"content": "That note is done; retire it."},
        headers={"Accept": "application/json"},
    )
    assert deprecate_waiting.status_code == 200, deprecate_waiting.text
    deprecate_body = deprecate_waiting.json()
    assert deprecate_body["run"]["status"] == "waiting"
    deprecate_approval = deprecate_body["pending_approvals"][0]
    assert deprecate_approval["preview"]["mode"] == "deprecate"
    assert deprecate_approval["preview"]["content"] == ""
    assert deprecate_approval["preview"]["supersedes"] == [approved_memory_id]
    assert deprecate_approval["preview"]["reason"] == "Already handled."
    assert memory_count() == approved_memories

    deprecate_approved = client.post(
        f"/api/v1/agent/approvals/{deprecate_approval['id']}/approve",
        headers={"Accept": "application/json"},
    )
    assert deprecate_approved.status_code == 200, deprecate_approved.text
    deprecate_completed = deprecate_approved.json()
    assert deprecate_completed["run"]["status"] == "completed"
    assert deprecate_completed["answer"] == ("The memory was retired without a replacement.")
    deprecate_results = [
        entry
        for entry in deprecate_completed["tool_results"]
        if entry["data"]["tool"] == "save_memory"
    ]
    assert len(deprecate_results) == 1
    assert deprecate_results[0]["data"]["mode"] == "deprecate"
    assert deprecate_results[0]["data"]["memory_ids"] == [approved_memory_id]
    assert memory_count() == approved_memories
    retired = client.get(f"/api/v1/memories/{approved_memory_id}").json()
    assert retired["target"]["status"] == "deprecated"
    assert retired["target"]["superseded_by_id"] is None
    assert retired["target"]["deprecated_reason"] == "Already handled."
    assert retired["target"]["deprecated_at"] is not None

    # Rejecting appends a clear tool result and resumes without a write.
    reject_fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {
                    "content": "This memory must be rejected.",
                    "user_confirmed": True,
                },
                call_id="call_reject_memory",
            ),
            text_result("Understood. The memory was not saved."),
        ]
    )
    client.app.state.agent_chat_generator = reject_fake
    reject_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Memory rejection"},
    ).json()
    reject_waiting = client.post(
        f"/api/v1/agent/conversations/{reject_conversation['id']}/messages",
        json={"content": "Save this note."},
        headers={"Accept": "application/json"},
    )
    assert reject_waiting.status_code == 200, reject_waiting.text
    reject_body = reject_waiting.json()
    assert reject_body["run"]["status"] == "waiting"
    reject_approval_id = reject_body["pending_approvals"][0]["id"]

    rejected_turn = client.post(
        f"/api/v1/agent/approvals/{reject_approval_id}/reject",
        headers={"Accept": "application/json"},
    )
    assert rejected_turn.status_code == 200, rejected_turn.text
    rejected_body = rejected_turn.json()
    assert rejected_body["run"]["status"] == "completed"
    assert rejected_body["answer"] == "Understood. The memory was not saved."
    rejected_results = [
        entry for entry in rejected_body["tool_results"] if entry["data"]["tool"] == "save_memory"
    ]
    assert len(rejected_results) == 1
    assert rejected_results[0]["data"]["status"] == "error"
    assert rejected_results[0]["data"]["error_code"] == "memory_rejected"
    assert "No memory was saved" in rejected_results[0]["model"][0]["content"]
    assert memory_count() == approved_memories
    duplicate_reject = client.post(
        f"/api/v1/agent/approvals/{reject_approval_id}/reject",
        headers={"Accept": "application/json"},
    )
    assert duplicate_reject.status_code == 409
    assert duplicate_reject.json()["error"] == "agent_approval_not_pending"

    # A waiting run whose approval was invalidated fails closed on restart.
    orphan_fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {"content": "Orphaned approval.", "user_confirmed": True},
                call_id="call_orphan_memory",
            )
        ]
    )
    client.app.state.agent_chat_generator = orphan_fake
    orphan_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Orphaned approval"},
    ).json()
    orphan_waiting = client.post(
        f"/api/v1/agent/conversations/{orphan_conversation['id']}/messages",
        json={"content": "Save the orphan note."},
        headers={"Accept": "application/json"},
    ).json()
    assert orphan_waiting["run"]["status"] == "waiting"
    orphan_approval_id = orphan_waiting["pending_approvals"][0]["id"]
    orphan_run_id = orphan_waiting["run"]["id"]
    with _direct_engine() as engine, engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_approval SET status = 'expired', resolved_at = now() "
                "WHERE id = :approval_id AND user_id = :user_id"
            ),
            {"approval_id": orphan_approval_id, "user_id": root_account.user_id},
        )

    with TestClient(create_app(settings)):
        pass

    with _direct_engine() as engine, engine.connect() as connection:
        orphan_status, orphan_error = connection.execute(
            text(
                "SELECT status, error_code FROM agent_run WHERE id = :run_id AND user_id = :user_id"
            ),
            {"run_id": orphan_run_id, "user_id": root_account.user_id},
        ).one()
    assert orphan_status == "failed"
    assert orphan_error == "approval_orphaned"
    orphan_resolution = client.post(
        f"/api/v1/agent/approvals/{orphan_approval_id}/approve",
        headers={"Accept": "application/json"},
    )
    assert orphan_resolution.status_code == 409
    assert orphan_resolution.json()["error"] == "agent_approval_not_pending"

    # Archiving a conversation expires the pending write and fails closed.
    archive_fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {"content": "Archived approval.", "user_confirmed": True},
                call_id="call_archived_memory",
            )
        ]
    )
    client.app.state.agent_chat_generator = archive_fake
    archive_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Archived approval"},
    ).json()
    archive_waiting = client.post(
        f"/api/v1/agent/conversations/{archive_conversation['id']}/messages",
        json={"content": "Save the archived note."},
        headers={"Accept": "application/json"},
    ).json()
    assert archive_waiting["run"]["status"] == "waiting"
    archive_approval_id = archive_waiting["pending_approvals"][0]["id"]
    archived_approval_conversation = client.patch(
        f"/api/v1/agent/conversations/{archive_conversation['id']}",
        json={"status": "archived"},
    )
    assert archived_approval_conversation.status_code == 200
    archived_resolution = client.post(
        f"/api/v1/agent/approvals/{archive_approval_id}/approve",
        headers={"Accept": "application/json"},
    )
    assert archived_resolution.status_code == 409
    assert archived_resolution.json()["error"] == "agent_conversation_archived"
    assert memory_count() == approved_memories

    # ------------------------------------------------------------------
    # save_memory_requires_approval=false: the backend authorizes the write
    # immediately. No waiting run or approval row is created, and the model's
    # own user_confirmed=false does not prevent it because authorization is
    # backend-side.
    # ------------------------------------------------------------------
    current_settings = client.get("/api/v1/agent/settings").json()["config"]
    disabled_settings = {
        **current_settings,
        "save_memory_requires_approval": False,
    }
    disabled_response = client.put(
        "/api/v1/agent/settings",
        json=disabled_settings,
    )
    assert disabled_response.status_code == 200, disabled_response.text
    assert disabled_response.json()["config"]["save_memory_requires_approval"] is False

    direct_content = "Direct memory with the approval gate disabled."
    direct_fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {"content": direct_content, "user_confirmed": False},
                call_id="call_direct_memory",
            ),
            text_result("Saved directly with backend authorization."),
        ]
    )
    client.app.state.agent_chat_generator = direct_fake
    direct_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Direct memory write"},
    ).json()
    before_direct_memories = memory_count()
    direct_turn = client.post(
        f"/api/v1/agent/conversations/{direct_conversation['id']}/messages",
        json={"content": "Save this memory directly."},
        headers={"Accept": "application/json"},
    )
    assert direct_turn.status_code == 200, direct_turn.text
    direct_body = direct_turn.json()
    assert direct_body["run"]["status"] == "completed"
    assert direct_body["pending_approvals"] == []
    assert direct_body["answer"] == "Saved directly with backend authorization."
    assert [entry["kind"] for entry in direct_body["entries"]] == [
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.assistant",
    ]
    direct_results = [
        entry for entry in direct_body["tool_results"] if entry["data"]["tool"] == "save_memory"
    ]
    assert len(direct_results) == 1
    assert direct_results[0]["data"]["status"] == "ok"
    assert direct_results[0]["data"]["memory_id"] > 0
    assert direct_results[0]["model"][0]["tool_call_id"] == "call_direct_memory"
    assert memory_count() == before_direct_memories + 1
    direct_approvals = client.get(
        f"/api/v1/agent/conversations/{direct_conversation['id']}/approvals"
    )
    assert direct_approvals.status_code == 200, direct_approvals.text
    assert direct_approvals.json()["resources"] == []

    # Turning the setting off never resolves an already-pending approval. The
    # row stays explicit, its card data remains available, and no write occurs
    # until a human approves it.
    restored_settings = client.put(
        "/api/v1/agent/settings",
        json=current_settings,
    )
    assert restored_settings.status_code == 200, restored_settings.text
    assert restored_settings.json()["config"]["save_memory_requires_approval"] is True

    pending_fake = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {
                    "content": "Pending memory across a toggle change.",
                    "user_confirmed": True,
                },
                call_id="call_pending_toggle",
            ),
            text_result("The pending memory was approved."),
        ]
    )
    client.app.state.agent_chat_generator = pending_fake
    pending_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Pending across toggle"},
    ).json()
    pending_waiting = client.post(
        f"/api/v1/agent/conversations/{pending_conversation['id']}/messages",
        json={"content": "Save the pending memory."},
        headers={"Accept": "application/json"},
    )
    assert pending_waiting.status_code == 200, pending_waiting.text
    pending_body = pending_waiting.json()
    assert pending_body["run"]["status"] == "waiting"
    pending_approval_id = pending_body["pending_approvals"][0]["id"]
    before_pending_memories = memory_count()

    disable_again = client.put(
        "/api/v1/agent/settings",
        json=disabled_settings,
    )
    assert disable_again.status_code == 200, disable_again.text
    still_pending = client.get(
        f"/api/v1/agent/conversations/{pending_conversation['id']}/approvals"
    )
    assert still_pending.status_code == 200, still_pending.text
    still_pending_body = still_pending.json()
    assert [item["id"] for item in still_pending_body["resources"]] == [pending_approval_id]
    assert still_pending_body["resources"][0]["status"] == "pending"
    assert memory_count() == before_pending_memories

    enable_again = client.put(
        "/api/v1/agent/settings",
        json=current_settings,
    )
    assert enable_again.status_code == 200, enable_again.text
    pending_approved = client.post(
        f"/api/v1/agent/approvals/{pending_approval_id}/approve",
        headers={"Accept": "application/json"},
    )
    assert pending_approved.status_code == 200, pending_approved.text
    assert pending_approved.json()["run"]["status"] == "completed"
    assert memory_count() == before_pending_memories + 1

    # Leave the singleton setting at its documented default.
    final_settings_reset = client.post("/api/v1/agent/settings/reset")
    assert final_settings_reset.status_code == 200, final_settings_reset.text
    final_settings_body = final_settings_reset.json()
    assert final_settings_body["config"] == defaults
    assert final_settings_body["config"]["save_memory_requires_approval"] is True

    # ------------------------------------------------------------------
    # The user profile is frozen into new conversations after the ordered
    # prompt sections, so the agent knows the chosen name and profile cards.
    # ------------------------------------------------------------------
    profile = client.put(
        "/api/v1/auth/profile",
        json={
            "display_name": "Alex",
            "cards": [
                {
                    "title": "Work",
                    "content": "I build local-first archives and teach AI courses.",
                }
            ],
        },
    )
    assert profile.status_code == 200, profile.text
    profile_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Profile prompt"},
    ).json()
    profile_detail = client.get(f"/api/v1/agent/conversations/{profile_conversation['id']}").json()
    profile_system = next(
        entry for entry in profile_detail["entries"] if entry["kind"] == "pi.system"
    )
    profile_sections = profile_system["data"]["sections"]
    assert [section["name"] for section in profile_sections] == [
        "system_prompt:1",
        "system_prompt:2",
        "system_prompt:3",
        "system_prompt:4",
        "agent_status_guide",
        "user_profile",
        "companion_persona",
    ]
    profile_section = profile_sections[-2]
    assert profile_section["name"] == "user_profile"
    assert "Name: Alex" in profile_section["content"]
    assert "Work: I build local-first archives" in profile_section["content"]
    assert "teach AI courses" in profile_section["content"]
    assert "Name: Alex" in profile_system["model"][0]["content"]

    # ------------------------------------------------------------------
    # Read-only web research tools use the injected service, never Tavily.
    # ------------------------------------------------------------------
    web_fake = FakeWebResearchService()
    client.app.state.web_research_service = web_fake
    web_answer = "Web research completed from the public sources."
    web_chat = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    (
                        "web_search",
                        {
                            "query": "tavily agent search",
                            "objective": (
                                "Find the canonical search API notes; prefer primary sources."
                            ),
                            "max_results": 2,
                        },
                    ),
                    (
                        "web_fetch",
                        {
                            "url": "https://example.com/research/page",
                            "max_chars": 4_000,
                        },
                    ),
                ],
                call_ids=["call_web_search", "call_web_fetch"],
                usage=TOOL_USAGE,
            ),
            text_result(web_answer, usage=ANSWER_USAGE),
        ]
    )
    client.app.state.agent_chat_generator = web_chat
    web_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Web research"},
    )
    assert web_conversation.status_code == 201, web_conversation.text
    web_turn = client.post(
        f"/api/v1/agent/conversations/{web_conversation.json()['id']}/messages",
        json={"content": "Research Tavily and read its guide."},
        headers={"Accept": "application/json"},
    )
    assert web_turn.status_code == 200, web_turn.text
    web_body = web_turn.json()
    assert web_body["run"]["status"] == "completed"
    assert web_body["answer"] == web_answer
    assert [entry["kind"] for entry in web_body["entries"]] == [
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.tool-result",
        "pi.assistant",
    ]
    web_tools = [entry["data"]["tool"] for entry in web_body["tool_results"]]
    assert web_tools == ["web_search", "web_fetch"]

    search_result = web_body["tool_results"][0]
    assert search_result["model"][0]["tool_call_id"] == "call_web_search"
    search_xml = search_result["model"][0]["content"]
    assert "<web_search " in search_xml
    assert 'query="tavily agent search"' in search_xml
    assert 'provider="tavily"' in search_xml
    assert 'results="2"' in search_xml
    assert 'retrieved_at="2026-10-25T00:00:00+00:00"' in search_xml
    assert 'url="https://example.com/tavily-search"' in search_xml
    assert "Tavily is a search API for agents." in search_xml
    search_data = search_result["data"]
    assert search_data["status"] == "ok"
    assert search_data["provider"] == "tavily"
    assert search_data["retrieved_at"] == "2026-10-25T00:00:00+00:00"
    assert [item["url"] for item in search_data["results"]] == [
        "https://example.com/tavily-search",
        "https://example.com/search-notes",
    ]
    assert web_fake.searches == [
        {
            "query": "tavily agent search",
            "objective": ("Find the canonical search API notes; prefer primary sources."),
            "max_results": 2,
            "search_depth": "basic",
            "include_domains": [],
            "exclude_domains": [],
        }
    ]

    fetch_result = web_body["tool_results"][1]
    assert fetch_result["model"][0]["tool_call_id"] == "call_web_fetch"
    fetch_xml = fetch_result["model"][0]["content"]
    assert "<web_fetch " in fetch_xml
    assert 'url="https://example.com/research/page"' in fetch_xml
    assert 'provider="tavily"' in fetch_xml
    assert 'retrieved_at="2026-10-25T00:00:00+00:00"' in fetch_xml
    assert 'page="1"' in fetch_xml
    assert 'total_pages="1"' in fetch_xml
    assert f'page_chars="{len(DEFAULT_FETCH_DOCUMENT)}"' in fetch_xml
    assert f'total_chars="{len(DEFAULT_FETCH_DOCUMENT)}"' in fetch_xml
    assert 'has_more="false"' in fetch_xml
    assert "next_page=" not in fetch_xml
    assert "<fetch_hint>Page 1 of 1. End of extracted content.</fetch_hint>" in fetch_xml
    assert "Markdown body for the fetched page." in fetch_xml
    fetch_data = fetch_result["data"]
    assert fetch_data["status"] == "ok"
    assert fetch_data["provider"] == "tavily"
    assert fetch_data["url"] == "https://example.com/research/page"
    assert fetch_data["page"] == 1
    assert fetch_data["total_pages"] == 1
    assert fetch_data["page_chars"] == len(DEFAULT_FETCH_DOCUMENT)
    assert fetch_data["total_chars"] == len(DEFAULT_FETCH_DOCUMENT)
    assert fetch_data["has_more"] is False
    assert fetch_data["next_page"] is None
    assert fetch_data["truncated"] is False
    assert "offset" not in fetch_data
    assert "total_lines" not in fetch_data
    # The v4-style max_chars argument is accepted but hidden and ignored.
    assert web_fake.fetches == [
        {
            "url": "https://example.com/research/page",
            "page": None,
            "offset": None,
        }
    ]

    # ------------------------------------------------------------------
    # Summary sources must advertise that they are a compressed view, not the
    # complete original memories, directly in the tool-result XML.
    # ------------------------------------------------------------------
    summary_first = create_memory(
        client,
        "The obsidian lens arrived for the telescope repair.",
        "2026-09-20T09:00:00Z",
    )
    summary_second = create_memory(
        client,
        "The telescope now uses the obsidian lens every night.",
        "2026-09-21T09:00:00Z",
    )
    summary_response = client.post(
        "/api/v1/summaries",
        json={
            "memory_ids": [
                summary_first["memory"]["memory_id"],
                summary_second["memory"]["memory_id"],
            ],
            "force": True,
        },
    )
    assert summary_response.status_code == 201, summary_response.text
    summary_body = summary_response.json()
    assert summary_body["memory_count"] == 2
    summary_id = summary_body["memory_summary_id"]

    summary_chat = FakeChatGenerator(
        [
            tool_call_result(
                "search_knowledge",
                {"query": "obsidian", "result_number": 5},
                call_id="call_summary_search",
                usage=TOOL_USAGE,
            ),
            text_result("The compressed summary is sufficient.", usage=ANSWER_USAGE),
        ]
    )
    client.app.state.agent_chat_generator = summary_chat
    summary_conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Summary compression"},
    )
    assert summary_conversation.status_code == 201, summary_conversation.text
    summary_turn = client.post(
        f"/api/v1/agent/conversations/{summary_conversation.json()['id']}/messages",
        json={"content": "What does the archive know about obsidian?"},
        headers={"Accept": "application/json"},
    )
    assert summary_turn.status_code == 200, summary_turn.text
    summary_turn_body = summary_turn.json()
    assert summary_turn_body["run"]["status"] == "completed"
    summary_entry = next(
        entry
        for entry in summary_turn_body["tool_results"]
        if entry["data"]["tool"] == "search_knowledge"
    )
    summary_xml = summary_entry["model"][0]["content"]
    assert f'<source kind="summary" id="{summary_id}"' in summary_xml
    assert 'view="compressed"' in summary_xml
    assert 'memory_count="2"' in summary_xml
    assert "<compressed_view" in summary_xml
    assert 'source_memory_count="2"' in summary_xml
    assert "This is a compressed summary of 2 original memories" in summary_xml
    assert "not the complete original content" in summary_xml
    summary_results = summary_entry["data"]["summary_results"]
    assert len(summary_results) == 1
    assert summary_results[0]["memory_summary_id"] == summary_id
    assert summary_results[0]["view"] == "compressed"
    assert summary_results[0]["memory_count"] == 2
    assert summary_results[0]["source_memory_ids"] == [
        summary_first["memory"]["memory_id"],
        summary_second["memory"]["memory_id"],
    ]
    assert summary_results[0]["period_start"] == "2026-09-20T09:00:00+00:00"
    assert summary_results[0]["period_end"] == "2026-09-21T09:00:00+00:00"


def test_cumulative_token_usage_does_not_abort_a_turn(
    client: TestClient,
    root_account: UserClient,
) -> None:
    """Large provider usage must not end a turn before its tools run."""
    create_text(
        client,
        "/agent/token-usage.md",
        "A wrench is still a hand tool.",
        "2026-10-29T09:00:00Z",
    )

    created = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Cumulative token usage"},
    )
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]

    huge_usage = {
        "prompt_tokens": 120_000,
        "completion_tokens": 30_000,
        "total_tokens": 150_000,
        "prompt_cache_hit_tokens": 0,
        "prompt_cache_miss_tokens": 120_000,
    }
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "search_knowledge",
                {"query": "wrench", "result_number": 1},
                usage=huge_usage,
            ),
            # The reported usage passes the trigger: the agent writes its
            # handoff note first, then the turn continues.
            text_result("Handoff: searched the archive for the wrench; answer next."),
            text_result("The turn continues.", usage=huge_usage),
        ]
    )

    turn = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": "Search the archive."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["error_code"] is None
    assert body["answer"] == "The turn continues."
    assert [entry["kind"] for entry in body["entries"]] == [
        "pi.user",
        "pi.assistant",
        "pi.tool-result",
        "pi.compaction-request",
        "pi.assistant",
        "pi.compaction",
        # The waiting message follows the boundary whole.
        "pi.user",
        "pi.assistant",
    ]
    compaction = next(entry for entry in body["entries"] if entry["kind"] == "pi.compaction")
    assert compaction["data"]["reason"] == "auto_context_threshold"


def test_tool_batch_past_the_old_call_cap_completes(
    client: TestClient,
) -> None:
    """One step may invoke more tools than the removed per-turn call cap."""
    created_file = create_text(
        client,
        "/agent/many-reads.md",
        "The wrench is a hand tool for chassis repair.",
        "2026-11-25T09:00:00Z",
    )
    file_id = int(created_file["id"])
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Many reads"},
    ).json()

    calls = [("read_file", {"file_id": file_id, "chunk": 1}) for _ in range(21)]
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_calls_result(
                calls,
                call_ids=[f"call_many_{index}" for index in range(1, 22)],
                usage=TOOL_USAGE,
            ),
            text_result("Every read finished.", usage=ANSWER_USAGE),
        ]
    )

    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Read the note from every angle."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["error_code"] is None
    results = [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]
    assert len(results) == 21
    assert all(entry["data"]["status"] == "ok" for entry in results)


def test_turn_past_the_old_step_cap_completes(client: TestClient) -> None:
    """A long tool loop keeps going until the model answers."""
    created_file = create_text(
        client,
        "/agent/many-steps.md",
        "The wrench is a hand tool for chassis repair.",
        "2026-11-25T09:05:00Z",
    )
    file_id = int(created_file["id"])
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Many steps"},
    ).json()

    scripted = [
        tool_call_result(
            "read_file",
            {"file_id": file_id, "chunk": 1},
            call_id=f"call_step_{index}",
            usage=TOOL_USAGE,
        )
        for index in range(1, 26)
    ]
    scripted.append(text_result("Finished after many steps.", usage=ANSWER_USAGE))
    client.app.state.agent_chat_generator = FakeChatGenerator(scripted)

    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Keep reading until the note is clear."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["error_code"] is None
    results = [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]
    assert len(results) == 25
    assert all(entry["data"]["status"] == "ok" for entry in results)


def test_web_fetch_paginates_across_two_calls(client: TestClient) -> None:
    """Two page-mode web_fetch calls in one turn read a long page without gaps."""
    document = "\n".join(f"Document line {index:03d}" for index in range(1, 226))
    web_fake = FakeWebResearchService(fetch_document=document)
    client.app.state.web_research_service = web_fake
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "web_fetch",
                {"url": "https://example.com/long"},
                call_id="call_fetch_first",
                usage=TOOL_USAGE,
            ),
            tool_call_result(
                "web_fetch",
                {"url": "https://example.com/long", "page": 2},
                call_id="call_fetch_second",
                usage=TOOL_USAGE,
            ),
            text_result("The long page was read completely.", usage=ANSWER_USAGE),
        ]
    )

    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Long page"},
    )
    assert conversation.status_code == 201, conversation.text
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation.json()['id']}/messages",
        json={"content": "Read the whole long page."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert [entry["data"]["tool"] for entry in body["tool_results"]] == [
        "web_fetch",
        "web_fetch",
    ]

    first_result, second_result = body["tool_results"]
    first_xml = first_result["model"][0]["content"]
    assert 'page="1"' in first_xml
    assert 'total_pages="2"' in first_xml
    assert 'page_chars="3599"' in first_xml
    assert f'total_chars="{len(document)}"' in first_xml
    assert 'has_more="true"' in first_xml
    assert 'next_page="2"' in first_xml
    assert 'source_truncated="false"' in first_xml
    assert 'truncated="true"' in first_xml
    assert (
        "<fetch_hint>Page 1 of 2. More content: call web_fetch again with page=2.</fetch_hint>"
    ) in first_xml
    assert "offset=" not in first_xml
    assert "next_offset" not in first_xml
    assert "total_lines" not in first_xml
    assert "returned_lines" not in first_xml
    assert " lines " not in first_xml
    first_data = first_result["data"]
    assert first_data["page"] == 1
    assert first_data["total_pages"] == 2
    assert first_data["page_chars"] == 3_599
    assert first_data["total_chars"] == len(document)
    assert first_data["has_more"] is True
    assert first_data["next_page"] == 2
    assert first_data["source_truncated"] is False
    assert first_data["truncated"] is True
    assert "offset" not in first_data
    assert "next_offset" not in first_data
    assert "total_lines" not in first_data
    assert "returned_lines" not in first_data

    second_xml = second_result["model"][0]["content"]
    assert 'page="2"' in second_xml
    assert 'total_pages="2"' in second_xml
    assert 'page_chars="449"' in second_xml
    assert 'has_more="false"' in second_xml
    assert "next_page=" not in second_xml
    assert "<fetch_hint>Page 2 of 2. End of extracted content.</fetch_hint>" in second_xml
    second_data = second_result["data"]
    assert second_data["page"] == 2
    assert second_data["page_chars"] == 449
    assert second_data["has_more"] is False
    assert second_data["next_page"] is None
    assert second_data["truncated"] is False

    assert _web_fetch_body(first_xml) + "\n" + _web_fetch_body(second_xml) == document
    assert web_fake.fetches == [
        {
            "url": "https://example.com/long",
            "page": None,
            "offset": None,
        },
        {
            "url": "https://example.com/long",
            "page": 2,
            "offset": None,
        },
    ]


def _run_web_search(
    client: TestClient,
    hits: list[WebSearchHit],
    *,
    provider_truncated: bool,
    call_id: str,
) -> dict[str, Any]:
    """Run one web_search tool call and return its persisted tool result."""
    client.app.state.web_research_service = FakeWebResearchService(
        search_results=hits,
        search_truncated=provider_truncated,
    )
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "web_search",
                {
                    "query": "search hint probe",
                    "objective": "Inspect the search hint.",
                },
                call_id=call_id,
                usage=TOOL_USAGE,
            ),
            text_result("Search hint inspected.", usage=ANSWER_USAGE),
        ]
    )
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": f"Search hint {call_id}"},
    )
    assert conversation.status_code == 201, conversation.text
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation.json()['id']}/messages",
        json={"content": "Check how the search result reports truncation."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    results = body["tool_results"]
    assert len(results) == 1
    assert results[0]["model"][0]["tool_call_id"] == call_id
    return results[0]


def _parse_web_search(xml: str) -> tuple[ElementTree.Element, str]:
    """Parse the complete <web_search> block and return it with its raw text."""
    start = xml.index("<web_search ")
    end = xml.index("</web_search>") + len("</web_search>")
    block = xml[start:end]
    return ElementTree.fromstring(block), block


def test_web_search_hint_reports_truncation_layers(client: TestClient) -> None:
    """Every search result names clipping locally and points to web_fetch."""
    long_content = "A & B <section> carries a long parameter note. " * 120
    long_result = _run_web_search(
        client,
        [
            WebSearchHit(
                title="Cats & <dogs>",
                url="https://example.com/long?a=1&b=2",
                content=long_content,
                score=0.9,
            )
        ],
        provider_truncated=False,
        call_id="call_long_excerpt",
    )
    long_xml = long_result["model"][0]["content"]
    long_root, long_block = _parse_web_search(long_xml)
    long_hit = long_root.find("result")
    assert long_hit is not None
    excerpt_chars = int(long_hit.attrib["excerpt_chars"])
    assert long_hit.attrib["content_chars"] == str(len(long_content))
    assert excerpt_chars <= WEB_RESULT_CONTENT_LIMIT
    assert excerpt_chars < len(long_content)
    assert long_hit.attrib["excerpt_truncated"] == "true"

    long_hint = long_root.find("search_hint")
    assert long_hint is not None
    assert long_hint.attrib == {
        "truncated": "true",
        "excerpts_clipped": "true",
        "provider_truncated": "false",
        "excerpt_limit": str(WEB_RESULT_CONTENT_LIMIT),
    }
    assert long_hint.text is not None
    assert "bounded excerpts" in long_hint.text
    assert "web_fetch" in long_hint.text
    assert "excerpt limit" in long_hint.text
    # The hint is deterministic, follows the last result, and escapes untrusted
    # title, URL, and content instead of injecting raw markup.
    assert long_block.index("<search_hint") > long_block.rindex("<result")
    assert long_block.endswith("</search_hint></web_search>")
    assert "Cats &amp; &lt;dogs&gt;" in long_block
    assert "?a=1&amp;b=2" in long_block
    assert "&lt;section&gt;" in long_block
    assert "A &amp; B" in long_block
    assert "Cats & <dogs>" not in long_block
    assert "?a=1&b=2" not in long_block
    assert "<section>" not in long_block
    # UI data semantics stay provider-only: the excerpt flag does not change the
    # provider truncation flag.
    assert long_result["data"]["truncated"] is False
    assert long_result["data"]["excerpt_truncated"] is True

    short_content = "Short and complete."
    short_result = _run_web_search(
        client,
        [
            WebSearchHit(
                title="Short note",
                url="https://example.com/short",
                content=short_content,
                score=0.5,
            )
        ],
        provider_truncated=False,
        call_id="call_short_excerpt",
    )
    short_root, _ = _parse_web_search(short_result["model"][0]["content"])
    short_hit = short_root.find("result")
    assert short_hit is not None
    assert short_hit.attrib["content_chars"] == str(len(short_content))
    assert short_hit.attrib["excerpt_chars"] == str(len(short_content))
    assert short_hit.attrib["excerpt_truncated"] == "false"
    short_hint = short_root.find("search_hint")
    assert short_hint is not None
    assert short_hint.attrib == {
        "truncated": "false",
        "excerpts_clipped": "false",
        "provider_truncated": "false",
        "excerpt_limit": str(WEB_RESULT_CONTENT_LIMIT),
    }
    assert short_hint.text is not None
    assert "bounded excerpts" in short_hint.text
    assert "web_fetch" in short_hint.text
    assert "clipped" not in short_hint.text

    provider_result = _run_web_search(
        client,
        [
            WebSearchHit(
                title="Provider page",
                url="https://example.com/provider",
                content=short_content,
                score=0.4,
            )
        ],
        provider_truncated=True,
        call_id="call_provider_cap",
    )
    provider_root, _ = _parse_web_search(provider_result["model"][0]["content"])
    provider_hint = provider_root.find("search_hint")
    assert provider_hint is not None
    assert provider_hint.attrib == {
        "truncated": "true",
        "excerpts_clipped": "false",
        "provider_truncated": "true",
        "excerpt_limit": str(WEB_RESULT_CONTENT_LIMIT),
    }
    assert provider_hint.text is not None
    assert "provider capped" in provider_hint.text
    assert "web_fetch" in provider_hint.text
    assert provider_result["data"]["truncated"] is True
    assert provider_result["data"]["excerpt_truncated"] is False


class ContextOverflowChatGenerator:
    """Raise one context-overflow provider error, then answer normally."""

    configured = True
    model_name = "fake-chat"
    max_output_tokens = 10_000

    def __init__(self) -> None:
        self.requests: list[list[dict[str, Any]]] = []

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        stream: bool = False,
        listener: ChatStreamListener | None = None,
    ) -> Any:
        del tools, model, stream
        self.requests.append([dict(message) for message in messages])
        if len(self.requests) == 1:
            raise AiContextWindowError()
        result = text_result("Recovered after compaction.")
        if listener is not None:
            await listener.on_text(result.text)
        return result


def test_agent_compacts_mid_run_before_provider_call(client: TestClient) -> None:
    """A full context compacts after tool/page growth instead of failing."""
    defaults = client.get("/api/v1/agent/settings").json()["defaults"]
    updated = client.put(
        "/api/v1/agent/settings",
        json={**defaults, "compaction_threshold_tokens": 1_000},
    )
    assert updated.status_code == 200, updated.text

    fake = FakeChatGenerator.from_texts(
        "Handoff: the person asked for a summary of the page; nothing done yet.",
        "Compacted answer.",
    )
    client.app.state.agent_chat_generator = fake
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Mid-run compaction"},
    ).json()
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={
            "content": "Summarize this page.",
            "page_context": {
                "key": PAGE_KEY,
                "path": PAGE_PATH,
                "title": PAGE_TITLE,
                "text": "x" * 11_000,
            },
        },
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Compacted answer."
    # The agent was asked for its handoff note, then answered on the
    # compacted context.
    assert any(
        isinstance(message.get("content"), str)
        and message["content"].startswith("<compaction_request")
        for message in fake.requests[0].messages
    )
    assert any(
        isinstance(message.get("content"), str) and message["content"].startswith("<compaction>")
        for message in fake.requests[1].messages
    )
    compactions = [entry for entry in body["entries"] if entry["kind"] == "pi.compaction"]
    assert len(compactions) == 1
    assert compactions[0]["data"]["reason"] == "auto_context_threshold"
    assert compactions[0]["data"]["auto"] is True


def test_agent_compacts_and_retries_after_provider_context_overflow(
    client: TestClient,
) -> None:
    """A provider context rejection becomes a compaction retry, not an error."""
    fake = ContextOverflowChatGenerator()
    client.app.state.agent_chat_generator = fake
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Provider context overflow"},
    ).json()
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Trigger a context overflow."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Recovered after compaction."
    # The rejected call, the agent's own compaction turn, then the retry.
    assert len(fake.requests) == 3
    assert "<compaction_request" in str(fake.requests[1][-2]["content"])
    retry_messages = fake.requests[2]
    retry_system = [message for message in retry_messages if message.get("role") == "system"]
    assert len(retry_system) == 2
    assert '<retry_notice reason="context_too_long">' in retry_system[-1]["content"]
    assert any(
        isinstance(message.get("content"), str) and message["content"].startswith("<compaction>")
        for message in fake.requests[2]
    )
    compactions = [entry for entry in body["entries"] if entry["kind"] == "pi.compaction"]
    assert len(compactions) == 1
    assert compactions[0]["data"]["reason"] == "provider_context_overflow"


def test_agent_status_system_message_exposes_runtime_limits(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The trailing system block carries only the model-actionable limits."""
    # The second step starts from the first call's reported input count.
    monkeypatch.setattr(FakeChatGenerator, "report_request_tokens", True)
    conversation_title = "RUNTIME-AGENT-STATUS-PRIVATE-TITLE"
    private_token = "RUNTIME-AGENT-STATUS-PRIVATE-TOKEN"
    fake = FakeChatGenerator(
        [
            tool_call_result(
                "calculate",
                {"expression": "1 + 1"},
                call_id="call_status_1",
            ),
            text_result("The answer is 2."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": conversation_title},
    ).json()
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": f"Add one and one. {private_token}"},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "The answer is 2."

    first_block = fake.requests[0].messages[-1]
    assert first_block["role"] == "system"
    first_content = first_block["content"]
    first = _agent_status_attributes(fake.requests[0])
    expected_keys = {
        "user_viewed_app_page_text_max_chars",
        "tool_result_text_max_chars",
        # Parallel tools are on by default: the total one batch shares.
        "parallel_tool_results_text_max_chars_total",
        "reply_output_max_tokens",
        "context_window_used_estimated_tokens",
        "context_window_limit_tokens",
        "context_window_remaining_tokens",
        "auto_compaction_threshold_tokens",
        "tokens_until_auto_compaction",
    }
    # The default test deployment has no web provider, so the block reports the
    # withheld web tools in the compact <tool_status> child (archive-agent-v32),
    # not the legacy root attribute. With no MCP server connected, the MCP
    # tool (archive-tools-v35) is withheld under other_tools as well.
    assert set(first) == expected_keys
    opening = first_content.split(">", 1)[0]
    assert re.findall(r' ([a-z_]+)="', opening) == sorted(expected_keys)
    # Google is not set up, so the Gmail, Calendar, and Contacts tools are
    # withheld too.
    assert (
        '<tool_status><google_workspace reason="google_not_configured" state="off" '
        'tools="calendar_create_event,calendar_delete_event,calendar_list_events,'
        "calendar_update_event,contacts_create,contacts_delete,contacts_list,"
        "contacts_read,contacts_search,contacts_update,gmail_draft,gmail_modify,"
        'gmail_read,gmail_search,gmail_send,gmail_trash" />'
        '<other_tools reason="no_mcp_server" state="off" '
        'tools="mcp" /><web_access reason="no_provider" state="off" '
        'tools="web_fetch,web_search" /></tool_status>'
    ) in first_content
    # The librarian's relationship rides the same per-request block as a child.
    relationship = re.search(r"<relationship ([^/]*)/>", first_content)
    assert relationship is not None
    assert re.findall(r'([a-z_]+)="', relationship.group(1)) == ["conversation_count", "of"]

    runtime = client.get("/api/v1/agent/settings").json()["config"]
    # The limit is the model's own window from the catalog; the archive has no
    # per-request limit of its own.
    limit = int(first["context_window_limit_tokens"])
    # The countdown ends where the agent is asked for its handoff note.
    threshold = (
        runtime["compaction_threshold_tokens"] * runtime["compaction_trigger_percent"] // 100
    )
    used = int(first["context_window_used_estimated_tokens"])
    assert limit > threshold
    assert int(first["auto_compaction_threshold_tokens"]) == threshold
    assert used > 0
    assert int(first["context_window_remaining_tokens"]) == max(0, limit - used)
    assert int(first["tokens_until_auto_compaction"]) == max(0, threshold - used)

    assert "active_provider" not in first_content
    assert "account_id" not in first_content
    assert "conversation_id" not in first_content
    assert "run_id" not in first_content
    assert "tool_count" not in first_content
    # Provider identity never appears; only the withheld tool names may.
    assert "web_search_provider" not in first_content
    assert "unavailable_tool_names" not in first_content
    assert "prompt_version" not in first_content
    assert "tools_version" not in first_content
    assert "context_window_tokens" not in first_content
    assert "max_parallel_tools" not in first_content
    assert "max_plot_traces" not in first_content
    assert "path" not in first_content
    assert "usage" not in first_content

    # A step after a tool result sees more context, and every derived value
    # stays consistent with the same effective budget.
    second_block = fake.requests[1].messages[-1]
    assert second_block["role"] == "system"
    second = _agent_status_attributes(fake.requests[1])
    assert set(second) == expected_keys
    second_used = int(second["context_window_used_estimated_tokens"])
    assert second_used > used
    assert int(second["context_window_limit_tokens"]) == limit
    assert int(second["auto_compaction_threshold_tokens"]) == threshold
    assert int(second["context_window_remaining_tokens"]) == max(0, limit - second_used)
    assert int(second["tokens_until_auto_compaction"]) == max(0, threshold - second_used)

    # The frozen system message is unchanged and remains first.
    frozen_system = fake.requests[0].messages[0]
    assert frozen_system is not first_block
    assert frozen_system["role"] == "system"
    assert not frozen_system["content"].startswith("<agent_status")
    assert "You are Apsor Archive" in frozen_system["content"]
    system_entry = client.get(
        f"/api/v1/agent/conversations/{conversation['id']}/entries",
        params={"limit": 2},
    ).json()["entries"][0]
    assert system_entry["kind"] == "pi.system"
    assert frozen_system["content"] == system_entry["model"][0]["content"]

    # No private or credential data enters the provider-only block.
    assert conversation_title not in first_content
    assert private_token not in first_content
    assert "user_id" not in first_content
    assert "api_key" not in first_content
    assert "base_url" not in first_content
    assert "request_id" not in first_content


_FULL_STATUS_OPENING = (
    '<agent_status auto_compaction_threshold_tokens="75000" '
    'context_window_limit_tokens="1000000" '
    'context_window_remaining_tokens="958000" '
    'context_window_used_estimated_tokens="42000" '
    'reply_output_max_tokens="10000" tokens_until_auto_compaction="33000" '
    'tool_result_text_max_chars="100000" '
    'user_viewed_app_page_text_max_chars="6000"'
)


def test_agent_status_block_is_deterministic() -> None:
    """Identical inputs render byte-identical provider status blocks."""
    first = render_agent_status(_agent_status_snapshot())
    second = render_agent_status(_agent_status_snapshot())

    assert first == second
    assert first == (_FULL_STATUS_OPENING + " />")
    keys = re.findall(r' ([a-z_]+)="', first)
    assert keys == sorted(keys)

    notice = '<retry_notice reason="output_limit">Retry with less data.</retry_notice>'
    with_notice = render_agent_status(_agent_status_snapshot(retry_notice=notice))
    assert with_notice == render_agent_status(_agent_status_snapshot(retry_notice=notice))
    assert with_notice == (_FULL_STATUS_OPENING + f">\n  {notice}\n</agent_status>")


def test_agent_status_block_omits_output_limit_when_unlimited() -> None:
    """An unlimited output cap and absent telemetry drop their attributes."""
    unlimited = render_agent_status(
        AgentStatus(
            tool_result_text_max_chars=100_000,
            user_viewed_app_page_text_max_chars=6_000,
            reply_output_max_tokens=0,
        )
    )

    assert "reply_output_max_tokens" not in unlimited
    for key in (
        "context_window_used_estimated_tokens",
        "context_window_limit_tokens",
        "context_window_remaining_tokens",
        "auto_compaction_threshold_tokens",
        "tokens_until_auto_compaction",
    ):
        assert key not in unlimited
    assert unlimited == (
        '<agent_status tool_result_text_max_chars="100000" '
        'user_viewed_app_page_text_max_chars="6000" />'
    )
    keys = re.findall(r' ([a-z_]+)="', unlimited)
    assert keys == sorted(keys)

    with_context = render_agent_status(
        AgentStatus(
            tool_result_text_max_chars=100_000,
            user_viewed_app_page_text_max_chars=6_000,
            reply_output_max_tokens=10_000,
            context_window_used_estimated_tokens=42_000,
            context_window_limit_tokens=1_000_000,
            context_window_remaining_tokens=958_000,
            auto_compaction_threshold_tokens=75_000,
            tokens_until_auto_compaction=33_000,
        )
    )
    assert with_context == (_FULL_STATUS_OPENING + " />")
    context_keys = re.findall(r' ([a-z_]+)="', with_context)
    assert context_keys == sorted(context_keys)


def test_provider_message_order_is_absolute(client: TestClient) -> None:
    """The frozen system message is first and the status block is exactly last."""
    fake = FakeChatGenerator(
        [
            tool_calls_result(
                [
                    ("calculate", {"expression": "1 + 1"}),
                    ("calculate", {"expression": "2 + 2"}),
                ],
                call_ids=["call_order_a", "call_order_b"],
            ),
            text_result("Both answers are ready."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Provider message order"},
    ).json()
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Add one and one, then two and two."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()

    assert len(fake.requests) == 2
    for request in fake.requests:
        assert request.messages[0]["role"] == "system"
        assert "You are Apsor Archive" in request.messages[0]["content"]
        assert request.messages[0]["content"].startswith("# Identity")
        assert request.messages[-1]["role"] == "system"
        assert request.messages[-1]["content"].startswith("<agent_status")
        status_blocks = [
            message
            for message in request.messages
            if isinstance(message.get("content"), str)
            and message["content"].startswith("<agent_status")
        ]
        assert len(status_blocks) == 1
        system_messages = [message for message in request.messages if message["role"] == "system"]
        assert len(system_messages) == 2

    first_context = _context_messages(fake.requests[0])
    second_context = _context_messages(fake.requests[1])
    assert [message["role"] for message in second_context] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
    ]
    # Earlier context messages keep their exact position and content.
    assert second_context[: len(first_context)] == first_context
    call_ids = [call["id"] for call in second_context[2].get("tool_calls", [])]
    assert call_ids == ["call_order_a", "call_order_b"]
    assert [message["tool_call_id"] for message in second_context[3:]] == call_ids

    # The provider-only block is never persisted in the transcript.
    entries = client.get(f"/api/v1/agent/conversations/{conversation['id']}/entries").json()[
        "entries"
    ]
    assert body["answer"] == "Both answers are ready."
    # The frozen system prompt explains the block, but no rendered block is stored.
    assert 'tool_result_text_max_chars="' not in json.dumps(entries)


def test_agent_status_is_last_in_the_exact_request_order(
    client: TestClient,
    settings: Settings,
) -> None:
    """The estimate and the provider request share one ordered message list."""
    fake = FakeChatGenerator(
        [
            tool_call_result(
                "calculate",
                {"expression": "1 + 1"},
                call_id="call_exact_order",
            ),
            text_result("The answer is 2."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Exact provider order"},
    ).json()
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Add one and one."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text

    assert len(fake.requests) == 2
    first = fake.requests[0]
    assert [message["role"] for message in first.messages] == [
        "system",
        "user",
        "system",
    ]
    assert first.messages[0]["content"].startswith("# Identity")
    assert "Add one and one." in first.messages[1]["content"]
    assert first.messages[-1]["content"].startswith("<agent_status")
    assert _context_messages(first) == first.messages[:-1]

    second = fake.requests[1]
    assert [message["role"] for message in second.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "system",
    ]
    assert second.messages[2]["tool_calls"][0]["id"] == "call_exact_order"
    assert second.messages[3]["tool_call_id"] == "call_exact_order"
    assert second.messages[-1]["content"].startswith("<agent_status")
    assert _context_messages(second) == second.messages[:-1]
    status_blocks = [
        message
        for message in second.messages
        if isinstance(message.get("content"), str)
        and message["content"].startswith("<agent_status")
    ]
    assert len(status_blocks) == 1

    # The rendered estimate is the estimate of exactly the request the provider
    # saw, including the trailing block that carries the estimate, while no
    # provider call has reported its size yet.
    assignment = client.get("/api/v1/model-assignments/me").json()
    model = assignment["effective_chat_model"] or settings.deepseek_model
    chars_per_token = chars_per_token_for(model)
    attributes = _agent_status_attributes(first)
    assert int(attributes["context_window_used_estimated_tokens"]) == (
        estimate_provider_context_tokens(
            ProviderContext(
                system_message=first.messages[0],
                tools=first.tools,
                messages=first.messages[1:],
                source_entry_ids=[],
                cache_prefix_hash="",
            ),
            strip_image_data=True,
            chars_per_token=chars_per_token,
        )
    )
    # After that call the measure starts from its reported input tokens and
    # adds only what joined since (this fake has no official counter, so the
    # reply and the tool result are estimated). Without an official counter it
    # is never below the whole-request estimate, which wins over this fake's
    # tiny reported usage. The floor counts the tools the request offers, so
    # the withheld web tools are not in it. The trailing block is added on top.
    reported = tool_call_result("calculate", {}).usage["prompt_tokens"]
    whole = estimate_provider_context_tokens(
        ProviderContext(
            system_message=second.messages[0],
            tools=second.tools,
            messages=second.messages[1:-1],
            source_entry_ids=[],
            cache_prefix_hash="",
        ),
        chars_per_token=chars_per_token,
    )
    baseline_plus_delta = reported + estimate_messages_tokens(
        second.messages[2:4], chars_per_token=chars_per_token
    )
    assert whole > baseline_plus_delta
    attributes = _agent_status_attributes(second)
    assert int(attributes["context_window_used_estimated_tokens"]) == (
        whole + estimate_messages_tokens([second.messages[-1]], chars_per_token=chars_per_token)
    )


def test_agent_status_estimate_uses_the_exact_provider_order(
    monkeypatch: Any,
) -> None:
    """The estimator is handed the same ordered list ``_provider_messages`` sends."""
    context = ProviderContext(
        system_message={"role": "system", "content": "# Identity\nYou are Apsor Archive."},
        tools=[{"type": "function", "function": {"name": "calculate"}}],
        messages=[
            {"role": "user", "content": "first question"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call_1", "type": "function"}],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "tool output"},
        ],
        source_entry_ids=[1, 2, 3],
        cache_prefix_hash="hash",
    )
    block = render_agent_status(_agent_status_snapshot())
    captured: dict[str, ProviderContext] = {}
    original = agent_service_module.estimate_provider_context_tokens

    def recording(candidate: ProviderContext, **kwargs: Any) -> int:
        captured["context"] = candidate
        return original(candidate, **kwargs)

    monkeypatch.setattr(
        agent_service_module,
        "estimate_provider_context_tokens",
        recording,
    )
    _estimated_provider_request_tokens(context, block, chars_per_token=3.0)

    estimated = captured["context"]
    assert [estimated.system_message, *estimated.messages] == _provider_messages(
        context,
        block,
    )
    assert estimated.messages[-1] == {"role": "system", "content": block}
    assert estimated.tools == context.tools
    assert estimated.system_message == context.system_message


def test_agent_status_block_does_not_change_cache_prefix_hash(
    client: TestClient,
) -> None:
    """The persisted frozen-prefix hash never includes the trailing status block."""
    fake = FakeChatGenerator(
        [
            tool_call_result(
                "calculate",
                {"expression": "1 + 1"},
                call_id="call_hash_1",
            ),
            text_result("The answer is 2."),
        ]
    )
    client.app.state.agent_chat_generator = fake
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Status cache prefix"},
    ).json()
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Add one and one."},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()

    assistant_entries = [entry for entry in body["entries"] if entry["kind"] == "pi.assistant"]
    assert len(assistant_entries) == 2
    persisted_hashes = {entry["data"]["cache_prefix_hash"] for entry in assistant_entries}
    assert len(persisted_hashes) == 1
    persisted = persisted_hashes.pop()

    assert len(fake.requests) == 2
    for request in fake.requests:
        frozen_system = request.messages[0]
        status_block = request.messages[-1]
        assert status_block["content"].startswith("<agent_status")
        assert _prefix_hash(frozen_system, request.tools) == persisted
        # Folding the block into the prefix would change the hash, which proves
        # the persisted value describes the frozen prefix alone.
        folded_system = {
            "role": "system",
            "content": frozen_system["content"] + status_block["content"],
        }
        assert _prefix_hash(folded_system, request.tools) != persisted


def test_context_estimate_ignores_inline_image_data_urls() -> None:
    """The status-block estimate must not count a base64 chat image as context."""
    image_data_url = "data:image/png;base64," + "A" * 200_000
    context = ProviderContext(
        system_message={"role": "system", "content": "You are Apsor Archive."},
        tools=[],
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "What is in this image?"},
                    {
                        "type": "image_url",
                        "image_url": {"url": image_data_url},
                    },
                ],
            }
        ],
        source_entry_ids=[1],
        cache_prefix_hash="hash",
    )

    full_estimate = estimate_provider_context_tokens(context)
    stripped_estimate = estimate_provider_context_tokens(
        context,
        strip_image_data=True,
    )

    assert full_estimate > 50_000
    # The image is charged by area instead; this header is unreadable, so it
    # costs the fixed conservative amount.
    assert stripped_estimate < 500 + UNKNOWN_IMAGE_TOKENS
    assert stripped_estimate < full_estimate


def test_context_window_error_body_is_classified() -> None:
    """Only context-length provider bodies become recoverable compaction errors."""
    assert _is_context_window_error(
        b'{"error":{"message":"maximum context length is 1000000 tokens"}}'
    )
    assert not _is_context_window_error(b'{"error":{"message":"invalid api key"}}')


def test_agent_chat_sends_the_model_maximum(settings: Settings) -> None:
    """A chat call sends the catalog maximum, never a smaller archive budget."""
    cap = chat_output_cap("deepseek-flash")
    assert cap is not None and cap > 20_000
    client = DeepSeekClient(
        api_key="test-key",
        base_url="https://example.invalid",
        model=settings.deepseek_model,
        timeout_seconds=1.0,
        max_tokens=settings.deepseek_max_tokens,
        chat_max_tokens=cap,
        temperature=0.0,
    )

    assert not hasattr(settings, "deepseek_chat_max_tokens")
    assert settings.deepseek_max_tokens == 1800
    assert client.max_output_tokens == cap
    assert client._base_payload(None, chat=True)["max_tokens"] == cap
    assert client._base_payload(None)["max_tokens"] == 1800


def test_agent_chat_output_budget_can_be_disabled(settings: Settings) -> None:
    """A zero chat cap omits max_tokens so the provider decides the limit."""
    client = DeepSeekClient(
        api_key="test-key",
        base_url="https://example.invalid",
        model=settings.deepseek_model,
        timeout_seconds=1.0,
        max_tokens=settings.deepseek_max_tokens,
        chat_max_tokens=0,
        temperature=0.0,
    )
    omitted = DeepSeekClient(
        api_key="test-key",
        base_url="https://example.invalid",
        model=settings.deepseek_model,
        timeout_seconds=1.0,
        max_tokens=settings.deepseek_max_tokens,
        temperature=0.0,
    )

    assert client.max_output_tokens == 0
    assert omitted.max_output_tokens == 0
    assert "max_tokens" not in client._base_payload(None, chat=True)
    assert "max_tokens" not in omitted._base_payload(None, chat=True)
    assert client._base_payload(None)["max_tokens"] == 1800


def test_web_fetch_footer_warns_about_an_empty_heading_section() -> None:
    result = WebFetchResponse(
        provider="tavily",
        url="https://example.com/article",
        content="## Career\n\n## Contact\n\nBody.",
        elapsed_ms=10,
        retrieved_at=datetime(2026, 10, 25, tzinfo=UTC),
    )

    footer = _web_fetch_footer(result)

    assert "End of extracted content." in footer
    assert "may have skipped that section" in footer
    assert "Do not treat it as empty" in footer


def test_present_resource_memory_carries_a_ui_only_excerpt(client: TestClient) -> None:
    """A presented memory gives the transcript a text preview the model never sees."""
    created = create_memory(
        client,
        "Grandma's   plum jam\nrecipe uses rock sugar and a pinch of salt.",
        "2024-06-01T00:00:00Z",
    )
    memory = created["memory"]
    assert isinstance(memory, dict)
    memory_id = int(memory["memory_id"])
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "present_resource",
                {"resource_type": "memory", "resource_id": memory_id},
                call_id="call_present_memory",
            ),
            text_result("Here is the recipe memory."),
        ]
    )
    conversation = client.post(
        "/api/v1/agent/conversations",
        json={"title": "Present memory"},
    ).json()
    response = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Show me the jam recipe."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    results = [
        entry
        for entry in response.json()["tool_results"]
        if entry["data"]["tool"] == "present_resource"
    ]
    assert len(results) == 1
    resource = results[0]["data"]["resource"]
    assert resource["resource_type"] == "memory"
    # The card names whose memory it shows, so the preview reads the right pool.
    assert resource["subject"] == "user"
    assert resource["excerpt"] == "Grandma's plum jam recipe uses rock sugar and a pinch of salt."
    assert "excerpt" not in json.dumps(results[0]["model"])
