"""Code mode: ``run_code`` in a real Monty sandbox.

The provider is offered exactly one tool. A program reaches every other tool
through ``search_tools``, ``get_tools``, and ``call_tool``; its calls run on
the same paths as direct calls and are stored as nested steps the provider
never sees. A call that needs approval pauses the program: its dump is stored
on the approval and restored in a fresh sandbox after the decision.

Monty is a local library (worker subprocesses, no network), so every test
runs offline against the real interpreter.
"""

import asyncio
import json
import time
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.infrastructure.sandbox.monty_sandbox import MontyCodeSandbox
from app.module.agent.domain.agent_domain import ToolOutcome
from app.module.agent.domain.run_code_domain import (
    CODE_MAX_CHARS,
    CodeLimits,
    HostDefer,
    HostError,
    HostValue,
    SandboxCall,
    code_argument,
    invalid_code_argument,
    render_result,
    run_code_definition,
    run_code_description,
)
from app.module.agent.domain.tool_search_domain import Unwrapped
from app.module.agent.protocol.chat_generator_protocol import ChatToolCall
from app.module.agent.protocol.code_sandbox_protocol import PreparedCall
from app.module.agent.service.code_mode import (
    CallPlan,
    CodeModeHost,
    CodeModePort,
    finish,
)
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from tests.conftest import UserClient
from tests.mcp_fake import FakeMcpServer

SERVERS = "/api/v1/mcp/servers"
URL = "https://mcp.example.com/mcp"
TOKEN = "s3cret-token-abcd"
LIMITS = CodeLimits(max_duration_seconds=2.0, max_memory_bytes=32 * 1024 * 1024)


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


class _Host:
    """A host whose calls sleep a little and report what they got."""

    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls: list[SandboxCall] = []
        self.active = 0
        self.peak = 0

    async def prepare(self, call: SandboxCall) -> PreparedCall:
        self.calls.append(call)
        if call.args and call.args[0] == "needs_approval":
            return HostDefer()
        if call.args and call.args[0] == "broken":
            return HostError("ValueError", "broken: arguments do not match")

        async def run() -> HostValue | HostError:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(self.delay)
            self.active -= 1
            return HostValue(f"{call.function}:{call.args[0] if call.args else ''}")

        return run


async def _sandboxed(code: str, host: _Host, limits: CodeLimits = LIMITS) -> Any:
    sandbox = MontyCodeSandbox(max_workers=2, max_duration_seconds=limits.max_duration_seconds)
    try:
        return await sandbox.run(code, host, limits)
    finally:
        await sandbox.close()


# -- the sandbox ----------------------------------------------------------------


def test_a_single_call_and_the_final_expression() -> None:
    host = _Host()
    outcome = _run(_sandboxed('text = await call_tool("read_file", {"file_id": 1})\ntext', host))
    assert outcome.status == "complete"
    assert outcome.has_result and outcome.result == "call_tool:read_file"
    assert outcome.output == ""
    assert [call.function for call in host.calls] == ["call_tool"]
    assert host.calls[0].args == ("read_file", {"file_id": 1})


def test_the_description_filter_example_runs() -> None:
    example = (
        "import re\n"
        'hits = [line for line in text.splitlines() if re.search(r"budget|\\d{4}-\\d{2}", line)]\n'
        "print(hits[:20])\n"
    )
    assert example in run_code_description(LIMITS)
    code = 'text = "plan\\nbudget\\nmet 2026-12-20\\nnotes"\n' + example
    outcome = _run(_sandboxed(code, _Host()))
    assert outcome.status == "complete"
    assert outcome.output == "['budget', 'met 2026-12-20']\n"


def test_gather_runs_independent_calls_together() -> None:
    host = _Host(delay=0.4)
    started = time.perf_counter()
    outcome = _run(
        _sandboxed(
            "import asyncio\n"
            "results = await asyncio.gather(*[call_tool(f't{i}', {}) for i in range(4)])\n"
            "print(len(results))\n",
            host,
        )
    )
    elapsed = time.perf_counter() - started
    assert outcome.status == "complete", outcome
    assert outcome.output == "4\n"
    assert host.peak == 4
    # Four 0.4 s calls one after another would take 1.6 s.
    assert elapsed < 1.4, elapsed


