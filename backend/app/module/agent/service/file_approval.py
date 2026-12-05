"""Approval cards for the librarian's library changes (archive-tools-v36).

When the account's Librarian access asks before writing, moving, or using the
paper basket, a call pauses as an ordinary durable approval. Its preview says
exactly what will happen, decided by a dry run of the same service code: a
``text_edit`` decided without writing, a move planned without changing a row,
and a basket change run in a SAVEPOINT and rolled back. A call that would fail
raises its usual error here, so it fails at once and never asks.
"""

from typing import Any

from app.module.agent.domain.tool_args import MoveFileDirectoryArgs, TextEditArgs, TrashArgs
from app.module.agent.exception.domain_error import (
    AgentFileMoveUnavailableError,
    AgentTextEditUnavailableError,
    AgentTrashUnavailableError,
)
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.schema.trash_schema import TrashEntrySchema

# Characters of old_str / new_str an approval card carries (each).
PREVIEW_TEXT_LIMIT = 4_000
# Moved files and basket items an approval card lists by id.
PREVIEW_ITEMS = 20
# The stable machine code of a declined library change.
DECLINED_CODE = "declined_by_user"
DECLINED_DETAIL = (
    "The person declined this change in the chat, so nothing in the File Library "
    "changed. Do not repeat the same call; ask what they would like instead."
)


def _clipped(text: str) -> tuple[str, bool]:
    if len(text) <= PREVIEW_TEXT_LIMIT:
        return text, False
    return text[:PREVIEW_TEXT_LIMIT], True


async def text_edit_preview(args: TextEditArgs, services: AgentToolServices) -> dict[str, Any]:
    if services.text_edit is None:
        raise AgentTextEditUnavailableError()
    decided = await services.text_edit.preview(args.path, args.old_str, args.new_str)
    old_text, old_truncated = _clipped(args.old_str)
    new_text, new_truncated = _clipped(args.new_str)
    create = decided.action == "created"
    return {
        "tool": "text_edit",
        "mode": "file_write",
        "action": "create" if create else "edit",
        "path": decided.path,
        "file_id": decided.file_id,
        "current_version": decided.current_version,
        "next_version": (decided.current_version or 0) + 1,
        "size_bytes": decided.size_bytes,
        "lines_removed": decided.lines_removed,
        "lines_added": decided.lines_added,
        "old_str": old_text,
        "old_str_truncated": old_truncated,
        "new_str": new_text,
        "new_str_truncated": new_truncated,
        "folders_to_create": decided.folders_to_create,
        "risk": (
            "Approving creates this file in the File Library. Rejecting writes nothing."
            if create
            else "Approving saves a new version; the current one is kept. Rejecting writes nothing."
        ),
    }


async def move_preview(
    args: MoveFileDirectoryArgs,
    services: AgentToolServices,
) -> dict[str, Any]:
    if services.mover is None:
        raise AgentFileMoveUnavailableError()
    planned = await services.mover.preview(args.from_path, args.to_path)
    return {
        "tool": "move_file_directory",
        "mode": "file_move",
        "kind": planned.kind,
        "file_id": planned.file_id,
        "from_path": planned.from_path,
        "to_path": planned.to_path,
        "files": planned.moved_files,
        "folders": planned.moved_folders,
        "merge_into": planned.merge_into,
        "folders_to_create": planned.created_folders,
        "moved": [
            {"file_id": item.file_id, "from_path": item.from_path, "to_path": item.to_path}
            for item in planned.files[:PREVIEW_ITEMS]
        ],
        "risk": (
            "Links, citations, and versions stay the same; nothing is overwritten. "
            "Rejecting moves nothing."
        ),
    }


def _entry(entry: TrashEntrySchema) -> dict[str, Any]:
    return {
        "kind": entry.kind,
        "name": entry.name,
        "original_path": entry.original_path,
        "file_id": entry.file_id,
        "file_count": entry.file_count,
        "folder_count": entry.folder_count,
        "size_bytes": entry.size_bytes,
    }


async def trash_preview(args: TrashArgs, services: AgentToolServices) -> dict[str, Any]:
    if services.trash is None:
        raise AgentTrashUnavailableError()
    if args.action == "restore":
        assert args.id is not None
        restored = await services.trash.preview_restore(args.id)
        return {
            "tool": "trash",
            "mode": "file_trash",
            "action": "restore",
            "ref": args.id,
            "kind": restored.kind,
            "name": restored.name,
            "file_id": restored.file_id,
            "original_path": restored.original_path,
            "restored_path": restored.restored_path,
            "renamed": restored.renamed,
            "renamed_files": restored.renamed_files,
            "restored_files": restored.restored_files,
            "risk": "Approving brings it back into the File Library. Rejecting changes nothing.",
        }
    moved = await services.trash.preview_delete(path=args.path, file_id=args.file_id)
    return {
        "tool": "trash",
        "mode": "file_trash",
        "action": "delete",
        "by": "file_id" if args.file_id is not None else "path",
        "path": args.path,
        "file_id": args.file_id,
        "files": moved.deleted_files,
        "folders": moved.deleted_folders,
        "items": [_entry(entry) for entry in moved.entries[:PREVIEW_ITEMS]],
        # Every basket entry the change makes; ``items`` lists the first ones.
        "item_count": len(moved.entries),
        "risk": (
            "Nothing is erased. It can be restored from the paper basket; only the "
            "person can delete forever. Rejecting changes nothing."
        ),
    }
