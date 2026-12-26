"""Per-conversation endpoint choice: validation, routing, schedules, and RLS.

Endpoints are real ``chat_provider_config`` rows written through the root
settings API (the offline probe accepts every save). Assignments, the schedule
slot, and the per-account grants are written straight into the database so
these tests do not depend on the model-assignment API. Every model call is a
scripted fake returned by a recording ``runtime.builder`` keyed by the
endpoint's model, so the test can tell which endpoint served a turn; the
``agent_chat_generator`` seam is never set because it bypasses assignments.
"""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.ai.user_models import ConversationRoute
from app.infrastructure.cache.agent_run_bus import InMemoryRunEventBus
from app.infrastructure.database.session import Database
from app.module.agent.dependencies import (
    build_headless_run_executor,
    build_schedule_dispatcher,
)
from app.module.agent.repository.conversation_route_repository import (
    approval_conversation_id,
    load_conversation_route,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import UserClient
from tests.test_agent_model_routing import RecordingBuilder

CONVERSATIONS = "/api/v1/agent/conversations"
SCHEDULES = "/api/v1/agent/schedules"

DAILY: dict[str, Any] = {
    "name": "Morning brief",
    "instruction": "Summarise new mail and today's events.",
    "recurrence": "daily",
    "time_of_day": "08:00",
    "time_zone": "Asia/Taipei",
}

PRIMARY = "primary-model"
AUX = "aux-model"
GRANTED = "granted-model"
OTHER = "other-model"
SCHEDULE = "schedule-model"
BACKUP = "backup-model"


# --- helpers ---------------------------------------------------------------------------------


def _endpoint(
    client: TestClient,
    label: str,
    model: str,
    *,
    provider: str = "deepseek",
    base_url: str = "https://api.deepseek.com",
) -> int:
    response = client.post(
        "/api/v1/settings/providers/chat",
        json={
            "provider": provider,
            "label": label,
            "model": model,
            "reasoning_effort": None,
            "base_url": base_url,
            "api_key": "sk-choice-key-1234",
            "activate": True,
        },
    )
    assert response.status_code == 200, response.text
    chat = next(group for group in response.json()["capabilities"] if group["capability"] == "chat")
    return int(next(item["id"] for item in chat["providers"] if item["label"] == label))


def _endpoints(client: TestClient) -> dict[str, int]:
    """Create one endpoint per role; ``granted`` speaks another provider."""
    return {
        "primary": _endpoint(client, "primary", PRIMARY),
        "aux": _endpoint(client, "aux", AUX),
        "granted": _endpoint(
            client,
            "granted",
            GRANTED,
            provider="openai-compatible",
            base_url="https://llm.example.com/v1",
        ),
        "other": _endpoint(client, "other", OTHER),
        "schedule": _endpoint(client, "schedule", SCHEDULE),
        "backup": _endpoint(client, "backup", BACKUP),
    }


def _assign(
    engine: Engine,
    user_id: int,
    *,
    primary: int | None,
    aux: int | None = None,
    backup: int | None = None,
    schedule: int | None = None,
    schedule_backup: int | None = None,
) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE app_user SET chat_provider_config_id = :primary, "
                "aux_provider_config_id = :aux, chat_backup_provider_config_id = :backup, "
                "aux_backup_provider_config_id = NULL, "
                "schedule_provider_config_id = :schedule, "
                "schedule_backup_provider_config_id = :schedule_backup WHERE id = :id"
            ),
            {
                "primary": primary,
                "aux": aux,
                "backup": backup,
                "schedule": schedule,
                "schedule_backup": schedule_backup,
                "id": user_id,
            },
        )


def _grant(engine: Engine, user_id: int, endpoint_id: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO account_chat_endpoint_grant (user_id, chat_provider_config_id) "
                "VALUES (:user_id, :endpoint_id)"
            ),
            {"user_id": user_id, "endpoint_id": endpoint_id},
        )


