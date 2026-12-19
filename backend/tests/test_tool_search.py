"""Tool search mode (experimental): search_tools, get_tools, and call_tool.

With ``APSOR_AGENT_TOOL_SEARCH_ENABLED`` the provider gets only the three meta
tools. These tests cover the pure ranking and id rules, the service with a
fake embedder and a fake MCP library (lazy vectors, the stale rules), the
agent integration (offered tools, call_tool unwrap, schema hints), full turns
through the API, and the migration's columns. Everything is offline.
"""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.module.agent.domain.agent_domain import ProviderContext, ToolOutcome
from app.module.agent.domain.context_domain import prefix_hash
from app.module.agent.domain.tool_catalog import tool_definitions
from app.module.agent.domain.tool_search_domain import (
    CALL_TOOL_NAME,
    META_TOOL_NAMES,
    index_text,
    mcp_purpose,
    meta_tool_definitions,
    parse_tool_id,
    rank_entries,
    unwrap_call_tool,
)
from app.module.agent.protocol.chat_generator_protocol import ChatResult, ChatToolCall
from app.module.agent.service import tool_search_service
from app.module.agent.service.agent_service import AgentService
from app.module.agent.service.tool_search_service import ToolSearchService
from app.module.agent.test.fake_chat_generator import (
    FakeChatGenerator,
    text_result,
    tool_call_result,
)
from app.module.mcp.dependencies import build_mcp_agent_service
from app.module.mcp.schema.mcp_agent_schema import (
    McpAgentServer,
    McpAgentTool,
    McpSearchableTool,
    McpToolEmbedding,
)
from tests.conftest import UserClient
from tests.mcp_fake import FakeMcpServer

SERVERS = "/api/v1/mcp/servers"
URL = "https://mcp.example.com/mcp"
TOKEN = "s3cret-token-abcd"
_WORDS = ("weather", "file", "memory", "light", "issue")


# -- fakes --------------------------------------------------------------------


class _Embedder:
    """Deterministic vectors: one axis per keyword, plus a constant axis."""

    def __init__(self, *, model: str = "fake-embed", fail: bool = False) -> None:
        self.model_name = model
        self.dimension = len(_WORDS) + 1
        self.fail = fail
        self.batches: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        if self.fail:
            raise RuntimeError("embedding provider down")
        return [[float(value.lower().count(word)) for word in _WORDS] + [0.05] for value in texts]


def _mcp_tool(
    name: str,
    description: str,
    *,
    slug: str = "home",
    permission: str = "ask",
    definition_hash: str = "a" * 64,
    embedding: list[float] | None = None,
    embedding_model: str | None = None,
    embedding_hash: str | None = None,
) -> McpSearchableTool:
    return McpSearchableTool(
        server_slug=slug,
        name=name,
        title=None,
        description=description,
        permission=permission,  # type: ignore[arg-type]
        read_only=False,
        destructive=False,
        definition_hash=definition_hash,
        input_schema={
            "type": "object",
            "properties": {"city": {"type": "string", "description": "City name"}},
        },
        embedding=embedding,
        embedding_model=embedding_model,
        embedding_hash=embedding_hash,
    )


class _Mcp:
    def __init__(self, tools: Sequence[McpSearchableTool]) -> None:
        self.tools = list(tools)
        self.stored: list[McpToolEmbedding] = []

    async def searchable_tools(self) -> list[McpSearchableTool]:
        return list(self.tools)

    async def store_tool_embeddings(self, items: Sequence[McpToolEmbedding]) -> None:
        self.stored.extend(items)

    async def catalog(self) -> list[McpAgentServer]:
        by_slug: dict[str, list[McpAgentTool]] = {}
        for item in self.tools:
            by_slug.setdefault(item.server_slug, []).append(
                McpAgentTool(
                    name=item.name,
                    title=item.title,
                    description=item.description,
                    read_only=item.read_only,
                    destructive=item.destructive,
                    permission=item.permission,
                    input_schema=item.input_schema,
                )
            )
        return [
            McpAgentServer(slug=slug, name=slug.title(), tools=tuple(tools))
            for slug, tools in by_slug.items()
        ]


@pytest.fixture(autouse=True)
def _fresh_builtin_cache() -> None:
    tool_search_service._builtin_vectors.clear()


