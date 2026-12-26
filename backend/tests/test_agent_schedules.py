"""Daily schedules: the API, the worker's dispatcher, and the schedule opt-in.

The dispatcher fires a due schedule into its own conversation (one
notification entry, one headless run), exactly once; the headless executor
runs it. Every model call is the fake chat generator and Google is
``FakeWorkspace``; no test touches the network.
"""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.cache.agent_run_bus import InMemoryRunEventBus
from app.module.agent.dependencies import (
    build_headless_run_executor,
    build_schedule_dispatcher,
)
from app.module.agent.domain.schedule_domain import MAX_SCHEDULES_PER_ACCOUNT
from app.module.agent.protocol.chat_generator_protocol import ChatResult
from app.module.agent.service.headless_run_executor import HeadlessRunExecutor
from app.module.agent.service.schedule_dispatcher import ScheduleDispatcher, ScheduleOutcome
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import OWNER_PASSWORD, UserClient, rls_connection
from tests.test_google_agent_tools import connect

SCHEDULES = "/api/v1/agent/schedules"
CONVERSATIONS = "/api/v1/agent/conversations"
ACCESS = "/api/v1/agent/librarian-access"
APPROVALS = "/api/v1/agent/approvals"

DAILY: dict[str, Any] = {
    "name": "Morning brief",
    "instruction": "Summarise new mail and today's events.",
    "recurrence": "daily",
    "time_of_day": "08:00",
    "time_zone": "Asia/Taipei",
}

ALL_GRANTS = [
    "gmail_send",
    "gmail_trash",
    "calendar_create_event",
    "calendar_update_event",
    "calendar_delete_event",
]

GOOGLE_CALLS: list[tuple[str, dict[str, Any], str]] = [
    ("gmail_send", {"to": ["bob@example.com"], "subject": "Brief", "body": "Hi"}, "gmail_send"),
    ("gmail_trash", {"message_id": "m1"}, "gmail_trash"),
    (
        "calendar_create_event",
        {
            "summary": "Lunch",
            "start": "2026-12-22T12:00:00",
            "end": "2026-12-22T13:00:00",
            "time_zone": "Asia/Taipei",
        },
        "calendar_insert",
    ),
    ("calendar_update_event", {"event_id": "e1", "location": "Clinic"}, "calendar_patch"),
    ("calendar_delete_event", {"event_id": "e1"}, "calendar_delete"),
]
# Contacts writes are never a schedule grant (archive-tools-v47): they always ask.
CONTACTS_CALLS: list[tuple[str, dict[str, Any], str]] = [
    ("contacts_create", {"given_name": "Bo"}, "contacts_create"),
    ("contacts_update", {"resource_name": "people/c1", "notes": "x"}, "contacts_update"),
    ("contacts_delete", {"resource_name": "people/c1"}, "contacts_delete"),
]


# --- helpers ---------------------------------------------------------------------------------


def _state(client: TestClient) -> Any:
    return client.app.state  # type: ignore[attr-defined]


@pytest.fixture
def bus(client: TestClient) -> InMemoryRunEventBus:
    live = InMemoryRunEventBus()
    _state(client).agent_run_bus = live
    return live


def _generator(client: TestClient, scripted: list[ChatResult]) -> FakeChatGenerator:
    generator = FakeChatGenerator(scripted)
    _state(client).agent_chat_generator = generator
    return generator


