"""Create a folder path and its missing ancestors (shared by files and the basket)."""

from app.module.knowledge.domain.path_domain import path_segments
from app.module.knowledge.exception.domain_error import TreePathConflictError
from app.module.knowledge.model.folder_model import FolderModel
from app.module.knowledge.protocol.file_repository_protocol import FileRepositoryProtocol
from app.module.knowledge.protocol.folder_repository_protocol import FolderRepositoryProtocol


async def ensure_folder_chain(
    directory: str,
    *,
    user_id: int,
    folder_repository: FolderRepositoryProtocol,
    file_repository: FileRepositoryProtocol,
) -> tuple[FolderModel | None, int]:
    """Create every missing folder in ``directory``.

    Returns the leaf folder (``None`` for the root) and how many folders were
    created. A path held by a current file is ``409 tree_path_conflict``.
    """
    parent_id: int | None = None
    current: FolderModel | None = None
    created = 0
    segments = path_segments(directory)
    for index, segment in enumerate(segments, start=1):
        directory_path = "/" + "/".join(segments[:index])
        folder = await folder_repository.get_by_path(directory_path)
        if folder is None:
            if await file_repository.get_current_by_path(directory_path) is not None:
                raise TreePathConflictError(directory_path)
            folder = await folder_repository.add_if_absent(
                FolderModel(
                    user_id=user_id,
                    parent_id=parent_id,
                    path=directory_path,
                    name=segment,
                    depth=index,
                )
            )
            created += 1
        parent_id = folder.id
        current = folder
    return current, created