def _service(
    embedder: _Embedder | None = None,
    mcp: _Mcp | None = None,
    *,
    max_results: int = 10,
) -> ToolSearchService:
    return ToolSearchService(
        embedder=embedder,
        mcp=mcp,  # type: ignore[arg-type]
        max_results=max_results,
    )


def _ids(outcome: ToolOutcome) -> list[str]:
    return [hit["id"] for hit in outcome.data["hits"]]


# -- pure rules -----------------------------------------------------------------


def test_parse_tool_id_splits_mcp_ids_on_the_first_two_dots() -> None:
    builtin = parse_tool_id("read_file")
    assert builtin is not None and builtin.source == "builtin" and builtin.name == "read_file"
    dotted = parse_tool_id("mcp.home-1.lights.turn_on")
    assert dotted is not None and dotted.source == "mcp"
    assert (dotted.server, dotted.name) == ("home-1", "lights.turn_on")
    for bad in ("", "mcp.", "mcp.Home.x", "mcp.home", "Read File", 7, None, "x" * 300):
        assert parse_tool_id(bad) is None


def test_index_text_and_mcp_purpose() -> None:
    value = index_text(
        "mcp.home.get_state",
        "Read a state",
        "Reads   the state.",
        {
            "properties": {
                "entity": {"type": "string", "description": "The entity id"},
                "filter": {
                    "type": "object",
                    "description": "Filters",
                    "properties": {"area": {"description": "Room"}},
                },
                "rows": {"type": "array", "items": {"properties": {"key": {}}}},
            }
        },
    )
    assert value.splitlines() == [
        "mcp home get state",
        "Read a state",
        "Reads the state.",
        "entity: The entity id",
        "filter: Filters",
        "filter.area: Room",
        "rows:",
        "rows.key:",
    ]
    assert mcp_purpose("  Create  issue ", "ignored") == "Create issue"
    assert mcp_purpose(None, "Opens a door. Then more.") == "Opens a door."
    assert mcp_purpose(None, "開門。然後") == "開門。"
    clipped = mcp_purpose(None, "word " * 40)
    assert len(clipped) == 60 and clipped.endswith("…")


def test_rank_fuses_vector_and_bm25_and_falls_back_to_lexical() -> None:
    texts = ["read file archive", "weather forecast", "memory note", "weather file"]
    terms = ["weather"]
    # Vectors favour entry 2, BM25 favours 1 and 3: RRF puts the lexical and
    # vector agreement first, and no hit is dropped by a threshold.
    vectors = [[0.1, 0.0], [0.6, 0.8], [1.0, 0.0], [0.0, 1.0]]
    order, ranking = rank_entries(texts, terms, query_vector=[1.0, 0.0], vectors=vectors, limit=10)
    assert ranking == "hybrid"
    assert sorted(order) == [0, 1, 2, 3]
    assert order[0] == 1
    lexical, mode = rank_entries(texts, terms, query_vector=None, vectors=None, limit=3)
    assert mode == "lexical"
    # BM25 order, then catalog order for the rest.
    assert lexical[:2] == [1, 3] and lexical[2] == 0
    # A missing vector ranks lexically rather than guessing.
    _order, partial = rank_entries(
        texts, terms, query_vector=[1.0, 0.0], vectors=[*vectors[:3], None], limit=2
    )
    assert partial == "lexical"


def test_unwrap_call_tool_rules() -> None:
    builtins = {"read_file", "read_path"}
    mcp_ids = {"mcp.home.get_state"}

    def unwrap(arguments: dict[str, Any], parse_error: str | None = None) -> Any:
        return unwrap_call_tool(
            arguments, parse_error=parse_error, builtin_ids=builtins, mcp_ids=mcp_ids
        )

    built = unwrap({"id": "read_file", "arguments": {"file_id": 3}})
    assert (built.name, built.arguments) == ("read_file", {"file_id": 3})
    as_string = unwrap({"id": "read_file", "arguments": '{"file_id": 4}'})
    assert as_string.arguments == {"file_id": 4}
    remote = unwrap({"id": "mcp.home.get_state", "arguments": {"entity": "x"}})
    assert remote.name == "mcp"
    assert remote.arguments == {"server": "home", "tool": "get_state", "arguments": {"entity": "x"}}
    for arguments, code in (
        ({"id": "web_search", "arguments": {}}, "unknown_tool"),
        ({"id": "mcp.home.call_service", "arguments": {}}, "unknown_tool"),
        ({"id": "mcp", "arguments": {}}, "unknown_tool"),
        ({"id": "nonsense id", "arguments": {}}, "unknown_tool"),
        ({"id": "search_tools", "arguments": {}}, "invalid_tool_arguments"),
        ({"id": "read_file", "file_id": 3}, "invalid_tool_arguments"),
        ({"id": "read_file", "arguments": "[1]"}, "invalid_tool_arguments"),
        ({"id": "read_file", "arguments": "{bad"}, "invalid_tool_arguments"),
    ):
        result = unwrap(arguments)
        assert result.name is None and result.error_code == code, arguments
        assert result.error
    assert "search_tools" in unwrap({"id": "nope", "arguments": {}}).error
    assert unwrap({}, parse_error="Expecting value").error_code == "invalid_tool_arguments"