def test_printed_output_versus_a_final_result() -> None:
    printed = _run(_sandboxed("print('hello')\nx = 1", _Host()))
    assert printed.status == "complete" and printed.output == "hello\n"
    assert not printed.has_result
    valued = _run(_sandboxed("{'a': [1, 2]}", _Host()))
    assert valued.has_result and valued.result == {"a": [1, 2]}

    def body(outcome: Any) -> dict[str, Any]:
        rendered = render_result(
            output=outcome.output,
            output_truncated=False,
            has_result=outcome.has_result,
            result=outcome.result,
            error=None,
            max_chars=10_000,
        )
        return dict(json.loads(rendered))

    assert body(printed) == {"output": "hello\n"}
    assert body(valued) == {"result": {"a": [1, 2]}}
    assert body(_run(_sandboxed("x = None", _Host()))) == {}


@pytest.mark.parametrize(
    ("code", "kind", "needle"),
    [
        ("def f(:\n    pass", "syntax", "SyntaxError"),
        ("values = [1, 2]\nvalues[5]", "runtime", "IndexError"),
        ("while True:\n    pass", "timeout", "TimeoutError"),
        ("chunks = []\nwhile True:\n    chunks.append('x' * 100000)", "memory", "MemoryError"),
        ("open('/etc/passwd').read()", "runtime", "Error"),
        ("undefined_function()", "runtime", "NameError"),
    ],
)
def test_errors_and_limits_come_back_with_the_diagnostic(code: str, kind: str, needle: str) -> None:
    outcome = _run(_sandboxed(code, _Host()))
    assert outcome.status == "error"
    assert outcome.error_kind == kind
    assert needle in (outcome.error or "")


def test_an_error_raised_into_the_program_can_be_caught() -> None:
    outcome = _run(
        _sandboxed(
            "try:\n"
            "    await call_tool('broken', {})\n"
            "except ValueError as error:\n"
            "    print('caught', error)\n",
            _Host(),
        )
    )
    assert outcome.status == "complete"
    assert outcome.output == "caught broken: arguments do not match\n"


def test_a_pause_is_dumped_and_resumed_in_a_new_pool() -> None:
    code = (
        "print('before')\n"
        "kept = [1, 2, 3]\n"
        "try:\n"
        "    await call_tool('broken', {})\n"
        "except ValueError:\n"
        "    print('caught')\n"
        "answer = await call_tool('needs_approval', {'path': 'a.md'})\n"
        "print('after', answer)\n"
        "sum(kept)\n"
    )
    host = _Host()
    paused = _run(_sandboxed(code, host))
    assert paused.status == "suspended"
    assert paused.output == "before\ncaught\n"
    assert paused.snapshot and len(paused.snapshot) < 1024 * 1024
    (waiting,) = paused.deferred
    assert waiting.args == ("needs_approval", {"path": "a.md"})

    async def resume() -> Any:
        # A new pool: as after a restart, nothing of the first worker remains.
        sandbox = MontyCodeSandbox(max_workers=1, max_duration_seconds=2.0)
        try:
            return await sandbox.resume(
                paused.snapshot,
                {waiting.call_id: HostValue("approved result")},
                [],
                output=paused.output,
                output_truncated=False,
                host=_Host(),
                limits=LIMITS,
            )
        finally:
            await sandbox.close()

    resumed = _run(resume())
    assert resumed.status == "complete", resumed
    assert resumed.output == "before\ncaught\nafter approved result\n"
    assert resumed.result == 6


# -- the host -------------------------------------------------------------------


def _port(executed: list[ChatToolCall]) -> CodeModePort:
    async def search(_query: str, _limit: int) -> Any:
        return [], "lexical", False

    async def describe(ids: Sequence[str]) -> list[dict[str, Any]]:
        return [{"id": tool_id, "description": "", "parameters": {}} for tool_id in ids]

    async def resolve(tool_id: str, arguments: Any) -> Unwrapped:
        if tool_id == "nope":
            return Unwrapped(error_code="unknown_tool", error="No tool has the id 'nope'.")
        return Unwrapped(name=tool_id, arguments=dict(arguments))

    async def plan(_call: ChatToolCall) -> CallPlan:
        return CallPlan()

    async def execute(call: ChatToolCall, _approved: bool, _share: int) -> ToolOutcome:
        executed.append(call)
        return ToolOutcome(content=f"<{call.name}/>", data={"tool": call.name})

    return CodeModePort(
        search=search,
        describe=describe,
        resolve=resolve,
        plan=plan,
        execute=execute,
        unapprovable=lambda name: ToolOutcome(content=name, data={}, status="error"),
        search_limit=10,
    )


