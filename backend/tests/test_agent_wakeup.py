"""Agent wake-ups: finished downloads wake the agent in a headless run.

The producer is the ``url_download`` trigger, the dispatcher and the headless
executor are the worker's loops, and the attach endpoint is how a browser
watches a run it did not start. Every model call is the fake chat generator;
no test touches the network.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.infrastructure.cache.agent_run_bus import InMemoryRunEventBus
from app.module.agent.dependencies import (
    build_headless_agent_service,
    build_headless_run_executor,
    build_run_attach_service,
    build_wakeup_dispatcher,
)
from app.module.agent.protocol.chat_generator_protocol import ChatResult
from app.module.agent.service.agent_service import AgentService
from app.module.agent.service.headless_run_executor import HeadlessRunExecutor
from app.module.agent.service.wakeup_dispatcher import WakeupDispatcher
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import OWNER_PASSWORD, UserClient, rls_connection

CONVERSATIONS = "/api/v1/agent/conversations"
ACCESS = "/api/v1/agent/librarian-access"
APPROVALS = "/api/v1/agent/approvals"
DOWNLOADS = "/api/v1/url-downloads"


# --- fakes and helpers ---------------------------------------------------------------------


class GatedChatGenerator(FakeChatGenerator):
    """A fake provider that holds every call until the test opens the gate."""

    def __init__(self, results: list[ChatResult]) -> None:
        super().__init__(results)
        self.called = asyncio.Event()
        self.gate = asyncio.Event()

    async def complete_chat(self, *args: Any, **kwargs: Any) -> ChatResult:
        self.called.set()
        await self.gate.wait()
        return await super().complete_chat(*args, **kwargs)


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


def _ask_before_write(client: TestClient, value: bool) -> None:
    payload = {"ask_before_write": value, "ask_before_move": False, "ask_before_trash": False}
    assert client.put(ACCESS, json=payload).status_code == 200


def _conversation(client: TestClient) -> int:
    response = client.post(CONVERSATIONS, json={"title": "Downloads"})
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


def _message(client: TestClient, conversation_id: int, content: str) -> dict[str, Any]:
    response = client.post(
        f"{CONVERSATIONS}/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _download(url: str) -> ChatResult:
    return tool_call_result("download_url", {"url": url})


def _downloads(client: TestClient, conversation_id: int) -> list[dict[str, Any]]:
    listed = client.get(DOWNLOADS, params={"conversation_id": conversation_id})
    assert listed.status_code == 200, listed.text
    items: list[dict[str, Any]] = listed.json()["downloads"]
    return sorted(items, key=lambda item: int(item["id"]))


def _finish(engine: Engine, download_id: int, status: str = "ready") -> None:
    """Move a download to a terminal state the way the worker's UPDATE does."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE url_download SET status = CAST(:status AS varchar), finished_at = now(), "
                "bytes_done = 42, mime_type = 'text/plain', "
                "error_code = CASE WHEN CAST(:status AS varchar) = 'failed' "
                "THEN 'url_download_http_error' END "
                "WHERE id = :id"
            ),
            {"status": status, "id": download_id},
        )


def _wakeups(engine: Engine, **where: Any) -> list[dict[str, Any]]:
    clause = " AND ".join(f"{key} = :{key}" for key in where) or "true"
    with engine.begin() as connection:
        rows = connection.execute(
            text(f"SELECT * FROM agent_wakeup WHERE {clause} ORDER BY id"),
            where,
        ).mappings()
        return [dict(row) for row in rows]


def _run_row(engine: Engine, run_id: int) -> dict[str, Any]:
    with engine.begin() as connection:
        return dict(
            connection.execute(text("SELECT * FROM agent_run WHERE id = :id"), {"id": run_id})
            .mappings()
            .one()
        )


