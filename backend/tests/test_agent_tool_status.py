"""Withheld tools are reported compactly to the model and reviewably to the person.

From archive-agent-v32 the trailing <agent_status> carries one <tool_status>
child when catalog tools are switched off; conversations frozen earlier keep the
legacy unavailable_tool_names attribute. Each assistant step stores what it was
told in data.tool_status (never sent to the provider) and the entry API exposes it.
"""

import asyncio
import xml.etree.ElementTree as ET  # nosec B405 - parses only our own rendered output
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.module.agent.domain.agent_domain import ProviderContext, TranscriptEntry
from app.module.agent.domain.agent_status_domain import (
    AgentStatus,
    WithheldTool,
    agent_status_guide,
    render_agent_status,
    render_tool_status,
    unavailable_tool_names_attribute,
)
from app.module.agent.domain.context_domain import build_context
from app.module.agent.domain.system_entry_domain import build_system_data, build_system_model
from app.module.agent.domain.tool_catalog import (
    PROMPT_VERSION,
    tool_definitions,
    tool_status_explained,
)
from app.module.agent.schema.agent_schema import AgentEntrySchema
from app.module.agent.service.agent_service import AgentService
from app.module.agent.service.tool_search_service import ToolSearchService
from app.module.agent.test.fake_chat_generator import FakeChatGenerator, text_result
from app.module.auth.domain.quota_domain import quota_denial

WEB_OFF = (
    '<tool_status><web_access reason="no_provider" state="off" '
    'tools="web_fetch,web_search" /></tool_status>'
)
# A real run also withholds the MCP tools while the account has no server,
# and the Gmail, Calendar, and Contacts tools while root has not set up Google.
GOOGLE_TOOLS = (
    "calendar_create_event,calendar_delete_event,calendar_list_events,"
    "calendar_update_event,contacts_create,contacts_delete,contacts_list,"
    "contacts_read,contacts_search,contacts_update,gmail_draft,gmail_modify,"
    "gmail_read,gmail_search,gmail_send,gmail_trash"
)
RUN_OFF = (
    '<tool_status><google_workspace reason="google_not_configured" state="off" '
    f'tools="{GOOGLE_TOOLS}" /><other_tools reason="no_mcp_server" state="off" '
    'tools="mcp" /><web_access reason="no_provider" state="off" '
    'tools="web_fetch,web_search" /></tool_status>'
)
CATALOG = {"search_knowledge", "web_fetch", "web_search", "read_file"}


def _status(**overrides: Any) -> AgentStatus:
    values: dict[str, Any] = {
        "tool_result_text_max_chars": 1000,
        "user_viewed_app_page_text_max_chars": 500,
        "reply_output_max_tokens": 100,
    }
    values.update(overrides)
    return AgentStatus(**values)


# --- rendering --------------------------------------------------------------------


def test_nothing_withheld_renders_nothing() -> None:
    assert render_tool_status([], CATALOG) is None
    block = render_agent_status(_status(tool_status=None))
    assert "tool_status" not in block
    assert block.endswith(" />")


def test_web_off_is_one_compact_line_with_one_reason() -> None:
    rendered = render_tool_status(
        [WithheldTool("web_search", "no_provider"), WithheldTool("web_fetch", "no_provider")],
        CATALOG,
    )
    assert rendered == WEB_OFF
    assert "\n" not in rendered
    # Input order never changes the bytes.
    again = render_tool_status(
        [WithheldTool("web_fetch", "no_provider"), WithheldTool("web_search", "no_provider")],
        sorted(CATALOG, reverse=True),
    )
    assert again == rendered


def test_partial_group_and_mixed_reasons() -> None:
    partial = render_tool_status([WithheldTool("web_fetch", "disabled_for_account")], CATALOG)
    assert partial == (
        '<tool_status><web_access reason="disabled_for_account" state="partial" '
        'tools="web_fetch" /></tool_status>'
    )
    mixed = render_tool_status(
        [
            WithheldTool("web_search", "no_provider"),
            WithheldTool("web_fetch", "allowance_exhausted"),
        ],
        CATALOG,
    )
    assert mixed == (
        '<tool_status><web_access reason="web_fetch:allowance_exhausted,'
        'web_search:no_provider" state="off" tools="web_fetch,web_search" />'
        "</tool_status>"
    )


