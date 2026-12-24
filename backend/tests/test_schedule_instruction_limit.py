"""The schedule instruction limit is a root setting stored in ``agent_config``.

``schedule_instruction_max_chars`` (default 10,000, 1,000 to 100,000) bounds a
new instruction and a changed one, on the Schedules API and through the
agent's ``manage_schedule`` tool alike. Lowering it never alters an existing
schedule: it keeps firing whole, and its other fields stay editable.
"""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.module.agent.domain.schedule_domain import (
    DEFAULT_INSTRUCTION_MAX_CHARS,
    INSTRUCTION_HARD_MAX_CHARS,
    MIN_INSTRUCTION_MAX_CHARS,
)
from app.module.agent.test.fake_chat_generator import text_result
from tests.conftest import UserClient
from tests.test_agent_schedules import DAILY, _due, _execute, _fire, _generator, bus
from tests.test_schedule_tool import CREATE, _results, _text, _turn

__all__ = ["bus"]

SETTINGS = "/api/v1/agent/settings"
SCHEDULES = "/api/v1/agent/schedules"
LIMITS = f"{SCHEDULES}/limits"
FIELD = "schedule_instruction_max_chars"


def _set_limit(client: TestClient, limit: int) -> dict[str, Any]:
    current = client.get(SETTINGS)
    assert current.status_code == 200, current.text
    stored = client.put(SETTINGS, json={**current.json()["config"], FIELD: limit})
    assert stored.status_code == 200, stored.text
    body: dict[str, Any] = stored.json()
    return body


def _create(client: TestClient, instruction: str) -> Any:
    return client.post(SCHEDULES, json={**DAILY, "instruction": instruction})


def test_the_migration_defaults_the_column_to_10000(owner_engine: Engine) -> None:
    with owner_engine.begin() as connection:
        connection.execute(text("INSERT INTO agent_config (id) VALUES (1)"))
        stored = connection.execute(text(f"SELECT {FIELD} FROM agent_config WHERE id = 1"))
        assert stored.scalar_one() == DEFAULT_INSTRUCTION_MAX_CHARS == 10_000


def test_the_database_keeps_only_the_hard_cap(client: TestClient, owner_engine: Engine) -> None:
    created = _create(client, "Short.")
    assert created.status_code == 201, created.text
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_schedule SET instruction = :text WHERE id = :id"),
            {"text": "x" * INSTRUCTION_HARD_MAX_CHARS, "id": created.json()["id"]},
        )
    with pytest.raises(IntegrityError, match="ck_agent_schedule_instruction_length"):
        with owner_engine.begin() as connection:
            connection.execute(
                text("UPDATE agent_schedule SET instruction = :text WHERE id = :id"),
                {"text": "x" * (INSTRUCTION_HARD_MAX_CHARS + 1), "id": created.json()["id"]},
            )


def test_root_reads_updates_and_validates_the_limit(client: TestClient) -> None:
    body = client.get(SETTINGS).json()
    assert body["defaults"][FIELD] == body["config"][FIELD] == 10_000
    assert client.get(LIMITS).json() == {"instruction_max_chars": 10_000}
    for invalid in (MIN_INSTRUCTION_MAX_CHARS - 1, INSTRUCTION_HARD_MAX_CHARS + 1, 0):
        refused = client.put(SETTINGS, json={**body["config"], FIELD: invalid})
        assert refused.status_code == 400, refused.text
        assert refused.json()["error"] == "invalid_request"
        assert FIELD in refused.json()["detail"]
    for edge in (MIN_INSTRUCTION_MAX_CHARS, INSTRUCTION_HARD_MAX_CHARS):
        assert _set_limit(client, edge)["config"][FIELD] == edge
        assert client.get(LIMITS).json() == {"instruction_max_chars": edge}
    reset = client.post(f"{SETTINGS}/reset")
    assert reset.status_code == 200 and reset.json()["config"][FIELD] == 10_000


