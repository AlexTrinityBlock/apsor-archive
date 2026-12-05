"""Render the agent's ``move_file_directory`` tool (archive-tools-v36).

The tool moves one file, or a folder with everything in it, through the
knowledge slice's ``FileMoveService`` on the tool call's owner-scoped session.
The source is a path (a file or a folder) or one file's id. The model sees
strict XML whose every moved file is a ``file:<id> <path>`` line; the chat
card gets a small dict.
"""

from typing import Any

from app.module.agent.domain.tool_args import MoveFileDirectoryArgs
from app.module.agent.domain.xml_domain import attributes, xml_text
from app.module.agent.exception.domain_error import AgentFileMoveUnavailableError
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.schema.file_schema import FileMoveResultSchema

MOVE_NOTE = (
    "Only paths changed: the file ids stay the same, so keep using them; citations, "
    "links, and shares follow the ids. Older versions of a file keep the path they "
    "had. Items already in the paper basket keep their old paths: restoring one puts "
    "it back there and recreates the folders it needs."
)
# Moved files the chat card keeps (the model sees every listed line).
CARD_FILES = 20
# Folders the card names as created.
CARD_CREATED = 20


async def move_source(args: MoveFileDirectoryArgs, services: AgentToolServices) -> str:
    """The path the move starts from: ``from_path``, or the current file ``from_file_id``.

    An older version's id is refused with the current version's id
    (``file_version_replaced``); a deleted or unknown id is ``file_not_found``.
    """
    if args.from_file_id is None:
        assert args.from_path is not None
        return args.from_path
    file = await services.file_service.require_current_file(args.from_file_id)
    return file.raw_file_path


async def run_move(
    args: MoveFileDirectoryArgs,
    services: AgentToolServices,
) -> tuple[str, dict[str, Any], None]:
    """Move one file or folder tree; refusals raise ``FileMoveRefusedError``."""
    if services.mover is None:
        raise AgentFileMoveUnavailableError()
    source = await move_source(args, services)
    return move_result(await services.mover.move(source, args.to_path))


def move_result(result: FileMoveResultSchema) -> tuple[str, dict[str, Any], None]:
    """The model-facing XML and the card data of one finished move."""
    values: dict[str, object] = {
        "kind": result.kind,
        "from_path": result.from_path,
        "to_path": result.to_path,
        "moved_files": result.moved_files,
        "moved_folders": result.moved_folders,
    }
    if result.merge_into is not None:
        values["merged_into"] = result.merge_into
    if result.created_folders:
        values["created_folders"] = len(result.created_folders)
    if result.files_truncated:
        values["files_listed"] = len(result.files)
    if result.access_gained:
        values["access_gained"] = ", ".join(result.access_gained)
    if result.access_lost:
        values["access_lost"] = ", ".join(result.access_lost)
    lines = "\n".join(f"file:{item.file_id} {item.to_path}" for item in result.files)
    content = f"<move{attributes(values)}>"
    if lines:
        content += f"<files>{xml_text(lines)}</files>"
    if result.created_folders:
        content += (
            f"<created_folders>{xml_text(chr(10).join(result.created_folders))}</created_folders>"
        )
    content += f"<note>{xml_text(MOVE_NOTE)}</note></move>"
    data: dict[str, Any] = {
        "kind": result.kind,
        "from_path": result.from_path,
        "to_path": result.to_path,
        "file_id": result.file_id,
        "moved_files": result.moved_files,
        "moved_folders": result.moved_folders,
        "merged": result.merge_into is not None,
        "merge_into": result.merge_into,
        "created_folders": result.created_folders[:CARD_CREATED],
        "created_folder_count": len(result.created_folders),
        "access_gained": result.access_gained,
        "access_lost": result.access_lost,
        "files": [
            {"file_id": item.file_id, "from_path": item.from_path, "to_path": item.to_path}
            for item in result.files[:CARD_FILES]
        ],
    }
    return content, data, None