# -- the service -------------------------------------------------------------


def test_search_ranks_builtin_and_mcp_tools_with_hybrid_ranking() -> None:
    embedder = _Embedder()
    mcp = _Mcp([_mcp_tool("forecast", "Get the weather forecast for a city.")])
    service = _service(embedder, mcp, max_results=3)
    outcome = asyncio.run(
        service.search({"query": "weather forecast"}, tool_definitions(companion=False))
    )
    assert outcome.status == "ok"
    assert outcome.data["ranking"] == "hybrid"
    assert _ids(outcome)[0] == "mcp.home.forecast"
    assert len(_ids(outcome)) == 3
    assert outcome.content.startswith(
        '<tool_search query="weather forecast" count="3" more="true">'
    )
    assert (
        '<tool id="mcp.home.forecast" purpose="Get the weather forecast for a city." '
        'source="mcp" runs="after_approval"/>' in outcome.content
    )
    # The meta tools and the mcp tool are never hits.
    everything = asyncio.run(
        _service(embedder, mcp, max_results=50).search(
            {"query": "tool"}, tool_definitions(companion=False)
        )
    )
    assert not {"mcp", *META_TOOL_NAMES} & set(_ids(everything))
    assert "read_file" in _ids(everything)


def test_builtin_vectors_are_cached_per_model_and_text() -> None:
    embedder = _Embedder()
    service = _service(embedder)
    definitions = tool_definitions(companion=False)
    asyncio.run(service.search({"query": "read a file"}, definitions))
    first = len(embedder.batches[0])
    assert first == 1 + len([d for d in definitions if d["function"]["name"] != "mcp"])
    asyncio.run(service.search({"query": "save a memory"}, definitions))
    # Only the query is embedded the second time.
    assert embedder.batches[1] == ["save a memory"]
    other = _Embedder(model="other-model")
    asyncio.run(_service(other).search({"query": "x"}, definitions))
    assert len(other.batches[0]) == first


def test_embedding_failure_ranks_lexically() -> None:
    mcp = _Mcp([_mcp_tool("forecast", "Get the weather forecast.")])
    outcome = asyncio.run(
        _service(_Embedder(fail=True), mcp).search(
            {"query": "weather"}, tool_definitions(companion=False)
        )
    )
    assert outcome.data["ranking"] == "lexical"
    assert 'ranking="lexical"' in outcome.content
    assert _ids(outcome)[0] == "mcp.home.forecast"
    assert mcp.stored == []
    no_embedder = asyncio.run(
        _service(None, mcp).search({"query": "weather"}, tool_definitions(companion=False))
    )
    assert no_embedder.data["ranking"] == "lexical"


