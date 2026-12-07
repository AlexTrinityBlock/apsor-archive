"""Shared-file recall for search: the recipient's side of searching shares.

The owner asked that files shared with an account be searchable by it. This
service is the only search code path that reads another account's chunks. It
works through ``SharedItemRepository``, whose every statement runs inside
``share_recipient_scope`` and repeats the share boundary in SQL, so the scope
is never active for an ordinary search statement.

What it may see: the current, non-staged chunks of a current, non-deleted file
that an active share (of a still-active owner) covers, either the shared file
itself or a file inside a shared folder subtree. Never memories, summaries,
history, file names outside the share, or a chunk's contextual-retrieval
context. Results carry the share and the owner's display name and only
recipient-relative paths.

One instance serves one search: the visible shares are read once and reused
for the cache fingerprint, the recall, and the hydration.
"""

from collections.abc import Sequence

from app.module.knowledge.domain.share_domain import (
    AccountRef,
    share_specificity,
    shared_location,
)
from app.module.knowledge.model.file_model import FileModel
from app.module.knowledge.model.file_share_model import SHARE_KIND_FILE, FileShareModel
from app.module.knowledge.protocol.account_directory_protocol import AccountDirectoryProtocol
from app.module.knowledge.protocol.cache_protocol import CacheProtocol
from app.module.knowledge.protocol.file_share_repository_protocol import (
    SharedFileChunk,
    SharedItemRepositoryProtocol,
)
from app.module.knowledge.protocol.shared_search_protocol import SharedHit, SharedRecall
from app.module.knowledge.schema.share_schema import ShareAccountSchema, SharedSearchOriginSchema
from app.module.knowledge.service.cache_keys import user_version_scope


class SharedFileSearch:
    """Recall, fingerprint, and hydrate the chunks of files shared with one account."""

    def __init__(
        self,
        *,
        recipient_user_id: int,
        shared_repository: SharedItemRepositoryProtocol,
        directory: AccountDirectoryProtocol,
        cache: CacheProtocol,
    ) -> None:
        self.recipient_user_id = recipient_user_id
        self.shared_repository = shared_repository
        self.directory = directory
        self.cache = cache
        self._shares: list[FileShareModel] | None = None
        self._owners: dict[int, AccountRef] = {}

    async def _visible_shares(self) -> list[FileShareModel]:
        """Shares addressed to the caller whose owner is still active (read once)."""
        if self._shares is None:
            shares = await self.shared_repository.list_received()
            self._owners = await self.directory.get_many(sorted({s.user_id for s in shares}))
            # A disabled owner's shares are hidden, exactly as in Shared with me.
            self._shares = [share for share in shares if share.user_id in self._owners]
        return self._shares

    async def cache_fingerprint(self) -> str:
        """What a cached search over shares depends on, beyond the caller's own index.

        The visible share ids (a revoked share disappears, a new one appears,
        and a re-share gets a new id), each owner's archive index version (any
        file, folder, move, delete, or new version of the owner's bumps it),
        and the owners' shown names. A change to any of them is a new cache
        key, so a revoked share is never served from the cache.
        """
        shares = await self._visible_shares()
        if not shares:
            return ""
        parts = [",".join(str(share.id) for share in sorted(shares, key=lambda item: item.id))]
        for owner_id in sorted(self._owners):
            if not any(share.user_id == owner_id for share in shares):
                continue
            version = await self.cache.get_version(user_version_scope(owner_id))
            owner = self._owners[owner_id]
            parts.append(f"{owner_id}:{version}:{owner.username}:{owner.display_name or ''}")
        return "|".join(parts)

    async def recall(
        self,
        embedding: Sequence[float],
        *,
        model: str,
        limit: int,
    ) -> SharedRecall:
        """The exact top ``limit`` shared file chunks by dot product, hydrated.

        Only chunks embedded by ``model`` at the query's dimension score, as
        in the caller's own recall; an owner's chunk of another model is left
        out rather than compared across spaces.
        """
        shares = await self._visible_shares()
        if not shares:
            return SharedRecall([], {})
        candidates = await self.shared_repository.shared_file_vector_candidates(
            shares, embedding, model=model, limit=limit
        )
        if not candidates:
            return SharedRecall([], {})
        chunks = await self.shared_repository.shared_file_chunks(
            shares, [candidate.chunk_id for candidate in candidates]
        )
        by_id = {chunk.id: chunk for chunk in chunks}
        return SharedRecall(
            [candidate for candidate in candidates if candidate.chunk_id in by_id],
            by_id,
        )

    def _covering_share(self, file: FileModel) -> FileShareModel | None:
        covering = [
            share
            for share in self._shares or []
            if share.user_id == file.user_id
            and (
                (share.item_kind == SHARE_KIND_FILE and share.file_id == file.id)
                or (
                    share.folder_path is not None
                    and file.raw_file_path.startswith(f"{share.folder_path.rstrip('/')}/")
                )
            )
        ]
        if not covering:
            return None
        return min(
            covering,
            key=lambda share: share_specificity(share.item_kind, share.folder_path, share.id),
        )

    async def hits(self, chunks: Sequence[SharedFileChunk]) -> dict[int, SharedHit]:
        """The file and share of each shared chunk, keyed by chunk id.

        A chunk whose file is no longer covered (revoked or moved out between
        recall and hydration) is simply left out.
        """
        shares = await self._visible_shares()
        if not shares or not chunks:
            return {}
        files = {
            file.id: file
            for file in await self.shared_repository.shared_files_for_search(
                shares, sorted({chunk.source_id for chunk in chunks})
            )
        }
        result: dict[int, SharedHit] = {}
        for chunk in chunks:
            file = files.get(chunk.source_id)
            if file is None or file.user_id != chunk.user_id:
                continue
            share = self._covering_share(file)
            if share is None:
                continue
            display_path, origin = shared_origin(share, self._owners[share.user_id], file)
            result[chunk.id] = SharedHit(file=file, display_path=display_path, origin=origin)
        return result


def shared_origin(
    share: FileShareModel,
    owner: AccountRef,
    file: FileModel,
) -> tuple[str, SharedSearchOriginSchema]:
    """The recipient-visible path of a shared file and the share it is shown under."""
    location = shared_location(
        item_kind=share.item_kind,
        folder_path=share.folder_path,
        raw_file_path=file.raw_file_path,
        file_name=file.file_name,
    )
    return location.display_path, SharedSearchOriginSchema(
        share_id=share.id,
        item_kind="file" if share.item_kind == SHARE_KIND_FILE else "folder",
        share_name=location.share_name,
        path=location.path,
        owner=ShareAccountSchema(
            user_id=owner.user_id,
            username=owner.username,
            display_name=owner.display_name,
        ),
    )