def _dispatcher(client: TestClient, **overrides: Any) -> WakeupDispatcher:
    dispatcher = build_wakeup_dispatcher(_state(client))
    for name, value in overrides.items():
        setattr(dispatcher, name, value)
    return dispatcher


def _executor(client: TestClient) -> HeadlessRunExecutor:
    return build_headless_run_executor(_state(client))


def _dispatch(client: TestClient, dispatcher: WakeupDispatcher) -> Any:
    assert client.portal is not None
    return client.portal.call(dispatcher.run_once)


def _execute(client: TestClient, executor: HeadlessRunExecutor) -> bool:
    assert client.portal is not None
    return bool(client.portal.call(executor.run_once))


def _entries(client: TestClient, conversation_id: int) -> list[dict[str, Any]]:
    response = client.get(f"{CONVERSATIONS}/{conversation_id}")
    assert response.status_code == 200, response.text
    entries: list[dict[str, Any]] = response.json()["entries"]
    return entries


def _wakeup_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        entry
        for entry in entries
        if entry["kind"] == "pi.user" and isinstance((entry.get("data") or {}).get("wakeup"), dict)
    ]


def _queued_turn(
    client: TestClient, scripted: list[ChatResult], content: str = "Save those."
) -> tuple[int, dict[str, Any], FakeChatGenerator]:
    _ask_before_write(client, False)
    generator = _generator(client, scripted)
    conversation_id = _conversation(client)
    body = _message(client, conversation_id, content)
    return conversation_id, body, generator


def _sse_events(lines: Iterator[str]) -> Iterator[tuple[str, dict[str, Any]]]:
    name: str | None = None
    for line in lines:
        if line.startswith("event: "):
            name = line.removeprefix("event: ").strip()
        elif line.startswith("data: ") and name is not None:
            yield name, json.loads(line.removeprefix("data: "))
            name = None


# --- the producer ----------------------------------------------------------------------------


def test_the_tool_asks_to_wake_and_a_finished_download_records_one_wakeup(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, body, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    result = next(entry for entry in body["entries"] if entry["kind"] == "pi.tool-result")
    assert "you are woken in this conversation" in str(result["model"])
    [download] = _downloads(client, conversation_id)
    run_id = body["run"]["id"]
    with owner_engine.begin() as connection:
        row = connection.execute(
            text("SELECT wake_agent, origin_run_id FROM url_download WHERE id = :id"),
            {"id": download["id"]},
        ).one()
    assert row.wake_agent is True and row.origin_run_id == run_id

    # Not terminal yet: nothing is recorded.
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE url_download SET status = 'ingesting' WHERE id = :id"),
            {"id": download["id"]},
        )
    assert _wakeups(owner_engine) == []

    _finish(owner_engine, download["id"])
    [wakeup] = _wakeups(owner_engine)
    assert wakeup["status"] == "pending" and wakeup["origin_run_id"] == run_id
    assert wakeup["conversation_id"] == conversation_id
    assert wakeup["wakeup_key"] == f"url_download:{download['id']}"
    assert wakeup["payload"]["status"] == "ready" and wakeup["payload"]["source"] == "download_url"


def test_wakeups_are_idempotent_per_download_and_per_delivery(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    # A second terminal transition (re-queue, finish again) must not add a row.
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE url_download SET status = 'queued' WHERE id = :id"),
            {"id": download["id"]},
        )
    _finish(owner_engine, download["id"])
    assert len(_wakeups(owner_engine)) == 1

    _generator(client, [text_result("Saved.")])
    dispatcher = _dispatcher(client)
    outcome = _dispatch(client, dispatcher)
    assert outcome.status == "delivered" and outcome.run_id is not None
    assert _dispatch(client, dispatcher) is None
    assert len(_wakeup_entries(_entries(client, conversation_id))) == 1


