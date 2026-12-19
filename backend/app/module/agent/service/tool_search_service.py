"""The agent's tool search: pool, vectors, ranking, and results.

The pool is the run's offered built-in tools (the ``mcp`` tool and the meta
tools excluded) plus the account's usable MCP tools. Built-in vectors live in
a process-level cache keyed by the embedding model, its dimension, and the
SHA-256 of the index text; the tool text is versioned in code and the vectors
depend only on the deployment's embedding model. MCP vectors live on the
owner-only ``mcp_server_tool`` row: a missing or stale one (another model,
dimension, or definition) is embedded with the query in one call, with no
database session open, and written back guarded by its ``definition_hash``.
Any embedding failure ranks lexically; the search itself never fails on it.
"""

import hashlib
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any

from app.module.agent.domain.agent_domain import ToolOutcome
from app.module.agent.domain.tool_catalog import TOOL_SPECS
from app.module.agent.domain.tool_search_domain import (
    GET_TOOLS_MAX_IDS,
    GET_TOOLS_NAME,
    QUERY_MAX_CHARS,
    SEARCH_TOOLS_LIMIT_MAX,
    SEARCH_TOOLS_NAME,
    Ranking,
    ToolEntry,
    Unwrapped,
    builtin_entry,
    call_tool_target,
    mcp_entry,
    mcp_tool_id,
    parse_tool_id,
    query_terms,
    rank_entries,
    render_builtin_tool,
    render_parameters_hint,
    render_search,
    render_tools,
    render_unknown_tool,
    unwrap_call_tool,
)
from app.module.agent.domain.xml_domain import attributes, clip, clipped_text
from app.module.agent.protocol.mcp_protocol import McpAgentToolsProtocol
from app.module.agent.protocol.tool_search_protocol import (
    ToolSearchEmbedderProtocol,
    ToolSearchEmbeddingQuotaProtocol,
)
from app.module.agent.service.mcp_tools import render_search_tool, search_tool_value
from app.module.mcp.schema.mcp_agent_schema import (
    McpAgentTool,
    McpSearchableTool,
    McpToolEmbedding,
)
from app.shared.cpu_runner import CpuRunner, run_inline
from app.shared.unit_vector import to_unit_half

logger = logging.getLogger(__name__)

_SUMMARIES = {spec.name: spec.summary for spec in TOOL_SPECS}
_ERROR_DETAIL_CHARS = 1_000
# Process-level built-in vectors: (model, dimension, sha256(index text)) to
# the fp16 unit vector. The key set is small (each offered tool in its plain
# and companion form, per model); the cap only guards against churn.
_BUILTIN_VECTOR_CAP = 1_024
_builtin_vectors: dict[tuple[str, int, str], list[float]] = {}


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_stale(tool: McpSearchableTool, model: str, dimension: int) -> bool:
    return (
        tool.embedding is None
        or tool.embedding_model != model
        or len(tool.embedding) != dimension
        or tool.embedding_hash != tool.definition_hash
    )


def _error(name: str, code: str, detail: str, started: float) -> ToolOutcome:
    """An error outcome in the registry's shape (``<error code>`` + UI data)."""
    normalized = " ".join(detail.split())
    return ToolOutcome(
        content=(
            f"<error{attributes({'code': code})}>"
            f"{clipped_text(normalized, _ERROR_DETAIL_CHARS)}</error>"
        ),
        data={
            "tool": name,
            "status": "error",
            "error_code": code,
            "detail": clip(normalized, _ERROR_DETAIL_CHARS),
            "duration_ms": _elapsed_ms(started),
        },
        status="error",
        error_code=code,
    )


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


