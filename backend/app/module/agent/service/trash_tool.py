"""Render the agent's ``trash`` tool (archive-tools-v34): the paper basket.

The tool moves File Library files and folders to the paper basket (one file
by ``file_id``, or a whole folder by ``path``; a path naming a file is refused
with its id), browses it
by original location, searches deleted names, and restores items. It never
deletes forever; that is the person's decision in the paper basket page.
Results are strict XML for the model and small dicts for the chat card.
"""

from collections.abc import Mapping
from typing import Any

from app.module.agent.domain.tool_args import TrashArgs
from app.module.agent.domain.tool_catalog import file_ref
from app.module.agent.domain.xml_domain import attributes, xml_text
from app.module.agent.exception.domain_error import (
    AgentTrashUnavailableError,
    TrashPathIsFileError,
)
from app.module.agent.protocol.tool_service_protocol import AgentToolServices
from app.module.knowledge.schema.trash_schema import (
    TrashBrowseSchema,
    TrashEntrySchema,
    TrashInsideFileSchema,
    TrashInsideFolderSchema,
    TrashMoveResultSchema,
    TrashRestoreResultSchema,
    TrashSearchSchema,
)

DELETE_NOTE = (
    "Moved to the paper basket: it is out of the library and search but nothing "
    "is erased. Restore it with action restore and this id. Only the person can "
    "delete it forever."
)
# Items the chat card keeps per result (the model sees every listed row).
CARD_ITEMS = 20


async def refuse_file_path(args: TrashArgs, services: AgentToolServices) -> None:
    """A delete by path that names a file is refused with the file's id.

    path is for folders; one file is deleted by ``file_id``, so the call names
    exactly the version it means. A delete by ``file_id`` of an older version
    is refused with the current version's id.
    """
    if services.trash is None:
        raise AgentTrashUnavailableError()
    if args.action != "delete":
        return
    if args.file_id is not None:
        await services.file_service.require_current_file(args.file_id)
        return
    assert args.path is not None
    file_id = await services.trash.file_id_at(args.path)
    if file_id is not None:
        raise TrashPathIsFileError(args.path, file_id)


async def run_trash(
    args: TrashArgs,
    services: AgentToolServices,
    *,
    legacy_path: bool = False,
) -> tuple[str, dict[str, Any], None]:
    """Run one trash action on the owner's basket.

    ``legacy_path`` resumes an approval made before file ids existed: its
    delete may name a file by path, as it was approved.
    """
    if services.trash is None:
        raise AgentTrashUnavailableError()
    if args.action == "delete":
        if not legacy_path:
            await refuse_file_path(args, services)
        if args.file_id is not None:
            return _delete_result(await services.trash.delete_file(args.file_id), "file_id")
        assert args.path is not None
        return _delete_result(await services.trash.delete_path(args.path), "path")
    if args.action == "list":
        return _list_result(await services.trash.browse(args.path or "/"))
    if args.action == "search":
        assert args.query is not None
        return _search_result(await services.trash.search(args.query, args.path or "/"))
    assert args.id is not None
    return _restore_result(await services.trash.restore(args.id))


def _entry_values(entry: TrashEntrySchema) -> dict[str, object]:
    values: dict[str, object]
    if entry.kind == "file" and entry.file_id is not None:
        # A deleted file is named like every file; restore takes that id.
        values = {
            "ref": file_ref(entry.file_id, entry.original_path),
            "kind": entry.kind,
        }
    else:
        values = {"id": entry.ref, "kind": entry.kind, "path": entry.original_path}
    values["size_bytes"] = entry.size_bytes
    if entry.kind == "folder":
        values["files"] = entry.file_count
        values["folders"] = entry.folder_count
    values["deleted_at"] = entry.deleted_at.isoformat()
    values["deleted_by"] = entry.deleted_by
    return values


def _entry_data(entry: TrashEntrySchema) -> dict[str, Any]:
    return {
        "entry_id": entry.id,
        "ref": entry.ref,
        "kind": entry.kind,
        "name": entry.name,
        "original_path": entry.original_path,
        "original_parent": entry.original_parent,
        "size_bytes": entry.size_bytes,
        "file_count": entry.file_count,
        "folder_count": entry.folder_count,
        "deleted_at": entry.deleted_at.isoformat(),
        "deleted_by": entry.deleted_by,
        "file_id": entry.file_id,
    }


def _empty(name: str, values: Mapping[str, object]) -> str:
    return f"<{name}{attributes({k: v for k, v in values.items() if v is not None})}/>"


def _open(name: str, values: Mapping[str, object]) -> str:
    return f"<{name}{attributes({k: v for k, v in values.items() if v is not None})}>"


def _file_values(file_id: int | None, path: str) -> dict[str, object]:
    """``ref="file:<id> <path>"`` for a file with an id, else its path."""
    return {"ref": file_ref(file_id, path)} if file_id is not None else {"path": path}


def _inside_folder(folder: TrashInsideFolderSchema) -> str:
    return _empty("folder", {"path": folder.original_path, "files": folder.file_count})


