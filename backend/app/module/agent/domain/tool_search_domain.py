"""Tool search: three meta tools in place of the whole tool list (experimental).

With ``APSOR_AGENT_TOOL_SEARCH_ENABLED`` the provider is sent only
``search_tools``, ``get_tools``, and ``call_tool``. Every offered built-in tool
and every usable MCP tool of the account is a searchable entry with an id: a
built-in tool's id is its name, an MCP tool's is ``mcp.<server>.<tool>``.

Ranking reuses the archive's rule unchanged: the vector order (dot product of
fp16 unit vectors), BM25 over the pool's index texts with the CJK fallback,
reciprocal rank fusion (``app.shared.text.bm25.rerank_candidates``), then the
top N with no threshold. Without vectors the order is BM25, then catalog
order (``ranking="lexical"``).

A valid ``call_tool`` is rewritten into the real call before the assistant
entry is stored (``unwrap_call_tool``), so approvals, permissions, and tool
cards work exactly as for a direct call. This module is pure.
"""

import json
import re
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.module.agent.domain.tool_catalog import MCP_TOOL_NAME, MCP_TOOL_NAMES
from app.module.agent.domain.xml_domain import attributes, xml_text
from app.shared.text.bm25 import candidate_bm25_with_fallback, rerank_candidates
from app.shared.text.ngram import unique_query_terms

SEARCH_TOOLS_NAME = "search_tools"
GET_TOOLS_NAME = "get_tools"
CALL_TOOL_NAME = "call_tool"
META_TOOL_NAMES = frozenset({SEARCH_TOOLS_NAME, GET_TOOLS_NAME, CALL_TOOL_NAME})
# Never ids in the index: the meta tools themselves and the mcp tool (with its
# retired aliases), whose tools are indexed one by one instead.
NOT_INDEXED = META_TOOL_NAMES | MCP_TOOL_NAMES

QUERY_MAX_CHARS = 500
GET_TOOLS_MAX_IDS = 5
# The most hits one search_tools call may ask for. It bounds one result's
# length, never which tools rank: the model widens recall with limit, or pages
# on with offset.
SEARCH_TOOLS_LIMIT_MAX = 30
MCP_PURPOSE_CHARS = 60
MCP_ID_PREFIX = "mcp"
_TOOL_ID_MAX_CHARS = 200

_BUILTIN_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MCP_SLUG = re.compile(r"^[a-z0-9_-]{1,32}$")
_MCP_TOOL = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s|(?<=[。！？])")

Source = Literal["builtin", "mcp"]
Ranking = Literal["hybrid", "lexical"]

SEARCH_TOOLS_DESCRIPTION = (
    "Find tools by what you want to do. Returns {limit} tool ids by default, "
    "best first, each with a few-word purpose. Read a tool with get_tools before "
    "its first call. When nothing fits, search again with other words, raise "
    "limit to see more, or pass offset for the next page."
)
GET_TOOLS_DESCRIPTION = (
    "Read the full description and parameter schema of tools by the ids search_tools returned."
)
CALL_TOOL_DESCRIPTION = (
    "Run one tool by id with arguments that match its parameter schema. The "
    "tool's own approval rules still apply."
)
UNKNOWN_TOOL_TEXT = "Search with search_tools."


def meta_tool_definitions(max_results: int) -> list[dict[str, Any]]:
    """The three OpenAI-style definitions sent in place of the tool list."""
    return [
        _function(
            SEARCH_TOOLS_NAME,
            SEARCH_TOOLS_DESCRIPTION.format(limit=max_results),
            {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": QUERY_MAX_CHARS,
                        "description": "What you want to do, in a few words.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": SEARCH_TOOLS_LIMIT_MAX,
                        "description": f"How many tools to return (default {max_results}).",
                    },
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Ranked tools to skip, for the next page (default 0).",
                    },
                },
                "required": ["query"],
            },
        ),
        _function(
            GET_TOOLS_NAME,
            GET_TOOLS_DESCRIPTION,
            {
                "type": "object",
                "properties": {
                    "ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": GET_TOOLS_MAX_IDS,
                        "description": "Tool ids exactly as search_tools returned them.",
                    }
                },
                "required": ["ids"],
            },
        ),
        _function(
            CALL_TOOL_NAME,
            CALL_TOOL_DESCRIPTION,
            {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The tool id."},
                    "arguments": {
                        "type": "object",
                        "description": "The tool's arguments, matching its parameter schema.",
                    },
                },
                "required": ["id", "arguments"],
            },
        ),
    ]