class ToolSearchService:
    """Search, read, and resolve the run's tools by id for one account."""

    def __init__(
        self,
        *,
        embedder: ToolSearchEmbedderProtocol | None,
        mcp: McpAgentToolsProtocol | None,
        max_results: int,
        quota: ToolSearchEmbeddingQuotaProtocol | None = None,
        cpu_runner: CpuRunner = run_inline,
    ) -> None:
        self.embedder = embedder
        self.mcp = mcp
        self.max_results = max_results
        self.quota = quota
        self.cpu_runner = cpu_runner

    # -- pool ---------------------------------------------------------------

    @staticmethod
    def builtin_entries(definitions: Sequence[Mapping[str, Any]]) -> list[ToolEntry]:
        """Entries of the offered built-in definitions, in catalog order."""
        entries: list[ToolEntry] = []
        for definition in definitions:
            function = definition.get("function")
            name = function.get("name") if isinstance(function, Mapping) else None
            entry = builtin_entry(definition, _SUMMARIES.get(str(name), ""))
            if entry is not None:
                entries.append(entry)
        return entries

    async def _mcp_tools(self) -> list[McpSearchableTool]:
        if self.mcp is None:
            return []
        try:
            return list(await self.mcp.searchable_tools())
        except Exception:
            logger.warning("tool search: mcp tool lookup failed; searching built-in tools only")
            return []

    # -- vectors ------------------------------------------------------------

    async def _vectors(
        self,
        query: str,
        builtins: Sequence[ToolEntry],
        mcp_tools: Sequence[McpSearchableTool],
        mcp_entries: Sequence[ToolEntry],
    ) -> tuple[list[float] | None, list[list[float] | None] | None]:
        """The query vector and one vector per entry (built-ins, then MCP).

        ``(None, None)`` when there is no embedder, the allowance is spent,
        or embedding fails: the caller then ranks lexically.
        """
        embedder = self.embedder
        if embedder is None or embedder.dimension <= 0:
            return None, None
        model, dimension = embedder.model_name, embedder.dimension
        builtin_keys = [(model, dimension, _text_hash(entry.index_text)) for entry in builtins]
        missing_builtins = [
            index for index, key in enumerate(builtin_keys) if key not in _builtin_vectors
        ]
        stale_mcp = [
            index for index, tool in enumerate(mcp_tools) if _is_stale(tool, model, dimension)
        ]
        texts = [query]
        texts.extend(builtins[index].index_text for index in missing_builtins)
        texts.extend(mcp_entries[index].index_text for index in stale_mcp)
        # The account pays for its query and its own MCP tools; the built-in
        # vectors are shared by the whole process.
        characters = len(query) + sum(len(mcp_entries[index].index_text) for index in stale_mcp)
        if self.quota is not None and not await self.quota.embedding_allowed(characters):
            logger.info("tool search: embedding allowance exhausted; ranking lexically")
            return None, None
        try:
            raw = await embedder.embed(texts)
            if len(raw) != len(texts) or any(len(vector) != dimension for vector in raw):
                raise ValueError("embedding count or dimension mismatch")
            vectors = [to_unit_half(vector) for vector in raw]
        except Exception as exc:
            logger.warning(
                "tool search: embedding failed; ranking lexically: %s", type(exc).__name__
            )
            return None, None
        if self.quota is not None:
            await self.quota.record_embedding(characters)
        offset = 1
        if len(_builtin_vectors) + len(missing_builtins) > _BUILTIN_VECTOR_CAP:
            _builtin_vectors.clear()
        for index in missing_builtins:
            _builtin_vectors[builtin_keys[index]] = vectors[offset]
            offset += 1
        fresh_mcp: dict[int, list[float]] = {}
        for index in stale_mcp:
            fresh_mcp[index] = vectors[offset]
            offset += 1
        await self._store_mcp(mcp_tools, fresh_mcp, model)
        entry_vectors: list[list[float] | None] = [
            _builtin_vectors.get(key) for key in builtin_keys
        ]
        entry_vectors.extend(
            fresh_mcp.get(index, tool.embedding) for index, tool in enumerate(mcp_tools)
        )
        return vectors[0], entry_vectors

    async def _store_mcp(
        self,
        mcp_tools: Sequence[McpSearchableTool],
        fresh: Mapping[int, list[float]],
        model: str,
    ) -> None:
        if not fresh or self.mcp is None:
            return
        items = [
            McpToolEmbedding(
                server_slug=mcp_tools[index].server_slug,
                name=mcp_tools[index].name,
                definition_hash=mcp_tools[index].definition_hash,
                embedding=vector,
                model=model,
            )
            for index, vector in fresh.items()
        ]
        try:
            await self.mcp.store_tool_embeddings(items)
        except Exception:
            # The vectors still rank this search; the next one embeds again.
            logger.warning("tool search: storing mcp tool vectors failed")

    # -- search and read (run_code host functions, retired meta tools) ------

    async def search(
        self,
        arguments: Mapping[str, Any],
        definitions: Sequence[Mapping[str, Any]],
    ) -> ToolOutcome:
        """Run ``search_tools``: the top hits of the run's searchable tools."""
        started = time.perf_counter()
        raw_query = arguments.get("query")
        extra = sorted(key for key in arguments if key not in {"query", "limit", "offset"})
        if not isinstance(raw_query, str) or extra:
            return _error(
                SEARCH_TOOLS_NAME,
                "invalid_tool_arguments",
                "search_tools takes query (what you want to do, in a few words) and "
                "optionally limit and offset.",
                started,
            )
        limit = _whole_number(arguments.get("limit"), default=self.max_results)
        offset = _whole_number(arguments.get("offset"), default=0)
        explicit_limit = arguments.get("limit") is not None
        if limit is None or (explicit_limit and not 1 <= limit <= SEARCH_TOOLS_LIMIT_MAX):
            return _error(
                SEARCH_TOOLS_NAME,
                "invalid_tool_arguments",
                f"limit must be a whole number from 1 to {SEARCH_TOOLS_LIMIT_MAX}.",
                started,
            )
        if offset is None or offset < 0:
            return _error(
                SEARCH_TOOLS_NAME,
                "invalid_tool_arguments",
                "offset must be a whole number of 0 or more.",
                started,
            )
        query = " ".join(raw_query.split())
        if not query or len(query) > QUERY_MAX_CHARS:
            return _error(
                SEARCH_TOOLS_NAME,
                "invalid_tool_arguments",
                f"query must contain between 1 and {QUERY_MAX_CHARS} characters.",
                started,
            )
        hits, ranking, more = await self.ranked(query, definitions, limit=limit, offset=offset)
        content, data = render_search(query, hits, ranking, offset=offset, more=more)
        return ToolOutcome(
            content=content,
            data={
                **data,
                "status": "ok",
                "duration_ms": _elapsed_ms(started),
                "truncated": False,
            },
        )

    async def ranked(
        self,
        query: str,
        definitions: Sequence[Mapping[str, Any]],
        *,
        limit: int,
        offset: int = 0,
    ) -> tuple[list[ToolEntry], Ranking, bool]:
        """One page of the run's searchable tools ranked for ``query``.

        Returns the hits, how they were ranked, and whether more follow.
        """
        builtins = self.builtin_entries(definitions)
        mcp_tools = await self._mcp_tools()
        mcp_entries = [
            mcp_entry(
                server_slug=tool.server_slug,
                name=tool.name,
                title=tool.title,
                description=tool.description,
                input_schema=tool.input_schema,
                permission=tool.permission,
            )
            for tool in mcp_tools
        ]
        entries = [*builtins, *mcp_entries]
        query_vector, vectors = await self._vectors(query, builtins, mcp_tools, mcp_entries)
        order, ranking = await self.cpu_runner(
            _rank,
            [entry.index_text for entry in entries],
            query_terms(query),
            query_vector,
            vectors,
            offset + limit,
        )
        page = order[offset:]
        return [entries[index] for index in page], ranking, offset + limit < len(entries)

    async def describe(
        self,
        ids: Sequence[str],
        definitions: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Each id's full description and parameter schema, as plain values.

        A built-in tool gives its definition's description and parameters; an
        MCP tool its clipped description and input schema, marked untrusted;
        an id outside the run's searchable tools says so.
        """
        builtins = {entry.id: entry for entry in self.builtin_entries(definitions)}
        servers = await self._mcp_servers(ids)
        values: list[dict[str, Any]] = []
        for tool_id in ids:
            parsed = parse_tool_id(tool_id)
            if parsed is not None and parsed.source == "builtin" and tool_id in builtins:
                entry = builtins[tool_id]
                values.append(
                    {
                        "id": entry.id,
                        "description": entry.description,
                        "parameters": entry.parameters,
                    }
                )
                continue
            if parsed is not None and parsed.source == "mcp" and parsed.server is not None:
                tool = servers.get((parsed.server, parsed.name))
                if tool is not None:
                    values.append(search_tool_value(tool_id, parsed.server, tool))
                    continue
            values.append(
                {
                    "id": tool_id[:200],
                    "error": "No tool has this id in this conversation; find ids with "
                    "search_tools.",
                }
            )
        return values

    async def get(
        self,
        arguments: Mapping[str, Any],
        definitions: Sequence[Mapping[str, Any]],
    ) -> ToolOutcome:
        """Run ``get_tools``: each id's full description and schema, in order."""
        started = time.perf_counter()
        ids = arguments.get("ids")
        extra = sorted(key for key in arguments if key != "ids")
        if isinstance(ids, str):
            ids = [ids]
        if (
            extra
            or not isinstance(ids, list)
            or not 1 <= len(ids) <= GET_TOOLS_MAX_IDS
            or not all(isinstance(item, str) for item in ids)
        ):
            return _error(
                GET_TOOLS_NAME,
                "invalid_tool_arguments",
                f"get_tools takes ids: a list of 1 to {GET_TOOLS_MAX_IDS} tool ids exactly "
                "as search_tools returned them.",
                started,
            )
        builtins = {entry.id: entry for entry in self.builtin_entries(definitions)}
        wanted = [str(item) for item in ids]
        servers = await self._mcp_servers(wanted)
        blocks: list[str] = []
        shown: list[dict[str, str]] = []
        for tool_id in wanted:
            parsed = parse_tool_id(tool_id)
            block: str | None = None
            source = "builtin"
            if parsed is not None and parsed.source == "builtin" and tool_id in builtins:
                block = render_builtin_tool(builtins[tool_id])
            elif parsed is not None and parsed.source == "mcp" and parsed.server is not None:
                tool = servers.get((parsed.server, parsed.name))
                if tool is not None:
                    block = render_search_tool(tool_id, parsed.server, tool)
                    source = "mcp"
            if block is None:
                blocks.append(render_unknown_tool(tool_id))
                shown.append({"id": tool_id[:200], "source": "unknown"})
            else:
                blocks.append(block)
                shown.append({"id": tool_id, "source": source})
        return ToolOutcome(
            content=render_tools(blocks),
            data={
                "tool": GET_TOOLS_NAME,
                "tools": shown,
                "status": "ok",
                "duration_ms": _elapsed_ms(started),
                "truncated": False,
            },
        )

    async def _mcp_servers(self, ids: Sequence[str]) -> dict[tuple[str, str], McpAgentTool]:
        """The usable MCP tools named by ``ids``, by (server slug, tool name)."""
        wanted = {
            (parsed.server, parsed.name)
            for parsed in (parse_tool_id(tool_id) for tool_id in ids)
            if parsed is not None and parsed.source == "mcp" and parsed.server is not None
        }
        if not wanted or self.mcp is None:
            return {}
        try:
            servers = await self.mcp.catalog()
        except Exception:
            logger.warning("tool search: mcp catalog lookup failed")
            return {}
        return {
            (server.slug, tool.name): tool
            for server in servers
            for tool in server.tools
            if (server.slug, tool.name) in wanted
        }

    async def unwrap(
        self,
        arguments: Mapping[str, Any],
        *,
        parse_error: str | None,
        definitions: Sequence[Mapping[str, Any]],
    ) -> Unwrapped:
        """Resolve one ``call_tool`` against the run's searchable tools.

        The account's MCP tools are read only when the id names one.
        """
        builtin_ids = {entry.id for entry in self.builtin_entries(definitions)}
        mcp_ids: set[str] = set()
        target = call_tool_target(arguments) if parse_error is None else None
        if target is not None and target.source == "mcp":
            mcp_ids = {mcp_tool_id(tool.server_slug, tool.name) for tool in await self._mcp_tools()}
        return unwrap_call_tool(
            arguments,
            parse_error=parse_error,
            builtin_ids=builtin_ids,
            mcp_ids=mcp_ids,
        )

    def invalid_call(self, unwrapped: Unwrapped, name: str) -> ToolOutcome:
        """The error outcome of a ``call_tool`` that could not be resolved."""
        return _error(
            name,
            unwrapped.error_code or "invalid_tool_arguments",
            unwrapped.error or "call_tool could not be resolved; search with search_tools.",
            time.perf_counter(),
        )

    def parameters_hint(
        self,
        name: str,
        definitions: Sequence[Mapping[str, Any]],
    ) -> str | None:
        """The parameter schema appended to a failed built-in call, if searchable."""
        for entry in self.builtin_entries(definitions):
            if entry.id == name:
                return render_parameters_hint(name, entry.parameters)
        return None


def _whole_number(value: object, *, default: int) -> int | None:
    """An optional integer argument; ``None`` when it is not a whole number."""
    if value is None:
        return default
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _rank(
    texts: list[str],
    terms: list[str],
    query_vector: list[float] | None,
    vectors: list[list[float] | None] | None,
    limit: int,
) -> tuple[list[int], str]:
    return rank_entries(
        texts,
        terms,
        query_vector=query_vector,
        vectors=vectors,
        limit=limit,
    )


__all__ = ["ToolSearchService"]