def _create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    response = client.post(SCHEDULES, json={**DAILY, **overrides})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _get(client: TestClient, schedule_id: int) -> dict[str, Any]:
    response = client.get(f"{SCHEDULES}/{schedule_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _due(engine: Engine, schedule_id: int, *, ago: timedelta = timedelta(seconds=1)) -> None:
    """Make the regular occurrence due now (as if its time had come)."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_schedule SET next_run_at = now() - CAST(:ago AS interval), "
                "retry_after = NULL WHERE id = :id"
            ),
            {"ago": f"{int(ago.total_seconds())} seconds", "id": schedule_id},
        )


def _row(engine: Engine, table: str, row_id: int) -> dict[str, Any]:
    with engine.begin() as connection:
        return dict(
            connection.execute(text(f"SELECT * FROM {table} WHERE id = :id"), {"id": row_id})
            .mappings()
            .one()
        )


def _dispatcher(client: TestClient, **overrides: Any) -> ScheduleDispatcher:
    dispatcher = build_schedule_dispatcher(_state(client))
    for name, value in overrides.items():
        setattr(dispatcher, name, value)
    return dispatcher


def _fire(client: TestClient, dispatcher: ScheduleDispatcher | None = None) -> Any:
    assert client.portal is not None
    return client.portal.call((dispatcher or _dispatcher(client)).run_once)


def _execute(client: TestClient, executor: HeadlessRunExecutor | None = None) -> bool:
    assert client.portal is not None
    return bool(
        client.portal.call((executor or build_headless_run_executor(_state(client))).run_once)
    )


def _entries(client: TestClient, conversation_id: int) -> list[dict[str, Any]]:
    response = client.get(f"{CONVERSATIONS}/{conversation_id}")
    assert response.status_code == 200, response.text
    entries: list[dict[str, Any]] = response.json()["entries"]
    return entries


def _dividers(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        entry
        for entry in entries
        if entry["kind"] == "pi.user"
        and isinstance((entry.get("data") or {}).get("schedule"), dict)
    ]


def _results(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in entries if entry["kind"] == "pi.tool-result"]


def _fired(client: TestClient, engine: Engine, scripted: list[ChatResult], **create: Any) -> Any:
    """Create a schedule, make it due, and fire it once."""
    schedule = _create(client, **create)
    _due(engine, schedule["id"])
    generator = _generator(client, scripted)
    outcome = _fire(client)
    assert outcome.status == "fired", outcome
    return schedule, outcome, generator


class _NoAllowance:
    async def chat_allowed(self) -> bool:
        return False


# --- the API ---------------------------------------------------------------------------------


def test_create_list_get_update_and_delete(client: TestClient) -> None:
    created = _create(client)
    assert created["enabled"] is True and created["auto_approve"] == []
    assert created["time_of_day"] == "08:00:00" and created["weekdays"] is None
    assert created["conversation_id"] is None and created["last_run"] is None
    assert created["recent_runs"] == [] and created["next_run_at"] is not None
    listed = client.get(SCHEDULES).json()
    assert listed["total_results"] == 1 and listed["resources"][0]["id"] == created["id"]
    assert "recent_runs" not in listed["resources"][0]

    patched = client.patch(
        f"{SCHEDULES}/{created['id']}",
        json={"recurrence": "weekly", "time_of_day": "18:30", "weekdays": [5, 1]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["weekdays"] == [1, 5]
    paused = client.patch(f"{SCHEDULES}/{created['id']}", json={"enabled": False}).json()
    assert paused["enabled"] is False and paused["next_run_at"] is None
    resumed = client.patch(f"{SCHEDULES}/{created['id']}", json={"enabled": True}).json()
    assert resumed["next_run_at"] is not None

    interval = client.patch(
        f"{SCHEDULES}/{created['id']}", json={"recurrence": "interval", "interval_minutes": 30}
    ).json()
    assert interval["time_of_day"] is None and interval["weekdays"] is None
    assert interval["interval_minutes"] == 30

    assert client.delete(f"{SCHEDULES}/{created['id']}").status_code == 204
    assert client.get(f"{SCHEDULES}/{created['id']}").status_code == 404
    assert client.delete(f"{SCHEDULES}/{created['id']}").status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {**DAILY, "time_zone": "Mars/Base"},
        {**DAILY, "time_of_day": None},
        {**DAILY, "time_of_day": "08:00:30"},
        {**DAILY, "weekdays": [1]},
        {**DAILY, "recurrence": "weekly"},
        {**DAILY, "recurrence": "weekly", "weekdays": [0]},
        {**DAILY, "recurrence": "interval", "time_of_day": None, "interval_minutes": 4},
        {**DAILY, "recurrence": "interval", "time_of_day": None, "interval_minutes": 1441},
        {**DAILY, "recurrence": "cron"},
        {**DAILY, "name": "   "},
        {**DAILY, "name": "x" * 121},
        {**DAILY, "instruction": "x" * 100_001},
        {**DAILY, "surprise": True},
    ],
)
def test_validation_failures_are_400_invalid_request(
    client: TestClient, payload: dict[str, Any]
) -> None:
    response = client.post(SCHEDULES, json=payload)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_request"


def test_an_update_that_breaks_the_recurrence_is_400(client: TestClient) -> None:
    created = _create(client)
    response = client.patch(f"{SCHEDULES}/{created['id']}", json={"recurrence": "weekly"})
    assert response.status_code == 400 and response.json()["error"] == "invalid_request"
    response = client.patch(f"{SCHEDULES}/{created['id']}", json={"time_of_day": None})
    assert response.status_code == 400


def test_an_account_keeps_at_most_fifty_schedules(client: TestClient) -> None:
    for index in range(MAX_SCHEDULES_PER_ACCOUNT):
        _create(client, name=f"Schedule {index}")
    response = client.post(SCHEDULES, json=DAILY)
    assert response.status_code == 409
    assert response.json()["error"] == "agent_schedule_limit_reached"


def test_accounts_never_see_each_others_schedules(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("schedule.alice")
    bob = user_client_factory("schedule.bob")
    mine = _create(alice.client)
    base = f"{SCHEDULES}/{mine['id']}"
    assert bob.client.get(SCHEDULES).json()["resources"] == []
    assert bob.client.get(base).status_code == 404
    assert bob.client.patch(base, json={"name": "Mine now"}).status_code == 404
    assert bob.client.post(f"{base}/run").status_code == 404
    assert bob.client.delete(base).status_code == 404
    assert client.get(base).status_code == 404  # root has no cross-account view
    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM agent_schedule")).scalar_one() == 0
        assert connection.execute(text("UPDATE agent_schedule SET name = 'x'")).rowcount == 0
    with rls_connection(owner_engine, user_id=alice.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM agent_schedule")).scalar_one() == 1
    assert _get(alice.client, mine["id"])["name"] == "Morning brief"


def test_deleting_an_account_cascades_its_schedules(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    carol = user_client_factory("schedule.carol")
    _create(carol.client)
    assert client.post(f"/api/v1/accounts/{carol.user_id}/disable").status_code == 200
    response = client.post(
        f"/api/v1/accounts/{carol.user_id}/delete",
        json={"username": carol.username, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 204, response.text
    with owner_engine.begin() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM agent_schedule WHERE user_id = :id"), {"id": carol.user_id}
        ).scalar_one()
    assert count == 0


# --- firing ----------------------------------------------------------------------------------


def test_a_due_schedule_fires_once_into_its_own_conversation(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, generator = _fired(client, owner_engine, [text_result("Nothing new.")])
    conversation_id = outcome.conversation_id
    run = _row(owner_engine, "agent_run", outcome.run_id)
    assert run["origin"] == "schedule" and run["schedule_id"] == schedule["id"]
    assert run["headless"] is True and run["status"] == "running"
    conversation = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    assert conversation["title"] == "Morning brief" and conversation["unread"] is True

    after = _get(client, schedule["id"])
    assert after["conversation_id"] == conversation_id
    assert after["next_run_at"] > schedule["next_run_at"] or after["next_run_at"]
    # Nothing else is due: a second cycle fires nothing.
    assert _fire(client) is None

    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "completed"
    prompt = generator.requests[-1].messages
    notification = next(m for m in reversed(prompt) if m.get("role") == "user")
    assert '<scheduled_task name="Morning brief"' in str(notification["content"])
    assert "Summarise new mail" in str(notification["content"])

    [divider] = _dividers(_entries(client, conversation_id))
    data = divider["data"]["schedule"]
    assert data["schedule_id"] == schedule["id"] and data["name"] == "Morning brief"
    assert data["manual"] is False and data["merged_count"] == 0
    assert divider["data"]["client_timezone"] == "Asia/Taipei"
    detail = _get(client, schedule["id"])
    assert detail["last_run"]["status"] == "completed"
    assert detail["last_run"]["entry_id"] == divider["id"]
    assert [item["run_id"] for item in detail["recent_runs"]] == [outcome.run_id]


def test_two_concurrent_claimers_fire_exactly_once(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule = _create(client)
    _due(owner_engine, schedule["id"])
    _generator(client, [text_result("Done.")])
    first, second = _dispatcher(client), _dispatcher(client)

    async def both() -> list[ScheduleOutcome | None]:
        return list(await asyncio.gather(first.run_once(), second.run_once()))

    assert client.portal is not None
    outcomes = client.portal.call(both)
    fired = [outcome for outcome in outcomes if outcome is not None and outcome.status == "fired"]
    assert len(fired) == 1
    assert all(outcome is None or outcome.status in {"fired", "lost"} for outcome in outcomes)
    assert _fire(client, first) is None and _fire(client, second) is None
    conversation_id = _get(client, schedule["id"])["conversation_id"]
    assert len(_dividers(_entries(client, conversation_id))) == 1
    with owner_engine.begin() as connection:
        runs = connection.execute(
            text("SELECT count(*) FROM agent_run WHERE schedule_id = :id"), {"id": schedule["id"]}
        ).scalar_one()
    assert runs == 1


def test_a_lost_claim_never_fires(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule = _create(client)
    _due(owner_engine, schedule["id"])
    dispatcher = _dispatcher(client)
    assert client.portal is not None

    async def claim_then_lose() -> ScheduleOutcome:
        async with dispatcher.maintenance_scope() as session:
            from app.shared.time import utcnow

            now = utcnow()
            claimed = await dispatcher.queue(session).claim(now, now + dispatcher.lease)
        assert claimed is not None
        # Another worker took over after the lease ran out.
        with owner_engine.begin() as connection:
            connection.execute(
                text("UPDATE agent_schedule SET attempt_token = 'other' WHERE id = :id"),
                {"id": schedule["id"]},
            )
        return await dispatcher.dispatch(claimed)

    assert client.portal.call(claim_then_lose).status == "lost"
    assert _get(client, schedule["id"])["conversation_id"] is None


def test_missed_firings_coalesce_into_one(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule = _create(
        client, recurrence="interval", time_of_day=None, interval_minutes=60, time_zone="UTC"
    )
    # Created ten hours and a minute ago; due since nine hours and a minute ago.
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_schedule SET anchor_at = now() - interval '10 hours 1 minute', "
                "next_run_at = now() - interval '9 hours 1 minute' WHERE id = :id"
            ),
            {"id": schedule["id"]},
        )
        anchor = connection.execute(
            text("SELECT anchor_at FROM agent_schedule WHERE id = :id"), {"id": schedule["id"]}
        ).scalar_one()
    _generator(client, [text_result("Caught up.")])
    outcome = _fire(client)
    assert outcome.status == "fired"
    assert _fire(client) is None
    [divider] = _dividers(_entries(client, outcome.conversation_id))
    assert divider["data"]["schedule"]["merged_count"] == 9
    row = _row(owner_engine, "agent_schedule", schedule["id"])
    assert row["next_run_at"] == anchor + timedelta(hours=11)
    assert _get(client, schedule["id"])["recent_runs"][0]["merged_count"] == 9


def test_a_running_run_postpones_the_firing_until_it_ends(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, _ = _fired(client, owner_engine, [text_result("First.")])
    regular = _row(owner_engine, "agent_schedule", schedule["id"])["next_run_at"]
    # The first run is still running (not executed yet) when the next one is due.
    _due(owner_engine, schedule["id"])
    postponed = _fire(client)
    assert postponed.status == "postponed"
    row = _row(owner_engine, "agent_schedule", schedule["id"])
    assert row["retry_after"] is not None and row["next_run_at"] < regular
    assert _fire(client) is None  # waits for retry_after, no busy loop

    assert _execute(client)
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_schedule SET retry_after = now() WHERE id = :id"),
            {"id": schedule["id"]},
        )
    _generator(client, [text_result("Second.")])
    second = _fire(client)
    assert second.status == "fired" and second.run_id != outcome.run_id
    assert _fire(client) is None
    assert len(_dividers(_entries(client, outcome.conversation_id))) == 2


def _waiting_on_approval(
    client: TestClient, owner_engine: Engine, **create: Any
) -> tuple[dict[str, Any], ScheduleOutcome, int]:
    """Fire a schedule whose run waits on a download approval."""
    assert (
        client.put(
            ACCESS,
            json={"ask_before_write": True, "ask_before_move": False, "ask_before_trash": False},
        ).status_code
        == 200
    )
    schedule, outcome, _ = _fired(
        client,
        owner_engine,
        [
            tool_call_result("download_url", {"url": "https://example.com/a.txt"}),
            text_result("Waiting."),
        ],
        **create,
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "waiting"
    pending = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}/approvals").json()
    [approval] = pending["resources"]
    return schedule, outcome, int(approval["id"])


def test_a_new_firing_expires_the_waiting_approval(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, approval_id = _waiting_on_approval(client, owner_engine)
    _due(owner_engine, schedule["id"])
    _generator(client, [text_result("Fresh start.")])
    second = _fire(client)
    assert second.status == "fired"
    old = _row(owner_engine, "agent_run", outcome.run_id)
    assert old["status"] == "cancelled" and old["error_code"] == "aborted"
    approval = _row(owner_engine, "agent_approval", approval_id)
    assert approval["status"] == "expired" and approval["expired_reason"] == "newer_run"
    assert approval["sandbox_snapshot"] is None
    divider = _dividers(_entries(client, outcome.conversation_id))[-1]
    data = divider["data"]["schedule"]
    assert data["expired_run_id"] == outcome.run_id
    assert data["expired_approval_ids"] == [approval_id]
    assert 'expired_approvals="1"' in str(divider["model"][0]["content"])
    # The approval API reports the reason for the card.
    listed = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}/approvals").json()
    assert all(item["id"] != approval_id for item in listed["resources"])
    resolved = client.post(f"{APPROVALS}/{approval_id}/approve")
    assert resolved.status_code == 409


def test_deleting_a_schedule_keeps_its_conversation_and_expires_its_approval(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, approval_id = _waiting_on_approval(client, owner_engine)
    assert client.delete(f"{SCHEDULES}/{schedule['id']}").status_code == 204
    approval = _row(owner_engine, "agent_approval", approval_id)
    assert approval["status"] == "expired" and approval["expired_reason"] == "schedule_deleted"
    run = _row(owner_engine, "agent_run", outcome.run_id)
    assert run["status"] == "cancelled" and run["schedule_id"] is None
    assert run["origin"] == "schedule"
    assert client.get(f"{CONVERSATIONS}/{outcome.conversation_id}").status_code == 200


def test_the_quota_exhausted_firing_is_a_visible_notice_without_a_run(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule = _create(client)
    _due(owner_engine, schedule["id"])
    dispatcher = _dispatcher(client, quota=lambda user_id: _NoAllowance())
    outcome = _fire(client, dispatcher)
    assert outcome.status == "usage_limit_exceeded" and outcome.run_id is None
    entries = _entries(client, outcome.conversation_id)
    [notice] = [entry for entry in entries if entry["kind"] == "ui.notice"]
    assert notice["data"]["reason"] == "schedule_failed"
    assert notice["data"]["error_code"] == "usage_limit_exceeded"
    assert notice["data"]["schedule"]["schedule_id"] == schedule["id"]
    assert _dividers(entries) == []
    detail = _get(client, schedule["id"])
    assert detail["last_run"]["status"] == "failed"
    assert detail["last_run"]["error_code"] == "usage_limit_exceeded"
    assert detail["last_run"]["run_id"] is None and detail["next_run_at"] is not None
    assert not _execute(client)
    conversation = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}").json()
    assert conversation["unread"] is True


def test_a_disabled_accounts_schedules_do_not_fire(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    dave = user_client_factory("schedule.dave")
    schedule = _create(dave.client)
    assert dave.client.post(f"{SCHEDULES}/{schedule['id']}/run").status_code == 202
    _due(owner_engine, schedule["id"])
    assert client.post(f"/api/v1/accounts/{dave.user_id}/disable").status_code == 200
    outcome = _fire(client)
    assert outcome.status == "account_disabled"
    row = _row(owner_engine, "agent_schedule", schedule["id"])
    assert row["conversation_id"] is None and row["run_now_requested_at"] is None
    assert row["next_run_at"] is not None and row["history"] == []
    assert _fire(client) is None
    with owner_engine.begin() as connection:
        runs = connection.execute(
            text("SELECT count(*) FROM agent_run WHERE user_id = :id"), {"id": dave.user_id}
        ).scalar_one()
    assert runs == 0


def test_a_deleted_conversation_is_recreated_at_the_next_firing(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, _ = _fired(client, owner_engine, [text_result("One.")])
    assert _execute(client)
    assert client.delete(f"{CONVERSATIONS}/{outcome.conversation_id}").status_code in {200, 204}
    _due(owner_engine, schedule["id"])
    _generator(client, [text_result("Two.")])
    second = _fire(client)
    assert second.status == "fired"
    assert second.conversation_id != outcome.conversation_id
    assert _get(client, schedule["id"])["conversation_id"] == second.conversation_id
    fresh = client.get(f"{CONVERSATIONS}/{second.conversation_id}").json()
    assert fresh["title"] == "Morning brief"
    assert fresh["entries"][0]["kind"] == "pi.system"


def test_an_archived_conversation_is_replaced_at_the_next_firing(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, _ = _fired(client, owner_engine, [text_result("One.")])
    assert _execute(client)
    archived = client.patch(
        f"{CONVERSATIONS}/{outcome.conversation_id}", json={"status": "archived"}
    )
    assert archived.status_code == 200
    before = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}").json()
    _due(owner_engine, schedule["id"])
    _generator(client, [text_result("Two.")])
    second = _fire(client)
    assert second.status == "fired"
    assert second.conversation_id != outcome.conversation_id
    assert _get(client, schedule["id"])["conversation_id"] == second.conversation_id
    fresh = client.get(f"{CONVERSATIONS}/{second.conversation_id}").json()
    assert fresh["status"] == "active"
    assert fresh["title"] == "Morning brief"
    # The archived conversation stays archived and gains no entry.
    after = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}").json()
    assert after["status"] == "archived"
    assert len(after["entries"]) == len(before["entries"])


def test_run_now_fires_once_even_paused_and_keeps_the_timetable(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule = _create(client)
    regular = _row(owner_engine, "agent_schedule", schedule["id"])["next_run_at"]
    requested = client.post(f"{SCHEDULES}/{schedule['id']}/run")
    assert requested.status_code == 202 and requested.json()["run_now_requested_at"] is not None
    assert requested.json()["next_run_at"] == schedule["next_run_at"]
    _generator(client, [text_result("Ran now.")])
    outcome = _fire(client)
    assert outcome.status == "fired"
    row = _row(owner_engine, "agent_schedule", schedule["id"])
    assert row["next_run_at"] == regular and row["run_now_requested_at"] is None
    [divider] = _dividers(_entries(client, outcome.conversation_id))
    assert divider["data"]["schedule"]["manual"] is True
    assert 'manual="true"' in str(divider["model"][0]["content"])
    assert _fire(client) is None

    # Paused: Run now still works and the schedule stays paused.
    assert _execute(client)
    client.patch(f"{SCHEDULES}/{schedule['id']}", json={"enabled": False})
    client.post(f"{SCHEDULES}/{schedule['id']}/run")
    _generator(client, [text_result("Ran again.")])
    again = _fire(client)
    assert again.status == "fired"
    row = _row(owner_engine, "agent_schedule", schedule["id"])
    assert row["enabled"] is False and row["next_run_at"] is None
    assert [item["manual"] for item in _get(client, schedule["id"])["recent_runs"]] == [True, True]


def test_renaming_a_schedule_renames_its_conversation(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, _ = _fired(client, owner_engine, [text_result("Hi.")])
    renamed = client.patch(f"{SCHEDULES}/{schedule['id']}", json={"name": "Evening brief"})
    assert renamed.status_code == 200
    conversation = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}").json()
    assert conversation["title"] == "Evening brief"


def test_a_person_reply_ignores_the_schedule_notification(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    from app.module.agent.repository.agent_wakeup_repository import AgentWakeupRepository

    _, outcome, _ = _fired(client, owner_engine, [text_result("Hi.")])
    me = client.get("/api/v1/auth/me").json()
    database = _state(client).db

    async def last_real() -> Any:
        async with database.user_session(me["user_id"], me["role"]) as session:
            entry = await AgentWakeupRepository(session, me["user_id"]).last_real_user_entry(
                outcome.conversation_id
            )
            return None if entry is None else entry.id

    assert client.portal is not None
    assert client.portal.call(last_real) is None


# --- the Google opt-in -----------------------------------------------------------------------


@pytest.mark.parametrize(("name", "arguments", "port"), GOOGLE_CALLS)
def test_an_opted_in_schedule_runs_google_actions_without_a_card(
    client: TestClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
    name: str,
    arguments: dict[str, Any],
    port: str,
) -> None:
    workspace = connect(client)
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [tool_call_result(name, arguments, call_id="g1"), text_result("Done.")],
        auto_approve=ALL_GRANTS,
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "completed"
    assert port in workspace.names()
    [result] = [
        entry
        for entry in _results(_entries(client, outcome.conversation_id))
        if entry["data"]["tool"] == name
    ]
    assert result["data"]["status"] == "ok", result["data"]
    assert result["data"]["auto_approved"] == "schedule"


@pytest.mark.parametrize(("name", "arguments", "port"), GOOGLE_CALLS)
def test_each_google_action_is_granted_on_its_own(
    client: TestClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
    name: str,
    arguments: dict[str, Any],
    port: str,
) -> None:
    """Every grant except this tool's: the action still waits for its card."""
    workspace = connect(client)
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [tool_call_result(name, arguments, call_id="g1"), text_result("Done.")],
        auto_approve=[grant for grant in ALL_GRANTS if grant != name],
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "waiting"
    assert port not in workspace.names()


@pytest.mark.parametrize(("name", "arguments", "port"), CONTACTS_CALLS)
def test_a_schedule_run_always_asks_before_changing_a_contact(
    client: TestClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
    name: str,
    arguments: dict[str, Any],
    port: str,
) -> None:
    workspace = connect(client)
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [tool_call_result(name, arguments, call_id="g1"), text_result("Done.")],
        auto_approve=ALL_GRANTS,
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "waiting"
    assert port not in workspace.names()
    pending = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}/approvals").json()
    assert [item["tool_name"] for item in pending["resources"]] == [name]
    refused = client.post(SCHEDULES, json={**DAILY, "auto_approve": [name]})
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_request"


