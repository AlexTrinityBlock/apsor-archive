"""Web tools are searchable by the model only when the account can use them."""

import asyncio

from fastapi.testclient import TestClient

from app.module.agent.domain.agent_domain import ProviderContext
from app.module.agent.domain.agent_status_domain import AgentStatus, render_agent_status
from app.module.agent.domain.tool_catalog import tool_definitions
from app.module.agent.domain.tool_search_domain import META_TOOL_NAMES
from app.module.agent.service.agent_service import AgentService
from app.module.agent.service.tool_search_service import ToolSearchService
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)


class _Quota:
    def __init__(self, *, search: bool, fetch: bool) -> None:
        self.search = search
        self.fetch = fetch
        self.checks = 0

    async def chat_allowed(self) -> bool:
        return True

    async def web_search_allowed(self) -> bool:
        self.checks += 1
        return self.search

    async def web_fetch_allowed(self) -> bool:
        self.checks += 1
        return self.fetch


def _service(*, search: str, fetch: str, quota: _Quota | None) -> AgentService:
    """Only the attributes the tool-offer helpers read; no database needed."""
    service = object.__new__(AgentService)
    service.web_search_provider = search
    service.web_fetch_provider = fetch
    service.quota = quota
    service._unavailable_tools = {}
    service._withheld_tools = ()
    service.tool_search = ToolSearchService(embedder=None, mcp=None, max_results=10)
    service._searchable_definitions = ()
    return service


def _context() -> ProviderContext:
    return ProviderContext(
        # A companion conversation (the frozen persona heading is present).
        system_message={"role": "system", "content": "# Companion persona: Vellum"},
        tools=tool_definitions(companion=True),
        messages=[],
        source_entry_ids=[],
        cache_prefix_hash="x",
    )


def _offered(service: AgentService) -> set[str]:
    """The run's searchable tools; the provider itself gets only the meta tools."""
    context = asyncio.run(service._offered_tools_only(_context(), run_id=1))
    assert {tool["function"]["name"] for tool in context.tools} == META_TOOL_NAMES
    return {tool["function"]["name"] for tool in service._searchable_definitions}


def test_disabled_account_is_not_offered_web_tools() -> None:
    quota = _Quota(search=False, fetch=False)
    service = _service(search="tavily", fetch="tavily", quota=quota)
    offered = _offered(service)
    assert "web_search" not in offered
    assert "web_fetch" not in offered
    assert "search_knowledge" in offered
    assert service._withheld_tools == ("web_fetch", "web_search")
    # Resolved once per run.
    asyncio.run(service._offered_tools_only(_context(), run_id=1))
    assert quota.checks == 2


def test_enabled_account_is_offered_web_tools() -> None:
    service = _service(search="tavily", fetch="exa", quota=_Quota(search=True, fetch=True))
    assert {"web_search", "web_fetch"} <= _offered(service)
    assert service._withheld_tools == ()


def test_each_web_tool_follows_its_own_toggle_and_provider() -> None:
    service = _service(search="tavily", fetch="tavily", quota=_Quota(search=True, fetch=False))
    names = _offered(service)
    assert "web_search" in names and "web_fetch" not in names

    unconfigured = _service(search="none", fetch="tavily", quota=None)
    names = _offered(unconfigured)
    assert "web_search" not in names and "web_fetch" in names


def test_status_block_names_withheld_tools() -> None:
    status = AgentStatus(
        tool_result_text_max_chars=1,
        user_viewed_app_page_text_max_chars=1,
        reply_output_max_tokens=0,
        unavailable_tool_names=("web_search", "web_fetch"),
    )
    assert 'unavailable_tool_names="web_fetch,web_search"' in render_agent_status(status)
    plain = AgentStatus(
        tool_result_text_max_chars=1,
        user_viewed_app_page_text_max_chars=1,
        reply_output_max_tokens=0,
    )
    assert "unavailable_tool_names" not in render_agent_status(plain)


def test_run_without_web_providers_offers_no_web_tools(client: TestClient) -> None:
    """The default test deployment has no web provider, so none are offered."""
    chat = FakeChatGenerator(
        [
            tool_call_result("get_tools", {"ids": ["search_knowledge", "web_search", "web_fetch"]}),
            text_result("Done."),
        ]
    )
    client.app.state.agent_chat_generator = chat
    conversation = client.post("/api/v1/agent/conversations", json={"title": "Offer"})
    assert conversation.status_code == 201, conversation.text
    turn = client.post(
        f"/api/v1/agent/conversations/{conversation.json()['id']}/messages",
        json={"content": "hello"},
        headers={"Accept": "application/json"},
    )
    assert turn.status_code == 200, turn.text
    assert {tool["function"]["name"] for tool in chat.requests[0].tools} == META_TOOL_NAMES
    result = next(entry for entry in turn.json()["entries"] if entry["kind"] == "pi.tool-result")
    content = result["model"][0]["content"]
    assert '<tool id="search_knowledge" source="builtin">' in content
    assert '<tool id="web_search" error="unknown_tool">' in content
    assert '<tool id="web_fetch" error="unknown_tool">' in content
