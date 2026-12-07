"""read_timeline with day_range=1 lists the whole day, paged; longer ranges sample.

One day is every event in time order, none skipped: 60 per page, each with a
320-character excerpt, and ``next_page`` while more follow. ``page`` with scope
archive needs ``day_range=1``; a longer range keeps the five-anchor sample.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

from fastapi.testclient import TestClient

from app.module.agent.service.tool_registry import (
    DAY_TIMELINE_EXCERPT_CHARS,
    DAY_TIMELINE_PAGE_SIZE,
    TIMELINE_DAY_MORE_NOTE,
    TIMELINE_SAMPLED_NOTE,
    AgentToolRegistry,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.knowledge.schema.timeline_schema import (
    TimelineEventSchema,
    TimelineResponseSchema,
)
from tests.helpers import create_memory

DAY = datetime(2026, 3, 14, tzinfo=UTC)
CONVERSATIONS = "/api/v1/agent/conversations"


class _Timeline:
    """A day of ``count`` memories, each 1,000 characters, one minute apart.

    ``total`` is how many events the window holds (a sampled range lists fewer).
    """

    def __init__(self, count: int, *, total: int | None = None) -> None:
        self.count = count
        self.total = total
        self.calls: list[dict[str, Any]] = []

    async def get_timeline(self, **kwargs: Any) -> TimelineResponseSchema:
        self.calls.append(kwargs)
        events = [
            TimelineEventSchema(
                kind="memory",
                time=DAY + timedelta(minutes=number),
                content=f"{number:03d} " + "x" * 996,
                title=f"Memory {number}",
                memory_id=1_000 + number,
            )
            for number in range(self.count)
        ]
        return TimelineResponseSchema(
            range_start=DAY,
            range_end=DAY + timedelta(days=1, microseconds=-1),
            day_range=kwargs["day_range"],
            sampled=len(events),
            total=self.total if self.total is not None else len(events),
            skipped=(self.total or len(events)) - len(events),
            truncated=False,
            events=events,
            skips=[],
            density=[],
            mode="complete" if kwargs.get("complete") else "sparse",
        )


def _run(timeline: _Timeline, arguments: dict[str, Any]) -> Any:
    @asynccontextmanager
    async def scope() -> Any:
        yield SimpleNamespace(timeline_service=timeline)

    return asyncio.run(
        AgentToolRegistry(scope).execute(
            "read_timeline",
            {"year": 2026, "month": 3, "day": 14, **arguments},
            call_id="call-1",
            max_chars=200_000,
        )
    )


def test_one_day_is_listed_whole_in_pages() -> None:
    timeline = _Timeline(DAY_TIMELINE_PAGE_SIZE + 5)
    first = _run(timeline, {"day_range": 1})
    assert first.status == "ok", first.content
    assert timeline.calls[0]["complete"] is True
    root = ElementTree.fromstring(first.content)
    assert root.tag == "timeline"
    assert root.get("mode") == "complete"
    assert (root.get("page"), root.get("pages"), root.get("next_page")) == ("1", "2", "2")
    events = root.findall("event")
    assert len(events) == DAY_TIMELINE_PAGE_SIZE
    # Time order, none skipped, each excerpt at most 320 characters.
    assert [event.get("memory_id") for event in events[:2]] == ["1000", "1001"]
    assert all(len(event.text or "") == DAY_TIMELINE_EXCERPT_CHARS for event in events)
    assert all(event.find("truncated") is not None for event in events)

    second = _run(timeline, {"day_range": 1, "page": 2})
    assert second.data["page"] == 2 and second.data["next_page"] is None
    assert [event["memory_id"] for event in second.data["events"]] == [
        1_000 + number for number in range(DAY_TIMELINE_PAGE_SIZE, DAY_TIMELINE_PAGE_SIZE + 5)
    ]
    assert second.data["first_position"] == DAY_TIMELINE_PAGE_SIZE + 1


def test_a_longer_range_keeps_sampling_and_takes_no_page() -> None:
    timeline = _Timeline(3)
    week = _run(timeline, {"day_range": 7})
    assert week.status == "ok"
    assert timeline.calls[0]["complete"] is False
    assert week.data["mode"] == "sparse" and "page" not in week.data

    paged = _run(timeline, {"day_range": 7, "page": 2})
    assert paged.data["error_code"] == "invalid_tool_arguments"
    assert "day_range=1" in paged.data["detail"]


def _notes(content: str) -> list[str]:
    root = ElementTree.fromstring(content)
    return [note.text or "" for note in root.findall("timeline_note")]


def test_a_day_with_another_page_says_how_to_read_on() -> None:
    timeline = _Timeline(DAY_TIMELINE_PAGE_SIZE + 5)
    first = _run(timeline, {"day_range": 1})
    assert _notes(first.content) == [TIMELINE_DAY_MORE_NOTE]
    # The note is the element's last child, after every event.
    assert list(ElementTree.fromstring(first.content))[-1].tag == "timeline_note"
    last = _run(timeline, {"day_range": 1, "page": 2})
    assert _notes(last.content) == []
    # A day that fits on one page has nothing more to read.
    assert _notes(_run(_Timeline(3), {"day_range": 1}).content) == []


def test_a_range_that_skipped_events_says_it_is_sampled() -> None:
    sampled = _run(_Timeline(3, total=40), {"day_range": 7})
    assert sampled.status == "ok", sampled.content
    assert _notes(sampled.content) == [TIMELINE_SAMPLED_NOTE]
    whole = _run(_Timeline(3), {"day_range": 7})
    assert _notes(whole.content) == []


def test_the_whole_day_end_to_end(client: TestClient) -> None:
    for hour in (9, 12, 15):
        create_memory(client, f"Harbour log at {hour} o'clock.", f"2026-03-14T{hour:02d}:00:00Z")
    create_memory(client, "The day after.", "2026-03-15T09:00:00Z")
    client.app.state.agent_chat_generator = FakeChatGenerator(
        [
            tool_call_result(
                "read_timeline", {"year": 2026, "month": 3, "day": 14, "day_range": 1}
            ),
            text_result("Done."),
        ]
    )
    conversation = client.post(CONVERSATIONS, json={"title": "Day"}).json()
    response = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": "What happened that day?"},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    (result,) = [entry for entry in response.json()["entries"] if entry["kind"] == "pi.tool-result"]
    data = result["data"]
    assert data["mode"] == "complete" and data["pages"] == 1 and data["next_page"] is None
    contents = [event["content"] for event in data["events"]]
    assert len(contents) == 3 and all("Harbour log" in text for text in contents)