def test_groups_are_sorted_and_unknown_tools_are_never_silent() -> None:
    rendered = render_tool_status(
        [
            WithheldTool("web_search", "no_provider"),
            WithheldTool("recall_my_memories", "no_librarian"),
            WithheldTool("zeta_tool", 'odd"<&>'),
        ],
        {*CATALOG, "recall_my_memories", "zeta_tool"},
    )
    assert rendered is not None
    root = ET.fromstring(rendered)  # nosec B314 - our own rendered output
    assert [child.tag for child in root] == ["librarian_memory", "other_tools", "web_access"]
    assert root[0].attrib == {
        "reason": "no_librarian",
        "state": "off",
        "tools": "recall_my_memories",
    }
    assert root[1].attrib == {"reason": 'odd"<&>', "state": "off", "tools": "zeta_tool"}
    assert root[2].attrib["state"] == "partial"


def test_status_block_places_tool_status_as_a_strict_xml_child() -> None:
    block = render_agent_status(
        _status(tool_status=WEB_OFF, retry_notice="<retry_notice reason='x'>r</retry_notice>")
    )
    root = ET.fromstring(block)  # nosec B314 - our own rendered output
    assert [child.tag for child in root] == ["retry_notice", "tool_status"]
    assert "unavailable_tool_names" not in root.attrib
    assert f"  {WEB_OFF}\n" in block


def test_legacy_attribute_text_matches_the_rendered_block() -> None:
    block = render_agent_status(_status(unavailable_tool_names=("web_search", "web_fetch")))
    attribute = unavailable_tool_names_attribute(("web_search", "web_fetch"))
    assert attribute == 'unavailable_tool_names="web_fetch,web_search"'
    assert f" {attribute}" in block
    assert unavailable_tool_names_attribute(()) is None


def test_guide_explains_tool_status_in_the_frozen_prompt() -> None:
    content = agent_status_guide()["content"]
    assert "A <tool_status> child appears only when" in content
    assert "with web_access off, do not claim to have browsed" in content
    for code in (
        "no_provider",
        "disabled_for_account",
        "allowance_exhausted",
        "not_allowed",
        "no_librarian",
    ):
        assert code in content
    data = build_system_data(provider="fake", model="fake-model", sections=[])
    assert "A <tool_status> child" in build_system_model(data)[0]["content"]


# --- version gating ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        (PROMPT_VERSION, True),
        ("archive-agent-v32", True),
        ("archive-agent-v40", True),
        ("archive-agent-v31", False),
        ("archive-agent-v30", False),
        ("archive-agent-v3", False),
        ("", False),
        (None, False),
        ("archive-agent-vX", False),
    ],
)
def test_tool_status_is_gated_by_the_frozen_prompt_version(
    version: str | None, expected: bool
) -> None:
    assert tool_status_explained(version) is expected


# --- service: reasons, gating, and the stored record -----------------------------


class _DenialQuota:
    def __init__(self, reasons: dict[str, str | None]) -> None:
        self.reasons = reasons

    async def chat_allowed(self) -> bool:
        return True

    async def web_tool_denial(self, tool_name: str) -> str | None:
        return self.reasons.get(tool_name)


class _YesNoQuota:
    async def chat_allowed(self) -> bool:
        return True

    async def web_search_allowed(self) -> bool:
        return False

    async def web_fetch_allowed(self) -> bool:
        return True


def _service(*, search: str, fetch: str, quota: Any) -> AgentService:
    service = object.__new__(AgentService)
    service.web_search_provider = search
    service.web_fetch_provider = fetch
    service.quota = quota
    service._unavailable_tools = {}
    service._withheld = ()
    service._withheld_tools = ()
    service._catalog_tool_names = frozenset()
    service._companion_active = None
    service.tool_search = ToolSearchService(embedder=None, mcp=None, max_results=10)
    service._searchable_definitions = ()
    return service


def _context(*, prompt_version: str, companion: bool = True) -> ProviderContext:
    content = "# Companion persona: Vellum" if companion else "You are Apsor Archive."
    return ProviderContext(
        system_message={"role": "system", "content": content},
        tools=tool_definitions(companion=companion),
        messages=[],
        source_entry_ids=[],
        cache_prefix_hash="x",
        prompt_version=prompt_version,
    )