def _function(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


@dataclass(frozen=True, slots=True)
class ToolEntry:
    """One searchable tool: its id, purpose, definition, and index text."""

    id: str
    purpose: str
    description: str
    parameters: dict[str, Any]
    source: Source
    index_text: str
    # MCP only: "automatically" or "after_approval".
    runs: str | None = None


@dataclass(frozen=True, slots=True)
class ToolId:
    """A parsed tool id: a built-in name, or an MCP server slug and tool name."""

    source: Source
    name: str
    server: str | None = None


def mcp_tool_id(server_slug: str, tool_name: str) -> str:
    return f"{MCP_ID_PREFIX}.{server_slug}.{tool_name}"


def parse_tool_id(value: object) -> ToolId | None:
    """Parse ``name`` or ``mcp.<slug>.<tool>``; ``None`` when it is neither.

    A slug never has a dot, so an MCP id splits on its first two dots and the
    tool name keeps any later dots.
    """
    if not isinstance(value, str) or not value or len(value) > _TOOL_ID_MAX_CHARS:
        return None
    if value.startswith(MCP_ID_PREFIX + "."):
        parts = value.split(".", 2)
        if len(parts) != 3 or not _MCP_SLUG.match(parts[1]) or not _MCP_TOOL.match(parts[2]):
            return None
        return ToolId(source="mcp", name=parts[2], server=parts[1])
    if not _BUILTIN_NAME.match(value):
        return None
    return ToolId(source="builtin", name=value)


def index_text(
    tool_id: str,
    purpose: str,
    description: str,
    parameters: Mapping[str, Any],
) -> str:
    """The one text a tool is embedded and BM25-scored by.

    The id with ``_`` and ``.`` as spaces, the purpose, the description, and
    one ``name: description`` line per parameter, flattened one level into the
    properties of an object (or an array of objects) parameter.
    """
    lines = [tool_id.replace("_", " ").replace(".", " "), purpose, description]
    lines.extend(_parameter_lines(parameters))
    return "\n".join(" ".join(line.split()) for line in lines if line and line.strip())


def _parameter_lines(parameters: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for name, prop in _properties(parameters).items():
        lines.append(f"{name}: {_description(prop)}")
        nested = _properties(prop)
        if not nested and isinstance(prop, Mapping):
            nested = _properties(prop.get("items"))
        lines.extend(f"{name}.{child}: {_description(value)}" for child, value in nested.items())
    return lines


def _properties(schema: object) -> dict[str, Any]:
    if not isinstance(schema, Mapping):
        return {}
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return {}
    return {str(key): value for key, value in properties.items()}


def _description(schema: object) -> str:
    if isinstance(schema, Mapping):
        value = schema.get("description")
        if isinstance(value, str):
            return value
    return ""


def first_sentence(text: str) -> str:
    collapsed = " ".join(text.split())
    return _SENTENCE_END.split(collapsed, maxsplit=1)[0].strip()


def mcp_purpose(title: str | None, description: str) -> str:
    """The title, else the first sentence of the description: one line, clipped."""
    text = " ".join((title or "").split()) or first_sentence(description)
    if len(text) <= MCP_PURPOSE_CHARS:
        return text
    return text[: MCP_PURPOSE_CHARS - 1].rstrip() + "…"


def builtin_entry(definition: Mapping[str, Any], summary: str) -> ToolEntry | None:
    """The entry of one offered built-in definition (``None`` if not indexed)."""
    function = definition.get("function")
    if not isinstance(function, Mapping):
        return None
    name = function.get("name")
    if not isinstance(name, str) or name in NOT_INDEXED:
        return None
    description = str(function.get("description") or "")
    raw_parameters = function.get("parameters")
    parameters = dict(raw_parameters) if isinstance(raw_parameters, Mapping) else {}
    purpose = summary or first_sentence(description)
    return ToolEntry(
        id=name,
        purpose=purpose,
        description=description,
        parameters=parameters,
        source="builtin",
        index_text=index_text(name, purpose, description, parameters),
    )


def mcp_entry(
    *,
    server_slug: str,
    name: str,
    title: str | None,
    description: str,
    input_schema: Mapping[str, Any],
    permission: str,
) -> ToolEntry:
    tool_id = mcp_tool_id(server_slug, name)
    purpose = mcp_purpose(title, description)
    parameters = dict(input_schema)
    return ToolEntry(
        id=tool_id,
        purpose=purpose,
        description=description,
        parameters=parameters,
        source="mcp",
        index_text=index_text(tool_id, purpose, description, parameters),
        runs="automatically" if permission == "allow" else "after_approval",
    )


def query_terms(query: str) -> list[str]:
    """Query terms built exactly as archive search builds them."""
    return unique_query_terms(" ".join(query.split()))


def dot(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def rank_entries(
    texts: Sequence[str],
    terms: Sequence[str],
    *,
    query_vector: Sequence[float] | None,
    vectors: Sequence[Sequence[float] | None] | None,
    limit: int,
) -> tuple[list[int], Ranking]:
    """Indices of the top ``limit`` entries and how they were ranked.

    With a query vector and a vector for every entry (all of its dimension):
    vector order by dot product, then ``rerank_candidates`` (BM25 with the
    CJK fallback, RRF k=60), sorted by the fused score, ties by vector rank,
    then catalog order. Otherwise BM25, ties by catalog order.
    """
    count = len(texts)
    keyed = dict(enumerate(texts))
    usable = (
        query_vector is not None
        and vectors is not None
        and len(vectors) == count
        and all(vector is not None and len(vector) == len(query_vector) for vector in vectors)
    )
    if usable:
        assert query_vector is not None and vectors is not None
        scores = [dot(query_vector, vector or ()) for vector in vectors]
        vector_order = sorted(range(count), key=lambda index: (-scores[index], index))
        vector_rank = {index: rank for rank, index in enumerate(vector_order)}
        _text_scores, _terms, fused = rerank_candidates(vector_order, keyed, terms)
        order = sorted(
            range(count),
            key=lambda index: (-fused.get(index, 0.0), vector_rank[index], index),
        )
        return order[:limit], "hybrid"
    text_scores, _terms = candidate_bm25_with_fallback(keyed, terms)
    order = sorted(range(count), key=lambda index: (-text_scores.get(index, 0.0), index))
    return order[:limit], "lexical"


@dataclass(frozen=True, slots=True)
class Unwrapped:
    """The real call a ``call_tool`` stands for, or why it cannot run."""

    name: str | None = None
    arguments: dict[str, Any] | None = None
    error_code: str | None = None
    error: str | None = None


def call_tool_target(arguments: Mapping[str, Any]) -> ToolId | None:
    """The parsed id of a ``call_tool`` call, if it has a well-formed one."""
    return parse_tool_id(arguments.get("id"))


def unwrap_call_tool(
    arguments: Mapping[str, Any],
    *,
    parse_error: str | None,
    builtin_ids: Container[str],
    mcp_ids: Container[str],
) -> Unwrapped:
    """Rewrite ``call_tool(id, arguments)`` into the real call, or explain why not.

    A built-in id becomes that tool with ``arguments``; an MCP id becomes
    ``mcp(server, tool, arguments)``. ``arguments`` may arrive as a JSON
    string. An id outside the run's searchable tools, a meta tool id, or
    malformed arguments stay a ``call_tool`` whose error says what to do.
    """
    if parse_error is not None:
        return Unwrapped(
            error_code="invalid_tool_arguments",
            error=(
                f"The call_tool arguments are not valid JSON ({parse_error}). Send "
                "call_tool with id and arguments as a JSON object."
            ),
        )
    extra = sorted(key for key in arguments if key not in {"id", "arguments"})
    if extra:
        return Unwrapped(
            error_code="invalid_tool_arguments",
            error=(
                f"call_tool takes only id and arguments; put {', '.join(extra)} inside arguments."
            ),
        )
    raw_id = arguments.get("id")
    parsed = parse_tool_id(raw_id)
    tool_id = raw_id if isinstance(raw_id, str) else ""
    if parsed is not None and parsed.source == "builtin" and parsed.name in META_TOOL_NAMES:
        return Unwrapped(
            error_code="invalid_tool_arguments",
            error=f"{parsed.name} is not run through call_tool; call {parsed.name} directly.",
        )
    if parsed is None or not _searchable(parsed, tool_id, builtin_ids, mcp_ids):
        shown = tool_id[:_TOOL_ID_MAX_CHARS] if tool_id else "(none)"
        return Unwrapped(
            error_code="unknown_tool",
            error=(
                f"No tool has the id {shown!r} in this conversation. Find tools with "
                "search_tools and pass an id exactly as it returns it; read a tool's "
                "parameters with get_tools."
            ),
        )
    tool_arguments = _tool_arguments(arguments.get("arguments"))
    if tool_arguments is None:
        return Unwrapped(
            error_code="invalid_tool_arguments",
            error=(
                f"arguments must be a JSON object for {tool_id}; read its parameters "
                "with get_tools."
            ),
        )
    if parsed.source == "builtin":
        return Unwrapped(name=parsed.name, arguments=tool_arguments)
    return Unwrapped(
        name=MCP_TOOL_NAME,
        arguments={"server": parsed.server, "tool": parsed.name, "arguments": tool_arguments},
    )


def _searchable(
    parsed: ToolId,
    tool_id: str,
    builtin_ids: Container[str],
    mcp_ids: Container[str],
) -> bool:
    if parsed.source == "builtin":
        return parsed.name not in NOT_INDEXED and parsed.name in builtin_ids
    return tool_id in mcp_ids


def _tool_arguments(value: object) -> dict[str, Any] | None:
    if value is None:
        return {}
    if isinstance(value, str):
        if not value.strip():
            return {}
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if isinstance(value, dict):
        return dict(value)
    return None


def _schema_json(parameters: Mapping[str, Any]) -> str:
    return json.dumps(parameters, ensure_ascii=False, separators=(",", ":"))


def render_search(
    query: str,
    hits: Sequence[ToolEntry],
    ranking: Ranking,
    *,
    offset: int = 0,
    more: bool = False,
) -> tuple[str, dict[str, Any]]:
    """The ``<tool_search>`` result and its UI-only data.

    ``offset`` is echoed when a later page was asked for; ``more`` says ranked
    tools follow this page.
    """
    root: dict[str, object] = {"query": query, "count": len(hits)}
    if offset:
        root["offset"] = offset
    if more:
        root["more"] = True
    if ranking == "lexical":
        root["ranking"] = "lexical"
    lines = [f"<tool_search{attributes(root)}>"]
    for hit in hits:
        values: dict[str, object] = {"id": hit.id, "purpose": hit.purpose}
        if hit.source == "mcp":
            values["source"] = "mcp"
            values["runs"] = hit.runs or "after_approval"
        lines.append(f"<tool{attributes(values)}/>")
    lines.append("</tool_search>")
    data = {
        "tool": SEARCH_TOOLS_NAME,
        "query": query,
        "hits": [{"id": hit.id, "purpose": hit.purpose, "source": hit.source} for hit in hits],
        "ranking": ranking,
        "offset": offset,
        "more": more,
    }
    return "\n".join(lines), data


def render_builtin_tool(entry: ToolEntry) -> str:
    """A built-in tool's description and parameters, as its definition carries them."""
    return (
        f"<tool{attributes({'id': entry.id, 'source': 'builtin'})}>"
        f"<description>{xml_text(entry.description)}</description>"
        f"<parameters>{xml_text(_schema_json(entry.parameters))}</parameters>"
        "</tool>"
    )


def render_unknown_tool(tool_id: str) -> str:
    shown = tool_id[:_TOOL_ID_MAX_CHARS]
    return (
        f"<tool{attributes({'id': shown, 'error': 'unknown_tool'})}>"
        f"{xml_text(UNKNOWN_TOOL_TEXT)}</tool>"
    )


def render_tools(blocks: Sequence[str]) -> str:
    return "<tools>\n" + "\n".join(blocks) + "\n</tools>"


def render_parameters_hint(name: str, parameters: Mapping[str, Any]) -> str:
    """The schema appended to a built-in call that failed validation."""
    return (
        f"\n<parameters{attributes({'tool': name})}>"
        f"{xml_text(_schema_json(parameters))}</parameters>"
    )


__all__ = [
    "CALL_TOOL_NAME",
    "GET_TOOLS_MAX_IDS",
    "GET_TOOLS_NAME",
    "META_TOOL_NAMES",
    "NOT_INDEXED",
    "QUERY_MAX_CHARS",
    "SEARCH_TOOLS_LIMIT_MAX",
    "SEARCH_TOOLS_NAME",
    "ToolEntry",
    "ToolId",
    "Unwrapped",
    "builtin_entry",
    "call_tool_target",
    "dot",
    "first_sentence",
    "index_text",
    "mcp_entry",
    "mcp_purpose",
    "mcp_tool_id",
    "meta_tool_definitions",
    "parse_tool_id",
    "query_terms",
    "rank_entries",
    "render_builtin_tool",
    "render_parameters_hint",
    "render_search",
    "render_tools",
    "render_unknown_tool",
    "unwrap_call_tool",
]