def test_mcp_vectors_are_embedded_lazily_when_stale() -> None:
    embedder = _Embedder()
    dimension = embedder.dimension
    fresh_vector = [0.0] * (dimension - 1) + [1.0]
    tools = [
        _mcp_tool("missing", "No vector yet."),
        _mcp_tool(
            "old_model",
            "Another model.",
            embedding=fresh_vector,
            embedding_model="older",
            embedding_hash="a" * 64,
        ),
        _mcp_tool(
            "old_dimension",
            "Another dimension.",
            embedding=[1.0, 0.0],
            embedding_model="fake-embed",
            embedding_hash="a" * 64,
        ),
        _mcp_tool(
            "changed",
            "A changed definition.",
            definition_hash="b" * 64,
            embedding=fresh_vector,
            embedding_model="fake-embed",
            embedding_hash="a" * 64,
        ),
        _mcp_tool(
            "fresh",
            "Up to date.",
            embedding=fresh_vector,
            embedding_model="fake-embed",
            embedding_hash="a" * 64,
        ),
    ]
    mcp = _Mcp(tools)
    outcome = asyncio.run(_service(embedder, mcp).search({"query": "vector"}, []))
    assert outcome.data["ranking"] == "hybrid"
    assert {item.name for item in mcp.stored} == {
        "missing",
        "old_model",
        "old_dimension",
        "changed",
    }
    stored = {item.name: item for item in mcp.stored}
    assert stored["changed"].definition_hash == "b" * 64
    assert all(item.model == "fake-embed" for item in mcp.stored)
    assert all(len(item.embedding) == dimension for item in mcp.stored)
    # One batch: the query first, then the stale tools.
    assert len(embedder.batches) == 1 and embedder.batches[0][0] == "vector"
    assert len(embedder.batches[0]) == 5


def test_get_tools_renders_builtin_mcp_and_unknown_ids() -> None:
    mcp = _Mcp([_mcp_tool("forecast", "Get the forecast.", permission="allow")])
    service = _service(None, mcp)
    definitions = tool_definitions(companion=False)
    outcome = asyncio.run(
        service.get(
            {"ids": ["read_file", "mcp.home.forecast", "web_magic", "mcp.home.gone"]},
            definitions,
        )
    )
    content = outcome.content
    assert content.startswith("<tools>\n") and content.endswith("\n</tools>")
    read_file = next(d for d in definitions if d["function"]["name"] == "read_file")
    schema = json.dumps(
        read_file["function"]["parameters"], ensure_ascii=False, separators=(",", ":")
    )
    assert '<tool id="read_file" source="builtin"><description>' in content
    assert schema.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") in content
    assert '<tool id="mcp.home.forecast" source="mcp" server="home" name="forecast"' in content
    assert 'runs="automatically"' in content and "call_tool(id, arguments)" in content
    assert '<tool id="web_magic" error="unknown_tool">Search with search_tools.</tool>' in content
    assert '<tool id="mcp.home.gone" error="unknown_tool">' in content
    bad = asyncio.run(service.get({"ids": []}, definitions))
    assert bad.status == "error" and bad.error_code == "invalid_tool_arguments"
    too_many = asyncio.run(service.get({"ids": ["a"] * 6}, definitions))
    assert too_many.error_code == "invalid_tool_arguments"
    empty_query = asyncio.run(service.search({"query": "   "}, definitions))
    assert empty_query.error_code == "invalid_tool_arguments"


# -- agent integration (no database) -------------------------------------------


def _agent(tool_search: ToolSearchService | None) -> AgentService:
    service = object.__new__(AgentService)
    service.web_search_provider = "none"
    service.web_fetch_provider = "none"
    service.quota = None
    service._unavailable_tools = {}
    service._withheld_tools = ()
    service.tool_search = tool_search
    service._searchable_definitions = ()
    return service


def _context() -> ProviderContext:
    tools = tool_definitions(companion=True)
    system = {"role": "system", "content": "# Companion persona: Vellum"}
    return ProviderContext(
        system_message=system,
        tools=tools,
        messages=[],
        source_entry_ids=[],
        cache_prefix_hash=prefix_hash(system, tools),
    )


def _names(tools: Sequence[dict[str, Any]]) -> list[str]:
    return [tool["function"]["name"] for tool in tools]


def test_flag_off_sends_the_normal_tool_list() -> None:
    baseline = object.__new__(AgentService)
    baseline.web_search_provider = "none"
    baseline.web_fetch_provider = "none"
    baseline.quota = None
    baseline._unavailable_tools = {}
    baseline._withheld_tools = ()
    before = asyncio.run(baseline._offered_tools_only(_context(), run_id=1))
    after = asyncio.run(_agent(None)._offered_tools_only(_context(), run_id=1))
    assert after == before
    assert "search_tools" not in _names(after.tools)
    assert after.cache_prefix_hash == prefix_hash(after.system_message, after.tools)