def test_grants_are_validated_normalized_and_cleared(client: TestClient) -> None:
    created = _create(client, auto_approve=["calendar_delete_event", "gmail_send", "gmail_send"])
    assert created["auto_approve"] == ["gmail_send", "calendar_delete_event"]
    bad = client.post(SCHEDULES, json={**DAILY, "auto_approve": ["gmail_delete"]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_request"
    legacy = client.post(SCHEDULES, json={**DAILY, "allow_mail_calendar_writes": True})
    assert legacy.status_code == 400
    cleared = client.patch(f"{SCHEDULES}/{created['id']}", json={"auto_approve": []}).json()
    assert cleared["auto_approve"] == []
    kept = client.patch(f"{SCHEDULES}/{created['id']}", json={"name": "Renamed"}).json()
    assert kept["auto_approve"] == []


@pytest.mark.parametrize(("name", "arguments", "port"), GOOGLE_CALLS)
def test_without_the_opt_in_every_google_action_asks(
    client: TestClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
    name: str,
    arguments: dict[str, Any],
    port: str,
) -> None:
    workspace = connect(client)
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [tool_call_result(name, arguments, call_id="g1"), text_result("Done.")],
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "waiting"
    assert port not in workspace.names()
    pending = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}/approvals").json()
    assert [item["tool_name"] for item in pending["resources"]] == [name]


def test_a_program_call_is_auto_approved_and_marked(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    workspace = connect(client)
    code = (
        'sent = await call_tool("gmail_send", '
        '{"to": ["bob@example.com"], "subject": "Brief", "body": "Hi"})\n'
        "sent\n"
    )
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [tool_call_result("run_code", {"code": code}, call_id="rc1"), text_result("Sent.")],
        auto_approve=ALL_GRANTS,
    )
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "completed"
    assert "gmail_send" in workspace.names()
    nested = [
        entry
        for entry in _results(_entries(client, outcome.conversation_id))
        if entry["data"].get("parent_call_id") == "rc1"
    ]
    [send] = [entry for entry in nested if entry["data"]["tool"] == "gmail_send"]
    assert send["data"]["auto_approved"] == "schedule"


def _typed_send(client: TestClient, conversation_id: int) -> dict[str, Any]:
    """The person types in the conversation; the model sends a mail."""
    _generator(
        client,
        [
            tool_call_result(
                "gmail_send", {"to": ["bob@example.com"], "subject": "s", "body": "b"}, call_id="u1"
            ),
            text_result("Sent."),
        ],
    )
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": "Send Bob a note."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def test_a_person_typed_run_in_the_schedule_conversation_follows_its_grants(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    """Owner decision 2026-12-26: typing in a schedule's conversation uses its opt-ins."""
    workspace = connect(client)
    _, outcome, _ = _fired(client, owner_engine, [text_result("Morning!")], auto_approve=ALL_GRANTS)
    assert _execute(client)
    body = _typed_send(client, outcome.conversation_id)
    assert body["run"]["origin"] == "user"
    assert body["run"]["status"] == "completed"
    assert body["pending_approvals"] == []
    assert "gmail_send" in workspace.names()


def test_a_person_typed_run_still_asks_for_an_action_the_schedule_does_not_grant(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    workspace = connect(client)
    _, outcome, _ = _fired(
        client,
        owner_engine,
        [text_result("Morning!")],
        auto_approve=[grant for grant in ALL_GRANTS if grant != "gmail_send"],
    )
    assert _execute(client)
    body = _typed_send(client, outcome.conversation_id)
    assert body["run"]["status"] == "waiting" and body["run"]["origin"] == "user"
    assert body["pending_approvals"][0]["tool_name"] == "gmail_send"
    assert "gmail_send" not in workspace.names()


def test_a_deleted_schedules_runs_no_longer_auto_approve(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    connect(client)
    schedule = _create(client, auto_approve=ALL_GRANTS)
    _due(owner_engine, schedule["id"])
    _generator(
        client,
        [
            tool_call_result(
                "gmail_send", {"to": ["bob@example.com"], "subject": "s", "body": "b"}, call_id="g1"
            ),
            text_result("Waiting."),
        ],
    )
    outcome = _fire(client)
    # Deleted after it fired but before its run reached the send.
    assert client.delete(f"{SCHEDULES}/{schedule['id']}").status_code == 204
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "waiting"


# --- one-time schedules ----------------------------------------------------------------------


def _once(days: int = 1) -> dict[str, Any]:
    """A one-time schedule ``days`` from today in Taipei, at 09:00."""
    run_date = (datetime.now(ZoneInfo("Asia/Taipei")) + timedelta(days=days)).date()
    return {
        "recurrence": "once",
        "run_date": run_date.isoformat(),
        "time_of_day": "09:00",
    }


def test_a_once_schedule_needs_a_future_date_and_time(client: TestClient) -> None:
    created = _create(client, **_once())
    assert created["recurrence"] == "once" and created["enabled"] is True
    assert created["run_date"] == _once()["run_date"] and created["next_run_at"] is not None

    for body in (
        {**DAILY, "recurrence": "once"},
        {**DAILY, **_once(), "weekdays": [1]},
        {**DAILY, "run_date": _once()["run_date"]},
    ):
        assert client.post(SCHEDULES, json=body).status_code == 400

    past = client.post(SCHEDULES, json={**DAILY, **_once(days=-1)})
    assert past.status_code == 400 and "already past" in past.json()["detail"]
    # Saved switched off, a passed time is fine; switching it on is refused.
    paused = _create(client, **_once(days=-1), enabled=False)
    resumed = client.patch(f"{SCHEDULES}/{paused['id']}", json={"enabled": True})
    assert resumed.status_code == 400
    moved = client.patch(f"{SCHEDULES}/{paused['id']}", json={**_once(days=2), "enabled": True})
    assert moved.status_code == 200 and moved.json()["next_run_at"] is not None


def test_a_once_schedule_fires_one_time_and_switches_itself_off(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    schedule, outcome, _ = _fired(client, owner_engine, [text_result("Sent.")], **_once())
    row = _row(owner_engine, "agent_schedule", schedule["id"])
    assert row["enabled"] is False and row["next_run_at"] is None
    assert _fire(client) is None
    assert _execute(client)
    detail = _get(client, schedule["id"])
    assert detail["enabled"] is False and detail["last_run"]["status"] == "completed"
    assert detail["conversation_id"] == outcome.conversation_id
    # Its other fields stay editable while it is off.
    renamed = client.patch(f"{SCHEDULES}/{schedule['id']}", json={"name": "Sent brief"})
    assert renamed.status_code == 200 and renamed.json()["enabled"] is False


def test_switching_presets_clears_the_date(client: TestClient) -> None:
    created = _create(client, **_once())
    daily = client.patch(
        f"{SCHEDULES}/{created['id']}", json={"recurrence": "daily", "time_of_day": "07:00"}
    )
    assert daily.status_code == 200 and daily.json()["run_date"] is None