def _revoke(engine: Engine, user_id: int, endpoint_id: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM account_chat_endpoint_grant "
                "WHERE user_id = :user_id AND chat_provider_config_id = :endpoint_id"
            ),
            {"user_id": user_id, "endpoint_id": endpoint_id},
        )


def _builder(client: TestClient, generators: dict[str, FakeChatGenerator]) -> RecordingBuilder:
    builder = RecordingBuilder(generators)
    runtime = client.app.state.ai_runtime  # type: ignore[attr-defined]
    assert isinstance(runtime, AiRuntime)
    runtime.builder = builder
    return builder


def _new_conversation(client: TestClient, **payload: Any) -> dict[str, Any]:
    response = client.post(CONVERSATIONS, json={"title": "Choice", **payload})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _conversation(client: TestClient, conversation_id: int) -> dict[str, Any]:
    response = client.get(f"{CONVERSATIONS}/{conversation_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _choose(client: TestClient, conversation_id: int, endpoint_id: int | None) -> Any:
    return client.patch(
        f"{CONVERSATIONS}/{conversation_id}", json={"chat_endpoint_id": endpoint_id}
    )


def _send(client: TestClient, conversation_id: int, content: str = "Hello.") -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _not_selectable(response: Any) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "endpoint_not_selectable"


def _db(client: TestClient) -> Database:
    database = client.app.state.db  # type: ignore[attr-defined]
    assert isinstance(database, Database)
    return database


def _schedule_column(engine: Engine, schedule_id: int) -> Any:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT chat_provider_config_id FROM agent_schedule WHERE id = :id"),
            {"id": schedule_id},
        ).scalar_one()


def _due(engine: Engine, schedule_id: int) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_schedule SET next_run_at = now() - interval '1 second', "
                "retry_after = NULL WHERE id = :id"
            ),
            {"id": schedule_id},
        )


def _fire_and_run(client: TestClient, engine: Engine, schedule_id: int) -> Any:
    """Make the schedule due, fire it, and drain its headless run."""
    _due(engine, schedule_id)
    state = client.app.state  # type: ignore[attr-defined]
    outcome = client.portal.call(build_schedule_dispatcher(state).run_once)
    assert outcome.status == "fired", outcome
    assert client.portal.call(build_headless_run_executor(state).run_once)
    return outcome


def _run_status(engine: Engine, run_id: int) -> str:
    with engine.connect() as connection:
        return str(
            connection.execute(
                text("SELECT status FROM agent_run WHERE id = :id"), {"id": run_id}
            ).scalar_one()
        )


@pytest.fixture
def bus(client: TestClient) -> InMemoryRunEventBus:
    live = InMemoryRunEventBus()
    client.app.state.agent_run_bus = live  # type: ignore[attr-defined]
    return live


# --- choosing an endpoint --------------------------------------------------------------------


