"""Shared files in the agent's tools: marking shared search hits, reading them.

Another account may share a file or folder with this one, read-only. Those
files' chunks appear among ``search_knowledge`` file results, marked
``shared="read-only"`` with the owner's name and the share; ``read_file`` on
such a file id falls back to the shared-with-me reader, which reads the
current version's text like an own file (offset, chunk, page, or grep, the
same coordinates), rebuilt from its indexed chunks and never verbatim.
Nothing here can change, move, or delete a shared file; ``read_image`` is
refused, and ``show_user_file`` answers ``<not_shown_to_user reason="shared"/>``.

Kept apart from ``tool_registry`` so the registry gains only small hooks.
"""

from collections.abc import Mapping
from typing import Any, Protocol
from urllib.parse import quote

from app.module.agent.domain.tool_args import ReadFileArgs
from app.module.agent.domain.tool_catalog import file_ref
from app.module.agent.domain.xml_domain import attributes, xml_text
from app.module.agent.protocol.tool_service_protocol import (
    AgentToolServices,
    FileTextReaderProtocol,
    SharedFileTextProtocol,
)
from app.module.knowledge.exception.domain_error import InvalidChunkWindowError
from app.module.knowledge.schema.file_schema import FilePageLocationSchema
from app.module.knowledge.schema.search_schema import FileSearchResultSchema
from app.module.knowledge.schema.share_schema import SharedSearchOriginSchema

SHARED_MARK = "read-only"
SHARED_READ_NOTE = (
    "This file belongs to another account, which shared it with this person "
    "read-only. Read it like any file (offset, chunk, page, grep); its text "
    "is rebuilt from the index, so it is not verbatim, and no picture or file "
    "card is available. It cannot be edited, moved, or deleted. Cite it as "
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


class ReadFileBody(Protocol):
    """``tool_registry._read_file_body``: renders a read through a given reader."""

    async def __call__(
        self,
        args: ReadFileArgs,
        services: AgentToolServices,
        images: None,
        reader: FileTextReaderProtocol,
    ) -> tuple[str, dict[str, Any], object]: ...


async def read_shared_file(
    args: ReadFileArgs,
    services: AgentToolServices,
    body: ReadFileBody,
) -> tuple[str, dict[str, Any], None] | None:
    """Read a file shared with this account like an own file, or ``None``.

    ``None`` means the id is not a shared file either, and the caller keeps
    its own ``file_not_found``. The read, page lookup, and grep are the own
    file renderer's (``body``) over the shared text, so the coordinates are
    the same; the result is then marked with the owner and the share.
    """
    if services.shared_files is None:
        return None
    text = await services.shared_files.read_shared_text(args.file_id)
    if text is None:
        return None
    if args.read_image:
        raise InvalidChunkWindowError(
            "This file is shared with this person read-only; read_image is not "
            "available for it. Read its text with offset, chunk, page, or grep."
        )
    if args.page is not None:
        location = await text.locate_page(args.file_id, args.page)
        if location.chunk is None:
            content, data = _page_missing(text, args.page, location)
            return _marked(content, data, text.shared, args)
    content, data, _file = await body(args, services, None, text)
    return _marked(content, data, text.shared, args)


def _page_missing(
    text: SharedFileTextProtocol,
    page: int,
    location: FilePageLocationSchema,
) -> tuple[str, dict[str, Any]]:
    """A page no chunk of the shared file covers: say which pages exist."""
    reason = "no_pages" if location.first_page is None else "page_not_found"
    empty = {"reason": reason, "first_page": location.first_page, "last_page": location.last_page}
    content = (
        _element(
            "file",
            {
                "ref": file_ref(text.file_id, text.raw_file_path),
                "name": text.file_name,
                "total_chunks": text.total_chunks,
                "page": page,
            },
        )
        + f"<empty{attributes({k: v for k, v in empty.items() if v is not None})}/>"
        + "</file>"
    )
    data: dict[str, Any] = {
        "file_id": text.file_id,
        "raw_file_path": text.raw_file_path,
        "file_name": text.file_name,
        "total_chunks": text.total_chunks,
        "page": page,
        "page_status": reason,
        "first_page": location.first_page,
        "last_page": location.last_page,
    }
    return content, data


def _marked(
    content: str,
    data: dict[str, Any],
    origin: SharedSearchOriginSchema,
    args: ReadFileArgs,
) -> tuple[str, dict[str, Any], None]:
    """Mark a rendered read as shared: owner and share on its root, a note, links."""
    open_end = content.index(">")
    if content[open_end - 1] == "/":
        open_end -= 1
    marks = attributes(
        {"shared": SHARED_MARK, "owner": owner_name(origin), "share": origin.share_name}
    )
    note = "<shared_note>" + xml_text(SHARED_READ_NOTE) + "</shared_note>"
    head, tail = content[:open_end], content[open_end:]
    closing = tail.index(">") + 1
    content = head + marks + tail[:closing] + note + tail[closing:]
    if args.show_user_file:
        # No file card for another account's file: say so instead of
        # silently showing nothing.
        content += f"<not_shown_to_user{attributes({'reason': 'shared'})}/>"
    viewer = shared_viewer_url(origin)
    marked = {**data, "shared": origin.model_dump(mode="json"), "viewer_url": viewer}
    if isinstance(data.get("matches"), list):
        marked["matches"] = [
            {**match, "viewer_url": viewer} if isinstance(match, dict) else match
            for match in data["matches"]
        ]
    return content, marked, None