def test_flag_on_sends_only_the_meta_tools() -> None:
    agent = _agent(_service(max_results=7))
    context = asyncio.run(agent._offered_tools_only(_context(), run_id=1))
    assert context.tools == meta_tool_definitions(7)
    assert _names(context.tools) == ["search_tools", "get_tools", "call_tool"]
    assert "Returns 7 tool ids by default" in context.tools[0]["function"]["description"]
    assert context.cache_prefix_hash == prefix_hash(context.system_message, context.tools)
    # Withheld tools are reported as before and are not searchable.
    assert set(agent._withheld_tools) >= {"web_search", "web_fetch"}
    searchable = _names(agent._searchable_definitions)
    assert "read_file" in searchable
    assert not {"web_search", "web_fetch"} & set(searchable)
    # The definitions keep the companion form the conversation was created with.
    read_memory = next(
        tool for tool in agent._searchable_definitions if tool["function"]["name"] == "read_memory"
    )
    assert "scope" in read_memory["function"]["parameters"]["properties"]


def test_call_tool_is_unwrapped_and_invalid_ids_stay() -> None:
    mcp = _Mcp([_mcp_tool("forecast", "Get the forecast.")])
    agent = _agent(_service(None, mcp))
    asyncio.run(agent._offered_tools_only(_context(), run_id=1))
    calls = [
        ChatToolCall(
            call_id="c1",
            name=CALL_TOOL_NAME,
            arguments={"id": "read_path", "arguments": {"path": "/"}},
            extra_content={"google": {"thought_signature": "sig"}},
        ),
        ChatToolCall(
            call_id="c2",
            name=CALL_TOOL_NAME,
            arguments={"id": "mcp.home.forecast", "arguments": '{"city": "Taipei"}'},
        ),
        ChatToolCall(call_id="c3", name=CALL_TOOL_NAME, arguments={"id": "web_search"}),
        ChatToolCall(call_id="c4", name="read_file", arguments={"file_id": 1}),
    ]
    result = asyncio.run(agent._unwrap_tool_calls(ChatResult(text="", tool_calls=calls)))
    first, second, third, fourth = result.tool_calls
    assert (first.call_id, first.name, first.arguments) == ("c1", "read_path", {"path": "/"})
    assert first.extra_content == {"google": {"thought_signature": "sig"}}
    assert json.loads(first.raw_arguments) == {"path": "/"}
    assert second.name == "mcp" and second.call_id == "c2"
    assert second.arguments == {
        "server": "home",
        "tool": "forecast",
        "arguments": {"city": "Taipei"},
    }
    assert third == calls[2]
    assert fourth == calls[3]
    assert asyncio.run(agent._call_needs_approval(third)) is False
    error = asyncio.run(agent._tool_search_outcome(third))
    assert error is not None and error.error_code == "unknown_tool"
    assert "search_tools" in error.content


def test_validation_errors_append_the_schema_only_in_search_mode() -> None:
    agent = _agent(_service())
    asyncio.run(agent._offered_tools_only(_context(), run_id=1))
    call = ChatToolCall(call_id="c", name="read_file", arguments={"nope": 1})
    failed = ToolOutcome(
        content='<error code="invalid_tool_arguments">bad</error>',
        data={},
        status="error",
        error_code="invalid_tool_arguments",
    )
    hinted = agent._with_parameters_hint(call, failed)
    assert hinted.content.startswith(failed.content)
    assert '<parameters tool="read_file">' in hinted.content
    other = replace(failed, error_code="file_not_found")
    assert agent._with_parameters_hint(call, other) == other
    assert _agent(None)._with_parameters_hint(call, failed) == failed


# -- full turns through the API ------------------------------------------------


def _enable(client: TestClient) -> None:
    state = client.app.state  # type: ignore[attr-defined]
    state.settings = state.settings.model_copy(update={"agent_tool_search_enabled": True})


def _turn(client: TestClient, scripted: list[Any]) -> tuple[dict[str, Any], FakeChatGenerator]:
    generator = FakeChatGenerator(scripted)
    client.app.state.agent_chat_generator = generator  # type: ignore[attr-defined]
    conversation = client.post("/api/v1/agent/conversations", json={"title": "Search"}).json()
    response = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/messages",
        json={"content": "Find the right tool."},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json(), generator