def _inside_file(file: TrashInsideFileSchema) -> str:
    return _empty(
        "file",
        {"ref": file_ref(file.file_id, file.original_path), "size_bytes": file.size_bytes},
    )


def _delete_result(
    result: TrashMoveResultSchema,
    by: str,
) -> tuple[str, dict[str, Any], None]:
    content = (
        _open(
            "trash",
            {
                "action": "delete",
                "deleted_files": result.deleted_files,
                "deleted_folders": result.deleted_folders,
            },
        )
        + "".join(_empty("item", _entry_values(entry)) for entry in result.entries)
        + f"<note>{xml_text(DELETE_NOTE)}</note>"
        + "</trash>"
    )
    data = {
        "action": "delete",
        "by": by,
        "entries": [_entry_data(entry) for entry in result.entries[:CARD_ITEMS]],
        "entry_count": len(result.entries),
        "deleted_files": result.deleted_files,
        "deleted_folders": result.deleted_folders,
    }
    return content, data, None


def _list_result(result: TrashBrowseSchema) -> tuple[str, dict[str, Any], None]:
    parts = [
        _open(
            "trash",
            {
                "action": "list",
                "path": result.path,
                "basket_items": result.totals.entries,
                "truncated": "true" if result.truncated else None,
            },
        )
    ]
    parts.extend(
        _empty("location", {"path": location.path, "items": location.entry_count})
        for location in result.locations
    )
    parts.extend(_empty("item", _entry_values(entry)) for entry in result.entries)
    for inside in result.inside:
        parts.append(
            _open(
                "inside",
                {
                    "id": inside.entry.ref,
                    "path": result.path,
                    "files_truncated": "true" if inside.files_truncated else None,
                },
            )
        )
        parts.extend(_inside_folder(folder) for folder in inside.folders)
        parts.extend(_inside_file(file) for file in inside.files)
        parts.append("</inside>")
    if not result.locations and not result.entries and not result.inside:
        parts.append(
            _empty(
                "empty",
                {"reason": "basket_empty" if result.totals.entries == 0 else "nothing_here"},
            )
        )
    parts.append("</trash>")
    count = len(result.entries) + sum(
        len(inside.files) + len(inside.folders) for inside in result.inside
    )
    data = {
        "action": "list",
        "path": result.path,
        "count": count,
        "location_count": len(result.locations),
        "basket_items": result.totals.entries,
        "entries": [_entry_data(entry) for entry in result.entries[:CARD_ITEMS]],
    }
    return "".join(parts), data, None


def _search_result(result: TrashSearchSchema) -> tuple[str, dict[str, Any], None]:
    parts = [
        _open(
            "trash",
            {
                "action": "search",
                "query": result.query,
                "path": result.path,
                "matches": len(result.hits),
                "truncated": "true" if result.truncated else None,
            },
        )
    ]
    for hit in result.hits:
        if hit.kind == "entry":
            parts.append(_empty("item", _entry_values(hit.entry)))
        elif hit.kind == "file":
            parts.append(
                _empty(
                    "file",
                    {
                        **_file_values(hit.file_id, hit.original_path),
                        "size_bytes": hit.size_bytes,
                        "inside": hit.entry.ref,
                    },
                )
            )
        else:
            parts.append(_empty("folder", {"path": hit.original_path, "inside": hit.entry.ref}))
    if not result.hits:
        parts.append(_empty("empty", {"reason": "no_match"}))
    parts.append("</trash>")
    data = {
        "action": "search",
        "query": result.query,
        "path": result.path,
        "count": len(result.hits),
        "hits": [
            {
                "kind": hit.kind,
                "name": hit.name,
                "original_path": hit.original_path,
                "ref": hit.entry.ref if hit.kind != "file" else str(hit.file_id),
                "entry_id": hit.entry.id,
            }
            for hit in result.hits[:CARD_ITEMS]
        ],
    }
    return "".join(parts), data, None


def _restore_result(result: TrashRestoreResultSchema) -> tuple[str, dict[str, Any], None]:
    values = {
        "action": "restore",
        "kind": result.kind,
        "original_path": result.original_path,
        "restored_path": result.restored_path,
        "renamed": "true" if result.renamed else "false",
        "renamed_files": result.renamed_files,
        "folders_recreated": "true" if result.folders_recreated else "false",
        "restored_files": result.restored_files,
        "ref": (
            file_ref(result.file_id, result.restored_path) if result.file_id is not None else None
        ),
    }
    content = _empty("trash", values)
    data = {
        "action": "restore",
        "kind": result.kind,
        "entry_id": result.entry_id,
        "name": result.name,
        "original_path": result.original_path,
        "restored_path": result.restored_path,
        "renamed": result.renamed,
        "renamed_files": result.renamed_files,
        "folders_recreated": result.folders_recreated,
        "restored_files": result.restored_files,
        "file_id": result.file_id,
        "entry_removed": result.entry_removed,
    }
    return content, data, None