def test_a_download_wakes_only_after_its_ingest_finished(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    import httpx2

    from tests.test_url_download import _ingest, _run, _text_body, _worker

    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/notes.txt"), text_result("Queued.")]
    )
    worker = _worker(client, lambda request: _text_body(b"Notes from the web.\n" * 10))
    assert _run(client, worker)
    [download] = _downloads(client, conversation_id)
    assert download["status"] == "ingesting"
    assert _wakeups(owner_engine) == []
    _ingest(client, worker)
    [download] = _downloads(client, conversation_id)
    assert download["status"] == "ready"
    [wakeup] = _wakeups(owner_engine)
    assert wakeup["payload"]["file_id"] == download["file_id"]
    del httpx2


# --- the dispatcher --------------------------------------------------------------------------


def test_a_delivered_wakeup_runs_headless_and_streams_to_the_bus(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, body, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    generator = _generator(client, [text_result("The file is saved.")])

    outcome = _dispatch(client, _dispatcher(client))
    assert outcome.status == "delivered"
    run = _run_row(owner_engine, outcome.run_id)
    assert run["origin"] == "wakeup" and run["headless"] is True and run["status"] == "running"
    [wakeup] = _wakeups(owner_engine)
    assert wakeup["status"] == "delivered" and wakeup["delivered_run_id"] == outcome.run_id

    active = client.get(f"{CONVERSATIONS}/{conversation_id}/active-run")
    assert active.status_code == 200 and active.json()["run"]["id"] == outcome.run_id

    assert _execute(client, _executor(client))
    run = _run_row(owner_engine, outcome.run_id)
    assert run["status"] == "completed" and run["lease_expires_at"] is None
    # The model saw the notification as the newest user message.
    last = generator.requests[-1].messages
    notification = next(message for message in reversed(last) if message.get("role") == "user")
    assert "<background_work_finished>" in str(notification["content"])
    assert f'download_id="{download["id"]}"' in str(notification["content"])

    entries = _entries(client, conversation_id)
    [wakeup_entry] = _wakeup_entries(entries)
    data = wakeup_entry["data"]["wakeup"]
    assert data["origin_run_id"] == body["run"]["id"] and data["merged"] is False
    assert [item["status"] for item in data["results"]] == ["ready"]
    assert entries[-1]["kind"] == "pi.assistant"

    detail = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    assert detail["unread"] is True and detail["active_run"] is None
    seen = client.post(f"{CONVERSATIONS}/{conversation_id}/seen")
    assert seen.status_code == 200 and seen.json()["unread"] is False


def test_the_barrier_delivers_two_downloads_once(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client,
        [
            _download("https://example.com/a.txt"),
            _download("https://example.com/b.txt"),
            text_result("Queued both."),
        ],
    )
    first, second = _downloads(client, conversation_id)
    dispatcher = _dispatcher(client)
    _finish(owner_engine, first["id"])
    assert _dispatch(client, dispatcher).status == "waiting_barrier"
    [waiting] = _wakeups(owner_engine)
    assert waiting["status"] == "waiting_barrier"
    assert _dispatch(client, dispatcher) is None  # not due before the barrier opens

    _finish(owner_engine, second["id"], status="failed")
    _generator(client, [text_result("One saved, one failed.")])
    outcome = _dispatch(client, dispatcher)
    assert outcome.status == "delivered"
    assert {row["status"] for row in _wakeups(owner_engine)} == {"delivered"}
    [entry] = _wakeup_entries(_entries(client, conversation_id))
    statuses = sorted(item["status"] for item in entry["data"]["wakeup"]["results"])
    assert statuses == ["failed", "ready"]


def test_the_barrier_ttl_delivers_partial_results(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client,
        [
            _download("https://example.com/a.txt"),
            _download("https://example.com/slow.txt"),
            text_result("Queued both."),
        ],
    )
    first, slow = _downloads(client, conversation_id)
    _finish(owner_engine, first["id"])
    _generator(client, [text_result("One is still running.")])
    outcome = _dispatch(client, _dispatcher(client, barrier_ttl=timedelta(0)))
    assert outcome.status == "delivered"
    [entry] = _wakeup_entries(_entries(client, conversation_id))
    results = {item["download_id"]: item for item in entry["data"]["wakeup"]["results"]}
    assert results[first["id"]]["status"] == "ready"
    assert results[slow["id"]]["status"] == "timed_out"
    assert results[slow["id"]]["error_code"] == "wakeup_timed_out"


def test_an_active_run_delays_delivery(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, body, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    run_id = body["run"]["id"]
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_run SET status = 'waiting' WHERE id = :id"), {"id": run_id}
        )
    _finish(owner_engine, download["id"])
    dispatcher = _dispatcher(client)
    assert _dispatch(client, dispatcher).status == "postponed"
    [row] = _wakeups(owner_engine)
    assert row["status"] == "pending" and row["deliver_after"] > row["created_at"]
    assert _dispatch(client, dispatcher) is None
    assert _wakeup_entries(_entries(client, conversation_id)) == []

    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE agent_run SET status = 'completed' WHERE id = :id"), {"id": run_id}
        )
        connection.execute(text("UPDATE agent_wakeup SET deliver_after = now()"))
    _generator(client, [text_result("Saved.")])
    assert _dispatch(client, dispatcher).status == "delivered"