def test_the_host_call_cap_and_unknown_ids() -> None:
    executed: list[ChatToolCall] = []
    limits = CodeLimits(max_duration_seconds=2.0, max_tool_calls=3)
    parent = ChatToolCall(call_id="rc1", name="run_code", arguments={})
    host = CodeModeHost(_port(executed), parent=parent, limits=limits, share=1, allow_approval=True)
    code = (
        "try:\n"
        "    await call_tool('nope', {})\n"
        "except LookupError as error:\n"
        "    print('lookup', error)\n"
        "for i in range(5):\n"
        "    try:\n"
        "        await call_tool('read_path', {'path': '/'})\n"
        "        print('ran', i)\n"
        "    except RuntimeError as error:\n"
        "        print('stopped', i, str(error)[:40])\n"
    )

    async def go() -> Any:
        sandbox = MontyCodeSandbox(max_workers=1, max_duration_seconds=2.0)
        try:
            return await sandbox.run(code, host, limits)
        finally:
            await sandbox.close()

    started = time.perf_counter()
    sandboxed = _run(go())
    code_run = finish(host, sandboxed, code=code, started=started, elapsed_ms=0, max_chars=5_000)
    assert code_run.outcome is not None and code_run.outcome.status == "ok"
    lines = sandboxed.output.splitlines()
    assert lines[0].startswith("lookup No tool has the id 'nope'")
    assert lines[1:3] == ["ran 0", "ran 1"]
    assert lines[3].startswith("stopped 2 This run reached its limit of 3")
    assert len(executed) == 2
    # Each call that ran is a nested step with its own id.
    assert [nested.call.call_id for nested in code_run.nested] == ["rc1#1", "rc1#2"]
    assert code_run.outcome.data["tool_calls"] == 6


# -- full turns through the API -------------------------------------------------


def _run_code(code: str, call_id: str) -> Any:
    return tool_call_result("run_code", {"code": code}, call_id=call_id)


