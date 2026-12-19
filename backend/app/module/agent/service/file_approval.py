"""Approval cards for the librarian's library changes (archive-tools-v36).

When the account's Librarian access asks before writing, moving, or using the
paper basket, a call pauses as an ordinary durable approval. Its preview says
exactly what will happen, decided by a dry run of the same service code: a
``text_edit`` decided without writing, a move planned without changing a row,
and a basket change run in a SAVEPOINT and rolled back. A call that would fail
raises its usual error here, so it fails at once and never asks.

Every preview carries a ``fingerprint`` of exactly what it covers. When the
person approves, the call recomputes it first and refuses with
``approval_stale`` if anything changed in between, so an approval never
applies to something other than what the card showed.
"""

import hashlib
import json
from typing import Any

from app.module.agent.domain.tool_args import (
    DownloadUrlArgs,
    MoveFileDirectoryArgs,
    TextEditArgs,
    TrashArgs,
)
from app.module.agent.exception.domain_error import (
    AgentFileMoveUnavailableError,
    AgentTextEditUnavailableError,
    AgentTrashUnavailableError,
    AgentUrlDownloadUnavailableError,
)
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.agent.service.move_tool import move_source
from app.module.agent.service.trash_tool import refuse_file_path
from app.module.knowledge.schema.file_schema import FileMoveResultSchema, TextEditPreviewSchema
from app.module.knowledge.schema.trash_schema import TrashEntrySchema, TrashRestoreResultSchema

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


# The risk line of a move, with and without a change of who can see the files.
MOVE_RISK = (
    "File ids, links, and citations stay the same; nothing is overwritten. Older "
    "versions keep their old path. Rejecting moves nothing."
)
MOVE_ACCESS_RISK = (
    "This move changes who can see these files through a shared folder. Approving "
    "applies the change in access shown here; rejecting moves nothing."
)
STALE_CODE = "approval_stale"


def _digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:32]


def _text_edit_fingerprint(decided: TextEditPreviewSchema) -> str:
    # Create vs edit, and the file version it edits.
    return _digest({"action": decided.action, "path": decided.path, "file_id": decided.file_id})


def _restore_fingerprint(restored: TrashRestoreResultSchema) -> str:
    return _digest(
        {
            "entry_id": restored.entry_id,
            "restored_path": restored.restored_path,
            "renamed": restored.renamed,
            "renamed_files": restored.renamed_files,
            "restored_files": restored.restored_files,
            "file_id": restored.file_id,
        }
    )


def move_changes_access(planned: FileMoveResultSchema) -> bool:
    """Whether a move gives or takes away another account's read access."""
    return bool(planned.access_gained or planned.access_lost)


async def current_fingerprint(
    args: Any,
    services: AgentToolServices,
    *,
    legacy_path: bool = False,
) -> str | None:
    """Recompute an approved call's fingerprint right before it runs.

    A change that would now fail raises its usual error instead.
    ``legacy_path`` keeps an approval made before file ids existed (a path
    naming an existing file) checkable exactly as it was approved.
    """
    if isinstance(args, TextEditArgs):
        if services.text_edit is None:
            raise AgentTextEditUnavailableError()
        # The real edit waits for an earlier job, so being busy is not a change.
        decided = await services.text_edit.preview(
            args.path,
            args.old_str,
            args.new_str,
            file_id=args.file_id,
            allow_existing_path=legacy_path,
            busy_check=False,
        )
        return _text_edit_fingerprint(decided)
    if isinstance(args, MoveFileDirectoryArgs):
        if services.mover is None:
            raise AgentFileMoveUnavailableError()
        # The move follows in this transaction: tree lock first, then rows.
        source = await move_source(args, services)
        planned = await services.mover.preview(source, args.to_path, lock=True)
        return planned.fingerprint
    if isinstance(args, TrashArgs):
        if services.trash is None:
            raise AgentTrashUnavailableError()
        if args.action == "restore":
            assert args.id is not None
            return _restore_fingerprint(await services.trash.preview_restore(args.id))
        if args.action == "delete":
            if not legacy_path:
                # An older version's id is refused with the current id first.
                await refuse_file_path(args, services)
            moved = await services.trash.preview_delete(path=args.path, file_id=args.file_id)
            return moved.fingerprint
    if isinstance(args, DownloadUrlArgs):
        # Nothing in the library is read or overwritten: a taken name gets a
        # number when the download finishes. Only a request that became
        # invalid is refused here.
        if services.url_downloads is None:
            raise AgentUrlDownloadUnavailableError()
        services.url_downloads.plan(args.url, folder=args.folder, file_name=args.file_name)
    return None


def _clipped(text: str) -> tuple[str, bool]:
    if len(text) <= PREVIEW_TEXT_LIMIT:
        return text, False
    return text[:PREVIEW_TEXT_LIMIT], True


async def text_edit_preview(args: TextEditArgs, services: AgentToolServices) -> dict[str, Any]:
    if services.text_edit is None:
        raise AgentTextEditUnavailableError()
    decided = await services.text_edit.preview(
        args.path, args.old_str, args.new_str, file_id=args.file_id
    )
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
        "fingerprint": _text_edit_fingerprint(decided),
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
    planned = await services.mover.preview(await move_source(args, services), args.to_path)
    changes_access = move_changes_access(planned)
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
        # Account display names (never emails) that gain or lose read access
        # through a folder share; such a move always asks.
        "access_gained": planned.access_gained,
        "access_lost": planned.access_lost,
        "changes_access": changes_access,
        "fingerprint": planned.fingerprint,
        "risk": MOVE_ACCESS_RISK if changes_access else MOVE_RISK,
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
            "fingerprint": _restore_fingerprint(restored),
            "risk": "Approving brings it back into the File Library. Rejecting changes nothing.",
        }
    await refuse_file_path(args, services)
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
        "fingerprint": moved.fingerprint,
        "risk": (
            "Nothing is erased. It can be restored from the paper basket; only the "
            "person can delete forever. Rejecting changes nothing."
        ),
    }


def download_url_preview(args: DownloadUrlArgs, services: AgentToolServices) -> dict[str, Any]:
    """The card of a download: what is fetched from where, and where it goes."""
    if services.url_downloads is None:
        raise AgentUrlDownloadUnavailableError()
    plan = services.url_downloads.plan(args.url, folder=args.folder, file_name=args.file_name)
    return {
        "tool": "download_url",
        "mode": "url_download",
        "url": plan.url,
        "host": plan.host,
        "folder_path": plan.folder_path,
        "file_name": plan.file_name,
        "target_path": plan.target_path,
        # Without a requested name the server's name may replace file_name.
        "name_from_server": plan.requested_file_name is None,
        "max_bytes": plan.max_bytes,
        "risk": (
            "Approving downloads this file from the internet into the File Library; a "
            "name that is already taken gets a number. Rejecting downloads nothing."
        ),
    }