def test_a_message_in_between_makes_the_delivery_merged(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _generator(client, [text_result("Sure.")])
    _message(client, conversation_id, "Meanwhile, what time is it?")
    _finish(owner_engine, download["id"])
    generator = _generator(client, [text_result("Also, the file is ready.")])
    outcome = _dispatch(client, _dispatcher(client))
    assert outcome.status == "merged"
    assert _wakeups(owner_engine)[0]["status"] == "merged"
    assert _execute(client, _executor(client))
    entries = _entries(client, conversation_id)
    [entry] = _wakeup_entries(entries)
    assert entry["data"]["wakeup"]["merged"] is True
    # Append-only: the notification follows the person's later message.
    user_ids = [item["id"] for item in entries if item["kind"] == "pi.user"]
    assert user_ids[-1] == entry["id"]
    assert len(generator.requests) == 1


def test_the_chain_cap_appends_a_notice_without_a_model_call(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [first] = _downloads(client, conversation_id)
    _finish(owner_engine, first["id"])
    # The woken agent queues another download in its headless run.
    generator = _generator(
        client, [_download("https://example.com/b.txt"), text_result("Queued the next one.")]
    )
    dispatcher = _dispatcher(client, max_per_chain=1)
    outcome = _dispatch(client, dispatcher)
    assert outcome.status == "delivered"
    assert _execute(client, _executor(client))
    calls = len(generator.requests)
    _, second = _downloads(client, conversation_id)
    assert _run_row(owner_engine, outcome.run_id)["status"] == "completed"
    [row] = _wakeups(owner_engine, origin_run_id=outcome.run_id) or [None]
    assert row is None  # the second download has not finished yet

    _finish(owner_engine, second["id"])
    capped = _dispatch(client, dispatcher)
    assert capped.status == "capped" and capped.run_id is None
    assert len(generator.requests) == calls
    assert _executor(client) and not _execute(client, _executor(client))
    entries = _entries(client, conversation_id)
    notice = next(entry for entry in entries if entry["id"] == capped.entry_id)
    assert notice["kind"] == "ui.notice"
    assert notice["data"]["reason"] == "wakeup_capped"
    assert notice["data"]["max_per_chain"] == 1
    assert "<background_work_finished>" in str(notice["model"])
    assert {row["status"] for row in _wakeups(owner_engine, origin_run_id=outcome.run_id)} == {
        "capped"
    }


def test_a_deleted_conversation_cancels_its_wakeups(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    assert client.delete(f"{CONVERSATIONS}/{conversation_id}").status_code in {200, 204}
    _finish(owner_engine, download["id"])
    assert len(_wakeups(owner_engine)) == 1
    assert _dispatch(client, _dispatcher(client)).status == "canceled"
    [row] = _wakeups(owner_engine)
    assert row["status"] == "canceled" and row["reason"] == "conversation_unavailable"


def test_the_flag_off_records_no_wakeups(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    state = _state(client)
    state.settings = state.settings.model_copy(update={"agent_wakeup_enabled": False})
    conversation_id, body, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    assert _wakeups(owner_engine) == []
    result = next(entry for entry in body["entries"] if entry["kind"] == "pi.tool-result")
    assert "<download_note>" in str(result["model"])

    # Rows recorded while the flag was on are cancelled, never run.
    dispatcher = _dispatcher(client, enabled=False)
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE url_download SET wake_agent = true, status = 'queued' WHERE id = :id"),
            {"id": download["id"]},
        )
        connection.execute(
            text("UPDATE url_download SET origin_run_id = :run WHERE id = :id"),
            {"run": body["run"]["id"], "id": download["id"]},
        )
    _finish(owner_engine, download["id"])
    assert _dispatch(client, dispatcher).status == "canceled"
    assert _wakeups(owner_engine)[0]["status"] == "canceled"


# --- headless runs: attach, cancel, approvals ----------------------------------------------


def _delivered(
    client: TestClient, owner_engine: Engine, generator: FakeChatGenerator
) -> tuple[int, int]:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    _state(client).agent_chat_generator = generator
    outcome = _dispatch(client, _dispatcher(client))
    assert outcome.status == "delivered"
    return conversation_id, int(outcome.run_id)


def _pending(client: TestClient, conversation_id: int) -> list[dict[str, Any]]:
    response = client.get(f"{CONVERSATIONS}/{conversation_id}/approvals")
    assert response.status_code == 200, response.text
    resources: list[dict[str, Any]] = response.json()["resources"]
    return resources


def _account(client: TestClient) -> tuple[int, str]:
    me = client.get("/api/v1/auth/me").json()
    return int(me["user_id"]), str(me["role"])


async def _attach(
    client: TestClient,
    conversation_id: int,
    run_id: int,
    generator: GatedChatGenerator,
    executor: HeadlessRunExecutor,
    *,
    account: tuple[int, str],
    on_snapshot: Callable[[AgentService], Awaitable[None]],
) -> list[tuple[str, dict[str, Any]]]:
    """Run the executor and an attach stream side by side in the app's loop.

    The TestClient buffers a whole response, so a live stream is read from the
    attach service directly; the HTTP route is covered by the finished-run and
    error cases.
    """
    state = _state(client)
    service = await build_headless_agent_service(
        state, user_id=account[0], role=account[1], conversation_id=conversation_id
    )
    attach = build_run_attach_service(state, service)
    task = asyncio.create_task(executor.run_once())
    async with asyncio.timeout(20):
        await generator.called.wait()
        seen: list[tuple[str, dict[str, Any]]] = []
        async for event in attach.stream(conversation_id, run_id):
            seen.append((event.event, event.data))
            if event.event == "snapshot":
                await on_snapshot(service)
        assert await task is True
    return seen


def test_attach_streams_a_snapshot_then_live_events_to_the_end(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    generator = GatedChatGenerator([text_result("The file is saved and indexed.")])
    conversation_id, run_id = _delivered(client, owner_engine, generator)

    account = _account(client)

    async def release(service: AgentService) -> None:
        del service
        generator.gate.set()

    assert client.portal is not None
    seen = client.portal.call(
        lambda: _attach(
            client,
            conversation_id,
            run_id,
            generator,
            _executor(client),
            account=account,
            on_snapshot=release,
        )
    )
    names = [name for name, _ in seen]
    assert names[0] == "snapshot" and names[-1] == "run_end"
    snapshot = seen[0][1]
    assert snapshot["run"]["id"] == run_id and snapshot["live"] is True
    assert any(entry["data"].get("wakeup") for entry in snapshot["entries"])
    assert "message_delta" in names and "message_end" in names
    assert seen[-1][1] == {"run_id": run_id, "status": "completed"}

    # Over HTTP, a finished run attaches as a snapshot and an immediate end.
    url = f"{CONVERSATIONS}/{conversation_id}/runs/{run_id}/events"
    with client.stream("GET", url) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = list(_sse_events(response.iter_lines()))
    assert [name for name, _ in events] == ["snapshot", "run_end"]
    assert events[1][1]["status"] == "completed"


def test_attach_refuses_another_conversations_run_and_unknown_runs(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    generator = FakeChatGenerator([text_result("Done.")])
    conversation_id, run_id = _delivered(client, owner_engine, generator)
    other = _conversation(client)
    assert client.get(f"{CONVERSATIONS}/{other}/runs/{run_id}/events").status_code == 404
    assert client.get(f"{CONVERSATIONS}/{conversation_id}/runs/999999/events").status_code == 404


def test_attach_without_a_live_bus_sends_a_snapshot_and_live_unavailable(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    generator = FakeChatGenerator([text_result("Done.")])
    conversation_id, run_id = _delivered(client, owner_engine, generator)
    del _state(client).agent_run_bus
    with client.stream("GET", f"{CONVERSATIONS}/{conversation_id}/runs/{run_id}/events") as r:
        events = list(_sse_events(r.iter_lines()))
    assert [name for name, _ in events] == ["snapshot", "live_unavailable"]
    assert events[0][1]["live"] is False


def test_cancel_stops_a_headless_run(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    generator = GatedChatGenerator([text_result("Never said.")])
    conversation_id, run_id = _delivered(client, owner_engine, generator)
    executor = _executor(client)
    executor.heartbeat_seconds = 0.1

    account = _account(client)

    async def stop(service: AgentService) -> None:
        run = await service.cancel_run(conversation_id, run_id)
        assert run.id == run_id and run.status == "running"

    assert client.portal is not None
    seen = client.portal.call(
        lambda: _attach(
            client,
            conversation_id,
            run_id,
            generator,
            executor,
            account=account,
            on_snapshot=stop,
        )
    )
    assert seen[-1] == ("run_end", {"run_id": run_id, "status": "cancelled"})
    assert _run_row(owner_engine, run_id)["status"] == "cancelled"
    assert generator.requests == []
    # Idempotent once settled, and the HTTP route answers the same.
    again = client.post(f"{CONVERSATIONS}/{conversation_id}/runs/{run_id}/cancel")
    assert again.status_code == 200 and again.json()["status"] == "cancelled"


def test_a_headless_run_pauses_for_approval_and_the_person_resumes_it(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    _ask_before_write(client, True)
    _generator(
        client,
        [
            _download("https://example.com/next.txt"),
            text_result("Waiting for you."),
            text_result("The next one is queued."),
        ],
    )
    outcome = _dispatch(client, _dispatcher(client))
    assert _execute(client, _executor(client))
    run = _run_row(owner_engine, outcome.run_id)
    assert run["status"] == "waiting" and run["headless"] is True
    detail = client.get(f"{CONVERSATIONS}/{conversation_id}").json()
    assert detail["active_run"]["id"] == outcome.run_id
    [approval] = _pending(client, conversation_id)

    approved = client.post(
        f"{APPROVALS}/{approval['id']}/approve", headers={"Accept": "application/json"}
    )
    assert approved.status_code == 200, approved.text
    run = _run_row(owner_engine, outcome.run_id)
    assert run["status"] == "completed" and run["headless"] is False
    # The resumed run is request-bound: the executor never claims it again.
    assert not _execute(client, _executor(client))
    assert len(_downloads(client, conversation_id)) == 2


def test_cancel_of_a_waiting_run_expires_its_approvals(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    _ask_before_write(client, True)
    _generator(client, [_download("https://example.com/next.txt"), text_result("Waiting.")])
    outcome = _dispatch(client, _dispatcher(client))
    assert _execute(client, _executor(client))
    cancelled = client.post(f"{CONVERSATIONS}/{conversation_id}/runs/{outcome.run_id}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert _pending(client, conversation_id) == []


def test_a_lost_lease_fails_the_headless_run_as_interrupted(
    client: TestClient, owner_engine: Engine, bus: InMemoryRunEventBus
) -> None:
    generator = FakeChatGenerator([text_result("Never said.")])
    _, run_id = _delivered(client, owner_engine, generator)
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE agent_run SET attempt_token = 'gone', "
                "lease_expires_at = now() - interval '1 minute' WHERE id = :id"
            ),
            {"id": run_id},
        )
    assert client.portal is not None
    assert client.portal.call(_executor(client).recover_stale) == 1
    run = _run_row(owner_engine, run_id)
    assert run["status"] == "failed" and run["error_code"] == "interrupted"
    assert generator.requests == []


# --- ownership -------------------------------------------------------------------------------


def _member_wakeup(member: UserClient, owner_engine: Engine) -> int:
    client = member.client
    _state(client).agent_run_bus = InMemoryRunEventBus()
    conversation_id, _, _ = _queued_turn(
        client, [_download("https://example.com/a.txt"), text_result("Queued.")]
    )
    [download] = _downloads(client, conversation_id)
    _finish(owner_engine, download["id"])
    return conversation_id


def test_rls_keeps_other_accounts_out_of_wakeups(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("wakeup.alice")
    bob = user_client_factory("wakeup.bob")
    _member_wakeup(alice, owner_engine)
    with rls_connection(owner_engine, user_id=alice.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM agent_wakeup")).scalar_one() == 1
    with rls_connection(owner_engine, user_id=bob.user_id, role="user") as connection:
        assert connection.execute(text("SELECT count(*) FROM agent_wakeup")).scalar_one() == 0
        updated = connection.execute(text("UPDATE agent_wakeup SET status = 'canceled'"))
        assert updated.rowcount == 0
    root = client.get("/api/v1/auth/me").json()["user_id"]
    with rls_connection(owner_engine, user_id=root, role="root") as connection:
        assert connection.execute(text("SELECT count(*) FROM agent_wakeup")).scalar_one() == 0


def test_deleting_an_account_cascades_its_wakeups(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("wakeup.carol")
    _member_wakeup(alice, owner_engine)
    assert len(_wakeups(owner_engine, user_id=alice.user_id)) == 1
    assert client.post(f"/api/v1/accounts/{alice.user_id}/disable").status_code == 200
    response = client.post(
        f"/api/v1/accounts/{alice.user_id}/delete",
        json={"username": alice.username, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 204, response.text
    assert _wakeups(owner_engine, user_id=alice.user_id) == []


def test_another_account_cannot_attach_or_cancel(
    client: TestClient,
    owner_engine: Engine,
    user_client_factory: Callable[..., UserClient],
) -> None:
    alice = user_client_factory("wakeup.dave")
    eve = user_client_factory("wakeup.eve")
    conversation_id = _member_wakeup(alice, owner_engine)
    _state(alice.client).agent_chat_generator = FakeChatGenerator([text_result("Done.")])
    outcome = _dispatch(alice.client, _dispatcher(alice.client))
    run_id = outcome.run_id
    base = f"{CONVERSATIONS}/{conversation_id}"
    assert eve.client.get(f"{base}/runs/{run_id}/events").status_code == 404
    assert eve.client.post(f"{base}/runs/{run_id}/cancel").status_code == 404
    assert eve.client.get(f"{base}/active-run").status_code == 404
    assert _run_row(owner_engine, run_id)["status"] == "running"