def _turn(
    client: TestClient,
    scripted: list[Any],
    *,
    conversation_id: int | None = None,
    content: str = "Use your tools.",
) -> tuple[dict[str, Any], FakeChatGenerator, int]:
    generator = FakeChatGenerator(scripted)
    client.app.state.agent_chat_generator = generator  # type: ignore[attr-defined]
    if conversation_id is None:
        conversation_id = client.post("/api/v1/agent/conversations", json={"title": "Code"}).json()[
            "id"
        ]
    response = client.post(
        f"/api/v1/agent/conversations/{conversation_id}/messages",
        json={"content": content},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json(), generator, conversation_id


def _results(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]


def _names(tools: Sequence[dict[str, Any]]) -> list[str]:
    return [tool["function"]["name"] for tool in tools]


def _content(entry: dict[str, Any]) -> dict[str, Any]:
    raw = entry["model"][0]["content"]
    start = raw.index(">") + 1
    end = raw.rindex("</tool_result>")
    unescaped = raw[start:end].replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return dict(json.loads(unescaped))


def test_run_code_is_the_only_tool_and_its_calls_are_nested_steps(client: TestClient) -> None:
    code = (
        'hits = await search_tools("list folders and files")\n'
        'ids = [hit["id"] for hit in hits]\n'
        'print("read_path" in ids)\n'
        'tools = await get_tools(["read_path"])\n'
        'print("path" in tools[0]["parameters"]["properties"])\n'
        'listing = await call_tool("read_path", {"path": "/"})\n'
        "len(listing) > 0\n"
    )
    body, generator, _conversation = _turn(client, [_run_code(code, "rc1"), text_result("Listed.")])
    assert body["run"]["status"] == "completed", body
    assert all(_names(request.tools) == ["run_code"] for request in generator.requests)
    results = _results(body)
    nested = [entry for entry in results if entry["data"].get("parent_call_id") == "rc1"]
    assert [entry["data"]["tool"] for entry in nested] == ["search_tools", "get_tools", "read_path"]
    assert [entry["data"]["call_id"] for entry in nested] == ["rc1#1", "rc1#2", "rc1#3"]
    assert all(entry["model"] == [] for entry in nested)
    (own,) = [entry for entry in results if entry["data"]["tool"] == "run_code"]
    assert own["data"]["status"] == "ok"
    assert own["data"]["code"] == code
    assert own["data"]["tool_calls"] == 3
    assert _content(own) == {"output": "True\nTrue\n", "result": True}
    # The provider sees only the run_code call and its one result.
    second = generator.requests[1].messages
    tool_messages = [message for message in second if message.get("role") == "tool"]
    assert [message["tool_call_id"] for message in tool_messages] == ["rc1"]
    calls = [
        call["function"]["name"]
        for message in second
        if message.get("role") == "assistant"
        for call in message.get("tool_calls") or []
    ]
    assert calls == ["run_code"]


def test_invalid_code_and_program_errors_are_tool_errors(client: TestClient) -> None:
    body, _generator, _conversation = _turn(
        client,
        [
            tool_call_result("run_code", {"program": "1"}, call_id="bad"),
            _run_code("[1][3]", "rt"),
            text_result("Done."),
        ],
    )
    assert body["run"]["status"] == "completed", body
    invalid, runtime = _results(body)
    assert invalid["data"]["error_code"] == "invalid_tool_arguments"
    assert runtime["data"]["error_code"] == "code_runtime_error"
    assert "IndexError" in _content(runtime)["error"]


def _connect(client: TestClient, server: FakeMcpServer) -> str:
    client.app.state.mcp_client = server.client()  # type: ignore[attr-defined]
    response = client.post(
        SERVERS,
        json={"display_name": "Home", "url": URL, "auth_kind": "bearer", "token": TOKEN},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["slug"])


def _program(slug: str) -> str:
    return (
        f'state = await call_tool("mcp.{slug}.get_state", {{"entity": "light.k"}})\n'
        'print("state", "untrusted" in state)\n'
        "try:\n"
        f'    done = await call_tool("mcp.{slug}.call_service", {{"entity": "switch.h"}})\n'
        '    print("service", "untrusted" in done)\n'
        "except PermissionError as error:\n"
        '    print("rejected", "call_service" in str(error))\n'
        '"finished"\n'
    )


def _snapshots(engine: Engine, user_id: int) -> list[bool]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT sandbox_snapshot IS NOT NULL FROM agent_approval "
                "WHERE user_id = :user_id ORDER BY id"
            ),
            {"user_id": user_id},
        ).scalars()
        return [bool(row) for row in rows]