def _results(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [entry for entry in body["entries"] if entry["kind"] == "pi.tool-result"]


def _assistant_calls(body: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for entry in body["entries"]:
        if entry["kind"] == "pi.assistant":
            for message in entry["model"]:
                calls.extend(message.get("tool_calls") or [])
    return calls


def test_search_get_and_call_a_builtin_tool(client: TestClient) -> None:
    _enable(client)
    body, generator = _turn(
        client,
        [
            tool_call_result("search_tools", {"query": "list folders"}, call_id="s1"),
            tool_call_result("get_tools", {"ids": ["read_path", "nope"]}, call_id="g1"),
            tool_call_result(
                "call_tool", {"id": "read_path", "arguments": {"path": "/"}}, call_id="c1"
            ),
            tool_call_result(
                "call_tool", {"id": "read_path", "arguments": {"bad": 1}}, call_id="c2"
            ),
            tool_call_result("call_tool", {"id": "web_search", "arguments": {}}, call_id="c3"),
            text_result("Done."),
        ],
    )
    assert body["run"]["status"] == "completed", body
    assert all(
        _names(request.tools) == ["search_tools", "get_tools", "call_tool"]
        for request in generator.requests
    )
    names = [call["function"]["name"] for call in _assistant_calls(body)]
    assert names == ["search_tools", "get_tools", "read_path", "read_path", "call_tool"]
    search, get, listed, invalid, unknown = _results(body)
    assert "<tool_search" in search["model"][0]["content"]
    assert "read_path" in [hit["id"] for hit in search["data"]["hits"]]
    assert '<tool id="read_path" source="builtin">' in get["model"][0]["content"]
    assert 'error="unknown_tool"' in get["model"][0]["content"]
    assert listed["data"]["status"] == "ok"
    assert invalid["data"]["error_code"] == "invalid_tool_arguments"
    assert '<parameters tool="read_path">' in invalid["model"][0]["content"]
    assert unknown["data"]["error_code"] == "unknown_tool"


def test_flag_off_turn_offers_the_normal_tools(client: TestClient) -> None:
    body, generator = _turn(client, [text_result("Hi.")])
    assert body["run"]["status"] == "completed"
    names = _names(generator.requests[0].tools)
    assert "read_file" in names and not META_TOOL_NAMES & set(names)


def _connect(client: TestClient, server: FakeMcpServer) -> dict[str, Any]:
    client.app.state.mcp_client = server.client()  # type: ignore[attr-defined]
    response = client.post(
        SERVERS,
        json={"display_name": "Home", "url": URL, "auth_kind": "bearer", "token": TOKEN},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _tool_rows(engine: Engine, user_id: int) -> dict[str, dict[str, Any]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT name, embedding IS NOT NULL AS has_vector, embedding_model, "
                "embedding_hash, definition_hash FROM mcp_server_tool WHERE user_id = :user_id"
            ),
            {"user_id": user_id},
        ).mappings()
        return {row["name"]: dict(row) for row in rows}


def test_mcp_tools_are_searched_embedded_and_called_with_approval(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    _enable(client)
    server = FakeMcpServer(token=TOKEN)
    slug = _connect(client, server)["slug"]
    assert all(
        not row["has_vector"] for row in _tool_rows(owner_engine, root_account.user_id).values()
    )
    body, generator = _turn(
        client,
        [
            tool_call_result("search_tools", {"query": "state of an entity"}, call_id="s1"),
            tool_call_result(
                "call_tool",
                {"id": f"mcp.{slug}.get_state", "arguments": {"entity": "light.k"}},
                call_id="c1",
            ),
            tool_call_result(
                "call_tool",
                {"id": f"mcp.{slug}.call_service", "arguments": {"entity": "switch.h"}},
                call_id="c2",
            ),
            text_result("Done."),
        ],
    )
    assert "mcp" not in _names(generator.requests[0].tools)
    search, got_state = _results(body)
    hits = {hit["id"]: hit for hit in search["data"]["hits"]}
    assert hits[f"mcp.{slug}.get_state"]["source"] == "mcp"
    assert search["data"]["ranking"] == "hybrid"
    assert got_state["data"]["mcp_mode"] == "call"
    assert server.calls[0]["params"]["arguments"] == {"entity": "light.k"}
    # The Ask tool waits for the person, exactly like a direct mcp call.
    assert body["run"]["status"] == "waiting"
    (approval,) = body["pending_approvals"]
    assert approval["tool_name"] == "mcp"
    assert approval["preview"]["mcp_tool"] == "call_service"
    rows = _tool_rows(owner_engine, root_account.user_id)
    runtime = client.app.state.ai_runtime  # type: ignore[attr-defined]
    for row in rows.values():
        assert row["has_vector"]
        assert row["embedding_model"] == runtime.embedder.model_name
        assert row["embedding_hash"] == row["definition_hash"]
    approved = client.post(
        f"/api/v1/agent/approvals/{approval['id']}/approve",
        headers={"Accept": "application/json"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["run"]["status"] == "completed"
    assert server.calls[-1]["params"]["name"] == "call_service"


def test_mcp_vector_write_is_guarded_by_the_definition_hash(
    client: TestClient,
    root_account: UserClient,
    owner_engine: Engine,
) -> None:
    server = FakeMcpServer(token=TOKEN)
    slug = _connect(client, server)["slug"]
    mcp = build_mcp_agent_service(
        client.app.state,  # type: ignore[attr-defined]
        user_id=root_account.user_id,
        role=root_account.role,
    )
    tools = client.portal.call(mcp.searchable_tools)
    assert {tool.name for tool in tools} == {"get_state", "call_service"}
    current = {tool.name: tool.definition_hash for tool in tools}

    async def store() -> None:
        await mcp.store_tool_embeddings(
            [
                McpToolEmbedding(
                    server_slug=slug,
                    name="get_state",
                    definition_hash=current["get_state"],
                    embedding=[3.0, 4.0],
                    model="m",
                ),
                McpToolEmbedding(
                    server_slug=slug,
                    name="call_service",
                    definition_hash="f" * 64,
                    embedding=[1.0, 0.0],
                    model="m",
                ),
            ]
        )

    client.portal.call(store)
    rows = _tool_rows(owner_engine, root_account.user_id)
    assert rows["get_state"]["has_vector"] and rows["get_state"]["embedding_model"] == "m"
    assert not rows["call_service"]["has_vector"]
    stored = {tool.name: tool for tool in client.portal.call(mcp.searchable_tools)}
    vector = stored["get_state"].embedding
    assert vector is not None and abs(vector[0] - 0.6) < 1e-3 and abs(vector[1] - 0.8) < 1e-3


def test_migration_adds_the_tool_vector_columns(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        columns = {
            row["column_name"]: row
            for row in connection.execute(
                text(
                    "SELECT column_name, is_nullable, udt_name, character_maximum_length "
                    "FROM information_schema.columns WHERE table_name = 'mcp_server_tool'"
                )
            ).mappings()
        }
    assert columns["embedding"]["udt_name"] == "halfvec"
    assert columns["embedding_model"]["character_maximum_length"] == 128
    assert columns["embedding_hash"]["character_maximum_length"] == 64
    assert all(
        columns[name]["is_nullable"] == "YES"
        for name in ("embedding", "embedding_model", "embedding_hash")
    )


def test_search_limit_and_offset_widen_recall_and_page_on() -> None:
    embedder = _Embedder()
    definitions = tool_definitions(companion=False)
    service = _service(embedder, max_results=3)
    first = asyncio.run(service.search({"query": "file"}, definitions))
    wide = asyncio.run(service.search({"query": "file", "limit": 6}, definitions))
    page = asyncio.run(service.search({"query": "file", "limit": 3, "offset": 3}, definitions))
    assert len(_ids(first)) == 3
    assert _ids(wide)[:3] == _ids(first)
    # The next page is exactly the rest of the wider ranking.
    assert _ids(page) == _ids(wide)[3:6]
    assert 'offset="3"' in page.content
    assert 'more="true"' in first.content
    assert page.data["offset"] == 3 and page.data["more"] is True
    # A page past the end is empty and says nothing more follows.
    tail = asyncio.run(service.search({"query": "file", "offset": 500}, definitions))
    assert _ids(tail) == [] and tail.data["more"] is False
    for bad in ({"limit": 0}, {"limit": 31}, {"limit": "5"}, {"offset": -1}, {"limit": True}):
        outcome = asyncio.run(service.search({"query": "file", **bad}, definitions))
        assert outcome.status == "error"
        assert outcome.error_code == "invalid_tool_arguments"
    schema = meta_tool_definitions(10)[0]["function"]["parameters"]["properties"]
    assert schema["limit"]["maximum"] == 30 and "offset" in schema