def test_each_web_tool_carries_its_own_reason() -> None:
    service = _service(
        search="tavily",
        fetch="none",
        quota=_DenialQuota({"web_search": "allowance_exhausted"}),
    )
    context = _context(prompt_version=PROMPT_VERSION)
    asyncio.run(service._offered_tools_only(context, run_id=1))
    assert service._withheld == (
        WithheldTool("web_fetch", "no_provider"),
        WithheldTool("web_search", "allowance_exhausted"),
    )
    fields = service._tool_status_fields(context)
    assert fields == {
        "tool_status": (
            '<tool_status><web_access reason="web_fetch:no_provider,'
            'web_search:allowance_exhausted" state="off" tools="web_fetch,web_search" />'
            "</tool_status>"
        )
    }


def test_a_yes_no_quota_reports_not_allowed() -> None:
    service = _service(search="tavily", fetch="exa", quota=_YesNoQuota())
    asyncio.run(service._offered_tools_only(_context(prompt_version=PROMPT_VERSION), run_id=1))
    assert service._withheld == (WithheldTool("web_search", "not_allowed"),)


def test_only_catalog_tools_are_reported() -> None:
    """recall_my_memories is not in a v24+ catalog, so a plain chat never reports it."""
    service = _service(search="tavily", fetch="tavily", quota=_DenialQuota({}))
    context = _context(prompt_version=PROMPT_VERSION, companion=False)
    offered = asyncio.run(service._offered_tools_only(context, run_id=1))
    assert service._withheld == ()
    assert [tool["function"]["name"] for tool in offered.tools] == ["run_code"]
    assert service._tool_status_fields(context) == {"tool_status": None}
    assert service._tool_status_record(context, "<agent_status />") is None


def test_legacy_conversation_keeps_the_attribute_and_records_it() -> None:
    service = _service(search="none", fetch="none", quota=None)
    context = _context(prompt_version="archive-agent-v30")
    asyncio.run(service._offered_tools_only(context, run_id=1))
    fields = service._tool_status_fields(context)
    assert fields == {"unavailable_tool_names": ("web_fetch", "web_search")}
    block = render_agent_status(_status(**fields))
    assert "<tool_status" not in block
    record = service._tool_status_record(context, block)
    assert record == {
        "format": "unavailable_tool_names",
        "injected": 'unavailable_tool_names="web_fetch,web_search"',
        "agent_status": block,
        "withheld": [
            {"tool": "web_fetch", "group": "web_access", "reason": "no_provider"},
            {"tool": "web_search", "group": "web_access", "reason": "no_provider"},
        ],
    }


def test_record_is_only_written_for_what_was_actually_sent() -> None:
    service = _service(search="none", fetch="none", quota=None)
    context = _context(prompt_version=PROMPT_VERSION)
    asyncio.run(service._offered_tools_only(context, run_id=1))
    assert service._tool_status_record(context, "<agent_status />") is None
    block = render_agent_status(_status(**service._tool_status_fields(context)))
    record = service._tool_status_record(context, block)
    assert record is not None
    assert record["format"] == "tool_status"
    assert record["injected"] == WEB_OFF
    assert record["agent_status"] == block


# --- persistence never reaches the provider ----------------------------------------


def _transcript(assistant_data: dict[str, Any]) -> list[TranscriptEntry]:
    system = build_system_data(provider="fake", model="fake-model", sections=[])
    return [
        TranscriptEntry(
            id=1,
            kind="pi.system",
            messages=tuple(build_system_model(system)),
            data=system,
        ),
        TranscriptEntry(
            id=2,
            kind="pi.user",
            messages=({"role": "user", "content": "hello"},),
            data={},
        ),
        TranscriptEntry(
            id=3,
            kind="pi.assistant",
            messages=({"role": "assistant", "content": "Hi."},),
            data=assistant_data,
        ),
    ]


def test_stored_tool_status_never_changes_the_provider_context() -> None:
    base = {"finish_reason": "stop", "step": 1}
    record = {
        "format": "tool_status",
        "injected": WEB_OFF,
        "agent_status": f'<agent_status a="1">\n  {WEB_OFF}\n</agent_status>',
        "withheld": [{"tool": "web_fetch", "group": "web_access", "reason": "no_provider"}],
    }
    plain = build_context(_transcript(base))
    recorded = build_context(_transcript({**base, "tool_status": record}))
    assert recorded == plain
    assert "tool_status" not in repr(recorded.messages)
    assert recorded.cache_prefix_hash == plain.cache_prefix_hash