def test_an_mcp_approval_pauses_the_program_and_survives_a_restart(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    server = FakeMcpServer(token=TOKEN)
    slug = _connect(client, server)
    body, _generator, _conversation = _turn(
        client, [_run_code(_program(slug), "rc1"), text_result("Switched.")]
    )
    # get_state (Allow) ran at once; call_service (Ask) waits for the person.
    assert body["run"]["status"] == "waiting", body
    assert server.calls[0]["params"]["arguments"] == {"entity": "light.k"}
    (approval,) = body["pending_approvals"]
    assert approval["tool_call_id"] == "rc1"
    assert approval["tool_name"] == "mcp"
    assert approval["preview"]["mcp_tool"] == "call_service"
    (nested,) = [entry for entry in _results(body) if entry["data"].get("parent_call_id")]
    assert nested["data"]["tool"] == "mcp" and nested["data"]["call_id"] == "rc1#1"
    assert not [entry for entry in _results(body) if entry["data"]["tool"] == "run_code"]
    assert _snapshots(owner_engine, root_account.user_id) == [True]

    # A restart: the next resolution gets a brand-new sandbox pool.
    client.app.state.code_sandbox = MontyCodeSandbox(  # type: ignore[attr-defined]
        max_workers=1, max_duration_seconds=30.0
    )
    client.app.state.agent_chat_generator = FakeChatGenerator(  # type: ignore[attr-defined]
        [text_result("Switched.")]
    )
    approved = client.post(
        f"/api/v1/agent/approvals/{approval['id']}/approve",
        headers={"Accept": "application/json"},
    )
    assert approved.status_code == 200, approved.text
    result = approved.json()
    assert result["run"]["status"] == "completed", result
    assert server.calls[-1]["params"]["name"] == "call_service"
    own = next(entry for entry in _results(result) if entry["data"]["tool"] == "run_code")
    assert _content(own) == {"output": "state True\nservice True\n", "result": "finished"}
    approved_step = next(
        entry for entry in _results(result) if entry["data"].get("call_id") == "rc1#2"
    )
    assert approved_step["data"]["tool"] == "mcp"
    assert _snapshots(owner_engine, root_account.user_id) == [False]


def test_a_rejection_raises_permission_error_in_the_program(client: TestClient) -> None:
    server = FakeMcpServer(token=TOKEN)
    slug = _connect(client, server)
    body, _generator, _conversation = _turn(
        client, [_run_code(_program(slug), "rc1"), text_result("Not switched.")]
    )
    (approval,) = body["pending_approvals"]
    client.app.state.agent_chat_generator = FakeChatGenerator(  # type: ignore[attr-defined]
        [text_result("Not switched.")]
    )
    rejected = client.post(
        f"/api/v1/agent/approvals/{approval['id']}/reject",
        headers={"Accept": "application/json"},
    )
    assert rejected.status_code == 200, rejected.text
    result = rejected.json()
    assert result["run"]["status"] == "completed", result
    assert all(call["params"].get("name") != "call_service" for call in server.calls)
    own = next(entry for entry in _results(result) if entry["data"]["tool"] == "run_code")
    assert _content(own) == {"output": "state True\nrejected True\n", "result": "finished"}


def test_old_meta_tool_entries_replay_unchanged(client: TestClient) -> None:
    body, first, conversation_id = _turn(
        client,
        [
            tool_call_result("search_tools", {"query": "list folders"}, call_id="s1"),
            tool_call_result(
                "call_tool", {"id": "read_path", "arguments": {"path": "/"}}, call_id="c1"
            ),
            text_result("Listed."),
        ],
    )
    assert body["run"]["status"] == "completed", body
    _body, second, _conversation = _turn(
        client,
        [text_result("Again.")],
        conversation_id=conversation_id,
        content="And now?",
    )
    replayed = second.requests[0].messages
    earlier = first.requests[-1].messages
    # Append-only: the next turn starts with the earlier turn's exact messages
    # (its trailing status block aside), the retired calls included.
    assert replayed[: len(earlier) - 1] == earlier[:-1]
    names = [
        call["function"]["name"]
        for message in replayed
        if message.get("role") == "assistant"
        for call in message.get("tool_calls") or []
    ]
    assert names == ["search_tools", "read_path"]
    assert _names(second.requests[0].tools) == ["run_code"]


def _sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for frame in body.split("\n\n"):
        name = None
        data = None
        for line in frame.splitlines():
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: ") :])
        if name is not None and isinstance(data, dict):
            events.append((name, data))
    return events


def test_the_resumed_stream_names_each_steps_parent(client: TestClient) -> None:
    server = FakeMcpServer(token=TOKEN)
    slug = _connect(client, server)
    body, _generator, _conversation = _turn(
        client, [_run_code(_program(slug), "rc1"), text_result("Switched.")]
    )
    (approval,) = body["pending_approvals"]
    client.app.state.agent_chat_generator = FakeChatGenerator(  # type: ignore[attr-defined]
        [text_result("Switched.")]
    )
    response = client.post(
        f"/api/v1/agent/approvals/{approval['id']}/approve",
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response.text
    ends = [data for name, data in _sse_events(response.text) if name == "tool_end"]
    assert [(data["tool_call_id"], data.get("parent_tool_call_id")) for data in ends] == [
        ("rc1#2", "rc1"),
        ("rc1", None),
    ]
    assert ends[-1]["name"] == "run_code" and ends[-1]["status"] == "ok"


def test_the_code_limit_is_a_setting_that_defaults_to_about_a_thousand_lines() -> None:
    assert CodeLimits().max_code_chars == CODE_MAX_CHARS == 100_000
    limits = CodeLimits(max_code_chars=5_000)
    schema = run_code_definition(limits)["function"]["parameters"]["properties"]["code"]
    assert schema["maxLength"] == 5_000
    assert code_argument({"code": "x" * 5_000}, None, 5_000) is not None
    assert code_argument({"code": "x" * 5_001}, None, 5_000) is None
    assert "5000 characters" in invalid_code_argument(5_000)
