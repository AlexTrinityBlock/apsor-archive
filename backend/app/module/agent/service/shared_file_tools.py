"""Shared files in the agent's tools: marking shared search hits, reading them.

Another account may share a file or folder with this one, read-only. Those
files' chunks appear among ``search_knowledge`` file results, marked
``shared="read-only"`` with the owner's name and the share; ``read_file`` on
such a file id falls back to the shared-with-me reader, which returns the
indexed chunk window of the current version only. Nothing here can change,
move, or delete a shared file; grep, page, and read_image are refused, and
``show_user_file`` answers ``<not_shown_to_user reason="shared"/>``.

Kept apart from ``tool_registry`` so the registry gains only two small hooks.
"""

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from app.module.agent.domain.tool_args import ReadFileArgs
from app.module.agent.domain.tool_catalog import file_ref
from app.module.agent.domain.xml_domain import attributes, clip, clipped_text, xml_text
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.exception.domain_error import InvalidChunkWindowError
from app.module.knowledge.schema.file_schema import ChunkSchema
from app.module.knowledge.schema.search_schema import FileSearchResultSchema
from app.module.knowledge.schema.share_schema import SharedSearchOriginSchema

SHARED_MARK = "read-only"
# The same clip as an own file's read_file chunk.
SHARED_CHUNK_LIMIT = 4_000
SHARED_EXCERPT_LIMIT = 600
SHARED_READ_NOTE = (
    "This file belongs to another account, which shared it with this person "
    "read-only. Only its indexed chunks can be read: no grep, page, picture, "
    "or file card, and it cannot be edited, moved, or deleted. Cite it as "
    "[file:id#chunk] and say whose file it is."
)


def owner_name(origin: SharedSearchOriginSchema) -> str:
    """The owner's shown name: the display name, else the username."""
    return origin.owner.display_name or origin.owner.username


def shared_viewer_url(origin: SharedSearchOriginSchema) -> str:
    """The Shared with me browser at the folder that holds the file."""
    parent = origin.path.rsplit("/", 1)[0] or "/"
    url = f"/library/shared/{origin.share_id}"
    if parent == "/":
        return url
    return f"{url}?path={quote(parent, safe='/')}"


def shared_source_attributes(result: FileSearchResultSchema) -> dict[str, object]:
    """Extra ``<source>`` attributes of a shared search hit; none for an own file."""
    if result.shared is None:
        return {}
    return {
        "shared": SHARED_MARK,
        "owner": owner_name(result.shared),
        "share": result.shared.share_name,
    }


def shared_result_data(result: FileSearchResultSchema) -> dict[str, Any]:
    """Extra data of a shared search hit (its share and a working viewer link)."""
    if result.shared is None:
        return {}
    return {
        "shared": result.shared.model_dump(mode="json"),
        "viewer_url": shared_viewer_url(result.shared),
    }


def _element(name: str, values: Mapping[str, object]) -> str:
    return f"<{name}{attributes({k: v for k, v in values.items() if v is not None})}>"


def _chunk_element(item: ChunkSchema) -> str:
    pages: dict[str, object] = {}
    if item.page_start is not None and item.page_end is not None:
        pages = (
            {"page": item.page_start}
            if item.page_start == item.page_end
            else {"pages": f"{item.page_start}-{item.page_end}"}
        )
    return (
        _element("chunk", {"index": item.chunk, "chars": item.char_count, **pages})
        + clipped_text(item.content, SHARED_CHUNK_LIMIT)
        + "</chunk>"
    )


async def read_shared_file(
    args: ReadFileArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None] | None:
    """Read a chunk window of a file shared with this account, or ``None``.

    ``None`` means the id is not a shared file either, and the caller keeps
    its own ``file_not_found``.
    """
    if services.shared_files is None:
        return None
    if args.grep is not None or args.page is not None or args.read_image:
        found = await services.shared_files.read_shared_chunks(args.file_id, chunk=1, chunk_range=0)
        if found is None:
            return None
        raise InvalidChunkWindowError(
            "This file is shared with this person read-only; read it by chunk "
            "(chunk and chunk_range), not by grep, page, or read_image."
        )
    result = await services.shared_files.read_shared_chunks(
        args.file_id, chunk=args.chunk, chunk_range=args.chunk_range
    )
    if result is None:
        return None
    window, origin = result.window, result.shared
    content = (
        _element(
            "file",
            {
                "ref": file_ref(window.file_id, window.raw_file_path),
                "name": window.file_name,
                "shared": SHARED_MARK,
                "owner": owner_name(origin),
                "share": origin.share_name,
                "total_chunks": window.total_chunks,
                "chunk_start": window.chunk_start,
                "chunk_end": window.chunk_end,
            },
        )
        + xml_text(SHARED_READ_NOTE)
        + "".join(_chunk_element(item) for item in window.chunks)
        + "</file>"
    )
    data: dict[str, Any] = {
        "file_id": window.file_id,
        "raw_file_path": window.raw_file_path,
        "file_name": window.file_name,
        "total_chunks": window.total_chunks,
        "chunk_start": window.chunk_start,
        "chunk_end": window.chunk_end,
        "indexed": True,
        "verbatim": False,
        "shared": origin.model_dump(mode="json"),
        "viewer_url": shared_viewer_url(origin),
        "chunks": [
            {
                "chunk": item.chunk,
                "char_start": item.char_start,
                "char_end": item.char_end,
                "char_count": item.char_count,
                "token_count": item.token_count,
                "excerpt": clip(item.content, SHARED_EXCERPT_LIMIT),
                "content": clip(item.content, SHARED_CHUNK_LIMIT),
                "page_start": item.page_start,
                "page_end": item.page_end,
            }
            for item in window.chunks
        ],
    }
    if args.show_user_file:
        # No file card for another account's file: say so instead of
        # silently showing nothing.
        content += f"<not_shown_to_user{attributes({'reason': 'shared'})}/>"
    return content, data, None