def test_patch_chooses_only_a_selectable_usable_endpoint(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    ids = _endpoints(client)
    inactive = _endpoint(client, "inactive", "inactive-model")
    _assign(
        owner_engine,
        root_account.user_id,
        primary=ids["primary"],
        aux=ids["aux"],
        schedule=ids["schedule"],
    )
    _grant(owner_engine, root_account.user_id, ids["granted"])
    _grant(owner_engine, root_account.user_id, inactive)
    deactivated = client.post(f"/api/v1/settings/providers/chat/{inactive}/deactivate")
    assert deactivated.status_code == 200, deactivated.text

    conversation = _new_conversation(client)
    conversation_id = int(conversation["id"])
    assert conversation["chat_endpoint_id"] is None
    assert conversation["model"] == PRIMARY

    chosen = _choose(client, conversation_id, ids["granted"])
    assert chosen.status_code == 200, chosen.text
    body = chosen.json()
    assert body["chat_endpoint_id"] == ids["granted"]
    assert (body["provider"], body["model"]) == ("openai-compatible", GRANTED)
    assert _conversation(client, conversation_id)["chat_endpoint_id"] == ids["granted"]

    # Not granted, granted but inactive, and missing endpoints are refused; the
    # earlier choice stays.
    _not_selectable(_choose(client, conversation_id, ids["other"]))
    _not_selectable(_choose(client, conversation_id, inactive))
    _not_selectable(_choose(client, conversation_id, 999_999))
    assert _conversation(client, conversation_id)["chat_endpoint_id"] == ids["granted"]

    # An endpoint on one of the account's slots needs no grant.
    slot = _choose(client, conversation_id, ids["schedule"])
    assert slot.status_code == 200, slot.text
    assert slot.json()["chat_endpoint_id"] == ids["schedule"]
    assert slot.json()["model"] == SCHEDULE

    # Omitting the field leaves the choice; null clears it.
    renamed = client.patch(f"{CONVERSATIONS}/{conversation_id}", json={"title": "Renamed"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["chat_endpoint_id"] == ids["schedule"]
    cleared = _choose(client, conversation_id, None)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["chat_endpoint_id"] is None


def test_create_accepts_a_selectable_endpoint_and_refuses_others(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _grant(owner_engine, root_account.user_id, ids["granted"])

    created = _new_conversation(client, chat_endpoint_id=ids["granted"])
    assert created["chat_endpoint_id"] == ids["granted"]
    assert (created["provider"], created["model"]) == ("openai-compatible", GRANTED)

    _not_selectable(client.post(CONVERSATIONS, json={"chat_endpoint_id": ids["other"]}))


def test_a_turn_runs_on_the_chosen_endpoint_until_the_grant_is_revoked(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _grant(owner_engine, root_account.user_id, ids["granted"])
    primary = FakeChatGenerator.from_texts("Primary answer.")
    granted = FakeChatGenerator.from_texts("Granted answer.")
    _builder(client, {PRIMARY: primary, GRANTED: granted})

    conversation_id = int(_new_conversation(client)["id"])
    assert _choose(client, conversation_id, ids["granted"]).status_code == 200

    first = _send(client, conversation_id)
    assert first["run"]["status"] == "completed"
    assert first["answer"] == "Granted answer."
    assert len(granted.requests) == 1 and primary.requests == []

    _revoke(owner_engine, root_account.user_id, ids["granted"])
    second = _send(client, conversation_id, "Again.")
    assert second["run"]["status"] == "completed"
    assert second["answer"] == "Primary answer."
    assert len(granted.requests) == 1 and len(primary.requests) == 1
    # The stored choice remains, but the labels follow the endpoint in use.
    detail = _conversation(client, conversation_id)
    assert detail["chat_endpoint_id"] == ids["granted"]
    assert (detail["provider"], detail["model"]) == ("deepseek", PRIMARY)


def test_a_chosen_endpoint_keeps_the_primary_backup(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    ids = _endpoints(client)
    _assign(
        owner_engine,
        root_account.user_id,
        primary=ids["primary"],
        aux=ids["aux"],
        backup=ids["backup"],
    )
    _grant(owner_engine, root_account.user_id, ids["granted"])
    primary = FakeChatGenerator.from_texts("Primary answer.")
    failing = FakeChatGenerator([])  # raises before any output: the chain fails over
    backup = FakeChatGenerator.from_texts("Backup answer.")
    _builder(client, {PRIMARY: primary, GRANTED: failing, BACKUP: backup})

    conversation_id = int(_new_conversation(client, chat_endpoint_id=ids["granted"])["id"])
    body = _send(client, conversation_id)
    assert body["run"]["status"] == "completed"
    assert body["answer"] == "Backup answer."
    assert len(failing.requests) == 1 and len(backup.requests) == 1
    assert primary.requests == []


def test_approval_resume_uses_the_conversation_endpoint(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _grant(owner_engine, root_account.user_id, ids["granted"])
    primary = FakeChatGenerator.from_texts("Primary answer.")
    granted = FakeChatGenerator(
        [
            tool_call_result(
                "save_memory",
                {"content": "The blue kettle.", "supersedes": [], "user_confirmed": True},
                call_id="call_memory",
            ),
            text_result("Saved on the granted endpoint."),
        ]
    )
    _builder(client, {PRIMARY: primary, GRANTED: granted})

    conversation_id = int(_new_conversation(client, chat_endpoint_id=ids["granted"])["id"])
    waiting = _send(client, conversation_id, "Remember the blue kettle.")
    assert waiting["run"]["status"] == "waiting"
    (approval,) = waiting["pending_approvals"]

    approved = client.post(
        f"/api/v1/agent/approvals/{approval['id']}/approve",
        headers={"Accept": "application/json"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["run"]["status"] == "completed"
    assert approved.json()["answer"] == "Saved on the granted endpoint."
    assert len(granted.requests) == 2
    assert primary.requests == []


def test_fork_keeps_the_choice(
    client: TestClient, root_account: UserClient, owner_engine: Engine
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _grant(owner_engine, root_account.user_id, ids["granted"])
    source = _new_conversation(client, chat_endpoint_id=ids["granted"])

    forked = client.post(f"{CONVERSATIONS}/{source['id']}/fork", json={"title": "Fork"})
    assert forked.status_code == 201, forked.text
    assert forked.json()["chat_endpoint_id"] == ids["granted"]


# --- schedules -------------------------------------------------------------------------------


def test_a_schedule_conversation_runs_on_the_schedule_slot(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
) -> None:
    ids = _endpoints(client)
    _assign(
        owner_engine,
        root_account.user_id,
        primary=ids["primary"],
        aux=ids["aux"],
        schedule=ids["schedule"],
    )
    primary = FakeChatGenerator.from_texts("Primary answer.")
    scheduled = FakeChatGenerator.from_texts("Scheduled answer.")
    _builder(client, {PRIMARY: primary, SCHEDULE: scheduled})

    schedule = client.post(SCHEDULES, json=DAILY)
    assert schedule.status_code == 201, schedule.text
    assert schedule.json()["chat_endpoint_id"] is None
    outcome = _fire_and_run(client, owner_engine, int(schedule.json()["id"]))

    assert _run_status(owner_engine, outcome.run_id) == "completed"
    assert len(scheduled.requests) == 1 and primary.requests == []
    detail = _conversation(client, outcome.conversation_id)
    assert detail["chat_endpoint_id"] is None
    assert detail["model"] == SCHEDULE


def test_a_schedule_conversation_without_a_schedule_slot_runs_on_the_primary(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    primary = FakeChatGenerator.from_texts("Primary answer.")
    _builder(client, {PRIMARY: primary})

    schedule = client.post(SCHEDULES, json=DAILY)
    assert schedule.status_code == 201, schedule.text
    outcome = _fire_and_run(client, owner_engine, int(schedule.json()["id"]))
    assert _run_status(owner_engine, outcome.run_id) == "completed"
    assert len(primary.requests) == 1


@pytest.mark.parametrize(
    ("schedule_slot", "backup_serves"),
    [(False, True), (True, False)],
    ids=["inherited-slot-inherits-backup", "explicit-slot-has-no-backup"],
)
def test_the_schedule_slot_inherits_the_primary_backup_only_while_inheriting(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
    schedule_slot: bool,
    backup_serves: bool,
) -> None:
    ids = _endpoints(client)
    _assign(
        owner_engine,
        root_account.user_id,
        primary=ids["primary"],
        aux=ids["aux"],
        backup=ids["backup"],
        schedule=ids["schedule"] if schedule_slot else None,
    )
    # Whichever endpoint the slot names fails before any output.
    backup = FakeChatGenerator.from_texts("Backup answer.")
    generators: dict[str, FakeChatGenerator] = {BACKUP: backup}
    generators[SCHEDULE if schedule_slot else PRIMARY] = FakeChatGenerator([])
    _builder(client, generators)

    schedule = client.post(SCHEDULES, json=DAILY)
    assert schedule.status_code == 201, schedule.text
    outcome = _fire_and_run(client, owner_engine, int(schedule.json()["id"]))
    status = _run_status(owner_engine, outcome.run_id)
    if backup_serves:
        assert status == "completed"
        assert len(backup.requests) == 1
    else:
        assert status == "failed"
        assert backup.requests == []


def test_schedule_endpoint_choice_is_validated_read_back_and_mirrored(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    bus: InMemoryRunEventBus,
) -> None:
    ids = _endpoints(client)
    _assign(
        owner_engine,
        root_account.user_id,
        primary=ids["primary"],
        aux=ids["aux"],
        schedule=ids["schedule"],
    )
    _grant(owner_engine, root_account.user_id, ids["granted"])
    primary = FakeChatGenerator.from_texts("Primary answer.")
    scheduled = FakeChatGenerator.from_texts("Scheduled answer.")
    granted = FakeChatGenerator.from_texts("Granted answer.")
    _builder(client, {PRIMARY: primary, SCHEDULE: scheduled, GRANTED: granted})

    _not_selectable(client.post(SCHEDULES, json={**DAILY, "chat_endpoint_id": ids["other"]}))
    created = client.post(SCHEDULES, json={**DAILY, "chat_endpoint_id": ids["granted"]})
    assert created.status_code == 201, created.text
    schedule_id = int(created.json()["id"])
    assert created.json()["chat_endpoint_id"] == ids["granted"]
    assert client.get(f"{SCHEDULES}/{schedule_id}").json()["chat_endpoint_id"] == ids["granted"]

    # The first firing creates the conversation with the schedule's choice.
    outcome = _fire_and_run(client, owner_engine, schedule_id)
    conversation_id = int(outcome.conversation_id)
    assert _run_status(owner_engine, outcome.run_id) == "completed"
    assert len(granted.requests) == 1 and scheduled.requests == []
    assert _conversation(client, conversation_id)["chat_endpoint_id"] == ids["granted"]

    # An invalid PATCH changes nothing; a valid one mirrors onto the conversation.
    refused = client.patch(f"{SCHEDULES}/{schedule_id}", json={"chat_endpoint_id": ids["other"]})
    _not_selectable(refused)
    assert _schedule_column(owner_engine, schedule_id) == ids["granted"]
    renamed = client.patch(f"{SCHEDULES}/{schedule_id}", json={"name": "Evening brief"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["chat_endpoint_id"] == ids["granted"]
    cleared = client.patch(f"{SCHEDULES}/{schedule_id}", json={"chat_endpoint_id": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["chat_endpoint_id"] is None
    assert _conversation(client, conversation_id)["chat_endpoint_id"] is None

    # Choosing in the schedule's conversation writes the schedule too, and the
    # next firing follows it.
    assert _choose(client, conversation_id, ids["granted"]).status_code == 200
    assert _schedule_column(owner_engine, schedule_id) == ids["granted"]
    assert client.get(f"{SCHEDULES}/{schedule_id}").json()["chat_endpoint_id"] == ids["granted"]
    granted.enqueue(text_result("Granted again."))
    second = _fire_and_run(client, owner_engine, schedule_id)
    assert second.conversation_id == conversation_id
    assert _run_status(owner_engine, second.run_id) == "completed"
    assert len(granted.requests) == 2 and scheduled.requests == []

    # Clearing it in the conversation returns both to the schedule slot.
    assert _choose(client, conversation_id, None).status_code == 200
    assert _schedule_column(owner_engine, schedule_id) is None
    third = _fire_and_run(client, owner_engine, schedule_id)
    assert _run_status(owner_engine, third.run_id) == "completed"
    assert len(scheduled.requests) == 1 and len(granted.requests) == 2


# --- the account boundary --------------------------------------------------------------------


def test_selectable_endpoints_are_per_account(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    # Endpoints exist before the member's app starts, so its runtime sees them.
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _grant(owner_engine, root_account.user_id, ids["granted"])
    mine = _new_conversation(client, chat_endpoint_id=ids["granted"])

    member = user_client_factory("choice.member")
    _assign(owner_engine, member.user_id, primary=ids["other"], aux=ids["aux"])
    theirs = _new_conversation(member.client)
    _not_selectable(_choose(member.client, int(theirs["id"]), ids["granted"]))
    _not_selectable(
        member.client.post(SCHEDULES, json={**DAILY, "chat_endpoint_id": ids["granted"]})
    )
    # Their own slot is selectable for them.
    assert _choose(member.client, int(theirs["id"]), ids["other"]).status_code == 200
    # Another account's conversation stays invisible.
    foreign = member.client.patch(
        f"{CONVERSATIONS}/{mine['id']}", json={"chat_endpoint_id": ids["other"]}
    )
    assert foreign.status_code == 404, foreign.text
    assert _conversation(client, int(mine["id"]))["chat_endpoint_id"] == ids["granted"]

    # The owner reads only their own grants under row-level security.
    async def member_grants() -> list[int]:
        async with _db(client).user_session(member.user_id, "user") as session:
            rows = await session.execute(
                text("SELECT chat_provider_config_id FROM account_chat_endpoint_grant")
            )
            return [int(row[0]) for row in rows]

    assert client.portal.call(member_grants) == []


def test_another_account_cannot_read_a_conversation_route(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _grant(owner_engine, root_account.user_id, ids["granted"])
    conversation_id = int(_new_conversation(client, chat_endpoint_id=ids["granted"])["id"])
    schedule = client.post(SCHEDULES, json={**DAILY, "chat_endpoint_id": ids["granted"]})
    assert schedule.status_code == 201, schedule.text
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_schedule SET conversation_id = :conversation WHERE id = :id"),
            {"conversation": conversation_id, "id": schedule.json()["id"]},
        )
    member = user_client_factory("route.member")
    database = _db(client)

    async def route(user_id: int, role: str, claimed_user: int) -> ConversationRoute:
        async with database.user_session(user_id, role) as session:
            return await load_conversation_route(
                session, user_id=claimed_user, conversation_id=conversation_id
            )

    owner_route = client.portal.call(route, root_account.user_id, "root", root_account.user_id)
    assert owner_route == ConversationRoute(endpoint_id=ids["granted"], scheduled=True)
    # Neither the member's own id nor the owner's id gets past RLS.
    assert client.portal.call(route, member.user_id, "user", member.user_id) == ConversationRoute()
    assert (
        client.portal.call(route, member.user_id, "user", root_account.user_id)
        == ConversationRoute()
    )


def test_another_account_cannot_resolve_an_approval_conversation(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    ids = _endpoints(client)
    _assign(owner_engine, root_account.user_id, primary=ids["primary"], aux=ids["aux"])
    _builder(
        client,
        {
            PRIMARY: FakeChatGenerator(
                [
                    tool_call_result(
                        "save_memory",
                        {"content": "A note.", "supersedes": [], "user_confirmed": True},
                    )
                ]
            )
        },
    )
    conversation_id = int(_new_conversation(client)["id"])
    (approval,) = _send(client, conversation_id, "Remember it.")["pending_approvals"]
    member = user_client_factory("approval.member")
    database = _db(client)

    async def lookup(user_id: int, role: str, claimed_user: int) -> int | None:
        async with database.user_session(user_id, role) as session:
            return await approval_conversation_id(
                session, user_id=claimed_user, approval_id=int(approval["id"])
            )

    assert (
        client.portal.call(lookup, root_account.user_id, "root", root_account.user_id)
        == conversation_id
    )
    assert client.portal.call(lookup, member.user_id, "user", member.user_id) is None
    assert client.portal.call(lookup, member.user_id, "user", root_account.user_id) is None