def test_entry_schema_exposes_only_assistant_records() -> None:
    record = {
        "format": "tool_status",
        "injected": WEB_OFF,
        "agent_status": "<agent_status />",
        "withheld": [{"tool": "web_fetch", "group": "web_access", "reason": "no_provider"}],
    }
    common = {
        "id": 1,
        "conversation_id": 1,
        "commit_seq": 1,
        "model": None,
        "head_entry_id": None,
        "edits": None,
        "by_run_id": None,
        "created_at": "2026-12-01T00:00:00Z",
    }
    entry = AgentEntrySchema.model_validate(
        {**common, "kind": "pi.assistant", "data": {"tool_status": record}}
    )
    assert entry.tool_status is not None
    assert entry.tool_status.injected == WEB_OFF
    assert entry.model_dump()["tool_status"]["withheld"][0]["reason"] == "no_provider"
    malformed = AgentEntrySchema.model_validate(
        {**common, "kind": "pi.assistant", "data": {"tool_status": {"format": "x"}}}
    )
    assert malformed.tool_status is None
    user = AgentEntrySchema.model_validate(
        {**common, "kind": "pi.user", "data": {"tool_status": record}}
    )
    assert user.tool_status is None


def test_quota_denial_names_disabled_and_exhausted() -> None:
    def row(enabled: bool, granted: int | None, used: int) -> Any:
        return SimpleNamespace(
            web_search_enabled=enabled,
            web_search_granted=granted,
            web_search_used_before_reset=0,
            web_search_calls=used,
        )

    assert quota_denial(row(False, None, 0), "web_search", 1) == "disabled"
    assert quota_denial(row(True, 2, 2), "web_search", 1) == "exhausted"
    assert quota_denial(row(True, 2, 1), "web_search", 1) is None
    assert quota_denial(row(True, None, 99), "web_search", 1) is None


# --- end to end -------------------------------------------------------------------


def test_run_injects_tool_status_and_stores_it_for_review(client: TestClient) -> None:
    """The default test deployment has no web provider or MCP server, so both are off."""
    chat = FakeChatGenerator([text_result("First."), text_result("Second.")])
    client.app.state.agent_chat_generator = chat
    conversation = client.post("/api/v1/agent/conversations", json={"title": "Status"})
    assert conversation.status_code == 201, conversation.text
    conversation_id = conversation.json()["id"]
    for content in ("hello", "again"):
        turn = client.post(
            f"/api/v1/agent/conversations/{conversation_id}/messages",
            json={"content": content},
            headers={"Accept": "application/json"},
        )
        assert turn.status_code == 200, turn.text

    first, second = chat.requests
    trailing = first.messages[-1]
    assert trailing["role"] == "system"
    assert trailing["content"].startswith("<agent_status")
    assert f"  {RUN_OFF}\n" in trailing["content"]
    assert "unavailable_tool_names" not in trailing["content"]
    # Only the trailing status mentions it; the replayed history never does.
    for request in (first, second):
        for message in request.messages[:-1]:
            assert "<tool_status><web_access" not in str(message.get("content"))
    # The second request replays the first step byte-for-byte as a prefix.
    assert second.messages[: len(first.messages) - 1] == first.messages[:-1]

    entries = client.get(
        f"/api/v1/agent/conversations/{conversation_id}/entries",
        params={"limit": 50},
    ).json()["entries"]
    assistants = [entry for entry in entries if entry["kind"] == "pi.assistant"]
    assert len(assistants) == 2
    for entry, request in zip(assistants, chat.requests, strict=True):
        status = entry["tool_status"]
        assert status["format"] == "tool_status"
        assert status["injected"] == RUN_OFF
        # The exact message the provider received for that step, unclipped.
        assert status["agent_status"] == request.messages[-1]["content"]
        assert status["withheld"] == [
            *(
                {"tool": name, "group": "google_workspace", "reason": "google_not_configured"}
                for name in GOOGLE_TOOLS.split(",")
            ),
            {"tool": "mcp", "group": "other_tools", "reason": "no_mcp_server"},
            {"tool": "web_fetch", "group": "web_access", "reason": "no_provider"},
            {"tool": "web_search", "group": "web_access", "reason": "no_provider"},
        ]
        assert entry["data"]["tool_status"] == status
    users = [entry for entry in entries if entry["kind"] == "pi.user"]
    assert all(entry["tool_status"] is None for entry in users)
