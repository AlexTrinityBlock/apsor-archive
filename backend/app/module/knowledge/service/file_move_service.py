"""Move one File Library file, or a folder with everything in it, to a new path.

The agent's ``move_file_directory`` tool runs here. It reuses the File
Library's own move paths: a file goes through ``FileService.move_file`` and a
folder whose destination is free through ``FileService.move_folder``, so file
ids, versions, chunks, embeddings, thumbnails, shares, and stored bytes stay
attached to the same rows and only paths change. Nothing is copied.

The one new case is a folder moved onto a folder that already exists: the two
trees merge (same-name subfolders merge recursively). Every destination path
is checked before any row changes; if one file name is already taken, the
whole move is refused and lists every collision. A move is one transaction:
all of it or nothing.

``preview`` runs the same checks without changing anything, for the approval
card. Rows are locked in the File Library's order (files, then folders), so a
move cannot deadlock against a concurrent delete, rename, or copy.

A move never races the ingestion queue: it takes the owner's file-tree lock
first (every enqueue holds it shared) and refuses with ``move_busy`` while a
queued or running job writes the moved file, anything under a moved folder,
or the destination. A job queued before is fenced at publication too (see
``FileService.publish_pending``).

A plan also says whose access changes: a folder share covers everything under
its folder, so a move into or out of a shared folder gives or takes away read
access. The agent always asks the person before such a move.
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from sqlalchemy.exc import IntegrityError

from app.module.knowledge.domain.path_domain import (
    InvalidPathValueError,
    directory_chain,
    extension,
    normalize_directory_path,
    normalize_file_path,
    parent_directory,
    path_segments,
)
from app.module.knowledge.domain.system_folder_domain import refuse_system_folders
from app.module.knowledge.domain.trash_domain import is_under
from app.module.knowledge.exception.domain_error import (
    FileMoveRefusedError,
    InvalidPathError,
    MoveBusyError,
    TreePathConflictError,
)
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import FileShareModel
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.protocol.account_directory_protocol import AccountDirectoryProtocol
from app.module.knowledge.protocol.file_share_repository_protocol import (
    FileShareRepositoryProtocol,
)
from app.module.knowledge.schema.file_schema import FileMoveResultSchema, MovedFileSchema
from app.module.knowledge.service.file_service import FileService
from app.shared.file_move_limits import MOVE_MAX_FILES
from app.shared.time import utcnow

# Files listed by id in a result; the counts always cover every file.
MOVE_LIST_LIMIT = 50
# Collisions and similar paths named in a refusal.
MOVE_PATHS_LIMIT = 50
MOVE_SIMILAR_LIMIT = 5


@dataclass(frozen=True)
class _Plan:
    kind: str
    source: str
    target: str
    file: FileModel | None
    files: list[tuple[FileModel, str]]
    folders: list[tuple[FolderModel, str]]
    merge_into: str | None
    target_folders: dict[str, FolderModel]
    folders_to_create: list[str]
    access_gained: tuple[str, ...] = ()
    access_lost: tuple[str, ...] = ()
    fingerprint: str = ""


class FileMoveService:
    """One owner's library moves on the caller's transaction."""

    def __init__(
        self,
        *,
        files: FileService,
        shares: FileShareRepositoryProtocol,
        directory: AccountDirectoryProtocol | None = None,
        max_files: int | None = None,
    ) -> None:
        self.files = files
        self.file_repository = files.file_repository
        self.folder_repository = files.folder_repository
        self.shares = shares
        self.directory = directory
        self.max_files = max_files if max_files is not None else MOVE_MAX_FILES

    async def preview(
        self,
        from_path: str,
        to_path: str,
        *,
        lock: bool = False,
    ) -> FileMoveResultSchema:
        """What :meth:`move` would do, or the refusal it would raise; changes nothing.

        With ``lock`` the file-tree lock is taken first, as a move does: a
        preview that runs in the same transaction as the move that follows
        (an approved call's check) must not lock rows before the tree.
        """
        plan = await self._plan(from_path, to_path, lock=lock)
        return self._result(plan, created=plan.folders_to_create)

    async def move(self, from_path: str, to_path: str) -> FileMoveResultSchema:
        """Move a file or a whole folder; refusals raise :class:`FileMoveRefusedError`."""
        plan = await self._plan(from_path, to_path, lock=True)
        try:
            if plan.kind == "file":
                assert plan.file is not None
                await self.files.move_file(plan.file.id, path=plan.target)
            elif plan.merge_into is None:
                await self.files.move_folder(plan.source, target_path=plan.target)
            else:
                await self._merge(plan)
        except (IntegrityError, TreePathConflictError) as exc:
            # A name taken between the checks and the write (a concurrent
            # upload or restore): the unique index refused it, nothing moved.
            raise FileMoveRefusedError(
                "move_name_taken",
                f"A name in {plan.target} was taken while the move ran; files are never "
                "overwritten, so nothing was moved.",
                paths=(plan.target,),
            ) from exc
        except MoveBusyError as exc:  # pragma: no cover - checked under the same lock
            raise _busy(exc) from exc
        return self._result(plan, created=plan.folders_to_create)

    # ------------------------------------------------------------------ plan

    async def _plan(self, from_path: str, to_path: str, *, lock: bool) -> _Plan:
        source = _directory(from_path, "from_path")
        target = _directory(to_path, "to_path")
        if source == "/":
            raise FileMoveRefusedError(
                "move_root", "The top of the File Library ('/') cannot be moved."
            )
        if lock:
            # Before any row lock: no job can be queued while the move decides.
            try:
                await self.files.lock_tree_for_move()
            except MoveBusyError as exc:
                raise _busy(exc) from exc
        plan = await self._plan_item(source, target)
        try:
            if plan.kind == "file":
                await self.files.refuse_busy_move(
                    files=[plan.source, plan.target, *plan.folders_to_create], lock=False
                )
            else:
                await self.files.refuse_busy_move(
                    files=plan.folders_to_create, folders=[plan.source, plan.target], lock=False
                )
        except MoveBusyError as exc:
            raise _busy(exc) from exc
        gained, lost = await self._access_changes(plan)
        return replace(
            plan,
            access_gained=await self._names(gained),
            access_lost=await self._names(lost),
            fingerprint=_fingerprint(plan, gained, lost),
        )

    async def _plan_item(self, source: str, target: str) -> _Plan:
        folder = await self.folder_repository.get_by_path(source)
        if folder is not None:
            return await self._plan_folder(folder, target)
        file = await self.file_repository.get_current_by_path(source)
        if file is None:
            similar = await self.files.similar_file_paths(source, limit=MOVE_SIMILAR_LIMIT)
            hint = (
                " Similar paths: " + ", ".join(similar) + "."
                if similar
                else " An item in the paper basket must be restored before it can be moved."
            )
            raise FileMoveRefusedError(
                "move_source_missing",
                f"Nothing is at {source} in the File Library.{hint}",
                paths=tuple(similar),
            )
        return await self._plan_file(file, target)

    async def _plan_file(self, file: FileModel, raw_target: str) -> _Plan:
        source = file.raw_file_path
        if raw_target == source:
            raise FileMoveRefusedError("move_same_path", f"{source} is already there.")
        if await self.folder_repository.get_by_path(raw_target) is not None or raw_target == "/":
            raise FileMoveRefusedError(
                "move_destination_is_folder",
                f"{raw_target} is a folder. to_path is the file's complete new path: to "
                f"move the file into that folder pass "
                f"{raw_target.rstrip('/')}/{file.file_name}.",
                paths=(raw_target,),
            )
        try:
            target = normalize_file_path(raw_target)
        except InvalidPathValueError as exc:
            raise InvalidPathError(f"to_path: {exc}") from exc
        if extension(target) != file.extension:
            raise FileMoveRefusedError(
                "move_extension_change",
                f"A moved file keeps its extension ({file.extension or 'none'}); "
                f"{target} would change it.",
                paths=(target,),
            )
        locked = await self.file_repository.list_current_for_update(
            file_ids=[file.id],
            folder_paths=[],
        )
        if not locked:
            raise FileMoveRefusedError("move_source_missing", f"Nothing is at {source}.")
        if await self.file_repository.get_current_by_path(target) is not None:
            raise FileMoveRefusedError(
                "move_name_taken",
                f"A file is already at {target}; files are never overwritten, so nothing "
                "was moved.",
                paths=(target,),
            )
        to_create = await self._folders_to_create(parent_directory(target))
        return _Plan(
            kind="file",
            source=source,
            target=target,
            file=file,
            files=[(file, target)],
            folders=[],
            merge_into=None,
            target_folders={},
            folders_to_create=to_create,
        )

    async def _plan_folder(self, folder: FolderModel, target: str) -> _Plan:
        source = folder.path
        # A system folder keeps its canonical path; moving into it is fine.
        refuse_system_folders([(folder.path, folder.system_role)])
        if target == source:
            raise FileMoveRefusedError("move_same_path", f"{source} is already there.")
        if is_under(target, source):
            raise FileMoveRefusedError(
                "move_into_itself",
                f"A folder cannot be moved into itself: {target} is inside {source}.",
            )
        if target == "/" or is_under(source, target):
            raise FileMoveRefusedError(
                "move_onto_ancestor",
                f"{target} already contains {source}. Move the items inside {source} "
                "one by one instead.",
            )
        if await self.file_repository.get_current_by_path(target) is not None:
            raise FileMoveRefusedError(
                "move_destination_is_file",
                f"A file is already at {target}; files are never overwritten.",
                paths=(target,),
            )
        existing = await self.folder_repository.get_by_path(target)
        # Count before locking: a folder above the limit is refused without
        # locking thousands of rows first.
        counted = await self.file_repository.count_current_under(source)
        if counted > self.max_files:
            raise FileMoveRefusedError(
                "move_too_large",
                f"{source} holds {counted} files; one move carries at most "
                f"{self.max_files}. Move its subfolders one at a time.",
            )
        locked_paths = [source] if existing is None else [source, target]
        # Files first, then folders: the File Library's lock order.
        locked_files = await self.file_repository.list_current_for_update(
            file_ids=[],
            folder_paths=locked_paths,
        )
        locked_folders = await self.folder_repository.list_for_update(locked_paths)
        source_files = [file for file in locked_files if is_under(file.raw_file_path, source)]
        source_folders = sorted(
            (item for item in locked_folders if item.path == source or is_under(item.path, source)),
            key=lambda item: (item.depth, item.path),
        )
        if not any(item.id == folder.id for item in source_folders):
            raise FileMoveRefusedError("move_source_missing", f"Nothing is at {source}.")
        refuse_system_folders((item.path, item.system_role) for item in source_folders)
        if len(source_files) > self.max_files:
            raise FileMoveRefusedError(
                "move_too_large",
                f"{source} holds {len(source_files)} files; one move carries at most "
                f"{self.max_files}. Move its subfolders one at a time.",
            )
        files = [(file, _rebase(file.raw_file_path, source, target)) for file in source_files]
        folders = [(item, _rebase(item.path, source, target)) for item in source_folders]
        for _row, new_path in (*files, *folders):
            if len(new_path) > 1024:
                raise InvalidPathError(f"{new_path} would exceed 1024 characters.")
        to_create = await self._folders_to_create(parent_directory(target))
        if existing is None:
            return _Plan(
                kind="folder",
                source=source,
                target=target,
                file=None,
                files=files,
                folders=folders,
                merge_into=None,
                target_folders={},
                folders_to_create=to_create,
            )
        target_files = {
            file.raw_file_path
            for file in locked_files
            if file.raw_file_path == target or is_under(file.raw_file_path, target)
        }
        target_folders = {
            item.path: item
            for item in locked_folders
            if item.path == target or is_under(item.path, target)
        }
        collisions = sorted(
            {
                new_path
                for _file, new_path in files
                if new_path in target_files or new_path in target_folders
            }
            | {new_path for _folder, new_path in folders if new_path in target_files}
        )
        if collisions:
            shown = collisions[:MOVE_PATHS_LIMIT]
            more = len(collisions) - len(shown)
            raise FileMoveRefusedError(
                "move_name_taken",
                f"{len(collisions)} name(s) are already taken in {target}, so nothing was "
                "moved: " + ", ".join(shown) + (f" (+{more} more)" if more else "") + ".",
                paths=tuple(shown),
                total=len(collisions),
            )
        shared = [
            new_path
            for item, new_path in folders
            if new_path in target_folders
            and await self.shares.list_for_item(file_id=None, folder_id=item.id)
        ]
        if shared:
            raise FileMoveRefusedError(
                "move_shared_folder_merge",
                "A shared folder cannot be merged into a folder that already exists, "
                "because its share would end: " + ", ".join(shared[:MOVE_PATHS_LIMIT]) + ".",
                paths=tuple(shared[:MOVE_PATHS_LIMIT]),
            )
        return _Plan(
            kind="folder",
            source=source,
            target=target,
            file=None,
            files=files,
            folders=folders,
            merge_into=target,
            target_folders=target_folders,
            folders_to_create=to_create,
        )

    async def _folders_to_create(self, directory: str) -> list[str]:
        """Folders on the way to ``directory`` that do not exist yet (root first)."""
        if directory == "/":
            return []
        missing: list[str] = []
        for path in [*directory_chain(directory)[1:], directory]:
            if await self.folder_repository.get_by_path(path) is not None:
                continue
            if await self.file_repository.get_current_by_path(path) is not None:
                raise FileMoveRefusedError(
                    "move_destination_is_file",
                    f"A file is already at {path}, so no folder can be created there.",
                    paths=(path,),
                )
            missing.append(path)
        return missing

    # ------------------------------------------------------------------ access

    async def _access_changes(self, plan: _Plan) -> tuple[set[int], set[int]]:
        """Recipients who can read a moved item only after, and only before, the move.

        A folder share covers its folder and everything inside it. A share of
        a folder that moves along keeps covering the same items (its path
        follows the folder), and a file share follows the file by id, so only
        shares of folders around the source or the destination change access.
        """
        shares = await self.shares.list_folder_shares()
        if not shares:
            return set(), set()
        moving = {folder.id: new_path for folder, new_path in plan.folders}
        items: list[tuple[str, str]] = [(_old_path(file, plan), new) for file, new in plan.files]
        items.extend((folder.path, new) for folder, new in plan.folders)
        gained: set[int] = set()
        lost: set[int] = set()
        for old, new in items:
            before = _covering(shares, old, {})
            after = _covering(shares, new, moving)
            gained |= after - before
            lost |= before - after
        return gained, lost

    async def _names(self, user_ids: Iterable[int]) -> tuple[str, ...]:
        """Display names (never emails) of the active accounts among ``user_ids``."""
        ids = sorted(set(user_ids))
        if not ids:
            return ()
        if self.directory is None:
            return tuple(f"account {user_id}" for user_id in ids)
        accounts = await self.directory.get_many(ids)
        return tuple(
            sorted(
                (ref.display_name or ref.username for ref in accounts.values()),
                key=str.casefold,
            )
        )

    # ------------------------------------------------------------------ merge

    async def _merge(self, plan: _Plan) -> None:
        """Merge a folder tree into an existing one; every check already passed."""
        now = utcnow()
        mapping: dict[int, FolderModel] = {}
        merged_away: list[FolderModel] = []
        for folder, new_path in plan.folders:
            existing = plan.target_folders.get(new_path)
            if existing is not None:
                mapping[folder.id] = existing
                merged_away.append(folder)
                continue
            parent_id = folder.parent_id
            parent = mapping.get(parent_id) if parent_id is not None else None
            if parent is None:  # pragma: no cover - the source root always merges
                raise InvalidPathError("The source folder tree is incomplete.")
            folder.path = new_path
            folder.depth = len(path_segments(new_path))
            folder.parent_id = parent.id
            folder.updated_at = now
            mapping[folder.id] = folder
        for file, new_path in plan.files:
            # A move never versions a file: id, chunks, embeddings, thumbnail,
            # shares, and the stored original stay attached to the same row.
            file.raw_file_path = new_path
            file.updated_at = now
        # A unique-index refusal here (a name taken since the checks) reaches
        # ``move`` as IntegrityError and becomes ``move_name_taken``.
        await self.file_repository.flush()
        await self.folder_repository.delete_many(merged_away)
        await self.files.bump_index_version()

    # ------------------------------------------------------------------ result

    def _result(self, plan: _Plan, *, created: Sequence[str]) -> FileMoveResultSchema:
        listed = sorted(plan.files, key=lambda item: item[1])[:MOVE_LIST_LIMIT]
        return FileMoveResultSchema(
            kind="file" if plan.kind == "file" else "folder",
            from_path=plan.source,
            to_path=plan.target,
            file_id=plan.file.id if plan.file is not None else None,
            moved_files=len(plan.files),
            moved_folders=len(plan.folders),
            merge_into=plan.merge_into,
            created_folders=list(created),
            files=[
                MovedFileSchema(file_id=file.id, from_path=_old_path(file, plan), to_path=new)
                for file, new in listed
            ],
            files_truncated=len(plan.files) > len(listed),
            access_gained=list(plan.access_gained),
            access_lost=list(plan.access_lost),
            fingerprint=plan.fingerprint,
        )


def _busy(exc: MoveBusyError) -> FileMoveRefusedError:
    return FileMoveRefusedError("move_busy", str(exc), paths=exc.paths)


def _covering(shares: Sequence[FileShareModel], path: str, moved: dict[int, str]) -> set[int]:
    """Recipients of the folder shares that cover ``path`` (``moved``: new folder paths)."""
    recipients: set[int] = set()
    for share in shares:
        root = moved.get(share.folder_id or 0, share.folder_path)
        if root is not None and (path == root or is_under(path, root)):
            recipients.add(share.recipient_user_id)
    return recipients


def _fingerprint(plan: _Plan, gained: set[int], lost: set[int]) -> str:
    """A digest of the rows a move covers, their newest change, and the access changes."""
    stamps = [file.updated_at for file, _new in plan.files]
    stamps.extend(folder.updated_at for folder, _new in plan.folders)
    payload = {
        "kind": plan.kind,
        "source": plan.source,
        "target": plan.target,
        "merge_into": plan.merge_into,
        "files": sorted(file.id for file, _new in plan.files),
        "folders": sorted(folder.id for folder, _new in plan.folders),
        "newest": max(stamps).isoformat() if stamps else None,
        "gained": sorted(gained),
        "lost": sorted(lost),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:32]


def _old_path(file: FileModel, plan: _Plan) -> str:
    """The file's path before the move (the row may already carry the new one)."""
    current = file.raw_file_path
    if plan.kind == "file":
        return plan.source
    if current == plan.target or is_under(current, plan.target):
        return _rebase(current, plan.target, plan.source)
    return current


def _directory(raw: str, name: str) -> str:
    try:
        return normalize_directory_path(raw)
    except InvalidPathValueError as exc:
        raise InvalidPathError(f"{name}: {exc}") from exc


def _rebase(path: str, old_root: str, new_root: str) -> str:
    return new_root + path[len(old_root) :]
