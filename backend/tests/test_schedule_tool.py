"""The agent's manage_schedule tool (archive-tools-v45) through full fake turns.

The tool reuses the Schedules API's service and validation; a new schedule
takes the person's browser zone from the turn; the model can never grant the
Google auto-approvals (only the person's approval of a request can); a run a
schedule started may only list and read. Every model call is the fake chat generator.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.infrastructure.cache.agent_run_bus import InMemoryRunEventBus
from app.module.agent.domain.schedule_domain import MAX_SCHEDULES_PER_ACCOUNT, SCHEDULE_GRANTS
from app.module.agent.domain.tool_catalog import SCHEDULE_TOOL_NAME, TOOL_SPECS, tool_definitions
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import UserClient
from tests.test_agent_schedules import _due, _entries, _execute, _fire, _generator, _row, bus
from tests.test_google_agent_tools import connect

__all__ = ["bus"]

SCHEDULES = "/api/v1/agent/schedules"
CONVERSATIONS = "/api/v1/agent/conversations"
APPROVALS = "/api/v1/agent/approvals"

CREATE: dict[str, Any] = {
    "action": "create",
    "title": "AI news",
    "content": "Collect today's English news about AI, Python, and TypeScript.",
    "recurrence": "daily",
    "time_of_day": "15:00",
}


def _turn(
    client: TestClient,
    calls: list[dict[str, Any]],
    *,
    zone: str | None = "Europe/Berlin",
    conversation_id: int | None = None,
) -> dict[str, Any]:
    scripted = [
        tool_call_result(SCHEDULE_TOOL_NAME, arguments, call_id=f"s{index}")
        for index, arguments in enumerate(calls)
    ]
    client.app.state.agent_chat_generator = FakeChatGenerator(  # type: ignore[attr-defined]
        [*scripted, text_result("Done.")]
    )
    if conversation_id is None:
        conversation_id = client.post(CONVERSATIONS, json={"title": "Plans"}).json()["id"]
    payload: dict[str, Any] = {"content": "Please set this up."}
    if zone is not None:
        payload["client_timezone"] = zone
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json=payload,
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _results(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry["data"] for entry in body["entries"] if entry["kind"] == "pi.tool-result"]


def _text(body: dict[str, Any], index: int = 0) -> str:
    entries = [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]
    return str(entries[index]["model"][0]["content"])


def _schedules(client: TestClient) -> list[dict[str, Any]]:
    return list(client.get(SCHEDULES).json()["resources"])


def _resolve(
    client: TestClient, approval: dict[str, Any], action: str, body: dict[str, Any] | None = None
) -> Any:
    return client.post(
        f"{APPROVALS}/{approval['id']}/{action}",
        json=body if body is not None else {},
        headers={"Accept": "application/json"},
    )


# -- the catalog ------------------------------------------------------------------------


def test_the_tool_never_offers_the_grants() -> None:
    [spec] = [spec for spec in TOOL_SPECS if spec.name == SCHEDULE_TOOL_NAME]
    properties = spec.parameters()["properties"]
    assert "allow_mail_calendar_writes" not in properties
    assert "auto_approve" not in properties and "grants" not in properties
    assert set(properties) == {
        "action",
        "schedule_id",
        "title",
        "content",
        "recurrence",
        "time_of_day",
        "run_date",
        "weekdays",
        "interval_minutes",
        "time_zone",
        "enabled",
        "request_mail_calendar_writes",
    }
    assert spec.parameters()["required"] == ["action"]
    assert not spec.requires_confirmation and spec.summary
    assert "error" not in spec.description.lower()
    assert any(
        item["function"]["name"] == SCHEDULE_TOOL_NAME for item in tool_definitions(companion=False)
    )


def test_a_model_supplied_grant_is_refused(client: TestClient) -> None:
    body = _turn(client, [{**CREATE, "auto_approve": list(SCHEDULE_GRANTS)}])
    [result] = _results(body)
    assert result["status"] == "error" and result["error_code"] == "invalid_tool_arguments"
    assert _schedules(client) == []


# -- create, list, update, delete -------------------------------------------------------


def test_create_list_update_and_delete(client: TestClient) -> None:
    body = _turn(client, [CREATE, {"action": "list"}])
    assert body["run"]["status"] == "completed" and body["pending_approvals"] == []
    created, listed = _results(body)
    assert created["status"] == "ok" and created["action"] == "create"
    [schedule] = _schedules(client)
    assert created["schedule_id"] == schedule["id"]
    assert schedule["time_zone"] == "Europe/Berlin" and schedule["auto_approve"] == []
    assert schedule["time_of_day"] == "15:00:00" and schedule["enabled"] is True
    shown = _text(body)
    assert f'id="{schedule["id"]}"' in shown and 'recurrence="every day at 15:00"' in shown
    assert 'time_zone="Europe/Berlin"' in shown and "T15:00:00+01:00" in shown
    assert f"/schedules/{schedule['id']}" in shown
    assert listed["count"] == 1 and listed["schedules"] == [schedule["id"]]
    assert 'count="1"' in _text(body, 1)

    sid = schedule["id"]
    body = _turn(
        client,
        [
            {
                "action": "update",
                "schedule_id": sid,
                "recurrence": "weekly",
                "time_of_day": "09:30",
                "weekdays": [5, 1],
            },
            {"action": "update", "schedule_id": sid, "enabled": False},
        ],
    )
    weekly, paused = _results(body)
    assert weekly["status"] == "ok" and paused["status"] == "ok"
    assert 'recurrence="every week on Monday, Friday at 09:30"' in _text(body)
    [schedule] = _schedules(client)
    assert schedule["weekdays"] == [1, 5] and schedule["enabled"] is False
    assert schedule["next_run_at"] is None and schedule["name"] == CREATE["title"]

    body = _turn(client, [{"action": "delete", "schedule_id": sid}])
    [deleted] = _results(body)
    assert deleted["status"] == "ok" and deleted["name"] == CREATE["title"]
    assert _schedules(client) == []


def test_list_clips_a_long_content_and_get_shows_it_whole(client: TestClient) -> None:
    content = "Step. " * 500 + "The last step."
    body = _turn(client, [{**CREATE, "content": content}])
    sid = _results(body)[0]["schedule_id"]
    body = _turn(client, [{"action": "list"}, {"action": "get", "schedule_id": sid}])
    listed, read = _results(body)
    assert listed["status"] == "ok" and read == {
        **read,
        "status": "ok",
        "action": "get",
        "schedule_id": sid,
    }
    clipped, whole = _text(body), _text(body, 1)
    assert "<truncated" in clipped and f'original_chars="{len(content)}"' in clipped
    assert "The last step." not in clipped and "action get" in clipped
    assert "<schedule_read><schedule " in whole and "<truncated" not in whole
    assert "The last step.</schedule></schedule_read>" in whole
    assert f'id="{sid}"' in whole


def test_the_time_zone_comes_from_the_turn_then_the_server(client: TestClient) -> None:
    _turn(client, [CREATE], zone="America/New_York")
    _turn(client, [{**CREATE, "title": "Server zone"}], zone=None)
    _turn(client, [{**CREATE, "title": "Explicit", "time_zone": "Asia/Tokyo"}])
    zones = {item["name"]: item["time_zone"] for item in _schedules(client)}
    assert zones == {
        "AI news": "America/New_York",
        "Server zone": client.app.state.settings.timezone,  # type: ignore[attr-defined]
        "Explicit": "Asia/Tokyo",
    }


@pytest.mark.parametrize(
    ("arguments", "code", "says"),
    [
        ({**CREATE, "time_zone": "Mars/Base"}, "agent_schedule_invalid_error", "IANA"),
        (
            {**CREATE, "recurrence": "interval", "time_of_day": None, "interval_minutes": 4},
            "agent_schedule_invalid_error",
            "interval_minutes",
        ),
        (
            {**CREATE, "recurrence": "weekly"},
            "agent_schedule_invalid_error",
            "weekdays",
        ),
        ({**CREATE, "time_of_day": "3pm"}, "agent_schedule_invalid_error", "time_of_day"),
        ({**CREATE, "title": "x" * 121}, "invalid_tool_arguments", "title"),
        ({"action": "create", "title": "Only a title"}, "invalid_tool_arguments", "content"),
        ({"action": "list", "title": "x"}, "invalid_tool_arguments", "title"),
        ({"action": "update", "schedule_id": 1}, "invalid_tool_arguments", "at least one"),
        ({"action": "delete"}, "invalid_tool_arguments", "schedule_id"),
        ({**CREATE, "enabled": False}, "invalid_tool_arguments", "enabled"),
        ({"action": "delete", "schedule_id": 999999}, "agent_schedule_not_found_error", "999999"),
    ],
)
def test_invalid_calls_explain_themselves(
    client: TestClient, arguments: dict[str, Any], code: str, says: str
) -> None:
    arguments = {key: value for key, value in arguments.items() if value is not None}
    body = _turn(client, [arguments])
    [result] = _results(body)
    assert result["status"] == "error" and result["error_code"] == code, result
    assert says in result["detail"]
    assert _schedules(client) == []


def test_the_account_limit_is_the_apis(client: TestClient) -> None:
    for index in range(MAX_SCHEDULES_PER_ACCOUNT):
        response = client.post(
            SCHEDULES,
            json={
                "name": f"S{index}",
                "instruction": "Do it.",
                "recurrence": "daily",
                "time_of_day": "08:00",
                "time_zone": "UTC",
            },
        )
        assert response.status_code == 201
    [result] = _results(_turn(client, [CREATE]))
    assert result["error_code"] == "agent_schedule_limit_error"
    assert "50" in result["detail"]


def test_another_accounts_schedule_is_not_found(
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("tool.alice")
    bob = user_client_factory("tool.bob")
    _turn(alice.client, [CREATE])
    [mine] = _schedules(alice.client)
    body = _turn(
        bob.client,
        [
            {"action": "list"},
            {"action": "update", "schedule_id": mine["id"], "title": "Mine now"},
            {"action": "delete", "schedule_id": mine["id"]},
        ],
    )
    listed, updated, deleted = _results(body)
    assert listed["count"] == 0
    assert updated["error_code"] == deleted["error_code"] == "agent_schedule_not_found_error"
    assert _schedules(alice.client)[0]["name"] == CREATE["title"]


# -- a schedule's own run ---------------------------------------------------------------


def test_a_schedules_run_may_only_list(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    """Decided from the run row (origin = schedule), never from the arguments."""
    response = client.post(
        SCHEDULES,
        json={
            "name": "Self",
            "instruction": "Make more schedules.",
            "recurrence": "daily",
            "time_of_day": "08:00",
            "time_zone": "UTC",
        },
    )
    sid = response.json()["id"]
    calls = [
        {"action": "list"},
        {"action": "get", "schedule_id": sid},
        {**CREATE, "title": "Another"},
        {"action": "update", "schedule_id": sid, "title": "Changed"},
        {"action": "delete", "schedule_id": sid},
        {"action": "update", "schedule_id": sid, "request_mail_calendar_writes": True},
    ]
    _due(owner_engine, sid)
    _generator(
        client,
        [
            *[
                tool_call_result(SCHEDULE_TOOL_NAME, arguments, call_id=f"r{index}")
                for index, arguments in enumerate(calls)
            ],
            text_result("Listed."),
        ],
    )
    outcome = _fire(client)
    assert outcome.status == "fired"
    assert _execute(client)
    assert _row(owner_engine, "agent_run", outcome.run_id)["status"] == "completed"
    results = [
        entry["data"]
        for entry in _entries(client, outcome.conversation_id)
        if entry["kind"] == "pi.tool-result"
    ]
    assert results[0]["status"] == "ok" and results[0]["count"] == 1
    assert results[1]["status"] == "ok" and results[1]["action"] == "get"
    assert [item["error_code"] for item in results[2:]] == ["agent_schedule_run_write_error"] * 4
    assert "only list and read" in results[2]["detail"]
    [schedule] = _schedules(client)
    assert schedule["name"] == "Self" and schedule["auto_approve"] == []
    pending = client.get(f"{CONVERSATIONS}/{outcome.conversation_id}/approvals").json()
    assert pending["resources"] == []


# -- requesting the Google permissions --------------------------------------------------


def _requested(client: TestClient, **extra: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    body = _turn(client, [{**CREATE, "request_mail_calendar_writes": True, **extra}])
    assert body["run"]["status"] == "waiting", body
    [approval] = body["pending_approvals"]
    assert approval["tool_name"] == SCHEDULE_TOOL_NAME
    assert _schedules(client) == []
    return body, approval


def test_a_request_shows_the_whole_schedule_on_one_card(client: TestClient) -> None:
    _, approval = _requested(client)
    preview = approval["preview"]
    assert preview["kind"] == "schedule_request" and preview["action"] == "create"
    assert preview["requested_grants"] == list(SCHEDULE_GRANTS)
    shown = preview["schedule"]
    assert shown["name"] == CREATE["title"] and shown["instruction"] == CREATE["content"]
    assert shown["recurrence_text"] == "every day at 15:00"
    assert shown["time_zone"] == "Europe/Berlin" and shown["next_run_at"]
    assert preview["before"] is None


def test_approving_some_grants_applies_exactly_those(client: TestClient) -> None:
    _, approval = _requested(client)
    response = _resolve(client, approval, "approve", {"grants": ["gmail_trash", "gmail_send"]})
    assert response.status_code == 200, response.text
    [schedule] = _schedules(client)
    assert schedule["auto_approve"] == ["gmail_send", "gmail_trash"]
    assert schedule["time_zone"] == "Europe/Berlin"


def test_approving_with_none_ticked_applies_without_grants(client: TestClient) -> None:
    _, approval = _requested(client)
    assert _resolve(client, approval, "approve", {"grants": []}).status_code == 200
    [schedule] = _schedules(client)
    assert schedule["name"] == CREATE["title"] and schedule["auto_approve"] == []


def test_approving_without_a_choice_grants_what_was_asked(client: TestClient) -> None:
    _, approval = _requested(client)
    assert _resolve(client, approval, "approve").status_code == 200
    assert _schedules(client)[0]["auto_approve"] == list(SCHEDULE_GRANTS)


def test_rejecting_applies_nothing(client: TestClient) -> None:
    _, approval = _requested(client)
    response = _resolve(client, approval, "reject")
    assert response.status_code == 200
    assert _schedules(client) == []
    [result] = [
        entry["data"]
        for entry in response.json()["entries"]
        if entry["kind"] == "pi.tool-result" and entry["data"].get("tool") == SCHEDULE_TOOL_NAME
    ]
    assert result["error_code"] == "schedule_request_rejected"
    assert "without request_mail_calendar_writes" in result["detail"]


def test_grants_are_validated_by_the_server(client: TestClient) -> None:
    _, approval = _requested(client)
    bad = _resolve(client, approval, "approve", {"grants": ["gmail_delete_forever"]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_request"
    assert _schedules(client) == []
    # The approval is still pending: a valid choice resolves it.
    assert _resolve(client, approval, "approve", {"grants": ["calendar_create_event"]}).is_success
    assert _schedules(client)[0]["auto_approve"] == ["calendar_create_event"]


def test_grants_are_refused_for_any_other_approval(client: TestClient) -> None:
    connect(client)
    client.app.state.agent_chat_generator = FakeChatGenerator(  # type: ignore[attr-defined]
        [
            tool_call_result("gmail_trash", {"message_id": "m1"}, call_id="g1"),
            text_result("Trashed."),
        ]
    )
    conversation = client.post(CONVERSATIONS, json={"title": "Mail"}).json()
    body = client.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        json={"content": "Trash it."},
        headers={"Accept": "application/json"},
    ).json()
    [approval] = body["pending_approvals"]
    response = _resolve(client, approval, "approve", {"grants": ["gmail_send"]})
    assert response.status_code == 400 and response.json()["error"] == "invalid_request"
    # Still pending: nothing was claimed or run.
    pending = client.get(f"{CONVERSATIONS}/{conversation['id']}/approvals").json()
    assert [item["id"] for item in pending["resources"]] == [approval["id"]]


def test_an_update_request_shows_before_and_after(client: TestClient) -> None:
    _turn(client, [CREATE])
    [schedule] = _schedules(client)
    body = _turn(
        client,
        [
            {
                "action": "update",
                "schedule_id": schedule["id"],
                "time_of_day": "16:00",
                "request_mail_calendar_writes": True,
            }
        ],
    )
    [approval] = body["pending_approvals"]
    preview = approval["preview"]
    assert preview["action"] == "update" and preview["schedule_id"] == schedule["id"]
    assert preview["before"]["time_of_day"] == "15:00"
    assert preview["schedule"]["time_of_day"] == "16:00"
    assert _schedules(client)[0]["time_of_day"] == "15:00:00"  # nothing applied yet

    assert _resolve(client, approval, "approve", {"grants": ["gmail_send"]}).is_success
    [after] = _schedules(client)
    assert after["time_of_day"] == "16:00:00" and after["auto_approve"] == ["gmail_send"]


def test_false_clears_every_grant_at_once_without_a_card(client: TestClient) -> None:
    response = client.post(
        SCHEDULES,
        json={
            "name": "Mail",
            "instruction": "Tidy the inbox.",
            "recurrence": "daily",
            "time_of_day": "08:00",
            "time_zone": "UTC",
            "auto_approve": list(SCHEDULE_GRANTS),
        },
    )
    schedule = response.json()
    body = _turn(
        client,
        [
            {
                "action": "update",
                "schedule_id": schedule["id"],
                "request_mail_calendar_writes": False,
            }
        ],
    )
    assert body["pending_approvals"] == [] and body["run"]["status"] == "completed"
    assert _schedules(client)[0]["auto_approve"] == []


def test_the_agent_can_create_a_once_schedule(client: TestClient) -> None:
    run_date = (datetime.now(ZoneInfo("Europe/Berlin")) + timedelta(days=1)).date().isoformat()
    body = _turn(
        client,
        [{**CREATE, "recurrence": "once", "run_date": run_date, "time_of_day": "09:00"}],
    )
    [created] = _results(body)
    assert created["status"] == "ok"
    [schedule] = _schedules(client)
    assert schedule["recurrence"] == "once" and schedule["run_date"] == run_date
    assert f'recurrence="once, on {run_date} at 09:00"' in _text(body)

    past = (datetime.now(ZoneInfo("Europe/Berlin")) - timedelta(days=1)).date().isoformat()
    body = _turn(
        client,
        [{**CREATE, "recurrence": "once", "run_date": past, "time_of_day": "09:00"}],
    )
    [refused] = _results(body)
    assert refused["status"] == "error" and "already past" in _text(body)