def test_a_normal_account_reads_the_limit_but_cannot_change_it(
    client: TestClient, user_client_factory: Callable[..., UserClient]
) -> None:
    member = user_client_factory("schedule.limit.member")
    # No agent_config row yet: the read neither needs nor creates one.
    assert member.client.get(LIMITS).json() == {"instruction_max_chars": 10_000}
    _set_limit(client, 2_500)
    assert member.client.get(LIMITS).json() == {"instruction_max_chars": 2_500}
    assert member.client.get(SETTINGS).status_code == 403
    defaults = client.get(SETTINGS).json()["defaults"]
    assert member.client.put(SETTINGS, json={**defaults, FIELD: 50_000}).status_code == 403
    assert member.client.get(LIMITS).json() == {"instruction_max_chars": 2_500}


def test_create_and_update_follow_the_stored_limit(client: TestClient) -> None:
    assert _create(client, "x" * 10_000).status_code == 201
    refused = _create(client, "x" * 10_001)
    assert refused.status_code == 400, refused.text
    assert refused.json()["error"] == "invalid_request"
    assert "10,000" in refused.json()["detail"] and "10,001" in refused.json()["detail"]

    _set_limit(client, 20_000)
    created = _create(client, "y" * 20_000)
    assert created.status_code == 201, created.text
    base = f"{SCHEDULES}/{created.json()['id']}"
    too_long = client.patch(base, json={"instruction": "z" * 20_001})
    assert too_long.status_code == 400 and "20,000" in too_long.json()["detail"]
    assert client.get(base).json()["instruction"] == "y" * 20_000


def test_a_lowered_limit_keeps_an_existing_schedule_whole(
    client: TestClient, owner_engine: Engine, bus: Any
) -> None:
    instruction = "Step. " * 1_000 + "The last step."
    created = _create(client, instruction)
    assert created.status_code == 201, created.text
    schedule_id = created.json()["id"]
    base = f"{SCHEDULES}/{schedule_id}"
    _set_limit(client, 2_000)

    assert client.get(base).json()["instruction"] == instruction
    renamed = client.patch(base, json={"name": "Renamed", "time_of_day": "09:15"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["instruction"] == instruction
    # Sending the stored instruction back unchanged (a whole-form save) is not a change.
    same = client.patch(base, json={"instruction": instruction, "enabled": True})
    assert same.status_code == 200, same.text
    changed = client.patch(base, json={"instruction": instruction + " More."})
    assert changed.status_code == 400 and "2,000" in changed.json()["detail"]
    assert client.patch(base, json={"instruction": "Shorter now."}).status_code == 200
    assert client.patch(base, json={"instruction": instruction}).status_code == 400

    # Put the long text back directly and fire: the run gets the whole of it.
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_schedule SET instruction = :text WHERE id = :id"),
            {"text": instruction, "id": schedule_id},
        )
    _due(owner_engine, schedule_id)
    generator = _generator(client, [text_result("Done.")])
    outcome = _fire(client)
    assert outcome.status == "fired", outcome
    assert _execute(client)
    prompt = generator.requests[-1].messages
    notification = next(m for m in reversed(prompt) if m.get("role") == "user")
    assert instruction in str(notification["content"])


def test_the_tool_follows_the_stored_limit(client: TestClient) -> None:
    _set_limit(client, 1_000)
    body = _turn(client, [{**CREATE, "content": "x" * 1_001}, {"action": "list"}])
    refused, listed = _results(body)
    assert refused["status"] == "error", refused
    assert refused["error_code"] == "agent_schedule_invalid_error"
    assert "content" in refused["detail"] and "1,000" in refused["detail"]
    assert "instruction" not in refused["detail"]
    assert listed["status"] == "ok"
    assert 'content_limit="1000"' in _text(body, 1)
    assert client.get(SCHEDULES).json()["resources"] == []

    [created] = _results(_turn(client, [{**CREATE, "content": "x" * 1_000}]))
    assert created["status"] == "ok", created
    [update] = _results(
        _turn(
            client,
            [{"action": "update", "schedule_id": created["schedule_id"], "content": "y" * 1_001}],
        )
    )
    assert update["error_code"] == "agent_schedule_invalid_error" and "1,000" in update["detail"]


def test_the_tool_refuses_a_content_over_the_hard_cap_before_it_runs(client: TestClient) -> None:
    body = _turn(client, [{**CREATE, "content": "x" * (INSTRUCTION_HARD_MAX_CHARS + 1)}])
    [result] = _results(body)
    assert result["error_code"] == "invalid_tool_arguments" and "content" in result["detail"]
